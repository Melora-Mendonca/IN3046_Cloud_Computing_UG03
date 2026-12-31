# AKS evaluation notes:

Date: 18 December 2026. 
Cluster: aks-deploy.sh (1x Standard_B2s_v2, zone 2, autoscaler 1-3, region belgiumcentral).

## Purpose

The proposal's risk register asks one question of the managed cluster: does the same stack behave the same way as minikube? 
Everything below is a documented observation from the create -> smoke -> delete cycles of the initial AKS testing in preparation for the official testing phase.

## What worked:

| Step | Command | Result | Duration |
|---|---|---|---|
| Cluster create | aks-deploy.sh | Succeeded (K8s 1.36.6, zone 2) | ~5 min (17:52-17:57) |
| OpenFaaS install | helm (same values as minikube) | Deployed, gateway rollout OK | ~2 min |
| Function deploy | faas-cli deploy | 4x "202 Accepted" | <10 s |
| Pods 4/1 Running | kubectl get pods | Running | ~34 s (Docker Hub pulls) |
| First invoke (warm*) | faas-cli invoke low-cpu-use | "Low CPU usage job completed!" | 1.40 s |
| Second invoke (warm) | faas-cli invoke low-cpu-use | same | 1.13 s |

*No true cold start is possible on either platform: the CE provider enforces a 1-replica floor, so pods were already running when first invoked. 
The platform's equivalent of cold start is pod creation time, measured above at ~34 s (network image pull + scheduling), vs near-instant on minikube's warm local cache.

## Differences vs minikube

1. Warm invoke latency: ~1.1-1.4 s on AKS vs ~1.0 s on minikube - the small premium is network distance (Belgium) + the port-forward hop. This is ignorable for the comparison.
2. First image pull: ~34 s for all four pods on AKS (network) vs instant on minikube (local cache). This matters for burst scale-up as new pods cost ~30s of readiness delay - the 
same delay SPES pre-warming is designed to avoid.
3. Per-cluster credentials: each fresh AKS cluster auto-generates a new basic-auth password; saved faas-cli credentials must be re-created per environment and matches team rule that
 config is injected, never hardcoded.
4. minikube's kubectl context was replaced by AKS's on get-credentials; switch back with kubectl config use-context minikube.

## Onboarding constraints discovered during testing

1. Region policy: Azure for Students enforces "Allowed resource deployment regions" - a per-subscription allow-list (belgiumcentral, austriaeast, germanywestcentral, spaincentral, 
northcentralus). uksouth, westeurope, northeurope, swedencentral all rejected. Accepted regions were found via policy assignment inspection after failures; region list must be re-checked 
before every region change.
2. Resource groups are exempt from the policy - allowed-region probing via group creation passes everywhere, which is misleading; probe with the actual resource type.
3. Provider registration: first-use subscription needed manual registration of ContainerService/Network/Compute/Storage.
4. VM size: B2s (v1) unavailable in germanywestcentral; B2s_v2 zone-restricted (available in zone 2 only in belgiumcentral). It was resolved with az vm list-skus + az vm list-usage cross-check 
(size x zone x quota).
5. helm --create-namespace only creates the release namespace, not the chart's functionNamespace (openfaas-fn). Masked on minikube where the namespace pre-existed. It was later fixed in the script.
6. faas-cli resolves template/ relative to cwd, and may not be on Git Bash's PATH. Script now runs deploy in a Functions/ subshell with a PATH fallback.
7. The deploy and smoke steps need the gateway port-forward before faas-cli runs – final script starts it in the background and the teardown stops it once the script ends.

## Issues and fixes

All of the above were hit and fixed immediately; the final script runs smoothly from nothing to four working functions (one remaining validation: a full from-scratch run after the teardown, done at the next session's start - will be updated after this is done).

## Timings / cost

- Cluster was created ~17:20, torn down ~20:20 (approx. 3 h of B2s_v2 in belgiumcentral, plus a second shorter cycle ~30 min) - well under £0.20 total against the student credit.
- Teardown is synchronous in aks-teardown.sh: command return = deletion complete = meter stopped.

## Verdict

AKS is proven for the January experiments: same OpenFaaS, same functions, same gateway API, deploy script functional, costs negligible with same-day teardown. 

From-scratch validation of the final script: confirmed on 31 Dec – one command from nothing to four functions serving requests (create → helm → forward → auto-login → deploy → invoke), pods ready in ~25 s, warm invokes 1.13 s / 1.32 s.
