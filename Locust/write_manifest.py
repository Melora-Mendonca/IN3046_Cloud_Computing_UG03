
import json
from pathlib import Path
import pandas as pd
import locust_replay as replay   # Runs the selection by importing the locust replay

ROOT = replay.ROOT # Reuses the repo-root path so the manifest is in the same location

# Builds a look-up dictionary, from the simulator's offline classification
cats = pd.read_csv(ROOT / "SPES_Sim" / "Results" / "SPES_Final" / "category_assignments.csv")
cat_by_index = dict(zip(cats["function_index"], cats["category"]))
forget_by_index = dict(zip(cats["function_index"], cats["forget_day"]))

# Creates the manifest itself using the run parameters from the locust_replay file
manifest = {
    "seed": replay.SETTINGS["seed"],
    "speed": replay.SETTINGS["speed"],
    "day": replay.SETTINGS["day"],
    "start_minute": replay.SETTINGS["start_minute"],
    "window_minutes": replay.SETTINGS["window_minutes"],
    "functions": [],
}

# Walks the four chosen functions
for function_index, endpoint, counts in replay.RUN:
    # For each function it adds which endpoint it maps to, its offline category, the forget by date, and two workload facts computed from the counts – total requests and peak rate.
    manifest["functions"].append({
        "function_index": function_index,
        "endpoint": endpoint,
        "category": cat_by_index.get(function_index, "Unknown"),
        "forget_day": forget_by_index.get(function_index),  # Nothing if the simulator never assigned one
        "total_requests": int(counts.sum()),
        "peak_per_minute": int(counts.max()),
    })

# Writes the manifest file
out = Path(__file__).resolve().parent / "replay_manifest.json"
with open(out, "w") as f:
    json.dump(manifest, f, indent=2)
print(f"Manifest written: {out}")
