import os
import requests

PROMETHEUS_URL = "http://127.0.0.1:9090"
GATEWAY_URL = "http://127.0.0.1:8080"
FUNCTION_NAMESPACE = "openfaas-fn"
MIN_REPLICAS = 1
MAX_REPLICAS = 5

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