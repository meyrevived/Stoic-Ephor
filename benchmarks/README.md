# Benchmark tooling

Stdlib-only Python >= 3.10. Run from anywhere; paths are resolved relative to the repo root.

## Pipeline

1. Run the harness (manual, needs `ENMAAS_API_KEY`): `python3 benchmarks/run.py --cycles 5` (or keep using `run.sh` for the baseline harness).
2. Aggregate a run into its summary: `python3 benchmarks/aggregate.py --run <run-id>` writes `benchmarks/results/<run-id>/summary.json`.
3. Publish a run by listing its id in `benchmarks/published-runs.txt` (one id per line; `#` comments allowed). A missing file means nothing is published.
4. Render the README blocks and SVGs: `python3 benchmarks/render_charts.py`.
5. Check they are in sync (for CI / pre-commit): `python3 benchmarks/render_charts.py --check` — writes nothing, exits 1 with a diff of the README table block and the names of differing SVGs, 0 otherwise.

## Publish gate

`render_charts.py` (write mode only) refuses to render when any published run's summary contains excluded samples (`error`, `truncated`, `missing_pair`, `zero_baseline`) in any model/arm. The error message names the run, model, arm and per-bucket counts. `--check` is a pure byte comparison and does not enforce the gate.

To publish a run with excluded samples, re-run the failed calls, re-aggregate, then render. `baseline-20261214` cannot be published as recorded (14 truncated glm-5-3 records: 13 vanilla, 1 counsel).

## Arm and model discovery

- If `benchmarks/arms.json` exists, its `arms` array defines the known arms and their order (allowlist). Otherwise the known set is the union of `meta.json["arms"]` and arms seen in records: `vanilla` first, rest sorted.
- Models are the directories under `benchmarks/results/<run-id>/` that contain a `records.jsonl`. If `meta.json` declares a `models` list (python-port harness), models outside it are ignored and counted in `warnings.unknown_model`.
- Records naming unknown arms or models are ignored, counted in `warnings.unknown_arm` / `warnings.unknown_model`.
- Duplicate records for the same `(model, cycle, prompt_id, arm)`: last one wins, counted in `warnings.duplicates`.
- Bad JSONL lines (bad UTF-8, truncated, non-record, non-finite numbers) are skipped, counted in `warnings.bad_lines`.

## Determinism

Both scripts are deterministic: no timestamps, no random ids, sorted keys, floats rounded to 6 decimals. Re-running yields byte-identical output. Tests assert this.

## Files

- `aggregate.py` — CLI: aggregates one run into `summary.json`.
- `render_charts.py` — CLI: rewrites README marker blocks and writes `benchmarks/assets/savings-light.svg` / `savings-dark.svg`; `--check` mode.
- `bench_records.py`, `bench_metrics.py`, `bench_summary.py` — record parsing, metrics, summary document.
- `bench_publish.py`, `bench_table.py`, `bench_svg.py`, `bench_readme.py` — publish list + gate, README table, SVG charts, README marker splicing.
- `bench_common.py` — shared constants, `BenchError`, run-id validation.

## Tests

`npm test` runs the Node tests and `python3 -m unittest discover -s tests/py -p "test_*.py"`.
