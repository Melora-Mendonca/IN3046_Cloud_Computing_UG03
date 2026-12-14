SPES Controller

Python program that reads function call counts from Prometheus and changes the number of running copies of each OpenFaaS function.

Setup

1. Install the library: pip install requests
2. Start the cluster (minikube start) and open two port-forwards in separate windows: Prometheus on port 9090 and the OpenFaaS gateway on port 8080.
3. Set the OpenFaaS admin password in PowerShell: $env:OPENFAAS_PASSWORD = "your-password"

Current functions:

-get_recent_calls(function_name) returns how many times a function was called in the last minute.
