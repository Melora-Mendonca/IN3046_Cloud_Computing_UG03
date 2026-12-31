# Azure trace replay (`locust_replay.py`)

Replays real invocation counts from the Azure evaluation trace against the four
OpenFaaS functions. Locust only generates load: The SPES controller sees the traffic through
Prometheus.

## How to run

```powershell
locust -f locust_replay.py --headless -u 4 -t <duration> --host http://127.0.0.1:8080
```

Replace duration with whatever run time limit you want to in the format: `10m`

## What it does
- Reads `Azure_Traces/processed-spes/evaluation_events.csv.gz` directly.
- Chooses a random chunk of the trace (a random day, 13 or 14, and a random start
  time, default length 180 Azure minutes) and four random Azure functions that are
  active in it. Each Azure function gets its own endpoint, so histories stay separate.
- Sends the recorded number of requests for every minute. Nothing is capped or invented.
- Assumption: the trace has one-minute resolution, so the N requests of a minute are
  spaced evenly across that minute.
- `SPEED` compresses time. `SPEED=24` replays one Azure minute in 2.5 s, so a 180
  minute chunk takes 7.5 minutes. The speed is printed and saved. The controller
  must use the same speed when it reads the metrics.


## Repeat the same workload
```powershell
$env:SEED = "36447"        # the seed printed by the first run
```
Use the same seed, the same `SPEED` and the same duration every time you want
the same workload. Without a seed, each run is different.

## Settings (environment variables, all optional)
| Variable | Meaning | Default |
|---|---|---|
| `SEED` | seed for the random choices | new random seed each run |
| `SPEED` | time compression | 12 |
| `WINDOW_MINUTES` | chunk length in Azure minutes | 180 |
| `DAY`, `START_MINUTE` | fix the chunk instead of choosing it randomly | random |
| `FUNCTIONS` | number of Azure functions to replay | 4 |
| `ENDPOINTS` | OpenFaaS function names, one per replayed function | `low-cpu-use,medium-cpu,heavy-cpu,variable-work` |
| `MIN_ACTIVE_FRAC` | only choose functions active in this share of the chunk | 0.2 |
| `MAX_PER_MINUTE` | only choose functions whose busiest minute is at most this | 30 |
| `OPENFAAS_USER`, `OPENFAAS_PASSWORD` | only sent if the password is set | none |

More than four functions needs more separate OpenFaaS deployments (one per Azure
function) listed in `ENDPOINTS`; the file stops with a message otherwise.

## Limits
- OpenFaaS CE keeps at least one replica, so a call never meets zero pods.
  Cold starts cannot be measured live; they come from the offline simulator.
- The mapping of Azure functions to the four workloads is arbitrary: a function's
  SPES category does not depend on which workload it runs.
