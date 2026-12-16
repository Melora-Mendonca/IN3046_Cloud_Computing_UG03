"""
Turn the Azure results into two things the rest of the team can use.

1. category_summary.csv
   How many Azure functions fall in each SPES category, plus how they did in
   the evaluation days (calls, cold starts, wasted memory). Good for the report.

2. function_profiles.json  +  replay/<name>.csv
   A handful of real Azure functions (one per category) for the live demo.
   - function_profiles.json tells the controller what it needs per function:
     the category, the waiting times to expect, give-up and pre-warm limits,
     and which functions trigger it. This replaces the placeholder rule.
   - replay/<name>.csv holds the calls per slot from the two evaluation days
     for Locust to replay against the matching OpenFaaS function.

It reads the output of the Azure simulator (SPES_Final folder) to choose the
functions, and the processed trace files to get their histories.

Run:
  python azure_profiles.py --data-dir <processed-spes> --results-dir <SPES_Final> --out-dir <folder>

Options worth knowing:
  --slot-seconds 6     replay one Azure minute in 6 seconds (default 60 = real time)
  --max-functions 10   OpenFaaS CE allows 15 functions per namespace
  --call-cap 20        cap calls per slot so the laptop cluster is not flooded
"""

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path

import pandas as pd

from spes_rules import (
    ALWAYS_WARM, REGULAR, APPRO_REGULAR, DENSE, SUCCESSIVE, CORRELATED,
    POSSIBLE, PULSED, UNKNOWN, STRATEGY, predictions_for, categorise_all,
)

MINUTES_PER_DAY = 1440
TRAIN_DAYS = 12
EVAL_DAYS = 2
OPENFAAS_CE_LIMIT = 15

# Order matters: one function per category is chosen in this order.
DEMO_CATEGORIES = [REGULAR, APPRO_REGULAR, POSSIBLE, CORRELATED, SUCCESSIVE,
                   DENSE, PULSED, ALWAYS_WARM]


def norm(label):
    """'Appro-Regular' -> 'appro_regular'; the runtime-only 'New_Poss' counts as possible."""
    name = label.lower().replace("-", "_").replace(" ", "_")
    return POSSIBLE if name == "new_poss" else name


def read_csv_rows(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------------------
# 1. The categorised summary (needs only the results folder, no traces)
# ---------------------------------------------------------------------------
def write_category_summary(results_dir, out_dir):
    assigned = {r["function_id"]: norm(r["category"])
                for r in read_csv_rows(results_dir / "category_assignments.csv")}
    totals = defaultdict(lambda: {"functions": 0, "eval_functions": 0, "calls": 0,
                                  "cold_starts": 0, "wasted_minutes": 0})
    # The assignments file lists every catalogue function, including ones never seen
    # in training (all labelled Unknown). category_counts.csv counts training
    # functions only, which is what the paper's category table uses.
    for row in read_csv_rows(results_dir / "category_counts.csv"):
        totals[norm(row["category"])]["functions"] += int(row["count"])
    for row in read_csv_rows(results_dir / "per_function_results.csv"):
        category = assigned.get(row["function_id"], UNKNOWN)
        t = totals[category]
        t["eval_functions"] += 1
        t["calls"] += int(row["invocations"])
        t["cold_starts"] += int(row["cold_starts"])
        t["wasted_minutes"] += int(row["wasted_memory_minutes"])

    all_functions = sum(t["functions"] for t in totals.values())
    path = out_dir / "category_summary.csv"
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["category", "functions", "share_of_functions", "eval_functions",
                    "eval_calls", "cold_starts", "wasted_memory_minutes"])
        for category in DEMO_CATEGORIES + [UNKNOWN]:
            t = totals.get(category)
            if t:
                w.writerow([category, t["functions"], f"{t['functions'] / all_functions:.3f}",
                            t["eval_functions"], t["calls"], t["cold_starts"],
                            t["wasted_minutes"]])
    print(f"Wrote {path}")
    return assigned


# ---------------------------------------------------------------------------
# 2. Choosing the demo functions
# ---------------------------------------------------------------------------
def choose_functions(assigned, results_dir, max_functions, min_active, max_active):
    """Pick demo functions: one per category first, then a second round if room."""
    active_minutes = {r["function_id"]: int(r["invoked_minutes"])
                      for r in read_csv_rows(results_dir / "per_function_results.csv")}

    pools = {}
    for category in DEMO_CATEGORIES:
        ids = [fid for fid, cat in assigned.items() if cat == category and fid in active_minutes]
        if category != ALWAYS_WARM:
            ids = [fid for fid in ids if min_active <= active_minutes[fid] <= max_active]
        ids.sort(key=lambda fid: (active_minutes[fid], fid))
        if ids:
            middle = len(ids) // 2          # the typical function, not an extreme one
            pools[category] = ids[middle:] + ids[:middle][::-1]
        else:
            print(f"Warning: no suitable {category} function found")

    chosen = []
    for round_number in range(2):
        for category in DEMO_CATEGORIES:
            pool = pools.get(category, [])
            if round_number < len(pool) and len(chosen) < max_functions:
                if category == ALWAYS_WARM and round_number > 0:
                    continue
                chosen.append((pool[round_number], category))
    return chosen


# ---------------------------------------------------------------------------
# 3. Reading the traces for just those functions
# ---------------------------------------------------------------------------
def load_series(path, wanted_indexes, first_day, days):
    series = {i: [0] * (days * MINUTES_PER_DAY) for i in wanted_indexes}
    columns = ["function_index", "day", "minute_of_day", "invocation_count"]
    for chunk in pd.read_csv(path, compression="gzip", chunksize=1_000_000, usecols=columns):
        chunk = chunk[chunk["function_index"].isin(wanted_indexes)]
        for index, day, minute, calls in chunk[columns].itertuples(index=False):
            series[index][(day - first_day) * MINUTES_PER_DAY + minute - 1] = int(calls)
    return series


class Series:
    """Just enough of a function for the categorisation rules."""
    def __init__(self, app, counts):
        self.app = app
        self.counts = counts


# ---------------------------------------------------------------------------
# 4. Putting it together
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--results-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--max-functions", type=int, default=10)
    parser.add_argument("--min-active", type=int, default=5,
                        help="smallest number of evaluation minutes with calls to consider")
    parser.add_argument("--max-active", type=int, default=1500)
    parser.add_argument("--slot-seconds", type=int, default=60)
    parser.add_argument("--call-cap", type=int, default=20)
    args = parser.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "replay").mkdir(exist_ok=True)

    assigned = write_category_summary(args.results_dir, args.out_dir)
    chosen = choose_functions(assigned, args.results_dir, args.max_functions,
                              args.min_active, args.max_active)

    # Correlated functions need their trigger in the demo too, so Locust can
    # replay the trigger and the controller can see it fire.
    candidates = defaultdict(list)
    path = args.results_dir / "correlation_candidates.csv"
    if path.exists():
        for row in read_csv_rows(path):
            candidates[row["target_function_id"]].append(
                (row["candidate_function_id"], int(row["lag_minutes"])))
    chosen_ids = {fid for fid, _ in chosen}
    triggers_of = {}
    for fid, category in list(chosen):
        if category == CORRELATED and candidates.get(fid):
            triggers_of[fid] = candidates[fid][:3]
            best_id = triggers_of[fid][0][0]
            # A trigger is needed for the demo to make sense, so it may go over
            # --max-functions, but never over the OpenFaaS CE limit.
            if best_id not in chosen_ids and len(chosen) < OPENFAAS_CE_LIMIT:
                chosen.append((best_id, assigned.get(best_id, UNKNOWN)))
                chosen_ids.add(best_id)

    catalog = {r["function_id"]: r for r in read_csv_rows(args.data_dir / "function_catalog.csv")}
    needed_ids = set(chosen_ids)
    for pairs in triggers_of.values():
        needed_ids.update(fid for fid, _ in pairs)
    index_of = {fid: int(catalog[fid]["function_index"]) for fid in needed_ids}
    wanted = set(index_of.values())

    print(f"Reading traces for {len(wanted)} functions (this can take a minute or two)...")
    train = load_series(args.data_dir / "training_events.csv.gz", wanted, 1, TRAIN_DAYS)
    evaluation = load_series(args.data_dir / "evaluation_events.csv.gz", wanted, 13, EVAL_DAYS)

    # Cross-check: what would the compact rules say about the same histories?
    mini = {fid: Series(catalog[fid]["app_id"], train[index_of[fid]]) for fid in needed_ids}
    my_rules = categorise_all(mini, TRAIN_DAYS * MINUTES_PER_DAY)

    profiles = []
    taken_names = set()
    for fid, category in chosen:
        name = f"spes-{category.replace('_', '-')}"
        while name in taken_names:
            name += "-2"
        taken_names.add(name)

        counts = train[index_of[fid]]
        plan = STRATEGY.get(category, {"give_up": 1, "prewarm": 2})
        profiles.append({
            "openfaas_name": name,
            "azure_function_id": fid,
            "category": category,
            "always_warm": category == ALWAYS_WARM,
            "predictions_slots": predictions_for(category, counts),
            "give_up_slots": plan["give_up"],
            "prewarm_slots": plan["prewarm"],
            "triggers": [{"azure_function_id": t, "lag_slots": lag}
                         for t, lag in triggers_of.get(fid, [])],
            "compact_rules_category": my_rules[fid].category,
            "eval_call_slots": sum(1 for c in evaluation[index_of[fid]] if c > 0),
            "eval_total_calls": sum(evaluation[index_of[fid]]),
        })

        replay_path = args.out_dir / "replay" / f"{name}.csv"
        with open(replay_path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["slot", "seconds_from_start", "calls", "calls_capped"])
            for slot, calls in enumerate(evaluation[index_of[fid]]):
                w.writerow([slot, slot * args.slot_seconds, calls, min(calls, args.call_cap)])

    # Triggers in the profile are easier to use by OpenFaaS name.
    name_of = {p["azure_function_id"]: p["openfaas_name"] for p in profiles}
    for p in profiles:
        for t in p["triggers"]:
            t["openfaas_name"] = name_of.get(t["azure_function_id"])

    output = {
        "slot_seconds": args.slot_seconds,
        "note": ("Times are in slots; one slot is one Azure minute, replayed in "
                 "slot_seconds seconds. predictions_slots are idle slots between calls."),
        "functions": profiles,
    }
    with open(args.out_dir / "function_profiles.json", "w") as f:
        json.dump(output, f, indent=2)

    print(f"Wrote {args.out_dir / 'function_profiles.json'} and {len(profiles)} replay files\n")
    print(f"{'OpenFaaS name':<24}{'Category':<15}{'Compact rules say':<19}{'Predictions':<14}{'Call slots':>10}")
    for p in profiles:
        print(f"{p['openfaas_name']:<24}{p['category']:<15}{p['compact_rules_category']:<19}"
              f"{str(p['predictions_slots']):<14}{p['eval_call_slots']:>10}")


if __name__ == "__main__":
    main()
