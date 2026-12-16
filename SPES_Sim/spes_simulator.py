"""SPES reproduction using the processed Azure Functions 2019 traces.

The pipeline follows the original paper and authors' notebook:
1. Load the 12 training days and two evaluation days.
2. Classify functions by invocation pattern, then apply six forgetting passes.
3. Find owner/application correlations using lags of 0-10 minutes.
4. Choose a supplementary strategy for remaining Unknown functions.
5. Simulate provisioning on the held-out two evaluation days.

The stages are kept in this file so the coursework implementation stays easy to run.
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import random
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

import numpy as np
import pandas as pd
from scipy import sparse

# Main stages: load traces -> classify -> forget -> correlate -> validate -> simulate.
MINUTES_PER_DAY = 1440
TRAIN_DAYS = 12
EVAL_DAYS = 2
VALID_SPLIT_DAY = 9
FORGET_DAYS = 6

# Numeric values intentionally match the original SPES notebook.
UNKNOWN = 0
WARM = 1
REGULAR = 2
APPRO_REGULAR = 3
DENSE = 4
SUCCESSIVE = 5
PLUSED = 6
POSSIBLE = 7
CORR = 8
NEW_POSS = 9
TYPE_NAMES = {
    UNKNOWN: "Unknown",
    WARM: "Always Warm",
    REGULAR: "Regular",
    APPRO_REGULAR: "Appro-Regular",
    DENSE: "Dense",
    SUCCESSIVE: "Successive",
    PLUSED: "Pulsed",
    POSSIBLE: "Possible",
    CORR: "Correlated",
    NEW_POSS: "New_Poss",
}

# Main SPES thresholds from the authors' run.ipynb and cal_corr.py.
FILL_ZERO_FLAG = True
SEQ_NUM_BOUND = 3
IDLE_NUM_MAX = 3
IDLE_PERCEN = 0.90
DENSE_UPPER_BOUND = 5
DENSE_PERCEN = 90
GAMMA_1 = 10
GAMMA_2 = 11
PRE_WARM = 2
PLUSED_GIVEUP = 3
POSS_GIVEUP = 1
CORR_GIVEUP = 1
DISCRETE_TH = 10
EN_STD = 2
CORR_REMOVAL_TH = 2
ALPHA = 0.5


@dataclass
class FunctionInfo:
    row: int
    function_index: int
    function_id: str
    owner_id: str
    app_id: str
    trigger_types: set[str]


@dataclass
class FunctionClass:
    category: int = UNKNOWN
    forget_day: int = 0
    loaded: bool = False
    wait_time: Optional[int] = None
    last_call: Optional[int] = None
    pred_interval: list[float] = field(default_factory=list)
    next_invok_start: list[tuple[float, float]] = field(default_factory=list)
    # For CORR categories this is a map from candidate row to predicted windows.
    corr_windows: dict[int, list[tuple[float, float]]] = field(default_factory=dict)
    idle_info: dict = field(default_factory=dict)
    lasting_info: dict = field(default_factory=dict)
    adp_wait: list[int] = field(default_factory=list)

    def load(self) -> None:
        self.loaded = True

    def unload(self) -> None:
        self.loaded = False


class TraceData:
    """Sparse representation of the current processed-spes CSV format."""

    def __init__(self, catalog: list[FunctionInfo], train: sparse.csr_matrix,
                 evaluation: sparse.csr_matrix):
        self.catalog = catalog
        self.train = train.tocsr()
        self.evaluation = evaluation.tocsr()
        self.evaluation_csc = self.evaluation.tocsc()
        self.owner_rows: dict[str, set[int]] = defaultdict(set)
        self.app_rows: dict[str, set[int]] = defaultdict(set)
        for f in catalog:
            self.owner_rows[f.owner_id].add(f.row)
            self.app_rows[f.app_id].add(f.row)
        self.train_present = set(np.flatnonzero(np.asarray(self.train.getnnz(axis=1)).ravel()).tolist())
        self.eval_present = set(np.flatnonzero(np.asarray(self.evaluation.getnnz(axis=1)).ravel()).tolist())
        self._train_bits: dict[int, int] = {}

    def active_bits(self, row: int) -> int:
        if row not in self._train_bits:
            # Correlation only needs to know whether a function ran, not its count.
            active = np.zeros(TRAIN_DAYS * MINUTES_PER_DAY, dtype=np.uint8)
            indices = self.train.getrow(row).indices
            active[indices] = 1
            packed = np.packbits(active, bitorder="little")
            self._train_bits[row] = int.from_bytes(packed.tobytes(), "little")
        return self._train_bits[row]

    def train_series(self, row: int, start_day: int = 0) -> np.ndarray:
        start = start_day * MINUTES_PER_DAY
        dense = np.zeros(TRAIN_DAYS * MINUTES_PER_DAY - start, dtype=np.int32)
        csr_row = self.train.getrow(row)
        mask = csr_row.indices >= start
        if np.any(mask):
            dense[csr_row.indices[mask] - start] = csr_row.data[mask]
        return dense

    def evaluation_minute(self, minute: int) -> dict[int, int]:
        start, end = self.evaluation_csc.indptr[minute:minute + 2]
        return {int(row): int(value) for row, value in
                zip(self.evaluation_csc.indices[start:end], self.evaluation_csc.data[start:end])}


def _read_catalog(path: Path) -> list[FunctionInfo]:
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    required = {"function_index", "function_id", "owner_id", "app_id", "trigger_types"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"function_catalog.csv is missing columns: {sorted(missing)}")
    if df["function_index"].duplicated().any():
        raise ValueError("function_catalog.csv contains duplicate function_index values")
    if df["function_id"].duplicated().any():
        raise ValueError("function_catalog.csv contains duplicate function_id values")
    catalog: list[FunctionInfo] = []
    for row, record in enumerate(df.to_dict("records")):
        trigger_text = record["trigger_types"]
        triggers = {part.strip() for part in trigger_text.split("|") if part.strip()}
        catalog.append(FunctionInfo(
            row=row,
            function_index=int(record["function_index"]),
            function_id=record["function_id"],
            owner_id=record["owner_id"],
            app_id=record["app_id"],
            trigger_types=triggers,
        ))
    return catalog


def _read_event_matrix(path: Path, catalog: list[FunctionInfo], days: int,
                        chunksize: int = 1_000_000, first_day: int = 1) -> sparse.csr_matrix:
    required = ("function_index", "day", "minute_of_day", "invocation_count")
    idx_to_row = {f.function_index: f.row for f in catalog}
    row_chunks: list[np.ndarray] = []
    col_chunks: list[np.ndarray] = []
    data_chunks: list[np.ndarray] = []

    for chunk in pd.read_csv(path, compression="gzip", chunksize=chunksize):
        missing = set(required) - set(chunk.columns)
        if missing:
            raise ValueError(f"{path.name} is missing columns: {sorted(missing)}")
        if chunk.empty:
            continue
        chunk = chunk[list(required)].copy()
        for col in required:
            values = pd.to_numeric(chunk[col], errors="raise").to_numpy(dtype=np.float64)
            if not np.isfinite(values).all() or np.any(values != np.floor(values)):
                raise ValueError(f"{path.name} contains a non-integer or non-finite {col} value")
            chunk[col] = values.astype(np.int64)
        last_day = first_day + days - 1
        if (chunk["day"] < first_day).any() or (chunk["day"] > last_day).any():
            raise ValueError(f"{path.name} has day values outside {first_day}..{last_day}")
        if (chunk["minute_of_day"] < 1).any() or (chunk["minute_of_day"] > MINUTES_PER_DAY).any():
            raise ValueError(f"{path.name} has minute_of_day values outside 1..1440")
        if (chunk["invocation_count"] <= 0).any():
            raise ValueError(f"{path.name} should contain only positive invocation_count rows")
        unknown = set(chunk["function_index"].unique()) - set(idx_to_row)
        if unknown:
            raise ValueError(f"{path.name} contains function_index values missing from catalogue: {list(unknown)[:5]}")
        rows = chunk["function_index"].map(idx_to_row).to_numpy(dtype=np.int32)
        cols = ((chunk["day"].to_numpy(dtype=np.int32) - first_day) * MINUTES_PER_DAY
                + chunk["minute_of_day"].to_numpy(dtype=np.int32) - 1)
        values = chunk["invocation_count"].to_numpy(dtype=np.int32)
        row_chunks.append(rows)
        col_chunks.append(cols.astype(np.int32, copy=False))
        data_chunks.append(values)

    if not row_chunks:
        return sparse.csr_matrix((len(catalog), days * MINUTES_PER_DAY), dtype=np.int32)
    rows = np.concatenate(row_chunks)
    cols = np.concatenate(col_chunks)
    values = np.concatenate(data_chunks)
    matrix = sparse.coo_matrix((values, (rows, cols)),
                               shape=(len(catalog), days * MINUTES_PER_DAY), dtype=np.int64).tocsr()
    matrix.sum_duplicates()
    if matrix.data.size and matrix.data.max() > np.iinfo(np.int32).max:
        raise OverflowError("Invocation count exceeds int32 capacity")
    matrix = matrix.astype(np.int32)
    return matrix


def load_trace_data(data_dir: Path, chunksize: int = 1_000_000,
                    load_evaluation: bool = True) -> TraceData:
    """Load the catalogue and training data; evaluation data is optional."""
    catalog_path = data_dir / "function_catalog.csv"
    train_path = data_dir / "training_events.csv.gz"
    paths = [catalog_path, train_path]
    eval_path = data_dir / "evaluation_events.csv.gz"
    if load_evaluation:
        paths.append(eval_path)
    for path in paths:
        if not path.is_file():
            raise FileNotFoundError(f"Required input file not found: {path}")

    catalog = _read_catalog(catalog_path)
    print(f"Loaded catalogue: {len(catalog):,} functions")
    train = _read_event_matrix(train_path, catalog, TRAIN_DAYS, chunksize)
    print(f"Loaded training events: {train.nnz:,} positive minute records")
    if load_evaluation:
        evaluation = _read_event_matrix(eval_path, catalog, EVAL_DAYS, chunksize, first_day=13)
        print(f"Loaded evaluation events: {evaluation.nnz:,} positive minute records")
    else:
        evaluation = sparse.csr_matrix((len(catalog), EVAL_DAYS * MINUTES_PER_DAY), dtype=np.int32)
        print("Skipping evaluation data (categories-only mode).")
    return TraceData(catalog, train, evaluation)


# Pattern detection and deterministic categorisation.
def invocation_runs(values: np.ndarray) -> list[int]:
    """Lengths of consecutive non-zero minute sequences (author conj_seq_lst)."""
    result: list[int] = []
    start = -1
    for i, value in enumerate(values):
        if bool(value):
            if start < 0:
                start = i
            if i == len(values) - 1 and i - start >= 0:
                result.append(i - start + 1)
        else:
            if start >= 0 and i - start >= 1:
                result.append(i - start)
            start = -1
    return result


def idle_runs(values: np.ndarray) -> list[int]:
    """Lengths of consecutive zero-invocation minute sequences."""
    result: list[int] = []
    start = -1
    for i, value in enumerate(values):
        if not bool(value):
            if start < 0:
                start = i
            if i == len(values) - 1 and i - start + 1 >= 1:
                result.append(i - start + 1)
        else:
            if start >= 0 and i - start >= 1:
                result.append(i - start)
            start = -1
    return result


def invocation_sequence_totals(values: np.ndarray) -> list[int]:
    """Invocation-count totals for active sequences; preserves notebook's run filter."""
    result: list[int] = []
    start = -1
    for i, value in enumerate(values):
        if bool(value):
            if start < 0:
                start = i
            if i == len(values) - 1 and i - start >= 0:
                result.append(int(values[start:i + 1].sum()))
        else:
            if start >= 0 and i - start >= 1:
                result.append(int(values[start:i].sum()))
            start = -1
    return result


def merge_idle_gaps(gaps: list[int]) -> list[int]:
    """Author's 'slacking' merge used as a second chance for Regular."""
    if not gaps:
        return gaps
    unique, counts = np.unique(gaps, return_counts=True)
    mode = int(unique[np.argmax(counts)])
    if mode < 500 or counts.max() < len(counts) / 2:
        return gaps
    used = [False] * len(gaps)
    merged: list[int] = []
    for i, value in enumerate(gaps):
        if value <= mode * 0.25:
            continue
        current = int(value)
        for k in range(1, i + 1):
            j = max(0, i - k)
            if gaps[j] >= mode * 0.75:
                break
            if current + gaps[j] <= mode and gaps[j] <= mode * 0.25 and not used[j]:
                used[j] = True
                current += int(gaps[j])
        for k in range(1, len(gaps) - i):
            j = min(len(gaps) - 1, i + k)
            if gaps[j] >= mode * 0.75:
                break
            if current + gaps[j] <= mode and gaps[j] <= mode * 0.25 and not used[j]:
                used[j] = True
                current += int(gaps[j])
        merged.append(current)
    if sum(used) / len(used) > 0.3:
        return gaps
    return merged


def _is_regular(gaps: list[int]) -> tuple[bool, int]:
    if not gaps:
        return False, 0
    values = np.asarray(gaps, dtype=np.float64)
    if np.percentile(values, 95) - np.percentile(values, 5) < 1:
        return True, 1
    mean = float(np.mean(values))
    if mean > 0 and float(np.std(values)) / mean <= 0.01:
        return True, 2
    return False, 0


def _approx_regular(gaps: list[int], require_three: bool = True) -> bool:
    if require_three and len(gaps) < SEQ_NUM_BOUND:
        return False
    if not gaps:
        return False
    _, counts = np.unique(gaps, return_counts=True)
    top = np.argsort(-counts)[:IDLE_NUM_MAX]
    return bool(counts.max() > 1 and counts[top].sum() >= counts.sum() * IDLE_PERCEN)


def categorize_first_pass(values: np.ndarray) -> int:
    """The five deterministic categories, in the original precedence order."""
    if values.size == 0:
        return UNKNOWN
    zero_count = int(np.count_nonzero(values == 0))
    if zero_count == 0 or zero_count < 0.001 * len(values):
        return WARM

    gaps = idle_runs(values)
    active_lengths = invocation_runs(values)

    if len(active_lengths) >= SEQ_NUM_BOUND and gaps:
        mode = int(np.unique(gaps, return_counts=True)[0][np.argmax(np.unique(gaps, return_counts=True)[1])])
        regular_gaps = list(gaps)
        if mode - regular_gaps[0] > 2:
            regular_gaps = regular_gaps[1:] if values[-1] > 0 else regular_gaps[1:-1]
        if len(regular_gaps) > SEQ_NUM_BOUND:
            regular, _ = _is_regular(regular_gaps)
            if regular:
                return REGULAR
        if FILL_ZERO_FLAG:
            merged = merge_idle_gaps(regular_gaps)
            regular, _ = _is_regular(merged)
            if regular:
                return REGULAR

    if _approx_regular(gaps):
        return APPRO_REGULAR

    if gaps and np.percentile(np.asarray(gaps), DENSE_PERCEN) < DENSE_UPPER_BOUND:
        return DENSE

    active_totals = invocation_sequence_totals(values)
    if active_lengths and active_totals:
        if min(active_lengths) >= GAMMA_1 or min(active_totals) >= GAMMA_2:
            return SUCCESSIVE
    return UNKNOWN


def recategorize_after_forgetting(values: np.ndarray) -> int:
    """Original re_categorzing rule used for still-Unknown functions."""
    if values.size == 0:
        return UNKNOWN
    if int(values.min()) > 0 or np.count_nonzero(values == 0) < 0.001 * len(values):
        return WARM
    active_lengths = invocation_runs(values)
    gaps = idle_runs(values)
    if not gaps:
        return UNKNOWN
    if len(active_lengths) >= SEQ_NUM_BOUND:
        regular_gaps = list(gaps)
        if values[-1] == 0:
            regular_gaps = regular_gaps[:-1]
        regular, _ = _is_regular(regular_gaps)
        if regular:
            return REGULAR
        if FILL_ZERO_FLAG:
            regular_gaps = merge_idle_gaps(regular_gaps)
            regular, _ = _is_regular(regular_gaps)
            if regular:
                return REGULAR
        if _approx_regular(gaps, require_three=False):
            return APPRO_REGULAR
    if np.percentile(np.asarray(gaps), DENSE_PERCEN) < DENSE_UPPER_BOUND:
        return DENSE
    active_totals = invocation_sequence_totals(values)
    if active_lengths and active_totals:
        # Note the source notebook uses a strict > for GAMMA_2 here.
        if min(active_lengths) >= GAMMA_1 or min(active_totals) > GAMMA_2:
            return SUCCESSIVE
    return UNKNOWN


def run_deterministic_categorization(data: TraceData) -> list[FunctionClass]:
    states = [FunctionClass() for _ in data.catalog]
    print("Classifying deterministic patterns...")
    for f in data.catalog:
        if f.row not in data.train_present:
            continue
        values = data.train_series(f.row)
        states[f.row].category = categorize_first_pass(values)
    counts = Counter(states[row].category for row in data.train_present)
    print("First-pass categories:", {TYPE_NAMES[k]: counts.get(k, 0) for k in range(10)})

    # This mirrors the author's six passes: unknown functions are reconsidered
    # after dropping one additional earliest day. The notebook stores the day
    # used for the successful classification as forget_day and keeps it.
    print("Running six forgetting/re-categorization passes...")
    changed_by_day = []
    for day in range(1, FORGET_DAYS + 1):
        changed = 0
        for f in data.catalog:
            if f.row not in data.train_present:
                continue
            state = states[f.row]
            if state.forget_day >= day:
                state.forget_day = 0
                state.category = UNKNOWN
            if state.category == UNKNOWN:
                values = data.train_series(f.row, start_day=day)
                if int(values.sum()) > 0:
                    new_category = recategorize_after_forgetting(values)
                    if new_category > UNKNOWN:
                        state.category = new_category
                        state.forget_day = day
                        changed += 1
        changed_by_day.append(changed)
        print(f"  Day {day}: {changed:,} newly categorised")
    counts = Counter(states[row].category for row in data.train_present)
    print("After forgetting:", {TYPE_NAMES[k]: counts.get(k, 0) for k in range(6)})
    return states


# Correlation discovery and supplementary strategy validation.
def _training_candidate_groups(data: TraceData, target_row: int) -> set[int]:
    f = data.catalog[target_row]
    candidates = (set(data.owner_rows[f.owner_id]) | set(data.app_rows[f.app_id])) & data.train_present
    candidates.discard(target_row)
    return candidates


def _lagged_correlation_sparse(data: TraceData, candidate_row: int, target_row: int,
                               start_day: int, lag: int) -> tuple[float, float]:
    """Return the same two rates as the authors' cal_corr.py, using bitsets."""
    length = TRAIN_DAYS * MINUTES_PER_DAY - start_day * MINUTES_PER_DAY - lag
    if length <= 0:
        return 0.0, 0.0

    candidate = data.active_bits(candidate_row) >> (start_day * MINUTES_PER_DAY)
    target = data.active_bits(target_row) >> (start_day * MINUTES_PER_DAY + lag)
    mask = (1 << length) - 1
    candidate &= mask
    target &= mask

    target_calls = target.bit_count()
    zero_minutes = length - target_calls
    if target_calls == 0:
        return 0.0, 0.0

    together = (candidate & target).bit_count()
    candidate_only = candidate.bit_count() - together
    return together / target_calls, candidate_only / zero_minutes if zero_minutes else 0.0


def _candidate_prediction(category: int, values: np.ndarray) -> list[float]:
    gaps = idle_runs(values)
    if not gaps:
        return []
    if category == REGULAR:
        return [float(np.median(gaps))]
    unique, counts = np.unique(gaps, return_counts=True)
    cut = min(5, int(np.count_nonzero(counts > 1)))
    order = np.argsort(-counts)[:cut]
    modes = unique[order]
    if category == APPRO_REGULAR:
        selected = [float(unique[idx]) for idx in order[:IDLE_NUM_MAX]]
        return selected
    if category == DENSE:
        # cal_corr.py's notebook cell uses DENSE_UPPER_BOUND for both cases.
        values = modes if len(modes) else unique
        return [float(np.min(values)),
                float(min(DENSE_UPPER_BOUND, int(np.max(values))))]
    return []


def discover_training_correlations(data: TraceData, states: list[FunctionClass],
                                   max_lag: int = 10, warm_threshold: float = 0.7,
                                   zero_threshold: Optional[float] = None) -> dict[int, list[tuple[int, int, float]]]:
    """Find owner/app candidates using the authors' lagged co-occurrence rule."""
    if zero_threshold is None:
        zero_threshold = 1.0 - warm_threshold
    result: dict[int, list[tuple[int, int, float]]] = {}
    unknown_rows = [row for row in sorted(data.train_present) if states[row].category == UNKNOWN]
    print(f"Searching correlations for {len(unknown_rows):,} Unknown functions...")
    for position, target_row in enumerate(unknown_rows, 1):
        if position % 500 == 0:
            print(f"  Correlation targets: {position:,}/{len(unknown_rows):,}")
        candidates = _training_candidate_groups(data, target_row)
        found: list[tuple[int, int, float]] = []
        for candidate_row in sorted(candidates):
            # cal_corr.py uses the candidate's forget day as the common start
            # offset for both the candidate and target histories.
            forget = states[candidate_row].forget_day
            if candidate_row not in data.train_present:
                continue
            for lag in range(max_lag + 1):
                rate, inconsistency = _lagged_correlation_sparse(
                    data, candidate_row, target_row, forget, lag)
                if rate >= warm_threshold and inconsistency <= zero_threshold:
                    found.append((candidate_row, lag, rate))
                    break
        if found:
            found.sort(key=lambda item: item[2], reverse=True)
            result[target_row] = found
    print(f"  Found correlated target functions: {len(result):,}")
    return result


def _build_candidate_last_calls(values: np.ndarray, validation_len: int) -> list[Optional[int]]:
    train_part = values[:-validation_len]
    active = np.flatnonzero(train_part > 0)
    last_call: Optional[int] = int(active[-1] - len(train_part)) if active.size else None
    valid = values[-validation_len:]
    result: list[Optional[int]] = []
    for minute, count in enumerate(valid):
        if count > 0:
            last_call = minute
        result.append(last_call)
    return result


def _prediction_windows(last_call: Optional[int], lag: int, category: int,
                        pred_values: list[float]) -> list[tuple[float, float]]:
    if last_call is None:
        return []
    windows = [(last_call, last_call + lag)]
    if category in (REGULAR, APPRO_REGULAR) and pred_values:
        windows.extend((last_call + 1 + p, last_call + 1 + p + lag) for p in pred_values)
    elif category == DENSE and len(pred_values) >= 2:
        windows.append((last_call + 1 + pred_values[0], last_call + 1 + pred_values[1] + lag))
    return windows


def _overlaps_prewarm(windows: Iterable[tuple[int, int]], minute: int,
                      prewarm: int = PRE_WARM) -> bool:
    return any(left <= minute + prewarm and right >= minute - prewarm
               for left, right in windows)


def _validate_plused(values: np.ndarray) -> tuple[float, float]:
    valid = values[VALID_SPLIT_DAY * MINUTES_PER_DAY:]
    used = int(np.count_nonzero(valid))
    invocations = int(valid.sum())
    if invocations == 0 or used == 0:
        return 20000.0, 20000.0
    active_minutes = np.flatnonzero(valid > 0)
    gaps_between_calls = np.diff(active_minutes)
    # A loaded function is retained through up to three idle minutes. If the
    # next call is further away, the three idle minutes are wasted and it is
    # unloaded before that next call.
    cold = 1 + int(np.count_nonzero(gaps_between_calls > PLUSED_GIVEUP))
    waste_between = np.where(gaps_between_calls > PLUSED_GIVEUP,
                              PLUSED_GIVEUP, np.maximum(gaps_between_calls - 1, 0))
    trailing_idle = min(PLUSED_GIVEUP, len(valid) - 1 - int(active_minutes[-1]))
    waste = int(waste_between.sum()) + trailing_idle
    return cold / invocations, waste / used


def _validate_possible(values: np.ndarray) -> tuple[float, float, bool]:
    train = values[:VALID_SPLIT_DAY * MINUTES_PER_DAY]
    valid = values[VALID_SPLIT_DAY * MINUTES_PER_DAY:]
    gaps = idle_runs(values)
    if not gaps:
        return 20000.0, 20000.0, False
    unique, counts = np.unique(gaps, return_counts=True)
    if int(valid.sum()) == 0:
        return 20000.0, 20000.0, bool(counts.max() >= 2)
    if int(counts.max()) < 2:
        return 20000.0, 20000.0, False

    cut = min(5, int(np.count_nonzero(counts > 1)))
    order = np.argsort(-counts)[:cut]
    modes = unique[order]
    discrete = int(modes.max() - modes.min()) > DISCRETE_TH
    pred = sorted(int(v) for v in modes) if discrete else [int(modes.min()), int(modes.max())]
    last = np.flatnonzero(train > 0)
    last_call = int(last[-1] - len(train)) if last.size else None
    wait = int(gaps[-1]) if train.size and train[-1] == 0 else 0
    loaded = bool(train.size and train[-1] > 0)
    windows: list[tuple[int, int]] = []
    if last_call is not None:
        if discrete:
            windows = [(last_call + p + 1, last_call + p + 1) for p in pred]
        else:
            windows = [(last_call + pred[0] + 1, last_call + pred[1] + 1)]
    if _overlaps_prewarm(windows, 0):
        loaded = True
    cold = 0
    waste = 0
    used = int(np.count_nonzero(valid))
    invocations = int(valid.sum())
    for minute, count in enumerate(valid):
        if count > 0:
            if not loaded:
                loaded = True
                cold += 1
            last_call = minute
            wait = 0
            if discrete:
                windows = [(minute + p + 1, minute + p + 1) for p in pred]
            else:
                windows = [(minute + pred[0] + 1, minute + pred[1] + 1)]
        else:
            wait += 1
            prewarm = _overlaps_prewarm(windows, minute)
            if loaded:
                waste += 1
                if not prewarm and wait >= POSS_GIVEUP:
                    loaded = False
            elif prewarm:
                loaded = True
    return (cold / invocations, waste / used if used else 20000.0, False)


def _validate_correlated(target_row: int, values: np.ndarray,
                         candidates: list[tuple[int, int, float]],
                         data: TraceData, states: list[FunctionClass],
                         candidate_predictions: dict[int, list[float]],
                         candidate_last_calls: dict[int, list[Optional[int]]]) -> tuple[float, float]:
    valid_start = VALID_SPLIT_DAY * MINUTES_PER_DAY
    train_part = values[:valid_start]
    valid = values[valid_start:]
    used = int(np.count_nonzero(valid))
    invocations = int(valid.sum())
    if invocations == 0 or used == 0:
        return 20000.0, 20000.0

    windows: list[tuple[int, int]] = []
    for candidate_row, lag, _ in candidates:
        candidate_values = data.train_series(candidate_row, start_day=states[candidate_row].forget_day)
        candidate_train = candidate_values[:valid_start - states[candidate_row].forget_day * MINUTES_PER_DAY]
        active = np.flatnonzero(candidate_train > 0)
        last_call = int(active[-1] - len(candidate_train)) if active.size else None
        if last_call is not None:
            windows.extend(_prediction_windows(last_call, lag, states[candidate_row].category,
                                               candidate_predictions.get(candidate_row, [])))
    loaded = bool(train_part.size and train_part[-1] > 0)
    target_gaps = idle_runs(train_part)
    # Use this target's own trailing idle gap (the notebook accidentally
    # reused a variable left over from its previous validation loop).
    wait = int(target_gaps[-1]) if train_part.size and train_part[-1] == 0 and target_gaps else 0
    if _overlaps_prewarm(windows, 0):
        loaded = True
    cold = 0
    waste = 0
    for minute, count in enumerate(valid):
        windows = []
        for candidate_row, lag, _ in candidates:
            last_calls = candidate_last_calls.get(candidate_row, [])
            last_call = last_calls[minute] if minute < len(last_calls) else None
            windows.extend(_prediction_windows(last_call, lag, states[candidate_row].category,
                                               candidate_predictions.get(candidate_row, [])))
        if count > 0:
            if not loaded:
                loaded = True
                cold += 1
            wait = 0
        else:
            wait += 1
            prewarm = _overlaps_prewarm(windows, minute)
            if loaded:
                waste += 1
                if not prewarm and wait >= CORR_GIVEUP:
                    loaded = False
            elif prewarm:
                loaded = True
    return cold / invocations, waste / used


def supplementary_assignment(data: TraceData, states: list[FunctionClass],
                             correlations: dict[int, list[tuple[int, int, float]]]) -> dict:
    """Assign Unknown functions to Plused, Possible or Correlated using validation."""
    unknown_rows = [row for row in sorted(data.train_present) if states[row].category == UNKNOWN]
    results: dict[int, dict[str, list[float]]] = {
        row: {"cold": [20000.0, 20000.0, 20000.0],
              "waste": [20000.0, 20000.0, 20000.0]}
        for row in unknown_rows
    }
    possible_no_validation: set[int] = set()
    candidate_predictions: dict[int, list[float]] = {}
    candidate_last_calls: dict[int, list[Optional[int]]] = {}

    print("Validating supplementary strategies (Plused / Possible / Correlated)...")
    for row in unknown_rows:
        values = data.train_series(row)
        results[row]["cold"][0], results[row]["waste"][0] = _validate_plused(values)
        cold, waste, flag = _validate_possible(values)
        results[row]["cold"][1], results[row]["waste"][1] = cold, waste
        if flag:
            possible_no_validation.add(row)

    # Build predictions and per-minute last-call histories for all candidates
    # used by the correlated validation step.
    candidate_rows = {candidate for group in correlations.values() for candidate, _, _ in group}
    validation_len = (TRAIN_DAYS - VALID_SPLIT_DAY) * MINUTES_PER_DAY
    for candidate_row in candidate_rows:
        values = data.train_series(candidate_row, start_day=states[candidate_row].forget_day)
        candidate_predictions[candidate_row] = _candidate_prediction(states[candidate_row].category, values)
        # Build with the exact nine-day boundary; when a forget offset is non-zero,
        # the original correlation stage still uses the first nine absolute days.
        full = data.train_series(candidate_row)
        candidate_last_calls[candidate_row] = _build_candidate_last_calls(full, validation_len)

    tried_corr = 0
    for row, candidates in correlations.items():
        if row not in results:
            continue
        values = data.train_series(row)
        if int(values[VALID_SPLIT_DAY * MINUTES_PER_DAY:].sum()) == 0:
            continue
        results[row]["cold"][2], results[row]["waste"][2] = _validate_correlated(
            row, values, candidates, data, states, candidate_predictions, candidate_last_calls)
        tried_corr += 1

    assigned = 0
    good = 0
    bad = 0
    forced = [0, 0, 0]
    for row, metrics in results.items():
        cold = np.asarray(metrics["cold"], dtype=np.float64)
        waste = np.asarray(metrics["waste"], dtype=np.float64)
        if float(np.min(cold)) < 20000:
            cold_idx = int(np.argmin(cold))
            waste_idx = int(np.argmin(waste))
            if cold_idx == waste_idx and cold[cold_idx] < 1:
                chosen = cold_idx
                good += 1
            elif cold_idx < waste_idx and cold[cold_idx] == cold[waste_idx]:
                chosen = waste_idx
                good += 1
            elif waste_idx < cold_idx and waste[cold_idx] == waste[waste_idx]:
                chosen = cold_idx
                good += 1
            elif cold[cold_idx] <= 0.1:
                chosen = cold_idx
            elif cold[cold_idx] == 1:
                bad += 1
                chosen = 1 if row in possible_no_validation else 0
            else:
                if row in possible_no_validation:
                    chosen = 1
                else:
                    delta_cold = ALPHA * (cold[waste_idx] - cold[cold_idx]) / cold[cold_idx]
                    delta_waste = ((waste[cold_idx] - waste[waste_idx]) / waste[waste_idx]
                                   if waste[waste_idx] else math.inf)
                    chosen = cold_idx if delta_cold <= delta_waste else waste_idx
                forced[chosen] += 1
            states[row].category = PLUSED + chosen
            assigned += 1
        elif row in possible_no_validation:
            states[row].category = POSSIBLE
            assigned += 1
    counts = Counter(states[row].category for row in data.train_present)
    print(f"  Unknown candidates tried: {len(results):,}")
    print(f"  Correlated validation cases: {tried_corr:,}")
    print(f"  Supplementary assignments: {assigned:,} (good={good:,}, forced={sum(forced):,}, fallback={bad:,})")
    print("  Final training categories:", {TYPE_NAMES[k]: counts.get(k, 0) for k in range(10)})
    return {"validation": results, "possible_without_validation": possible_no_validation,
            "assignments": assigned, "correlated_validation_cases": tried_corr}


# Prediction state and the two-day provisioning simulation.
def _make_state_predictions(data: TraceData, states: list[FunctionClass],
                            correlations: dict[int, list[tuple[int, int, float]]]) -> None:
    print("Preparing prediction intervals and initial memory state...")
    for f in data.catalog:
        state = states[f.row]
        state.loaded = False
        state.next_invok_start = []
        state.corr_windows = {}
        state.adp_wait = []
        if state.category == WARM:
            continue
        values = data.train_series(f.row, start_day=state.forget_day)
        active = np.flatnonzero(values > 0)
        if active.size == 0:
            state.last_call = None
            state.wait_time = None
            continue
        state.last_call = int(active[-1] - len(values))
        gaps = idle_runs(values)
        runs = invocation_runs(values)
        state.wait_time = int(gaps[-1]) if values[-1] == 0 and gaps else 0
        state.lasting_info = {"max": max(runs) if runs else 0,
                              "seq_num": len(runs)}
        state.idle_info = {"max": max(gaps) if gaps else 0,
                           "std": float(np.std(gaps)) if gaps else 0.0,
                           "kind": len(set(gaps))}
        if state.category == REGULAR:
            state.pred_interval = [float(np.median(gaps))] if gaps else []
        else:
            if gaps:
                unique, counts = np.unique(gaps, return_counts=True)
                mode_cut = min(5, int(np.count_nonzero(counts > 1)))
                order = np.argsort(-counts)
                top = order[:mode_cut]
                modes = unique[top]
                mode_counts = counts[top]
                state.idle_info["mode"] = [int(x) for x in modes]
                state.idle_info["mode_count"] = [int(x) for x in mode_counts]
            else:
                modes = np.asarray([], dtype=np.int64)
                state.idle_info["mode"] = []
                state.idle_info["mode_count"] = []

            if state.category == APPRO_REGULAR and len(gaps):
                unique, counts = np.unique(gaps, return_counts=True)
                order = np.argsort(-counts)
                state.pred_interval = [float(unique[idx]) for idx in
                                       order[:min(len(order), IDLE_NUM_MAX)]
                                       if counts[idx] > 0.1 * counts.sum()]
            elif state.category == DENSE:
                if len(modes):
                    state.pred_interval = [float(min(modes)),
                                           float(min(10, max(modes)))]
                else:
                    state.pred_interval = [float(min(gaps)),
                                           float(min(IDLE_NUM_MAX, max(gaps)))]
            elif state.category == NEW_POSS:
                state.category = UNKNOWN
            if state.category == POSSIBLE or (state.category == UNKNOWN and len(modes)):
                state.category = POSSIBLE
                state.idle_info["pred_interval_discrete"] = bool(
                    max(modes) - min(modes) > DISCRETE_TH)
                if state.idle_info["pred_interval_discrete"]:
                    state.pred_interval = sorted(float(x) for x in modes)
                else:
                    state.pred_interval = [float(min(modes)), float(max(modes))]

        if state.category == REGULAR and state.pred_interval:
            p = state.last_call + 1
            if p < 0:
                p += state.pred_interval[0] + 1
            error = min(state.idle_info.get("std", 0.0), EN_STD)
            state.next_invok_start = [(p - error, p + error)]
        elif state.category == APPRO_REGULAR:
            state.next_invok_start = [(int(state.last_call + p + 1),
                                       int(state.last_call + p + 1))
                                      for p in state.pred_interval]
        elif state.category == DENSE and len(state.pred_interval) >= 2:
            state.next_invok_start = [(int(state.last_call + state.pred_interval[0] + 1),
                                       int(state.last_call + state.pred_interval[1] + 1))]
        elif state.category in (POSSIBLE, NEW_POSS) and state.pred_interval:
            if state.idle_info.get("pred_interval_discrete", False):
                state.next_invok_start = [(int(state.last_call + p + 1),
                                           int(state.last_call + p + 1))
                                          for p in state.pred_interval]
            else:
                state.next_invok_start = [(int(state.last_call + state.pred_interval[0] + 1),
                                           int(state.last_call + state.pred_interval[1] + 1))]

    # Correlated functions predict from their candidate functions' calls and patterns.
    for target_row, candidates in correlations.items():
        state = states[target_row]
        if state.category != CORR:
            continue
        for candidate_row, lag, _ in candidates:
            candidate = states[candidate_row]
            windows = []
            if candidate.last_call is not None:
                windows.append((candidate.last_call, candidate.last_call + lag))
                if candidate.category != CORR:
                    windows.extend((left, right + lag)
                                   for left, right in candidate.next_invok_start)
            state.corr_windows[candidate_row] = windows

    # Initial prewarming rules from the paper's reference simulator.
    for f in data.catalog:
        if f.row not in data.train_present:
            continue
        state = states[f.row]
        category = state.category
        if category == WARM:
            state.load()
        elif category in (SUCCESSIVE, CORR, POSSIBLE, NEW_POSS, UNKNOWN) and state.last_call == -1:
            state.load()
        elif category == PLUSED and state.last_call + PLUSED_GIVEUP >= 0:
            state.load()
        elif category in (REGULAR, APPRO_REGULAR, DENSE) and state.last_call == -1 and (
                state.lasting_info.get("max", 0) > 1 or state.lasting_info.get("seq_num", 0) == 1):
            state.load()
        if category == CORR:
            windows = [w for rows in state.corr_windows.values() for w in rows]
            if _overlaps_prewarm(windows, 0):
                state.load()
        elif category in (REGULAR, APPRO_REGULAR, DENSE, POSSIBLE, NEW_POSS):
            if _overlaps_prewarm(state.next_invok_start, 0):
                state.load()


def _give_up(category: int) -> int:
    return {
        UNKNOWN: POSS_GIVEUP,
        WARM: MINUTES_PER_DAY * 14,
        REGULAR: 1,
        APPRO_REGULAR: 1,
        DENSE: DENSE_UPPER_BOUND,
        SUCCESSIVE: 1,
        PLUSED: PLUSED_GIVEUP,
        POSSIBLE: POSS_GIVEUP,
        CORR: CORR_GIVEUP,
        NEW_POSS: POSS_GIVEUP,
    }.get(category, POSS_GIVEUP)


def _update_adaptive_prediction(state: FunctionClass) -> None:
    category = state.category
    if category == REGULAR:
        observed = float(np.median(state.adp_wait))
        current = state.pred_interval[0]
        if abs(observed - current) > max(1.0, state.idle_info.get("std", 0.0)):
            state.pred_interval[0] = (current + observed) / 2
    elif category == DENSE:
        if abs(min(state.adp_wait) - state.pred_interval[0]) > 1:
            state.pred_interval[0] = float(min(state.adp_wait))
        if abs(max(state.adp_wait) - state.pred_interval[1]) > 1 and max(state.adp_wait) <= DENSE_UPPER_BOUND:
            state.pred_interval[1] = float(max(state.adp_wait))
    elif category in (POSSIBLE, NEW_POSS):
        unique, counts = np.unique(state.adp_wait, return_counts=True)
        mode_counts = state.idle_info.get("mode_count", [])
        if not mode_counts:
            return
        if int(counts.max()) >= max(2, int(mode_counts[-1])):
            order = np.argsort(-counts)
            modes = list(state.idle_info.get("mode", []))
            counts_list = list(mode_counts)
            for idx in order:
                value = int(unique[idx])
                count = int(counts[idx])
                if value in modes:
                    continue
                reverse_counts = list(reversed(counts_list))
                pos = len(counts_list) - bisect.bisect(reverse_counts, count)
                if pos >= len(counts_list):
                    continue
                if count > counts_list[pos]:
                    counts_list[pos] = count
                    modes[pos] = value
                elif count == counts_list[pos]:
                    counts_list.insert(pos, count)
                    modes.insert(pos, value)
            state.idle_info["mode"] = modes
            state.idle_info["mode_count"] = counts_list
            if modes:
                discrete = max(modes) - min(modes) > DISCRETE_TH
                state.idle_info["pred_interval_discrete"] = discrete
                state.pred_interval = (sorted(float(x) for x in modes) if discrete else
                                       [float(min(modes)), float(max(modes))])
    elif category == UNKNOWN:
        unique, counts = np.unique(state.adp_wait, return_counts=True)
        order = np.argsort(-counts)[:min(5, int(np.count_nonzero(counts > 1)))]
        modes = unique[order]
        if len(modes):
            state.category = NEW_POSS
            state.idle_info["mode"] = [int(x) for x in modes]
            state.idle_info["mode_count"] = [int(counts[idx]) for idx in order]
            discrete = int(modes.max() - modes.min()) > DISCRETE_TH
            state.idle_info["pred_interval_discrete"] = discrete
            state.pred_interval = (sorted(float(x) for x in modes) if discrete else
                                   [float(modes.min()), float(modes.max())])


def run_evaluation_simulation(data: TraceData, states: list[FunctionClass],
                              correlations: dict[int, list[tuple[int, int, float]]],
                              seed: int = 42) -> dict:
    """Run the two-day per-minute provisioning simulation."""
    _make_state_predictions(data, states, correlations)
    # The reference simulator iterates over every function known from training,
    # even when it receives no calls during evaluation, because an idle loaded
    # function still contributes to wasted memory time.
    metric_rows = sorted(data.eval_present)
    simulation_rows = sorted(data.train_present | data.eval_present)
    simulation_set = set(simulation_rows)
    metric_set = set(metric_rows)
    corr_rows = [row for row in simulation_rows if states[row].category == CORR]
    normal_rows = [row for row in simulation_rows if states[row].category != CORR]

    # Candidate -> correlated target links, used when a candidate invokes.
    candidate_to_targets: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for target, items in correlations.items():
        if target not in simulation_set or states[target].category != CORR:
            continue
        for candidate, lag, _ in items:
            if candidate in simulation_set:
                candidate_to_targets[candidate].append((target, lag))

    # New functions that first appear in evaluation have no historical class.
    # The notebook allows same-owner/app functions with an overlapping trigger
    # type to act as temporary correlation candidates.
    dynamic_targets: dict[int, set[int]] = {}
    dynamic_performance: dict[int, dict[int, int]] = {}
    dynamic_candidate_to_targets: dict[int, set[int]] = defaultdict(set)
    for target in metric_rows:
        if target in data.train_present:
            continue
        info = data.catalog[target]
        candidates = (data.owner_rows[info.owner_id] | data.app_rows[info.app_id]) & metric_set
        candidates.discard(target)
        candidates = {c for c in candidates
                      if info.trigger_types & data.catalog[c].trigger_types}
        if candidates:
            dynamic_targets[target] = candidates
            dynamic_performance[target] = {c: 0 for c in candidates}
            for candidate in candidates:
                dynamic_candidate_to_targets[candidate].add(target)

    # Create state entries for evaluation-only functions.
    for row in metric_rows:
        if row not in data.train_present:
            states[row] = FunctionClass(category=UNKNOWN)

    # Snapshot function types in list order and shuffle correlated rows each minute,
    # matching the reference's treatment of CORR targets.
    rng = random.Random(seed)
    # The notebook's non-correlated functions come from a set, so their order
    # is effectively arbitrary. Use one seeded shuffle for a reproducible order.
    rng.shuffle(normal_rows)
    func_cold = {row: 0 for row in metric_rows}
    func_invocations = {row: 0 for row in metric_rows}
    func_invoked_minutes = {row: 0 for row in metric_rows}
    func_waste = {row: 0 for row in metric_rows}
    memory: set[int] = {row for row in simulation_rows if states[row].loaded}
    memory_sizes: list[int] = []
    waste_memory_time = 0

    print("Running 2,880-minute evaluation simulation...")
    for minute in range(EVAL_DAYS * MINUTES_PER_DAY):
        current_invocations = data.evaluation_minute(minute)
        shuffled_corr_rows = corr_rows.copy()
        rng.shuffle(shuffled_corr_rows)
        order = normal_rows + shuffled_corr_rows
        for row in order:
            state = states[row]
            category = state.category
            invocation_count = current_invocations.get(row, 0)
            if invocation_count > 0:
                if row in metric_set:
                    func_invocations[row] += invocation_count
                    func_invoked_minutes[row] += 1
                if not state.loaded:
                    if row in metric_set:
                        func_cold[row] += 1
                    state.load()
                    memory.add(row)

                if state.wait_time is not None and state.wait_time > 0:
                    state.adp_wait.append(int(state.wait_time))
                    if len(state.adp_wait) >= 5 and category in (
                            REGULAR, DENSE, POSSIBLE, NEW_POSS, UNKNOWN):
                        _update_adaptive_prediction(state)

                state.wait_time = 0
                state.last_call = minute

                if category == REGULAR and state.pred_interval:
                    error = min(state.idle_info.get("std", 0.0), EN_STD)
                    gap = state.pred_interval[0]
                    state.next_invok_start = [(minute + 1 + gap - error,
                                               minute + 1 + gap + error)]
                elif category == APPRO_REGULAR:
                    state.next_invok_start = [(int(minute + p + 1), int(minute + p + 1))
                                              for p in state.pred_interval]
                elif category == DENSE and len(state.pred_interval) >= 2:
                    state.next_invok_start = [(int(minute + state.pred_interval[0] + 1),
                                               int(minute + state.pred_interval[1] + 1))]
                elif category in (POSSIBLE, NEW_POSS) and state.pred_interval:
                    if state.idle_info.get("pred_interval_discrete", False):
                        state.next_invok_start = [(int(minute + p + 1), int(minute + p + 1))
                                                  for p in state.pred_interval]
                    else:
                        state.next_invok_start = [(int(minute + state.pred_interval[0] + 1),
                                                   int(minute + state.pred_interval[1] + 1))]

                # This function may be a predictor for trained Correlated targets.
                for target, lag in candidate_to_targets.get(row, []):
                    target_state = states[target]
                    windows = [(minute, minute + lag)]
                    if category in (REGULAR, APPRO_REGULAR, DENSE, POSSIBLE, NEW_POSS) and state.next_invok_start:
                        windows.extend((left, right + lag) for left, right in state.next_invok_start)
                    target_state.corr_windows[row] = windows

                # Unseen targets use short-lived co-occurrence candidates.
                for target in dynamic_candidate_to_targets.get(row, set()):
                    if row not in dynamic_targets.get(target, set()):
                        continue
                    target_state = states[target]
                    if target_state.category == CORR:
                        target_state.corr_windows[row] = list(set(
                            target_state.corr_windows.get(row, []) + [(minute, minute + 1)]))
                    else:
                        target_state.next_invok_start = list(set(
                            target_state.next_invok_start + [(minute, minute + 1)]))
            else:
                if state.wait_time is None:
                    state.wait_time = 1
                else:
                    state.wait_time += 1
                if row in memory:
                    waste_memory_time += 1
                    if row in metric_set:
                        func_waste[row] += 1

                prewarm = False
                if category == REGULAR and state.next_invok_start and state.pred_interval:
                    left, right = state.next_invok_start[0]
                    # Matches the authors' notebook (cell 68):
                    #   p_small += (pred + 1) * int(p_large <= i)
                    # i.e. roll forward when right <= minute, and keep fractional
                    # minutes (the earlier version cut them with int()).
                    if right <= minute:
                        left += state.pred_interval[0] + 1
                    error = min(state.idle_info.get("std", 0.0), EN_STD)
                    state.next_invok_start[0] = (left, left + 2 * error)

                if category == CORR:
                    windows = [window for candidate_windows in state.corr_windows.values()
                               for window in candidate_windows]
                    prewarm = _overlaps_prewarm(windows, minute)
                elif category in (REGULAR, APPRO_REGULAR, DENSE, POSSIBLE, NEW_POSS, UNKNOWN):
                    prewarm = _overlaps_prewarm(state.next_invok_start, minute)

                if state.loaded and not prewarm and state.wait_time >= _give_up(category):
                    state.unload()
                    memory.discard(row)
                elif prewarm:
                    state.load()
                    memory.add(row)

        memory_sizes.append(len(memory))

        # Update which temporary correlation candidates are still useful.
        for target, candidates in list(dynamic_performance.items()):
            target_invoked = current_invocations.get(target, 0) > 0
            if target_invoked:
                for candidate in list(candidates):
                    if current_invocations.get(candidate, 0) > 0:
                        candidates[candidate] += 1
            if candidates:
                best = max(candidates.values())
                remove = [candidate for candidate, score in candidates.items()
                          if best - score >= CORR_REMOVAL_TH]
                for candidate in remove:
                    candidates.pop(candidate, None)
                    dynamic_targets[target].discard(candidate)

        if (minute + 1) % 480 == 0:
            print(f"  Simulated {minute + 1:,}/{EVAL_DAYS * MINUTES_PER_DAY:,} minutes")

    ratios = [func_cold[row] / func_invocations[row]
              for row in metric_rows if func_invocations[row] > 0]
    ratios_arr = np.asarray(ratios, dtype=np.float64)
    summary = {
        "evaluation_minutes": EVAL_DAYS * MINUTES_PER_DAY,
        "functions_with_evaluation_invocations": len(ratios),
        "invocation_count": int(sum(func_invocations.values())),
        "cold_start_count": int(sum(func_cold.values())),
        "cold_start_rate_overall": (float(sum(func_cold.values()) / sum(func_invocations.values()))
                                     if sum(func_invocations.values()) else None),
        "cold_start_rate_median_function": float(np.median(ratios_arr)) if ratios else None,
        "cold_start_rate_p75_function": float(np.percentile(ratios_arr, 75)) if ratios else None,
        "cold_start_rate_p90_function": float(np.percentile(ratios_arr, 90)) if ratios else None,
        "wasted_memory_time_minutes": int(waste_memory_time),
        "wasted_memory_time_per_minute": float(waste_memory_time / (EVAL_DAYS * MINUTES_PER_DAY)),
        "average_loaded_functions": float(np.mean(memory_sizes)) if memory_sizes else 0.0,
        "median_loaded_functions": float(np.median(memory_sizes)) if memory_sizes else 0.0,
        "max_loaded_functions": int(max(memory_sizes)) if memory_sizes else 0,
    }
    per_function = []
    for row in metric_rows:
        invocation_count = func_invocations[row]
        per_function.append({
            "function_index": data.catalog[row].function_index,
            "function_id": data.catalog[row].function_id,
            "category": TYPE_NAMES[states[row].category],
            "invocations": invocation_count,
            "invoked_minutes": func_invoked_minutes[row],
            "cold_starts": func_cold[row],
            "cold_start_rate": (func_cold[row] / invocation_count if invocation_count else None),
            "wasted_memory_minutes": func_waste[row],
        })
    summary["category_counts_after_simulation"] = dict(
        Counter(TYPE_NAMES[states[row].category] for row in metric_rows))
    return {"summary": summary, "per_function": per_function,
            "memory_sizes": memory_sizes}


# Results and command-line entry point.
def write_results(output_dir: Path, data: TraceData, states: list[FunctionClass],
                  supplementary: dict, simulation: dict,
                  training_categories: list[int],
                  correlations: dict[int, list[tuple[int, int, float]]],
                  run_config: dict) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    assignments = []
    for f in data.catalog:
        state = states[f.row]
        category = training_categories[f.row]
        assignments.append({
            "function_index": f.function_index,
            "function_id": f.function_id,
            "owner_id": f.owner_id,
            "app_id": f.app_id,
            "category": TYPE_NAMES[category],
            "category_code": category,
            "forget_day": state.forget_day,
        })
    pd.DataFrame(assignments).to_csv(output_dir / "category_assignments.csv", index=False)
    pd.DataFrame(simulation["per_function"]).to_csv(output_dir / "per_function_results.csv", index=False)
    pd.DataFrame({"minute": np.arange(len(simulation["memory_sizes"])),
                  "loaded_functions": simulation["memory_sizes"]}).to_csv(
                      output_dir / "memory_usage_by_minute.csv", index=False)
    training_counts = Counter(TYPE_NAMES[training_categories[row]] for row in data.train_present)
    pd.DataFrame([{"category": name, "count": training_counts.get(name, 0)}
                  for name in TYPE_NAMES.values()]).to_csv(output_dir / "category_counts.csv", index=False)

    # Keep the evidence behind the two expensive SPES stages, not only totals.
    correlation_rows = []
    for target, candidates in correlations.items():
        for candidate, lag, rate in candidates:
            correlation_rows.append({
                "target_function_id": data.catalog[target].function_id,
                "candidate_function_id": data.catalog[candidate].function_id,
                "candidate_category": TYPE_NAMES[training_categories[candidate]],
                "lag_minutes": lag,
                "co_occurrence_rate": rate,
            })
    pd.DataFrame(correlation_rows, columns=[
        "target_function_id", "candidate_function_id", "candidate_category",
        "lag_minutes", "co_occurrence_rate"
    ]).to_csv(output_dir / "correlation_candidates.csv", index=False)

    validation_rows = []
    for row, metrics in supplementary["validation"].items():
        validation_rows.append({
            "function_id": data.catalog[row].function_id,
            "assigned_category": TYPE_NAMES[training_categories[row]],
            "pulsed_cold_start_rate": metrics["cold"][0],
            "possible_cold_start_rate": metrics["cold"][1],
            "correlated_cold_start_rate": metrics["cold"][2],
            "pulsed_wasted_memory_per_invoked_minute": metrics["waste"][0],
            "possible_wasted_memory_per_invoked_minute": metrics["waste"][1],
            "correlated_wasted_memory_per_invoked_minute": metrics["waste"][2],
        })
    pd.DataFrame(validation_rows, columns=[
        "function_id", "assigned_category",
        "pulsed_cold_start_rate", "possible_cold_start_rate", "correlated_cold_start_rate",
        "pulsed_wasted_memory_per_invoked_minute",
        "possible_wasted_memory_per_invoked_minute",
        "correlated_wasted_memory_per_invoked_minute"
    ]).to_csv(output_dir / "strategy_validation.csv", index=False)

    output = {
        "reference": "BEbillionaireUSD/SPES run.ipynb and cal_corr.py",
        "configuration": run_config,
        "dataset": {
            "catalogue_functions": len(data.catalog),
            "training_functions": len(data.train_present),
            "evaluation_functions": len(data.eval_present),
            "training_positive_minute_records": int(data.train.nnz),
            "evaluation_positive_minute_records": int(data.evaluation.nnz),
        },
        "summary": simulation["summary"],
        "category_counts_training": dict(training_counts),
        "correlation_target_functions": len(correlations),
        "correlation_candidate_pairs": sum(len(items) for items in correlations.values()),
        "supplementary_assignments": supplementary["assignments"],
        "correlated_validation_cases": supplementary["correlated_validation_cases"],
        "notes": [
            "This is an independent Python implementation of the authors' public SPES code.",
            "The processed input retains the original 12-day training and 2-day evaluation split.",
            "The notebook's stale-variable use in correlated validation is replaced with the target's own trailing idle time.",
            "The notebook uses unordered sets and unseeded shuffling; this implementation uses a fixed seed for repeatability.",
        ],
    }
    (output_dir / "summary.json").write_text(json.dumps(output, indent=2), encoding="utf-8")


def write_category_results(output_dir: Path, data: TraceData,
                           states: list[FunctionClass]) -> None:
    """Save the six training categories without running SPES extensions."""
    output_dir.mkdir(parents=True, exist_ok=True)
    assignments = []
    for function in data.catalog:
        state = states[function.row]
        assignments.append({
            "function_index": function.function_index,
            "function_id": function.function_id,
            "owner_id": function.owner_id,
            "app_id": function.app_id,
            "category": TYPE_NAMES[state.category],
            "category_code": state.category,
            "forget_day": state.forget_day,
        })

    counts = Counter(states[row].category for row in data.train_present)
    pd.DataFrame(assignments).to_csv(output_dir / "category_assignments.csv", index=False)
    pd.DataFrame([
        {"category": TYPE_NAMES[category], "count": counts.get(category, 0)}
        for category in range(SUCCESSIVE + 1)
    ]).to_csv(output_dir / "category_counts.csv", index=False)

    summary = {
        "mode": "categories_only",
        "training_functions": len(data.train_present),
        "category_counts": {TYPE_NAMES[key]: counts.get(key, 0)
                            for key in range(SUCCESSIVE + 1)},
        "note": "Correlation, supplementary strategies and evaluation simulation were not run.",
    }
    (output_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"Finished. Category results saved to: {output_dir.resolve()}")


def run_pipeline(data_dir: Path, output_dir: Path, chunksize: int,
                 max_lag: int, warm_threshold: float, seed: int,
                 categories_only: bool = False, skip_simulation: bool = False) -> None:
    started = time.time()
    data = load_trace_data(data_dir, chunksize=chunksize,
                           load_evaluation=not categories_only)
    states = run_deterministic_categorization(data)
    if categories_only:
        write_category_results(output_dir, data, states)
        print(f"Total runtime: {(time.time() - started) / 60:.1f} minutes")
        return
    correlations = discover_training_correlations(
        data, states, max_lag=max_lag, warm_threshold=warm_threshold)
    supplementary = supplementary_assignment(data, states, correlations)
    training_categories = [state.category for state in states]
    if skip_simulation:
        simulation = {"summary": {"simulation_skipped": True},
                      "per_function": [], "memory_sizes": []}
    else:
        simulation = run_evaluation_simulation(data, states, correlations, seed=seed)
    write_results(
        output_dir, data, states, supplementary, simulation, training_categories,
        correlations,
        {
            "max_lag_minutes": max_lag,
            "co_occurrence_threshold": warm_threshold,
            "zero_inconsistency_threshold": 1.0 - warm_threshold,
            "random_seed": seed,
            "training_days": TRAIN_DAYS,
            "evaluation_days": EVAL_DAYS,
            "validation_training_days": VALID_SPLIT_DAY,
            "forgetting_passes": FORGET_DAYS,
        },
    )
    print(f"Finished. Results saved to: {output_dir.resolve()}")
    print(f"Total runtime: {(time.time() - started) / 60:.1f} minutes")
    if not skip_simulation:
        print(json.dumps(simulation["summary"], indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Rebuild the SPES categorisation and provisioning simulator using processed Azure Functions traces.")
    parser.add_argument("--data-dir", type=Path, default=Path("Azure_Traces/processed-spes"),
                        help="Folder containing function_catalog.csv and the two .csv.gz event files")
    parser.add_argument("--output-dir", type=Path, default=Path("Results/SPES"))
    parser.add_argument("--chunksize", type=int, default=1_000_000)
    parser.add_argument("--max-lag", type=int, default=10)
    parser.add_argument("--warm-threshold", type=float, default=0.7)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--categories-only", action="store_true",
                        help="Run the five main categories and six forgetting passes only")
    parser.add_argument("--skip-simulation", action="store_true",
                        help="Run categorisation, correlations and strategy validation, but skip the 2-day simulator")
    args = parser.parse_args()
    run_pipeline(args.data_dir, args.output_dir, args.chunksize, args.max_lag,
                 args.warm_threshold, args.seed, args.categories_only, args.skip_simulation)


if __name__ == "__main__":
    main()
