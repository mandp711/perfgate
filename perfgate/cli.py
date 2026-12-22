"""perfgate command line.

    perfgate run      --main-image app:main --pr-image app:pr --k6-script k6/search.js
    perfgate compare  results.json --threshold 0.10
    perfgate comment  comment.md
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Dict, List, Optional

from . import report, runner, stats


def _kv(items: Optional[List[str]]) -> Dict[str, str]:
    out = {}
    for item in items or []:
        k, sep, v = item.partition("=")
        if not sep:
            raise SystemExit(f"expected KEY=VALUE, got {item!r}")
        out[k] = v
    return out


def cmd_run(a: argparse.Namespace) -> int:
    cfg = runner.RunConfig(
        main_image=a.main_image, pr_image=a.pr_image, k6_script=a.k6_script,
        trials=a.trials, warmup=a.warmup, metric=a.metric, app_port=a.app_port,
        health_path=a.health_path, health_timeout=a.health_timeout, cpus=a.cpus,
        memory=a.memory, env=_kv(a.env), k6_env=_kv(a.k6_env), k6_mode=a.k6_mode,
        k6_image=a.k6_image, max_error_rate=a.max_error_rate, cooldown=a.cooldown,
    )
    results = runner.run(cfg)
    with open(a.output, "w") as f:
        json.dump(results, f, indent=2)
    runner.log(f"wrote {a.output}")
    return 0


def cmd_compare(a: argparse.Namespace) -> int:
    with open(a.results) as f:
        results = json.load(f)
    v = stats.decide(results["main"], results["pr"], threshold=a.threshold, alpha=a.alpha,
                     method=a.method, resamples=a.resamples, seed=a.seed)

    max_err = results.get("max_error_rate", a.max_error_rate)
    error_failure = None
    if results.get("pr_error_rate", 0.0) > max_err:
        error_failure = (f"PR error rate {results['pr_error_rate']:.2%} exceeds "
                         f"{max_err:.2%}; latency numbers are not trustworthy")

    os.makedirs(a.out_dir, exist_ok=True)
    chart_path = os.path.join(a.out_dir, "chart.svg")
    with open(chart_path, "w") as f:
        f.write(report.svg_chart(results["main"], results["pr"], results.get("metric", "p95")))
    md = report.markdown(results, v, error_failure, run_url=report.github_run_url(),
                         chart_url=a.chart_url)
    with open(os.path.join(a.out_dir, "comment.md"), "w") as f:
        f.write(md)
    verdict = v.to_dict()
    verdict["error_failure"] = error_failure
    verdict["fail"] = bool(v.regression or error_failure)
    with open(os.path.join(a.out_dir, "verdict.json"), "w") as f:
        json.dump(verdict, f, indent=2)

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(md)
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a") as f:
            f.write(f"fail={'true' if verdict['fail'] else 'false'}\n")
            f.write(f"change={v.change:.4f}\n")

    print(md)
    return 1 if verdict["fail"] and not a.no_fail else 0


def cmd_comment(a: argparse.Namespace) -> int:
    from . import github

    token = a.token or os.environ.get("GITHUB_TOKEN")
    repo = a.repo or os.environ.get("GITHUB_REPOSITORY")
    pr = a.pr or github.pr_number_from_event()
    if not (token and repo and pr):
        print("perfgate: need --token/GITHUB_TOKEN, --repo/GITHUB_REPOSITORY and --pr "
              "(or a pull_request event); skipping comment", file=sys.stderr)
        return 0
    with open(a.body) as f:
        body = f.read()
    url = github.upsert_comment(body, token, repo, int(pr),
                                api_url=os.environ.get("GITHUB_API_URL", "https://api.github.com"))
    print(f"perfgate: comment at {url}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="perfgate", description="Statistically sound PR performance gate")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run alternating k6 trials against main and PR images")
    r.add_argument("--main-image", required=True)
    r.add_argument("--pr-image", required=True)
    r.add_argument("--k6-script", required=True)
    r.add_argument("--trials", type=int, default=10, help="trials per version (default 10)")
    r.add_argument("--warmup", type=int, default=1, help="discarded warm-up runs per version")
    r.add_argument("--metric", default="p95", choices=sorted(runner.METRIC_KEYS))
    r.add_argument("--app-port", type=int, default=8080, help="port the app listens on inside the container")
    r.add_argument("--health-path", default="/health")
    r.add_argument("--health-timeout", type=float, default=120.0)
    r.add_argument("--cpus", help="docker --cpus limit per container, e.g. 1")
    r.add_argument("--memory", help="docker --memory limit per container, e.g. 512m")
    r.add_argument("--env", action="append", metavar="KEY=VALUE", help="env var for both app containers")
    r.add_argument("--k6-env", action="append", metavar="KEY=VALUE", help="env var passed to k6 (-e)")
    r.add_argument("--k6-mode", default="auto", choices=["auto", "local", "docker"])
    r.add_argument("--k6-image", default="grafana/k6:latest")
    r.add_argument("--max-error-rate", type=float, default=0.01)
    r.add_argument("--cooldown", type=float, default=2.0, help="seconds between trials")
    r.add_argument("-o", "--output", default="perfgate-results.json")
    r.set_defaults(func=cmd_run)

    c = sub.add_parser("compare", help="decide pass/fail and render the report")
    c.add_argument("results")
    c.add_argument("--threshold", type=float, default=0.10, help="min slowdown that matters (0.10 = 10%%)")
    c.add_argument("--alpha", type=float, default=0.05, help="significance level (CI = 1-alpha)")
    c.add_argument("--method", default="bootstrap", choices=stats.METHODS)
    c.add_argument("--resamples", type=int, default=10000)
    c.add_argument("--seed", type=int, default=0)
    c.add_argument("--max-error-rate", type=float, default=0.01)
    c.add_argument("--chart-url", help="public URL of chart.svg to embed in the comment")
    c.add_argument("--out-dir", default="perfgate-out")
    c.add_argument("--no-fail", action="store_true", help="always exit 0 (read verdict.json instead)")
    c.set_defaults(func=cmd_compare)

    m = sub.add_parser("comment", help="post or update the PR comment")
    m.add_argument("body", help="markdown file, e.g. perfgate-out/comment.md")
    m.add_argument("--token")
    m.add_argument("--repo", help="owner/name")
    m.add_argument("--pr", type=int)
    m.set_defaults(func=cmd_comment)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    a = build_parser().parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
