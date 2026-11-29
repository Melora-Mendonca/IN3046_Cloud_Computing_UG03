"""Prepare Azure Functions 2019 invocation traces for the SPES controller.

Creates only three files:
  function_catalog.csv       Function ID mapping and SPES relationship metadata.
  training_events.csv.gz     Positive invocation records for days 1-12.
  evaluation_events.csv.gz   Positive invocation records for days 13-14.

A missing event for a function/day/minute means zero invocations.
"""

from __future__ import annotations

import argparse
import gzip
from pathlib import Path
from typing import Dict, Set, Tuple

import numpy as np
import pandas as pd

ID_COLUMNS = ["HashOwner", "HashApp", "HashFunction", "Trigger"]
MINUTE_COLUMNS = [str(i) for i in range(1, 1441)]
EVENT_COLUMNS = ["function_index", "day", "minute_of_day", "invocation_count"]
CHUNK_SIZE = 500
DAYS = 14
MINUTES_PER_DAY = 1440


def find_input_files(input_dir: Path) -> Dict[int, Path]:
    """Find exactly one source invocation CSV for each of the 14 days."""
    files: Dict[int, Path] = {}
    for day in range(1, DAYS + 1):
        filename = f"invocations_per_function_md.anon.d{day:02d}.csv"
        matches = list(input_dir.rglob(filename))
        if len(matches) != 1:
            raise FileNotFoundError(
                f"Expected exactly one {filename} under {input_dir}; found {len(matches)}."
            )
        files[day] = matches[0]
    return files


def build_function_catalog(files: Dict[int, Path]) -> Tuple[pd.DataFrame, Dict[str, int]]:
    """Build one lookup row per HashFunction.

    SPES uses HashFunction as its function key. HashOwner and HashApp are
    retained to find functions belonging to the same owner/application.
    Trigger types are retained for trigger-based correlation checks.
    """
    metadata: Dict[str, dict] = {}
    print("Building function catalogue...")

    for _day, path in files.items():
        for chunk in pd.read_csv(
            path, usecols=ID_COLUMNS, dtype="string", chunksize=100_000
        ):
            if chunk[ID_COLUMNS].isna().any().any():
                raise ValueError(f"Missing identity/trigger value in {path.name}.")

            for owner, app, function, trigger in chunk[ID_COLUMNS].itertuples(
                index=False, name=None
            ):
                owner, app, function, trigger = map(str, (owner, app, function, trigger))
                item = metadata.get(function)
                if item is None:
                    item = {"owner_id": owner, "app_id": app, "triggers": set()}
                    metadata[function] = item
                elif item["owner_id"] != owner or item["app_id"] != app:
                    raise ValueError(
                        "A HashFunction maps to conflicting owners/apps: "
                        f"{function}. Check the source identifiers before continuing."
                    )
                item["triggers"].add(trigger)

    # Stable numbering means the same source dataset always gets the same indices.
    function_ids = sorted(metadata)
    function_to_index = {function_id: i for i, function_id in enumerate(function_ids)}

    rows = []
    for function_id in function_ids:
        item = metadata[function_id]
        rows.append({
            "function_index": function_to_index[function_id],
            "function_id": function_id,
            "owner_id": item["owner_id"],
            "app_id": item["app_id"],
            "trigger_types": "|".join(sorted(item["triggers"])),
        })

    catalog = pd.DataFrame(rows, columns=[
        "function_index", "function_id", "owner_id", "app_id", "trigger_types"
    ])
    return catalog, function_to_index


def validate_counts(chunk: pd.DataFrame, filename: str) -> np.ndarray:
    """Check that all invocation counts are finite non-negative integers."""
    values = chunk[MINUTE_COLUMNS].apply(pd.to_numeric, errors="raise").to_numpy(
        dtype=np.float64, copy=False
    )
    if not np.isfinite(values).all():
        raise ValueError(f"Missing or non-finite invocation count in {filename}.")
    if (values < 0).any():
        raise ValueError(f"Negative invocation count found in {filename}.")
    if (values != np.floor(values)).any():
        raise ValueError(f"Non-integer invocation count found in {filename}.")
    return values


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Create compact SPES traces from Azure Functions 2019."
    )
    parser.add_argument("--input-dir", required=True,
                        help="Folder containing the extracted Azure dataset.")
    parser.add_argument("--output-dir", default="processed-spes",
                        help="Output folder (default: processed-spes).")
    args = parser.parse_args()

    input_dir = Path(args.input_dir).expanduser().resolve()
    output_dir = Path(args.output_dir).expanduser().resolve()
    if not input_dir.is_dir():
        raise NotADirectoryError(f"Input folder does not exist: {input_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)

    files = find_input_files(input_dir)
    catalog, function_to_index = build_function_catalog(files)

    catalog_path = output_dir / "function_catalog.csv"
    train_path = output_dir / "training_events.csv.gz"
    eval_path = output_dir / "evaluation_events.csv.gz"
    catalog.to_csv(catalog_path, index=False)

    print(f"Functions in catalogue: {len(catalog):,}")
    print("Writing compressed events...")
    total_invocations = {"training": 0, "evaluation": 0}

    with gzip.open(train_path, "wt", newline="", encoding="utf-8") as train_handle, \
         gzip.open(eval_path, "wt", newline="", encoding="utf-8") as eval_handle:
        pd.DataFrame(columns=EVENT_COLUMNS).to_csv(train_handle, index=False)
        pd.DataFrame(columns=EVENT_COLUMNS).to_csv(eval_handle, index=False)

        for day, path in files.items():
            split = "training" if day <= 12 else "evaluation"
            handle = train_handle if day <= 12 else eval_handle
            raw_day_total = 0
            output_day_total = 0
            output_rows = 0

            print(f"Processing day {day:02d}: {path.name}")
            for chunk in pd.read_csv(path, chunksize=CHUNK_SIZE, dtype={
                "HashOwner": "string",
                "HashApp": "string",
                "HashFunction": "string",
                "Trigger": "string",
            }):
                missing = [column for column in ID_COLUMNS + MINUTE_COLUMNS
                           if column not in chunk.columns]
                if missing:
                    raise ValueError(f"{path.name} is missing columns: {missing[:10]}")
                if chunk[ID_COLUMNS].isna().any().any():
                    raise ValueError(f"Missing identity/trigger value in {path.name}.")

                values = validate_counts(chunk, path.name)
                raw_day_total += int(values.sum(dtype=np.float64))

                # Melt only this small chunk. Full hashes are replaced by compact indices.
                minute_counts = chunk[MINUTE_COLUMNS].apply(
                    pd.to_numeric, errors="raise"
                ).astype("int64")
                working = pd.concat([chunk[ID_COLUMNS], minute_counts], axis=1)
                events = working.melt(
                    id_vars=ID_COLUMNS,
                    value_vars=MINUTE_COLUMNS,
                    var_name="minute_of_day",
                    value_name="invocation_count",
                )
                events = events[events["invocation_count"] > 0]
                if events.empty:
                    continue

                events["function_index"] = events["HashFunction"].map(function_to_index)
                if events["function_index"].isna().any():
                    raise RuntimeError("A source function is missing from the catalogue.")
                events["function_index"] = events["function_index"].astype("int64")
                events["day"] = day
                events["minute_of_day"] = events["minute_of_day"].astype("int16")

                # Store day + minute within that day. The controller can calculate
                # its own array position; no minute_index column is stored.
                events = events[EVENT_COLUMNS]
                events.to_csv(handle, index=False, header=False)

                output_day_total += int(events["invocation_count"].sum())
                output_rows += len(events)

            if output_day_total != raw_day_total:
                raise RuntimeError(
                    f"Invocation total mismatch on day {day}: source={raw_day_total}, "
                    f"processed={output_day_total}. Output may be incomplete."
                )

            total_invocations[split] += raw_day_total
            print(
                f"  Day {day:02d}: {output_rows:,} event rows; "
                f"{raw_day_total:,} invocations (verified)"
            )

    print("\nFinished. Created only these three files:")
    print(f"  {catalog_path}")
    print(f"  {train_path}")
    print(f"  {eval_path}")
    print("\nVerified invocation totals:")
    print(f"  Training (days 1-12): {total_invocations['training']:,}")
    print(f"  Evaluation (days 13-14): {total_invocations['evaluation']:,}")

if __name__ == "__main__":
    main()
