# perfgate

A pull-request performance gate that blocks a PR only when the PR is **clearly and meaningfully** slower than main.

1. **Build** Docker images for `main` and the PR. Your workflow does this step (see `examples/perf.yml`).
2. **Run** both containers on the CI runner. k6 load-tests them one at a time.
3. **Repeat** the test N times (10 by default) in ABBA order (`main, PR, PR, main, …`), so both versions see the same runner noise. One warm-up run per version is thrown away first.
4. **Compare** the two sets of p95 values with a bootstrap CI on `median(PR) / median(main)`. A Mann-Whitney U test is also reported.
5. **Fail** only when the slowdown is significant (the CI is entirely above 0%) **and** larger than the threshold (10% by default). The check also fails if the PR's HTTP error rate is above `max-error-rate`, because latency from a failing service can't be trusted.
6. **Comment** on the PR with a results table, a per-trial chart and a link to the run. The tool edits the same comment on re-runs instead of adding a new one.

| Result | Verdict |
|---|---|
| +2%, very consistent | ✅ pass (real, but too small to care about) |
| +15%, CI −5% to +30% | ✅ pass (could be noise) |
| +18%, CI +12% to +25% | ❌ fail |

## Use it in your repo

Copy [`examples/perf.yml`](examples/perf.yml) to `.github/workflows/perf.yml` and point `uses:` at wherever you host this action. Your app needs:

- a `Dockerfile` at the repo root (or change the `docker build` lines)
- a health endpoint that returns 2xx when the app is ready (`health-path`, default `/health`)
- a k6 script that reads `__ENV.BASE_URL`. If you don't pass one, the bundled [`k6/search.js`](k6/search.js) runs 50 virtual users against `/search` for 30s.

Main inputs (see [`action.yml`](action.yml) for all of them):

| input | default | |
|---|---|---|
| `trials` | 10 | trials per version |
| `metric` | p95 | p95 / p99 / p90 / med / avg |
| `threshold` | 0.10 | smallest slowdown that should fail the check |
| `alpha` | 0.05 | significance level (95% CI) |
| `method` | bootstrap | `bootstrap`, `mannwhitney` or `both` (must all agree) |
| `cpus` | – | `docker --cpus` per container; recommended (`"1"`) |
| `k6-env` | – | e.g. `VUS=50` / `DURATION=30s` |

The action needs `pull-requests: write` to comment. PRs from forks get a read-only token, so the comment step only logs a warning there. The results still show in the job summary.

## CLI

Needs only Python ≥ 3.9 (no dependencies), Docker, and either k6 or the `grafana/k6` image.

```sh
python -m perfgate run --main-image app:main --pr-image app:pr --k6-script k6/search.js --cpus 1
python -m perfgate compare perfgate-results.json --threshold 0.10   # exits 1 on regression
python -m perfgate comment perfgate-out/comment.md --repo owner/name --pr 123
```

`compare` writes `perfgate-out/comment.md`, `chart.svg` and `verdict.json`.

## Tests

```sh
python -m unittest discover -s tests -v
```

[`.github/workflows/selftest.yml`](.github/workflows/selftest.yml) also runs an end-to-end check against the demo app in [`demo/`](demo). It builds two images with the same code (expected to pass) and two where the PR does about 3× the work (expected to fail).

## Notes on the statistics

- The **bootstrap** resamples each group's trials with replacement 10,000 times and takes the 2.5th and 97.5th percentiles of the median ratio. The seed is fixed, so a re-run on the same numbers gives the same verdict.
- **Mann-Whitney U** is one-sided ("is PR stochastically slower?"). It uses the exact distribution when there are no ties and a tie-corrected normal approximation otherwise. Because it works on ranks, a single outlier trial can't swing it.
- With 10 trials per version, the gate can only reliably detect slowdowns larger than the runner's trial-to-trial noise. If your CI is very noisy, raise `trials` or set `cpus` instead of lowering `threshold`.
