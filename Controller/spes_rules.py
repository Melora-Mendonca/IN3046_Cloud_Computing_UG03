"""
SPES categorisation rules (same rules as SPES_Sim/spes_simulator.py).

classify(counts) takes the per-minute call counts of ONE function (oldest first,
e.g. [0, 0, 3, 0, 0, 3, ...]) and returns its category:

    Always Warm, Regular, Appro-Regular, Dense, Successive, Possible, Unknown

Rules, checked in this order:
  Always Warm    no idle minutes (or fewer than 0.1% of minutes idle)
  Regular        gaps between calls are almost constant
  Appro-Regular  the 3 most common gaps cover at least 90% of all gaps
  Dense          90th percentile gap is below 5 minutes
  Successive     every burst lasts 10+ minutes, or has 11+ calls
  Possible       none of the above, but some gap value repeats
  Unknown        anything else

Pulsed and Correlated are not included: the simulator decides them by validating
on later training days (Correlated also needs app/owner info).
"""


from collections import Counter

# ---- constants (same values as the simulator / authors' run.ipynb) ----------
SEQ_NUM_BOUND = 3         # min number of active runs for Regular
IDLE_NUM_MAX = 3          # Appro-Regular: top-3 gap values ...
IDLE_PERCEN = 0.90        # ... must cover 90% of the gaps
DENSE_UPPER_BOUND = 5     # Dense: 90th percentile gap below 5 minutes
DENSE_PERCEN = 90
GAMMA_1 = 10              # Successive: every active run at least 10 minutes long
GAMMA_2 = 11              # ... or every active run has at least 11 calls

ALWAYS_WARM = "Always Warm"
REGULAR = "Regular"
APPRO_REGULAR = "Appro-Regular"
DENSE = "Dense"
SUCCESSIVE = "Successive"
POSSIBLE = "Possible"
UNKNOWN = "Unknown"

# ---- small helpers -----------------------------------------------------------
def percentile(values, pct):
    """Linear-interpolation percentile (same as numpy.percentile)."""
    ordered = sorted(values)
    pos = (len(ordered) - 1) * pct / 100.0
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def median(values):
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def std(values):
    mean = sum(values) / len(values)
    return (sum((v - mean) ** 2 for v in values) / len(values)) ** 0.5


def runs(counts, active):
    """Lengths of consecutive minutes that are active (call>0) or idle (call==0)."""
    result = []
    length = 0
    for value in counts:
        if (value > 0) == active:
            length += 1
        elif length:
            result.append(length)
            length = 0
    if length:
        result.append(length)
    return result


def active_run_totals(counts):
    """Number of calls inside each active run."""
    result = []
    total = 0
    in_run = False
    for value in counts:
        if value > 0:
            total += value
            in_run = True
        elif in_run:
            result.append(total)
            total = 0
            in_run = False
    if in_run:
        result.append(total)
    return result


def most_common_gap(gaps):
    # ties: smallest value first, like numpy.unique + argmax
    count = Counter(gaps)
    best = max(count.values())
    return min(g for g, c in count.items() if c == best)


def merge_idle_gaps(gaps):
    """Authors' 'slacking' merge: glue small gaps together for long-period functions."""
    if not gaps:
        return gaps
    count = Counter(gaps)
    mode = most_common_gap(gaps)
    if mode < 500 or max(count.values()) < len(count) / 2:
        return gaps
    used = [False] * len(gaps)
    merged = []
    for i, value in enumerate(gaps):
        if value <= mode * 0.25:
            continue
        current = value
        for k in range(1, i + 1):
            j = max(0, i - k)
            if gaps[j] >= mode * 0.75:
                break
            if current + gaps[j] <= mode and gaps[j] <= mode * 0.25 and not used[j]:
                used[j] = True
                current += gaps[j]
        for k in range(1, len(gaps) - i):
            j = min(len(gaps) - 1, i + k)
            if gaps[j] >= mode * 0.75:
                break
            if current + gaps[j] <= mode and gaps[j] <= mode * 0.25 and not used[j]:
                used[j] = True
                current += gaps[j]
        merged.append(current)
    if sum(used) / len(used) > 0.3:
        return gaps
    return merged


def is_regular(gaps):
    if not gaps:
        return False
    if percentile(gaps, 95) - percentile(gaps, 5) < 1:
        return True
    mean = sum(gaps) / len(gaps)
    return mean > 0 and std(gaps) / mean <= 0.01


def is_appro_regular(gaps):
    if len(gaps) < SEQ_NUM_BOUND:
        return False
    count = Counter(gaps)
    top3 = sum(c for _, c in count.most_common(IDLE_NUM_MAX))
    return max(count.values()) > 1 and top3 >= len(gaps) * IDLE_PERCEN


# ---- classification ----------------------------------------------------------
def classify(counts):
    """
    Return the SPES category for a per-minute call-count history.

    The idle gap that is still running (zeros at the end) is not a finished gap,
    so it is cut off first. Without this a Regular function flips to
    Appro-Regular while it waits for its next call.
    """
    end = len(counts)
    while end > 0 and counts[end - 1] == 0:
        end -= 1
    return classify_raw(counts[:end])


def classify_raw(counts):
    """Same rules as the simulator, applied to the history exactly as given."""
    if not counts or sum(counts) == 0:
        return UNKNOWN

    idle_minutes = sum(1 for c in counts if c == 0)
    if idle_minutes == 0 or idle_minutes < 0.001 * len(counts):
        return ALWAYS_WARM

    gaps = runs(counts, active=False)
    active_lengths = runs(counts, active=True)

    # Regular: gaps between calls are (almost) constant.
    if len(active_lengths) >= SEQ_NUM_BOUND and gaps:
        regular_gaps = list(gaps)
        if most_common_gap(gaps) - regular_gaps[0] > 2:      # first gap is cut short
            regular_gaps = regular_gaps[1:] if counts[-1] > 0 else regular_gaps[1:-1]
        if len(regular_gaps) > SEQ_NUM_BOUND and is_regular(regular_gaps):
            return REGULAR
        if is_regular(merge_idle_gaps(regular_gaps)):
            return REGULAR

    if is_appro_regular(gaps):
        return APPRO_REGULAR

    if gaps and percentile(gaps, DENSE_PERCEN) < DENSE_UPPER_BOUND:
        return DENSE

    totals = active_run_totals(counts)
    if active_lengths and totals:
        if min(active_lengths) >= GAMMA_1 or min(totals) >= GAMMA_2:
            return SUCCESSIVE

    # Fallback (simulator: Unknown with a repeated gap becomes Possible).
    if gaps and max(Counter(gaps).values()) > 1:
        return POSSIBLE
    return UNKNOWN
