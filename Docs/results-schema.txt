Every experiment run produces files in one agreed format, so that the Flask page and the report analysis can read any run without conversion code. If your component can't produce these columns exactly, tell the team before you write the code.

Where results live:

Google Cloud Storage bucket `in3046-ug03-results`, one folder per run:

    gs://in3046-ug03-results/<run_id>/

Run id format (this is the contract; the runner script produces exactly this):

    run_id = YYYYMMDD-HHMM-<config><runN>        e.g. 20261217-1145-A-run1

- config: A = SPES off, B = SPES on, C = SPES on + priority
- runN: 1, 2, 3... (repeat runs of the same config for noise)

Files per run:

### locust_stats.csv / locust_failures.csv  (produced by Locust)

The load test's own output, used as-is: Locust writes these when run with `--csv <prefix>`. The per-endpoint rows in locust_stats.csv are the source for requests_total, error_rate and the response-time percentiles. Column meanings are Locust's documented ones ("Name" = the request path, "Request Count", "Failure Count", "Median Response Time", "95th percentile" etc.).

### memory.csv  (produced by the runner script)

One row per function, from Prometheus at run end:

| column | type | meaning |
|---|---|---|
| function | string | faas_function label (e.g. low-cpu-use) |
| memory_mb | float | container working-set memory, MiB, 2 d.p. |
| timestamp | ISO-8601 | when the sample was taken |

### controller_log.csv  (produced by the controller, SPES-on runs only)

One row per controller decision:

| column | type | meaning |
|---|---|---|
| timestamp | ISO-8601 UTC | when the decision was made |
| function | string | target function |
| decision | enum | prewarm / hold / evict |
| replicas_before | int | replicas before the action |
| replicas_after | int | replicas requested after the action |
| reason | string | short rule that fired (e.g. "dense: burst predicted 90s") |

Conventions:

- Timestamps: ISO-8601, UTC.
- Latencies: milliseconds (Locust already reports ms).
- Memory: MiB.
- Line endings: LF. One header row per CSV.
- The three configs must be produced by the same runner script with only the
  config letter changed, so the only difference between runs is the config letter.

Simulator validation results:

The offline simulator does not use run_ids or configs, but its validation output (the numbers compared against the paper's reported figures) must use the same metric names as above: cold-start rate, wasted memory time, response-time percentiles, memory usage. so report tables can combine simulator and live results without translation.

