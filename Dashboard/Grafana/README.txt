Grafana dashboard

Live dashboard for the SPES controller. It shows calls per minute for all four functions, how many copies of each function are running, and how long calls take. It updates every 5 seconds, so you can watch the controller scale functions up and down during a test.

Loading it

Start the cluster (minikube start) and wait until the pods in the openfaas namespace are Running.
Start Grafana in the cluster: kubectl -n openfaas run grafana --image=stefanprodan/faas-grafana:4.6.3 --port=3000
Once the pod is Running, open the connection in its own PowerShell window and leave it open: kubectl port-forward -n openfaas pod/grafana 3000:3000
Go to http://127.0.0.1:3000 and log in with admin / admin (local cluster only).
Go to Dashboards, then Import, and upload spes-dashboard.json from this folder. Choose Prometheus as the data source if it asks.

Using it

The dashboard only shows data while functions are being called. Open the OpenFaaS gateway connection (kubectl port-forward -n openfaas svc/gateway 8080:8080), run the controller (python controller.py in the Controller folder) and send calls to a function from another window. The replica panel shows the controller's changes.

Notes

The Grafana pod is temporary. If the cluster or pod is rebuilt, repeat the steps above and re-import this file. Any changes made in Grafana need to be exported again (Share, then Export, then Save to file) and replaced in this folder.