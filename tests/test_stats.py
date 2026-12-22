import json
import os
import random
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from perfgate import report, runner, stats  # noqa: E402


def noisy(center, spread, n=10, seed=1):
    rng = random.Random(seed)
    return [center * (1 + rng.uniform(-spread, spread)) for _ in range(n)]


class TestMannWhitney(unittest.TestCase):
    def test_exact_complete_separation(self):
        r = stats.mann_whitney_u([6, 7, 8, 9, 10], [1, 2, 3, 4, 5])
        self.assertEqual(r.method, "exact")
        self.assertEqual(r.u, 25)
        self.assertAlmostEqual(r.p_value, 1 / 252, places=6)

    def test_exact_reverse_is_not_significant(self):
        r = stats.mann_whitney_u([1, 2, 3, 4, 5], [6, 7, 8, 9, 10])
        self.assertAlmostEqual(r.p_value, 1.0)

    def test_ties_use_normal_approx(self):
        r = stats.mann_whitney_u([2, 3, 3, 4, 5], [1, 2, 2, 3, 3])
        self.assertEqual(r.method, "normal")
        self.assertTrue(0 < r.p_value < 0.2)

    def test_robust_to_one_outlier(self):
        main = noisy(50, 0.02, seed=2)
        main[0] = 500  # one terrible runner moment
        pr = noisy(50, 0.02, seed=3)
        self.assertGreater(stats.mann_whitney_u(pr, main).p_value, 0.05)


class TestBootstrap(unittest.TestCase):
    def test_point_and_interval(self):
        main = noisy(50, 0.03, seed=4)
        pr = [x * 1.2 for x in noisy(50, 0.03, seed=5)]
        b = stats.bootstrap_ratio_ci(main, pr, resamples=4000)
        self.assertTrue(b.low < b.ratio < b.high)
        self.assertTrue(1.1 < b.low and b.high < 1.3)

    def test_deterministic_with_seed(self):
        main, pr = noisy(50, 0.1, seed=6), noisy(55, 0.1, seed=7)
        a = stats.bootstrap_ratio_ci(main, pr, resamples=2000, seed=42)
        b = stats.bootstrap_ratio_ci(main, pr, resamples=2000, seed=42)
        self.assertEqual((a.low, a.high), (b.low, b.high))


class TestVerdictTable(unittest.TestCase):
    """The three rows from the design doc."""

    def test_small_consistent_slowdown_passes(self):
        main = noisy(50, 0.01, seed=10)
        pr = [x * 1.02 for x in noisy(50, 0.01, seed=11)]
        v = stats.decide(main, pr, threshold=0.10)
        self.assertTrue(v.significant)
        self.assertFalse(v.regression)
        self.assertIn("below", v.reason)

    def test_large_but_noisy_passes(self):
        main = [50, 38, 62, 45, 58, 41, 66, 47, 53, 36]
        pr = [44, 75, 49, 70, 41, 80, 52, 61, 43, 66]
        v = stats.decide(main, pr, threshold=0.10)
        self.assertGreater(v.change, 0.10)
        self.assertLess(v.ci_low, 0)
        self.assertFalse(v.regression)
        self.assertIn("noise", v.reason)

    def test_large_and_real_fails(self):
        main = noisy(50, 0.04, seed=12)
        pr = [x * 1.18 for x in noisy(50, 0.04, seed=13)]
        v = stats.decide(main, pr, threshold=0.10)
        self.assertTrue(v.regression)
        self.assertGreater(v.ci_low, 0.05)

    def test_no_change_passes_all_methods(self):
        main, pr = noisy(50, 0.05, seed=14), noisy(50, 0.05, seed=15)
        for m in stats.METHODS:
            self.assertFalse(stats.decide(main, pr, method=m).regression, m)

    def test_improvement_flagged(self):
        main = noisy(50, 0.02, seed=16)
        pr = [x * 0.7 for x in noisy(50, 0.02, seed=17)]
        v = stats.decide(main, pr)
        self.assertTrue(v.improvement)
        self.assertFalse(v.regression)


class TestRunnerHelpers(unittest.TestCase):
    def test_abba_order(self):
        self.assertEqual(runner.trial_order(3), ["main", "pr", "pr", "main", "main", "pr"])
        o = runner.trial_order(10)
        self.assertEqual(o.count("main"), 10)
        self.assertEqual(o.count("pr"), 10)

    def test_extract_summary_export_format(self):
        s = {"metrics": {
            "http_req_duration": {"avg": 30.0, "med": 28.0, "p(95)": 50.5, "p(99)": 80.0},
            "http_req_failed": {"passes": 0, "fails": 1000, "value": 0.002},
            "http_reqs": {"count": 1000, "rate": 33.3}}}
        r = runner.extract_metric(s, "p95")
        self.assertEqual(r, {"latency": 50.5, "error_rate": 0.002, "requests": 1000.0})

    def test_extract_handle_summary_format(self):
        s = {"metrics": {
            "http_req_duration": {"type": "trend", "values": {"p(95)": 42.0, "med": 20.0}},
            "http_req_failed": {"type": "rate", "values": {"rate": 0.0}}}}
        self.assertEqual(runner.extract_metric(s, "med")["latency"], 20.0)

    def test_run_trials_with_fake_measure(self):
        fake = lambda label, i: {"latency": 50.0 if label == "main" else 60.0, "error_rate": 0.0}
        out = runner.run_trials(runner.trial_order(4), fake)
        self.assertEqual(out["pr"][0]["latency"], 60.0)
        self.assertEqual(len(out["main"]), 4)


class TestReportAndCli(unittest.TestCase):
    def test_markdown_and_svg(self):
        main = noisy(50, 0.04, seed=12)
        pr = [x * 1.18 for x in noisy(50, 0.04, seed=13)]
        v = stats.decide(main, pr)
        md = report.markdown({"metric": "p95", "main": main, "pr": pr}, v)
        self.assertIn(report.MARKER, md)
        self.assertIn("Regression detected", md)
        self.assertIn("xychart-beta", md)
        svg = report.svg_chart(main, pr)
        self.assertTrue(svg.startswith("<svg") and svg.strip().endswith("</svg>"))

    def test_cli_compare_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            for name, factor, expected in (("ok", 1.0, 0), ("bad", 1.25, 1)):
                path = os.path.join(d, f"{name}.json")
                main = noisy(50, 0.03, seed=20)
                with open(path, "w") as f:
                    json.dump({"metric": "p95", "main": main,
                               "pr": [x * factor for x in noisy(50, 0.03, seed=21)],
                               "main_error_rate": 0, "pr_error_rate": 0}, f)
                out = os.path.join(d, name)
                env = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
                p = subprocess.run([sys.executable, "-m", "perfgate", "compare", path,
                                    "--out-dir", out, "--resamples", "2000"],
                                   cwd=ROOT, capture_output=True, text=True, env=env)
                self.assertEqual(p.returncode, expected, p.stderr + p.stdout)
                for fn in ("comment.md", "chart.svg", "verdict.json"):
                    self.assertTrue(os.path.exists(os.path.join(out, fn)))

    def test_error_rate_fails(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "r.json")
            main = noisy(50, 0.03, seed=30)
            with open(path, "w") as f:
                json.dump({"main": main, "pr": main, "pr_error_rate": 0.2, "max_error_rate": 0.01}, f)
            env = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
            p = subprocess.run([sys.executable, "-m", "perfgate", "compare", path,
                                "--out-dir", d, "--resamples", "500"],
                               cwd=ROOT, capture_output=True, text=True, env=env)
            self.assertEqual(p.returncode, 1)
            self.assertIn("Error rate too high", p.stdout)


if __name__ == "__main__":
    unittest.main()
