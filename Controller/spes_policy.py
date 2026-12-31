from collections import Counter

from spes_rules import (
    ALWAYS_WARM, APPRO_REGULAR, DENSE, POSSIBLE, REGULAR, SUCCESSIVE, UNKNOWN,
    IDLE_NUM_MAX, median, runs, std,
)

PRE_WARM = 2
EN_STD = 2
DISCRETE_TH = 10
DENSE_MAX_GAP = 10
MAX_REPEATED_GAPS = 5
GIVE_UP_MINUTES = {REGULAR: 1, APPRO_REGULAR: 1, DENSE: 5, SUCCESSIVE: 1,
                   POSSIBLE: 1, UNKNOWN: 1}

# Works out how a function usually behaves from its history, ready for
# predicting its next call. Returns a dictionary with the category, the usual
# gaps in minutes between calls ("intervals"), whether those gaps are separate
# values ("discrete") and the spread of the gaps ("std").
def learn_habits(history, category):
    habits = {"category": category, "intervals": [], "discrete": False, "std": 0.0}
    gaps = runs(history, active=False)
    if not gaps or category not in (REGULAR, APPRO_REGULAR, DENSE, POSSIBLE):
        return habits

    habits["std"] = std(gaps)
    ranked = sorted(Counter(gaps).items(), key=lambda item: (-item[1], item[0]))
    repeated = sum(1 for _, count in ranked if count > 1)
    modes = [gap for gap, _ in ranked[:min(MAX_REPEATED_GAPS, repeated)]]

    if category == REGULAR:
        habits["intervals"] = [median(gaps)]
    elif category == APPRO_REGULAR:
        total = len(gaps)
        habits["intervals"] = [float(gap) for gap, count in ranked[:IDLE_NUM_MAX]
                               if count > 0.1 * total]
    elif category == DENSE:
        if modes:
            habits["intervals"] = [float(min(modes)), float(min(DENSE_MAX_GAP, max(modes)))]
        else:
            habits["intervals"] = [float(min(gaps)), float(min(IDLE_NUM_MAX, max(gaps)))]
    elif category == POSSIBLE and modes:
        habits["discrete"] = max(modes) - min(modes) > DISCRETE_TH
        if habits["discrete"]:
            habits["intervals"] = sorted(float(gap) for gap in modes)
        else:
            habits["intervals"] = [float(min(modes)), float(max(modes))]
    return habits

# Predicts when the next call is expected, given the minute of the most recent
# call. Returns a list of (earliest, latest) minute windows. The list is empty
# for types that have nothing to predict (Always Warm, Successive, Unknown) and
# for functions whose history gave no usual gaps.
def predict_windows(habits, last_call):
    category = habits["category"]
    intervals = habits["intervals"]
    if not intervals:
        return []
    if category == REGULAR:
        error = min(habits["std"], EN_STD)
        start = last_call + 1 + intervals[0]
        return [(start - error, start + error)]
    if category == APPRO_REGULAR or (category == POSSIBLE and habits["discrete"]):
        return [(last_call + gap + 1, last_call + gap + 1) for gap in intervals]
    if category in (DENSE, POSSIBLE) and len(intervals) >= 2:
        return [(last_call + min(intervals) + 1, last_call + max(intervals) + 1)]
    return []

# True when `minute` is within PRE_WARM minutes of any predicted window, which
# is the moment to have extra copies ready.
def in_prewarm_window(windows, minute):
    return any(left <= minute + PRE_WARM and right >= minute - PRE_WARM
               for left, right in windows)

# Builds the starting state for one function from its training history and
# category: its learned habits, the predicted windows, when it was last called
# (a negative minute, counting back from the start of the run), how many idle
# minutes have passed since then, and whether it starts out warm (only Always
# Warm functions do).
def new_state(history, category):
    habits = learn_habits(history, category)
    active = [i for i, count in enumerate(history) if count > 0]
    last_call = active[-1] - len(history) if active else None
    wait = len(history) - 1 - active[-1] if active else 0
    windows = predict_windows(habits, last_call) if last_call is not None else []
    if category == REGULAR and windows:
        shift = habits["intervals"][0] + 1
        while windows[0][1] < 0:
            windows = [(windows[0][0] + shift, windows[0][1] + shift)]
    return {"habits": habits, "windows": windows, "last_call": last_call,
            "wait": wait, "warm": category == ALWAYS_WARM}

# Moves one function forward by one minute and returns (decision, reason), where
# the decision is "prewarm", "hold" or "evict". `calls` is how many calls the
# function received in this minute and `minute` is the run's minute counter.
# The state is updated in place: a call resets the idle counter and recalculates
# the predicted windows; a quiet minute adds to the idle counter, rolls a Regular
# function's window forward if it has passed, then decides whether the function
# should be warmed up, kept as it is, or dropped back to the minimum.
def step(state, calls, minute):
    habits = state["habits"]
    category = habits["category"]
    name = category.lower()

    if category == ALWAYS_WARM:
        if calls > 0:
            state["last_call"] = minute
        return "hold", name + ": always kept warm"

    if calls > 0:
        state["wait"] = 0
        state["last_call"] = minute
        state["windows"] = predict_windows(habits, minute)
        if state["warm"]:
            return "hold", name + ": call arrived while warm"
        state["warm"] = True
        return "prewarm", name + ": call arrived before pre-warm (missed)"

    state["wait"] += 1
    if category == REGULAR and state["windows"]:
        left, right = state["windows"][0]
        if right <= minute:
            left += habits["intervals"][0] + 1
        error = min(habits["std"], EN_STD)
        state["windows"][0] = (left, left + 2 * error)

    soon = in_prewarm_window(state["windows"], minute)
    if soon and not state["warm"]:
        state["warm"] = True
        return "prewarm", name + ": call predicted within %d minutes" % PRE_WARM
    if soon:
        return "hold", name + ": call predicted within %d minutes" % PRE_WARM
    if state["warm"] and state["wait"] >= GIVE_UP_MINUTES.get(category, 1):
        state["warm"] = False
        return "evict", name + ": no call for %d minutes" % state["wait"]
    return "hold", name + ": waiting"
