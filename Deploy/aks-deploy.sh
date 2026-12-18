# Creates the AKS cluster + OpenFaaS for the SPES evaluation runs.
# Everything the experiments need in one command. It must be followed with aks-teardown.sh which 
# must be run the same day to avoid excess billing for nodes.

# Make sure you are logged into AKS Account before running this 

# tells the system to run this file with bash
#!/usr/bin/env bash
#Exits immediately if any command fails.
set -e

# Five variables holding every decision in one place
RG="rg-ug03-spes"
CLUSTER="ug03-spes"
REGION="uksouth"          # matches europe-west2 Cloud Run latencies closely
NODE_SIZE="Standard_B2s"  # 2 vCPU / 4 GB, cheapest tier that can comfortably run OpenFaaS and 4 functions
NODES=1

# Creates an Azure resource group to store everything the cluster needs to work, like VMs, disks and load balancers
echo "==> Creating resource group"
az group create --name "$RG" --location "$REGION"

# Creates a new AKS cluster. It can add upto 3 nodes under load, with auto-scaler and SSH keys for admin access
echo "==> Creating AKS cluster (takes 5-10 min)"
az aks create --resource-group "$RG" --name "$CLUSTER" --location "$REGION" --node-count "$NODES" --node-vm-size "$NODE_SIZE" --enable-cluster-autoscaler --min-count 1 --max-count 3 --generate-ssh-keys

# Writes an entry into the local kubeconfig and sets it as the current context.
echo "==> Pointing kubectl at AKS"
az aks get-credentials --resource-group "$RG" --name "$CLUSTER"

# Adds the repo, but if it's already added, that error is marked as harmless so that the command doesn't abort.
echo "==> Installing OpenFaaS CE (same helm values as the minikube README)"
helm repo add openfaas https://openfaas.github.io/faas-netes/ 2>/dev/null || true
helm repo update # Refreshes the local cache of what versions the repo offers

# Uses identical --set values on both clusters so that minikube and AKS run byte-identical OpenFaaS configurations, so any behaviour difference in the comparison is the platform's, not the config's.
helm upgrade openfaas --install openfaas/openfaas --namespace openfaas --set functionNamespace=openfaas-fn --set generateBasicAuth=true --create-namespace
# Blocks until the gateway deployment reports successfully rolled out
kubectl -n openfaas rollout status deploy/gateway

# Deploys all four functions from stack.yaml in the current directory. The images come from Docker Hub
echo "==> Deploying the four functions (pulled from Docker Hub)"
faas-cli deploy

# Port-forwards the AKS gateway, invokes a function once for testing, and then reminds to run aks-teardown.sh before finishing.
echo "==> Done. Smoke test:"
echo "    kubectl port-forward -n openfaas svc/gateway 8080:8080"
echo "    echo \"test\" | faas-cli invoke low-cpu-use"
echo "    THEN run aks-teardown.sh before finishing the session."
