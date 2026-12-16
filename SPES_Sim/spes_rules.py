"""
SPES categorisation rules.

Time is counted in one-minute slots. A function's history is a list with
the number of calls in each minute, e.g. [0, 0, 3, 1, 0, 0, 0, 2, ...].

Two words used throughout (same as the SPES paper):
  waiting time (WT)  = how many idle minutes sit between two bursts of calls
  active run         = a stretch of back-to-back minutes that all had calls

How it works:
  1. Look at the training history and put each function in a category.
  2. Each category has its own plan (STRATEGY) for when to load the
     function early and when to give up and unload it.

Simplifications compared with the paper: waiting times are cleaned by only
dropping the first and last one, and there is no online re-categorising.
"""

from collections import Counter
from dataclasses import dataclass, field
from statistics import median

# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------
ALWAYS_WARM = "always_warm"      # called in almost every minute
REGULAR = "regular"              # called on a fixed schedule
APPRO_REGULAR = "appro_regular"  # waiting times stick to a few values
DENSE = "dense"                  # short waits, never idle for long
SUCCESSIVE = "successive"        # calls arrive in waves
CORRELATED = "correlated"        # follows calls to another function
POSSIBLE = "possible"            # rare, but some waiting time repeats
PULSED = "pulsed"                # rare and unpredictable
UNKNOWN = "unknown"              # never called while we were watching

# ---------------------------------------------------------------------------
# Numbers you can tune
# ---------------------------------------------------------------------------
ALWAYS_WARM_IDLE_SHARE = 0.001   # idle for at most 0.1% of minutes -> always warm
MIN_WAITS = 4                    # need this many waiting times to see a pattern
REGULAR_SPREAD = 1               # 95th - 5th percentile of waits at most this
APPRO_MAX_MODES = 3              # look at the 3 most common waiting times
APPRO_COVERAGE = 0.9             # ...they must cover 90% of all waits
DENSE_P90_WAIT = 5               # 90% of waits are 5 minutes or shorter
SUCCESSIVE_MIN_LENGTH = 3        # typical wave lasts at least 3 minutes
SUCCESSIVE_MIN_CALLS = 10        # ...or has at least 10 calls
CORRELATION_LAG = 10             # target is called within 10 minutes of trigger
CORRELATION_MIN = 0.5            # at least half of the time
MAX_TRIGGER_ACTIVITY = 0.05      # a trigger must be active under 5% of minutes

# Plan per category:
#   give_up: idle minutes to wait after a call before unloading
#   prewarm: load the function when the predicted next call is this close
STRATEGY = {
    REGULAR:       {"give_up": 1, "prewarm": 2},
    APPRO_REGULAR: {"give_up": 1, "prewarm": 2},
    DENSE:         {"give_up": 5, "prewarm": 2},
    SUCCESSIVE:    {"give_up": 1, "prewarm": 2},   # stays loaded until the wave ends
    CORRELATED:    {"give_up": 1, "prewarm": 2},   # loaded when its trigger fires
    POSSIBLE:      {"give_up": 1, "prewarm": 4},   # wider pre-warm window
    PULSED:        {"give_up": 5, "prewarm": 2},   # tolerate the first cold start, then wait
    UNKNOWN:       {"give_up": 1, "prewarm": 2},
}
# ALWAYS_WARM has no plan: it is simply never unloaded.


@dataclass
class Decision:
    category: str
    predictions: list = field(default_factory=list)  # waiting times we expect
    triggers: list = field(default_factory=list)     # functions that warn us (correlated)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def percentile(values, p):
    ordered = sorted(values)
    return ordered[round(p / 100 * (len(ordered) - 1))]


def find_runs(counts):
    """Return (first_minute, last_minute, total_calls) for each active run."""
    runs = []
    start = None
    total = 0
    for minute, calls in enumerate(counts):
        if calls > 0:
            if start is None:
                start, total = minute, 0
            total += calls
        elif start is not None:
            runs.append((start, minute - 1, total))
            start = None
    if start is not None:
        runs.append((start, len(counts) - 1, total))
    return runs


def waiting_times(runs):
    """Idle minutes between the end of one run and the start of the next."""
    return [next_run[0] - this_run[1] - 1 for this_run, next_run in zip(runs, runs[1:])]


def predictions_for(category, counts):
    """Waiting times to expect between calls, for a function that already has a category.

    Used when another tool (for example the Azure simulator) chose the category
    and the controller still needs the numbers to pre-warm with.
    """
    waits = waiting_times(find_runs(counts))
    cleaned = waits[1:-1] or waits
    if not cleaned:
        return []
    common = Counter(cleaned).most_common(APPRO_MAX_MODES)
    if category == REGULAR:
        return [int(median(cleaned))]
    if category == APPRO_REGULAR:
        return [wait for wait, _ in common]
    if category == DENSE:
        return [min(w for w, _ in common), max(w for w, _ in common)]
    if category == POSSIBLE:
        return [w for w, n in Counter(waits).most_common(APPRO_MAX_MODES) if n >= 2]
    return []


# ---------------------------------------------------------------------------
# Step 1: categories we can spot from the function's own history
# ---------------------------------------------------------------------------
def classify_on_its_own(counts):
    """Return a Decision, or None if the function is 'indeterminate'."""
    idle_minutes = counts.count(0)
    if idle_minutes <= len(counts) * ALWAYS_WARM_IDLE_SHARE:
        return Decision(ALWAYS_WARM)

    runs = find_runs(counts)
    waits = waiting_times(runs)
    cleaned = waits[1:-1]    # first and last waits are cut off by the window edges
    if len(cleaned) < MIN_WAITS:
        return None

    # Regular: nearly the same wait every time
    if percentile(cleaned, 95) - percentile(cleaned, 5) <= REGULAR_SPREAD:
        return Decision(REGULAR, [int(median(cleaned))])

    # Approximately regular: a few waiting times cover almost everything
    common = Counter(cleaned).most_common(APPRO_MAX_MODES)
    if sum(n for _, n in common) / len(cleaned) >= APPRO_COVERAGE:
        return Decision(APPRO_REGULAR, [wait for wait, _ in common])

    # Dense: waits are short
    if percentile(cleaned, 90) <= DENSE_P90_WAIT:
        shortest_and_longest = [min(w for w, _ in common), max(w for w, _ in common)]
        return Decision(DENSE, shortest_and_longest)

    # Successive: calls come in waves
    run_lengths = [end - start + 1 for start, end, _ in runs]
    run_calls = [total for _, _, total in runs]
    if median(run_lengths) >= SUCCESSIVE_MIN_LENGTH or median(run_calls) >= SUCCESSIVE_MIN_CALLS:
        return Decision(SUCCESSIVE)

    return None


# ---------------------------------------------------------------------------
# Step 2: the leftovers (indeterminate functions)
# ---------------------------------------------------------------------------
def find_triggers(name, functions, train):
    """Other functions in the same app whose calls are usually followed by ours."""
    my_starts = [start for start, _, _ in find_runs(train[name])]
    triggers = []
    for other, fn in functions.items():
        if other == name or fn.app != functions[name].app:
            continue
        theirs = train[other]
        active_minutes = sum(1 for calls in theirs if calls > 0)
        if active_minutes > len(theirs) * MAX_TRIGGER_ACTIVITY:
            continue    # a busy function fires all the time, so it tells us nothing
        hits = sum(1 for m in my_starts if any(theirs[max(0, m - CORRELATION_LAG):m]))
        if hits / len(my_starts) >= CORRELATION_MIN:
            triggers.append(other)
    return triggers


def classify_leftover(name, functions, train):
    runs = find_runs(train[name])
    if not runs:
        return Decision(UNKNOWN)

    triggers = find_triggers(name, functions, train)
    if triggers:
        return Decision(CORRELATED, triggers=triggers)

    waits = waiting_times(runs)
    repeated = [w for w, n in Counter(waits).most_common(APPRO_MAX_MODES) if n >= 2]
    if repeated:
        return Decision(POSSIBLE, repeated)

    return Decision(PULSED)


# ---------------------------------------------------------------------------
# Put it together
# ---------------------------------------------------------------------------
def categorise_all(functions, train_end):
    """functions: {name: object with .app and .counts}. Returns {name: Decision}."""
    train = {name: fn.counts[:train_end] for name, fn in functions.items()}

    decisions = {}
    leftovers = []
    for name, history in train.items():
        decision = classify_on_its_own(history)
        if decision:
            decisions[name] = decision
        else:
            leftovers.append(name)

    for name in leftovers:
        decisions[name] = classify_leftover(name, functions, train)
    return decisions
