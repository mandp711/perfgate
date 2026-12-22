"""Start the main and PR containers and load-test them alternately with k6."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

# k6 summary keys for each metric name we accept on the command line.
METRIC_KEYS = {"p95": "p(95)", "p99": "p(99)", "p90": "p(90)", "med": "med", "avg": "avg"}


def log(msg: str) -> None:
    print(f"[perfgate] {msg}", file=sys.stderr, flush=True)


def sh(cmd: List[str], check: bool = True, capture: bool = False) -> subprocess.CompletedProcess:
    log("$ " + " ".join(cmd))
    return subprocess.run(cmd, check=check, text=True,
                          stdout=subprocess.PIPE if capture else None)


@dataclass
class Target:
    label: str          # "main" or "pr"
    image: str
    container: str
    host_port: int


@dataclass
class RunConfig:
    main_image: str
    pr_image: str
    k6_script: str
    trials: int = 10
    warmup: int = 1
    metric: str = "p95"
    app_port: int = 8080
    health_path: str = "/health"
    health_timeout: float = 120.0
    cpus: Optional[str] = None
    memory: Optional[str] = None
    env: Dict[str, str] = field(default_factory=dict)
    k6_env: Dict[str, str] = field(default_factory=dict)
    k6_mode: str = "auto"         # auto | local | docker
    k6_image: str = "grafana/k6:latest"
    max_error_rate: float = 0.01
    cooldown: float = 2.0


def trial_order(trials: int) -> List[str]:
    """ABBA counterbalancing: main,pr, pr,main, main,pr ...

    Plain alternation always runs main first in each pair; flipping every
    other pair cancels out any warm-up or drift that favours whichever goes
    second.
    """
    order: List[str] = []
    for i in range(trials):
        order += ["main", "pr"] if i % 2 == 0 else ["pr", "main"]
    return order


def extract_metric(summary: dict, metric: str) -> Dict[str, float]:
    """Pull latency + error rate out of a k6 summary (export or handleSummary format)."""
    metrics = summary.get("metrics", summary)
    dur = metrics["http_req_duration"]
    dur = dur.get("values", dur)
    key = METRIC_KEYS[metric]
    if key not in dur:
        raise KeyError(f"k6 summary lacks {key!r}; got {sorted(dur)}")
    failed = metrics.get("http_req_failed", {})
    failed = failed.get("values", failed)
    err = failed.get("rate", failed.get("value", 0.0))
    reqs = metrics.get("http_reqs", {})
    reqs = reqs.get("values", reqs)
    return {"latency": float(dur[key]), "error_rate": float(err or 0.0),
            "requests": float(reqs.get("count", 0))}


def run_trials(order: List[str], measure: Callable[[str, int], Dict[str, float]],
               cooldown: float = 0.0) -> Dict[str, List[Dict[str, float]]]:
    out: Dict[str, List[Dict[str, float]]] = {"main": [], "pr": []}
    for i, label in enumerate(order):
        r = measure(label, i)
        out[label].append(r)
        log(f"trial {i + 1}/{len(order)} {label:>4}: {r['latency']:.2f} ms "
            f"(errors {r['error_rate']:.2%})")
        if cooldown and i + 1 < len(order):
            time.sleep(cooldown)
    return out


class DockerRunner:
    def __init__(self, cfg: RunConfig):
        self.cfg = cfg
        suffix = f"{os.getpid()}"
        self.network = f"perfgate-{suffix}"
        self.targets = {
            "main": Target("main", cfg.main_image, f"perfgate-main-{suffix}", 18081),
            "pr": Target("pr", cfg.pr_image, f"perfgate-pr-{suffix}", 18082),
        }
        self.workdir = tempfile.mkdtemp(prefix="perfgate-")
        os.chmod(self.workdir, 0o777)  # k6 container runs as a non-root user
        mode = cfg.k6_mode
        if mode == "auto":
            mode = "local" if shutil.which("k6") else "docker"
        self.k6_mode = mode

    # ---- lifecycle ----------------------------------------------------- #
    def start(self) -> None:
        sh(["docker", "network", "create", self.network])
        for t in self.targets.values():
            cmd = ["docker", "run", "-d", "--name", t.container, "--network", self.network,
                   "--network-alias", t.label, "-p", f"127.0.0.1:{t.host_port}:{self.cfg.app_port}"]
            if self.cfg.cpus:
                cmd += ["--cpus", self.cfg.cpus]
            if self.cfg.memory:
                cmd += ["--memory", self.cfg.memory]
            for k, v in self.cfg.env.items():
                cmd += ["-e", f"{k}={v}"]
            sh(cmd + [t.image])
        for t in self.targets.values():
            self._wait_healthy(t)

    def stop(self) -> None:
        for t in self.targets.values():
            sh(["docker", "logs", "--tail", "20", t.container], check=False)
            sh(["docker", "rm", "-f", t.container], check=False)
        sh(["docker", "network", "rm", self.network], check=False)
        shutil.rmtree(self.workdir, ignore_errors=True)

    def _wait_healthy(self, t: Target) -> None:
        url = f"http://127.0.0.1:{t.host_port}{self.cfg.health_path}"
        deadline = time.time() + self.cfg.health_timeout
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(url, timeout=2) as r:
                    if 200 <= r.status < 300:
                        log(f"{t.label} healthy at {url}")
                        return
            except (urllib.error.URLError, ConnectionError, OSError):
                pass
            time.sleep(1)
        sh(["docker", "logs", t.container], check=False)
        raise RuntimeError(f"{t.label} container never became healthy at {url}")

    # ---- measurement --------------------------------------------------- #
    def measure(self, label: str, idx: int) -> Dict[str, float]:
        t = self.targets[label]
        out_name = f"{label}-{idx}.json"
        out_path = os.path.join(self.workdir, out_name)
        script = os.path.abspath(self.cfg.k6_script)
        stats = "avg,min,med,max,p(90),p(95),p(99)"
        env = dict(self.cfg.k6_env)

        if self.k6_mode == "local":
            env["BASE_URL"] = f"http://127.0.0.1:{t.host_port}"
            cmd = ["k6", "run", "--quiet", "--no-color", f"--summary-trend-stats={stats}",
                   "--summary-export", out_path]
            for k, v in env.items():
                cmd += ["-e", f"{k}={v}"]
            sh(cmd + [script])
        else:
            env["BASE_URL"] = f"http://{t.label}:{self.cfg.app_port}"
            sdir, sname = os.path.split(script)
            cmd = ["docker", "run", "--rm", "--network", self.network,
                   "-v", f"{sdir}:/scripts:ro", "-v", f"{self.workdir}:/out",
                   self.cfg.k6_image, "run", "--quiet", "--no-color",
                   f"--summary-trend-stats={stats}", "--summary-export", f"/out/{out_name}"]
            for k, v in env.items():
                cmd += ["-e", f"{k}={v}"]
            sh(cmd + [f"/scripts/{sname}"])

        with open(out_path) as f:
            return extract_metric(json.load(f), self.cfg.metric)


def run(cfg: RunConfig) -> dict:
    if cfg.metric not in METRIC_KEYS:
        raise ValueError(f"metric must be one of {sorted(METRIC_KEYS)}")
    runner = DockerRunner(cfg)
    try:
        runner.start()
        for i in range(cfg.warmup):
            for label in ("main", "pr"):
                log(f"warm-up {label} ({i + 1}/{cfg.warmup}), discarded")
                runner.measure(label, -1 - i)
        raw = run_trials(trial_order(cfg.trials), runner.measure, cfg.cooldown)
    finally:
        runner.stop()

    return {
        "metric": cfg.metric,
        "unit": "ms",
        "main_image": cfg.main_image,
        "pr_image": cfg.pr_image,
        "trials": cfg.trials,
        "main": [r["latency"] for r in raw["main"]],
        "pr": [r["latency"] for r in raw["pr"]],
        "main_error_rate": max((r["error_rate"] for r in raw["main"]), default=0.0),
        "pr_error_rate": max((r["error_rate"] for r in raw["pr"]), default=0.0),
        "max_error_rate": cfg.max_error_rate,
        "raw": raw,
    }
