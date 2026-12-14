import requests

PROMETHEUS_URL = "http://127.0.0.1:9090"
FUNCTION_NAMESPACE = "openfaas-fn"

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