SPES Controller

Python program that reads function call counts from Prometheus and changes the number of running copies of each OpenFaaS function.

Setup

1. Install the library: pip install requests
2. Start the cluster (minikube start) and open two port-forwards in separate windows: Prometheus on port 9090 and the OpenFaaS gateway on port 8080.
3. Load the OpenFaaS admin password into PowerShell (run this in each new window): $env:OPENFAAS_PASSWORD = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String((kubectl get secret -n openfaas basic-auth -o jsonpath="{.data.basic-auth-password}")))

Current functions:

-get_recent_calls(function_name) returns how many times a function was called in the last minute.
-set_replicas(function_name, replicas) sets how many copies of a function run. The number is kept between MIN_REPLICAS and MAX_REPLICAS, which are set at the top of controller.py.

Note: MAX_REPLICAS is 5 because OpenFaaS Community Edition does not allow more.
