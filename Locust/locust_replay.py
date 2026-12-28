"""Replays real Azure evaluation-trace invocations against OpenFaaS functions.

What it does
  * Reads evaluation_events.csv.gz directly (columns: function_index, day,
    minute_of_day, invocation_count).
  * Picks a few Azure functions (seeded random) and
    sends each one to its own OpenFaaS endpoint, so their histories stay separate.
  * Replays the recorded counts exactly, minute by minute. Nothing is capped,
    added or randomised except the choice of functions.

Assumptions (also printed at the start of every run)
  * The trace has one-minute resolution, so the N requests of an Azure minute are
    spaced evenly across that minute (request k at (k + 0.5) / N of the minute).
  * SPEED compresses time: SPEED=12 replays one Azure minute in 5 real seconds.
    The speed is reported at the start and saved in the run file. SPEED=1 is real time.
    Whatever reads the live metrics (the controller) must use the same speed.
  * Requests are sent on schedule whether or not earlier ones have finished.


Settings (environment variables, all optional)
  EVAL_FILE        path to evaluation_events.csv.gz   (default Azure_Traces/processed-spes/...)
  SEED             seed for the random choices         (default: a new random seed each run,
                   printed and saved, so any run can be repeated with SEED=<that number>)
  FUNCTIONS        how many Azure functions to replay  (default 4)
  ENDPOINTS        comma list of OpenFaaS function names, one per replayed function
                   (default low-cpu-use,medium-cpu,heavy-cpu,variable-work)
  WINDOW_MINUTES   length of the replayed chunk in Azure minutes (default 180)
  DAY, START_MINUTE   fix the chunk. Left unset, a random day (13 or 14) and a random
                   start time are chosen from the seed
  SPEED            time compression factor             (default 12 -> a 180 minute window takes 15 min)
  MIN_ACTIVE_FRAC  only choose functions active in at least this share of the window (default 0.2)
  MAX_PER_MINUTE   only choose functions whose busiest minute is at most this (default 30)
  OPENFAAS_USER / OPENFAAS_PASSWORD   only sent if the password is set

"""
import itertools
import os
import random
import time
from pathlib import Path

import gevent
import numpy as np
import pandas as pd
from locust import HttpUser, constant, events, task
from locust.exception import StopUser

ROOT = Path(__file__).resolve().parent.parent
EVAL_FILE = Path(os.environ.get("EVAL_FILE", ROOT / "Azure_Traces/processed-spes/evaluation_events.csv.gz"))
USER = os.environ.get("OPENFAAS_USER", "admin")
PASSWORD = os.environ.get("OPENFAAS_PASSWORD")
AUTH = (USER, PASSWORD) if PASSWORD else None
ENDPOINTS = [e for e in os.environ.get(
    "ENDPOINTS", "low-cpu-use,medium-cpu,heavy-cpu,variable-work").split(",") if e]


def load_window(day, start, minutes):
    """counts[function_index] -> int array, one entry per minute of the window."""
    frames = []
    for chunk in pd.read_csv(EVAL_FILE, chunksize=2_000_000,
                             usecols=["function_index", "day", "minute_of_day", "invocation_count"]):
        chunk = chunk[(chunk.day == day) & (chunk.minute_of_day > start)
                      & (chunk.minute_of_day <= start + minutes)]
        if len(chunk):
            frames.append(chunk)
    if not frames:
        raise SystemExit(f"No trace records for day {day}, minutes {start + 1}-{start + minutes}. "
                         "Check EVAL_FILE, DAY and START_MINUTE.")
    ev = pd.concat(frames)
    counts = {}
    for idx, rows in ev.groupby("function_index"):
        arr = np.zeros(minutes, dtype=np.int64)
        np.add.at(arr, (rows.minute_of_day - start - 1).to_numpy(), rows.invocation_count.to_numpy())
        counts[int(idx)] = arr
    return counts


def build_run():
    """Returns (settings, [(function_index, endpoint, counts), ...])."""
    seed = int(os.environ["SEED"]) if os.environ.get("SEED") else random.randrange(1, 100000)
    rng = np.random.default_rng(seed)
    minutes = int(os.environ.get("WINDOW_MINUTES", 180))
    day = int(os.environ["DAY"]) if os.environ.get("DAY") else int(rng.choice([13, 14]))
    start = int(os.environ["START_MINUTE"]) if os.environ.get("START_MINUTE") \
        else int(rng.integers(0, 1440 - minutes + 1))
    s = {"day": day, "start_minute": start, "window_minutes": minutes,
         "speed": float(os.environ.get("SPEED", 12)), "seed": seed}
    print(f"Random chunk from seed {seed} (repeat with SEED={seed})")
    counts = load_window(s["day"], s["start_minute"], s["window_minutes"])

    n = int(os.environ.get("FUNCTIONS", 4))
    if n > len(ENDPOINTS):
        raise SystemExit(f"{n} functions need {n} separate OpenFaaS functions; "
                         f"ENDPOINTS lists {len(ENDPOINTS)}. Deploy more and list them in ENDPOINTS.")
    min_active = float(os.environ.get("MIN_ACTIVE_FRAC", 0.2)) * s["window_minutes"]
    max_peak = int(os.environ.get("MAX_PER_MINUTE", 30))
    eligible = sorted(i for i, c in counts.items() if (c > 0).sum() >= min_active and c.max() <= max_peak)
    if len(eligible) < n:
        raise SystemExit(f"Only {len(eligible)} active functions in this chunk; try another SEED")
    picked = [int(i) for i in rng.choice(eligible, size=n, replace=False)]
    mapping = list(zip(picked, ENDPOINTS[:n]))
    print(f"{len(eligible):,} Azure functions eligible; picked {n}")

    endpoints = [e for _, e in mapping]
    if len(set(endpoints)) != len(endpoints):
        raise SystemExit("Each Azure function needs its own endpoint; ENDPOINTS lists one twice.")
    for i, e in mapping:
        if i not in counts:
            print(f"Warning: Azure function {i} has no calls in this window ({e} will get no requests)")

    s["functions"] = [{"function_index": i, "endpoint": e,
                       "total_requests": int(counts.get(i, np.zeros(1)).sum())} for i, e in mapping]
    return s, [(i, e, counts.get(i, np.zeros(s["window_minutes"], dtype=np.int64))) for i, e in mapping]


def build_schedule(counts, slot_seconds):
    """Seconds after the start for every request; N calls in a minute are spread evenly."""
    return [m * slot_seconds + (k + 0.5) / n * slot_seconds
            for m, n in enumerate(counts) for k in range(int(n))]


SETTINGS, RUN = build_run()
SLOT_SECONDS = 60.0 / SETTINGS["speed"]
_next_user = itertools.count()
_state = {"t0": 0.0, "running": 0}


@events.test_start.add_listener
def on_test_start(environment, **kwargs):
    _state["t0"] = time.time()
    minutes = SETTINGS["window_minutes"] * SLOT_SECONDS / 60
    print(f"Replay: day {SETTINGS['day']}, minutes {SETTINGS['start_minute']}-"
          f"{SETTINGS['start_minute'] + SETTINGS['window_minutes']}, speed x{SETTINGS['speed']:g} "
          f"(1 Azure minute = {SLOT_SECONDS:.1f} s), lasts {minutes:.1f} min")
    for i, e, c in RUN:
        print(f"  Azure function {i} -> {e}  ({int(c.sum())} requests, peak {int(c.max())}/min)")


class TraceUser(HttpUser):
    wait_time = constant(0)

    def on_start(self):
        n = next(_next_user)
        if n >= len(RUN):
            raise StopUser()          # more users than replayed functions
        self.function_index, self.endpoint, self.counts = RUN[n]
        _state["running"] += 1

    def call(self):
        if self.endpoint == "variable-work":
            body, ctype = '{"seconds": 1}', "application/json"
        else:
            body, ctype = "test", "text/plain"
        self.client.post(f"/function/{self.endpoint}", data=body, auth=AUTH,
                         headers={"Content-Type": ctype}, name=f"/function/{self.endpoint}")

    @task
    def replay(self):
        pending = []
        for t in build_schedule(self.counts, SLOT_SECONDS):
            wait = _state["t0"] + t - time.time()
            if wait > 0:
                gevent.sleep(wait)
            pending.append(gevent.spawn(self.call))
        gevent.joinall(pending, timeout=60)
        _state["running"] -= 1
        if _state["running"] == 0:
            self.environment.runner.quit()
        raise StopUser()
