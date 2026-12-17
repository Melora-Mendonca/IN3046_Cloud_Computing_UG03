# Cloud Run endpoints (managed-platform baseline)

## What this is:

Four Cloud Run services running the same function images as our OpenFaaS deployment. This is the managed-platform comparison the proposal mentions:
Same four handlers, same request bodies, but running on Google's serverless platform instead of the Kubernetes cluster. When we run the final
experiments, the same Locust replay gets pointed at these URLs as well, and the latency numbers go into the comparison alongside the minikube/AKS runs.

## The endpoints:

| Function | URL |
|---|---|
| low-cpu-use | https://fn-low-cpu-use-552235040196.europe-west2.run.app |
| medium-cpu | https://fn-medium-cpu-552235040196.europe-west2.run.app |
| heavy-cpu | https://fn-heavy-cpu-552235040196.europe-west2.run.app |
| variable-work | https://fn-variable-work-552235040196.europe-west2.run.app |

Region: europe-west2 (London). Project: in3046-ug03.

## How they're deployed (and why there are two registries):

The services pull from our Artifact Registry repo:
`europe-west2-docker.pkg.dev/in3046-ug03/spes/<function>:latest`

We tried deploying straight from Docker Hub first. It half-worked: one of the four images came up, the other three failed with "image not found" even though the same images deploy 
fine everywhere else. The reason is that Cloud Run doesn't pull from Docker Hub directly; it goes through Google's caching mirror, which only reliably serves images that are already 
cached. Our images are new and low-traffic, so the mirror hadn't seen them.

So the images now live in two places:
- Docker Hub (`mmendonca30/<function>:latest`): the source of truth. CI publishes here on every push to main, and minikube + AKS pull from here.
- Artifact Registry (`europe-west2-docker.pkg.dev/in3046-ug03/spes/`): a copy that exists only because Cloud Run needs it.

If a function image is ever updated, the copy needs refreshing too: docker pull from Docker Hub, retag to the AR path, push. (A future improvement would be teaching
the CI workflow to push to both registries.)

The deploy command for reference:

    gcloud run deploy fn-<name> \
      --image "europe-west2-docker.pkg.dev/in3046-ug03/spes/<name>:latest" \
      --region europe-west2 --allow-unauthenticated --max-instances 5

## Settings:

- `--allow-unauthenticated`: the load generator needs to hit these URLs without auth, same as it does against the OpenFaaS gateway. The functions are the same trivial 
demo handlers that are already public on Docker Hub; there is nothing secret in them.
- `--max-instances 5`: matches the OpenFaaS side (CE caps replicas per function at 5), so the comparison isn't skewed by one side being allowed  to scale far beyond the other.

## How to invoke:

Same as the OpenFaaS functions: POST, plain text body for the three fixed functions, JSON for variable-work:

    curl -X POST https://fn-low-cpu-use-552235040196.europe-west2.run.app -d "test"
    curl -X POST https://fn-variable-work-552235040196.europe-west2.run.app -d '{"seconds": 1}'

First request after an idle period is slow (a few seconds): that's Cloud Run scaling the instance up from zero, which is normal behaviour for this platform and actually one of the 
things we want to observe in the comparison. Subsequent requests while it stays warm are fast.

## Cost:

All four services sit at zero instances when idle and cost nothing until invoked. Storage in Artifact Registry is within the free tier at this image
size.
