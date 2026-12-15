import os
import time
import math
import requests

PROMETHEUS_URL = "http://127.0.0.1:9090"
GATEWAY_URL = "http://127.0.0.1:8080"
FUNCTION_NAMESPACE = "openfaas-fn"
MIN_REPLICAS = 1
MAX_REPLICAS = 5
CHECK_INTERVAL_SECONDS = 15
CALLS_PER_REPLICA = 10

# Returns how many times a function was called during the last `window`
# (for example "1m"), as reported by Prometheus. Returns 0.0 when Prometheus
# has no data for the function yet.
def get_recent_calls(function_name, window="1m"):
    query = (
        'sum(increase(gateway_function_invocation_started'
        '{function_name="%s.%s"}[%s]))' % (function_name, FUNCTION_NAMESPACE, window)
    )
    response = requests.get(
        PROMETHEUS_URL + "/api/v1/query",
        params={"query": query},
        timeout=5,
    )
    response.raise_for_status()
    results = response.json()["data"]["result"]
    if not results:
        return 0.0
    return float(results[0]["value"][1])

# Asks OpenFaaS to run `replicas` copies of a function. The number is kept
# between MIN_REPLICAS and MAX_REPLICAS so the controller can never ask for
# more than Community Edition allows or fewer than the chosen minimum.
# Returns the number that was actually requested.
# The admin password is read from the OPENFAAS_PASSWORD environment variable.
def set_replicas(function_name, replicas):
    replicas = max(MIN_REPLICAS, min(MAX_REPLICAS, int(replicas)))
    response = requests.post(
        GATEWAY_URL + "/system/scale-function/" + function_name,
        params={"namespace": FUNCTION_NAMESPACE},
        json={"serviceName": function_name, "replicas": replicas},
        auth=("admin", os.environ["OPENFAAS_PASSWORD"]),
        timeout=5,
    )
    response.raise_for_status()
    return replicas

# Placeholder rule for how many copies a function should have, given how many
# times it was called in the last minute: one copy for every CALLS_PER_REPLICA
# calls, rounded up. The real SPES rules will replace this function later.
# set_replicas keeps the result between MIN_REPLICAS and MAX_REPLICAS.
def decide_replicas(recent_calls):
    return math.ceil(recent_calls / CALLS_PER_REPLICA)

# Runs the controller for one function until it is stopped with Ctrl+C.
# Every CHECK_INTERVAL_SECONDS it reads the recent call count, decides how many
# copies are needed, changes the replica count only when the answer differs
# from the last one, and prints a log line. Connection errors are printed and
# the loop carries on with the next check. Ctrl+C stops it with a short message.
def run_controller(function_name):
    last_replicas = None
    print("Controller started for", function_name, "- press Ctrl+C to stop")
    try:
        while True:
            try:
                calls = get_recent_calls(function_name)
                wanted = decide_replicas(calls)
                if wanted != last_replicas:
                    last_replicas = set_replicas(function_name, wanted)
                    action = "set replicas to %d" % last_replicas
                else:
                    action = "no change"
                print("%s calls/min=%.1f -> %s" % (time.strftime("%H:%M:%S"), calls, action))
            except requests.RequestException as error:
                print("%s warning: %s" % (time.strftime("%H:%M:%S"), error))
            time.sleep(CHECK_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        print("Controller stopped")

if __name__ == "__main__":
    run_controller("low-cpu-use")