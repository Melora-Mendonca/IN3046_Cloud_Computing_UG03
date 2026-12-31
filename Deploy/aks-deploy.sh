# Creates the AKS cluster + OpenFaaS for the SPES evaluation runs.
# Everything the experiments need in one command. It must be followed with aks-teardown.sh which 
# must be run the same day to avoid excess billing for nodes.

# Make sure you are logged into Azure Account before running this 

# tells the system to run this file with bash
#!/usr/bin/env bash
#Exits immediately if any command fails.
set -e

# Five variables holding every decision in one place
RG="rg-ug03-spes"
CLUSTER="ug03-spes"
REGION="belgiumcentral"
NODE_SIZE="Standard_B2s_v2" # 2 vCPU / 8 GB, cheapest tier that can comfortably run OpenFaaS and 4 functions
NODES=1

# Creates an Azure resource group to store everything the cluster needs to work, like VMs, disks and load balancers
echo "==> Creating resource group"
az group create --name "$RG" --location "$REGION"

# Creates a new AKS cluster. It can add upto 3 nodes under load, with auto-scaler and SSH keys for admin access
echo "==> Creating AKS cluster (takes 5-10 min)"
if az aks show -g "$RG" -n "$CLUSTER" >/dev/null 2>&1; then
    echo "    Cluster exists - continuing"
else
    az aks create --resource-group "$RG" --name "$CLUSTER" --location "$REGION" --node-count "$NODES" --node-vm-size "$NODE_SIZE" --enable-cluster-autoscaler --min-count 1 --max-count 3 --zones 2 --generate-ssh-keys
fi
# Writes an entry into the local kubeconfig and sets it as the current context.
echo "==> Pointing kubectl at AKS"
az aks get-credentials --resource-group "$RG" --name "$CLUSTER"

# Creates the function namespace if missing. --create-namespace only
echo "==> Ensuring function namespace exists"
kubectl create namespace openfaas-fn 2>/dev/null || true

# Adds the repo, but if it's already added, that error is marked as harmless so that the command doesn't abort.
echo "==> Installing OpenFaaS CE (same helm values as the minikube README)"
helm repo add openfaas https://openfaas.github.io/faas-netes/ 2>/dev/null || true
# Refreshes the local cache of what versions the repo offers
helm repo update 

# Uses identical --set values on both clusters so that minikube and AKS run byte-identical OpenFaaS configurations, so any behaviour difference in the comparison is the platform's, not the config's.
helm upgrade openfaas --install openfaas/openfaas --namespace openfaas --set functionNamespace=openfaas-fn --set generateBasicAuth=true --create-namespace
# Blocks until the gateway deployment reports successfully rolled out
kubectl -n openfaas rollout status deploy/gateway

# The deploy step and smoke test talk to the gateway at 127.0.0.1:8080, which needs a port-forward. 
# Start one in the background which the teardown script stops later.
echo "==> Starting gateway port-forward in the background"
kubectl port-forward -n openfaas svc/gateway 8080:8080 > pf.log 2>&1 &
echo $! > pf.pid
sleep 5

# Deploys all four functions. faas-cli resolves the template/ directory
# The deploy must run from inside Functions/

# faas-cli may not be on the path inside Git Bash as Windows installs it
# elsewhere. If that is the case fall back to the known Windows location.
FAAS="faas-cli"
if ! command -v faas-cli >/dev/null 2>&1; then
    FAAS="/c/tools/faas-cli.exe"
fi

# A fresh cluster auto-generates a new basic-auth password, so faas-cli is logged in here automatically (overwrites the saved credential).
echo "==> Logging in to the gateway"
PW=$(kubectl -n openfaas get secret basic-auth -o jsonpath="{.data.basic-auth-password}" | base64 -d)
echo "$PW" | $FAAS login -u admin --password-stdin

echo "==> Deploying the four functions (pulled from Docker Hub)"
(cd Functions && $FAAS deploy)


# Prints the smoke-test steps to run manually, and then reminds to run aks-teardown.sh before finishing.
echo "==> Done. Smoke test (the gateway forward is already running):"
echo "    kubectl get pods -n openfaas-fn"
echo "    faas-cli invoke low-cpu-use"
echo "    THEN run aks-teardown.sh, which also stops the port-forward."

