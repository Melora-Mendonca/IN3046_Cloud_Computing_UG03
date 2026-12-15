SPES Controller

Python program that reads function call counts from Prometheus and changes the number of running copies of each OpenFaaS function.

Setup

1. Install the library: pip install requests
2. Start the cluster (minikube start) and open two port-forwards in separate windows: Prometheus on port 9090 and the OpenFaaS gateway on port 8080.
3. Load the OpenFaaS admin password into PowerShell (run this in each new window): $env:OPENFAAS_PASSWORD = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String((kubectl get secret -n openfaas basic-auth -o jsonpath="{.data.basic-auth-password}")))

Current functions:

- get_recent_calls(function_name) returns how many times a function was called in the last minute.

- set_replicas(function_name, replicas) sets how many copies of a function run. The number is kept between MIN_REPLICAS and MAX_REPLICAS, which are set at the top of controller.py.

Note: MAX_REPLICAS is 5 because OpenFaaS Community Edition does not allow more.

- decide_replicas(recent_calls) is the scaling rule: how many copies a function should have for a given call rate. Currently a placeholder (1 copy per 10 calls per minute). The SPES categorisation rules will replace it.

- run_controller(function_name) is the loop. Every 15 seconds it reads the call rate, decides the number of copies, changes it if needed and prints a log line.

Running it

With the cluster started, both port-forwards open and OPENFAAS_PASSWORD set, run this from the Controller folder: python controller.py

It runs for low-cpu-use. Stop it with Ctrl+C. To test it, send calls to the function from another window and watch the log. Copies go up as calls per minute rise and back down to MIN_REPLICAS when idle.
