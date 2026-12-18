# Deletes the newly created AKS evaluation cluster. It must be run as soon as the evaluation is over as the 
# node bills hourly from creation, so an idle cluster burns the limited credit.

# tells the system to run this file with bash
#!/usr/bin/env bash
#Exits immediately if any command fails.
set -e

# Name of the resource group
RG="rg-ug03-spes"

# Provides the name of the group to be deleted. Deleting the group deletes everything inside it too
echo "==> Deleting AKS cluster + resource group"
az group delete --name "$RG" --yes
echo "Deletion Completed. Verify in the Azure portal:"
echo "  - resource group gone, billing shows no AKS hours after today."
