"""Render the PR comment (Markdown) and a trial chart (SVG)."""
from __future__ import annotations

import os
from typing import List, Optional, Sequence

from .stats import Verdict

MARKER = "<!-- perfgate-report -->"


def _fmt_ms(v: float) -> str:
    return f"{v:.0f} ms" if v >= 100 else f"{v:.1f} ms"


def status(v: Verdict, error_failure: Optional[str]) -> str:
    if error_failure:
        return "❌ Error rate too high"
    if v.regression:
        return "❌ Regression detected"
    if v.improvement:
        return "🚀 Faster"
    return "✅ No significant regression"


def markdown(results: dict, v: Verdict, error_failure: Optional[str] = None,
             run_url: Optional[str] = None, chart_url: Optional[str] = None) -> str:
    metric = results.get("metric", "p95")
    main, pr = results["main"], results["pr"]
    lines = [
        MARKER,
        f"### Performance check: {status(v, error_failure)}",
        "",
        f"|  | main | PR |",
        f"|---|---|---|",
        f"| {metric} latency (median of {len(main)} / {len(pr)} trials) "
        f"| {_fmt_ms(v.main_median)} | {_fmt_ms(v.pr_median)} |",
        f"| Change | | **{v.change:+.1%}** ({1 - v.alpha:.0%} CI: {v.ci_low:+.1%} to {v.ci_high:+.1%}) |",
        f"| Mann-Whitney U (one-sided p) | | {'< 0.0001' if v.p_value < 1e-4 else f'{v.p_value:.4f}'} |",
    ]
    if "main_error_rate" in results:
        lines.append(f"| Worst trial error rate | {results['main_error_rate']:.2%} "
                     f"| {results['pr_error_rate']:.2%} |")
    lines += ["", f"**Why:** {error_failure or v.reason}.", ""]
    lines.append(
        f"<sub>Fails only if the slowdown is statistically significant "
        f"(method: `{v.method}`, α={v.alpha}) **and** larger than {v.threshold:.0%}.</sub>")
    lines.append("")

    if chart_url:
        lines += [f"![trial chart]({chart_url})", ""]
    lines += [
        "<details><summary>Trial results</summary>",
        "",
        "```mermaid",
        "xychart-beta",
        f'    title "{metric} latency per trial (ms)"',
        f'    x-axis "trial" [{", ".join(str(i + 1) for i in range(max(len(main), len(pr))))}]',
        f'    y-axis "ms"',
        f"    line [{', '.join(f'{x:.2f}' for x in main)}]",
        f"    line [{', '.join(f'{x:.2f}' for x in pr)}]",
        "```",
        "<sub>First line = main, second line = PR.</sub>",
        "",
        "| trial | main (ms) | PR (ms) |",
        "|---|---|---|",
    ]
    for i in range(max(len(main), len(pr))):
        m = f"{main[i]:.2f}" if i < len(main) else ""
        p = f"{pr[i]:.2f}" if i < len(pr) else ""
        lines.append(f"| {i + 1} | {m} | {p} |")
    lines += ["", "</details>"]
    if run_url:
        lines += ["", f"[Full run, logs and chart artifact]({run_url})"]
    return "\n".join(lines) + "\n"


def svg_chart(main: Sequence[float], pr: Sequence[float], metric: str = "p95",
              width: int = 640, height: int = 320) -> str:
    """Strip plot: every trial as a dot, a bar at each group's median."""
    from .stats import median

    pad_l, pad_r, pad_t, pad_b = 64, 24, 40, 40
    all_v: List[float] = list(main) + list(pr)
    lo, hi = min(all_v), max(all_v)
    span = (hi - lo) or max(hi * 0.1, 1.0)
    lo, hi = max(0.0, lo - span * 0.15), hi + span * 0.15

    def y(v: float) -> float:
        return pad_t + (hi - v) / (hi - lo) * (height - pad_t - pad_b)

    plot_w = width - pad_l - pad_r
    groups = [("main", main, "#6b7280", pad_l + plot_w * 0.3),
              ("PR", pr, "#d9480f", pad_l + plot_w * 0.7)]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
           f'viewBox="0 0 {width} {height}" font-family="system-ui,sans-serif" font-size="12">',
           f'<rect width="100%" height="100%" fill="#fff"/>',
           f'<text x="{pad_l}" y="22" font-size="14" font-weight="600" fill="#111">'
           f'{metric} latency per trial</text>']
    for i in range(5):
        v = lo + (hi - lo) * i / 4
        yy = y(v)
        out.append(f'<line x1="{pad_l}" x2="{width - pad_r}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="#e5e7eb"/>')
        out.append(f'<text x="{pad_l - 8}" y="{yy + 4:.1f}" text-anchor="end" fill="#6b7280">{v:.1f} ms</text>')
    for name, vals, color, cx in groups:
        n = len(vals)
        for i, v in enumerate(vals):
            jitter = (i - (n - 1) / 2) * min(8.0, 80.0 / max(n, 1))
            out.append(f'<circle cx="{cx + jitter:.1f}" cy="{y(v):.1f}" r="5" fill="{color}" fill-opacity="0.75"/>')
        if vals:
            my = y(median(vals))
            out.append(f'<line x1="{cx - 56}" x2="{cx + 56}" y1="{my:.1f}" y2="{my:.1f}" stroke="{color}" stroke-width="2.5"/>')
            out.append(f'<text x="{cx + 60}" y="{my + 4:.1f}" fill="{color}">median {median(vals):.1f}</text>')
        out.append(f'<text x="{cx}" y="{height - 14}" text-anchor="middle" font-weight="600" fill="{color}">{name}</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


def github_run_url() -> Optional[str]:
    server = os.environ.get("GITHUB_SERVER_URL")
    repo = os.environ.get("GITHUB_REPOSITORY")
    run_id = os.environ.get("GITHUB_RUN_ID")
    if server and repo and run_id:
        return f"{server}/{repo}/actions/runs/{run_id}"
    return None
