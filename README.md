# SPES on OpenFaaS

Local development environment for the SPES coursework project. Every team
member runs an identical minikube + OpenFaaS CE cluster on their own laptop.

## Repo layout

(Folders appear on GitHub as their owners commit their first files; empty
folders are not tracked by Git.)

- `Functions/`  demo Python functions + `stack.yaml` + build template
                (owner: A)


## Pinned software versions

Everyone MUST run these exact versions. Check with the provided command
and update this table only if the team agrees to upgrade together.

| Tool            | Version   | Check with              |
|-----------------|-----------|-------------------------|
| Docker Desktop  | v29.9.3   | `docker --version`      |
| minikube        | v1.39.0   | `minikube version`      |
| Kubernetes      | v1.31.0   | `kubectl get nodes`     |
| faas-cli        | v0.18.18  | `faas-cli version`      |
| OpenFaaS CE     | helm chart `openfaas/openfaas`, latest at install (25 Nov 2026) | `helm list -n openfaas` |
| Python          | 3.10+     | `python --version`      |
| Docker Hub      | free account; required to PUBLISH images, not to pull/deploy | https://hub.docker.com |

Note: faas-cli v0.18.18 has a bug where `faas-cli up` (the BUILD step) fails
on Windows. macOS/Linux users can use `faas-cli up` normally; Windows users
follow the manual build steps in Section 6. Deploys work everywhere with
v0.18.18.

## 1. Prerequisites

- Windows 10/11, macOS (Intel or Apple Silicon) or Linux
- 2 CPUs, 4 GB free RAM and 20 GB free disk for the cluster
- A GitHub account (added as a collaborator on this repo)
- A free Docker Hub account (https://hub.docker.com) – only needed if you
  will publish images (Member A publishes the functions; each member will
  publish their own component later)

## 2. Install the tools

Install in the following order:

### Docker Desktop
- Windows: download from https://www.docker.com/products/docker-desktop/ ,
  tick "Use WSL 2" during install, restart if asked, then start Docker
  Desktop and wait until it reports running.
- macOS: download the correct build for your chip (Apple Silicon vs Intel).

### minikube
- Windows (PowerShell): `winget install Kubernetes.minikube`
  - Accept the source agreements on first run, then open a NEW terminal so
    PATH updates apply.
- macOS (Homebrew): `brew install minikube`
- Linux: follow https://minikube.sigs.k8s.io/docs/start/

Verify: `minikube version` prints v1.39.0.

### faas-cli
- macOS/Linux: `curl -sLS https://cli.openfaas.com | sh`
- Windows: download the exe directly:
  `curl.exe -LO https://github.com/openfaas/faas-cli/releases/latest/download/faas-cli.exe`
  (run from `C:\tools`, or add that folder to PATH)

### Git
- Windows: `winget install --id Git.Git -e --source winget`
  (this also installs Git Bash, which Windows users should use for faas-cli
  and general repo work; PowerShell is fine for kubectl/minikube)
- Configure once: `git config --global user.name "Your Name"` and
  `git config --global user.email "your-github-email"`

### Python
Install Python 3.10 or newer, then:
`pip install locust pandas`

## 3. Start the cluster

Docker Desktop must be running first. Then run this command:

```
minikube start --driver=docker --kubernetes-version=v1.31.0 --container-runtime=docker
```

Notes:
- Both flags are pinned deliberately so every laptop runs an identical
  cluster; do not "customise" your own.
- First start downloads ~800 MB of images; later starts take seconds.

Verify:

```
kubectl get nodes        # expect: minikube  Ready  control-plane
```

If `kubectl` is not on PATH, `minikube kubectl -- get nodes` is equivalent.

## 4. Install OpenFaaS CE

macOS/Linux (arkade):
```
curl -SLsf https://dl.get-arkade.dev/ | sh
arkade install openfaas
```
If arkade fails to extract helm on your platform, use helm directly
(this is what I did on Windows):
```
helm repo add openfaas https://openfaas.github.io/faas-netes/
helm repo update
helm upgrade openfaas --install openfaas/openfaas --namespace openfaas \
  --set functionNamespace=openfaas-fn --set generateBasicAuth=true
```
Windows notes for arkade:
- arkade needs `HOME` set in cmd: `set HOME=%USERPROFILE%` first.
- `arkade get faas-cli` does not support Windows; download the exe directly
  (see faas-cli above).

Verify all pods Running:
```
kubectl get pods -n openfaas
```
Expect: gateway, queue-worker, prometheus, nats, alertmanager, faas-idler,
basic-auth-plug. Prometheus is bundled with OpenFaaS and is the data source
for the SPES controller.

## 5. Access the gateway

The gateway must be port-forwarded; keep this running in a seperate
terminal (it does NOT survive a restart – re-run it every session):

```
kubectl port-forward -n openfaas svc/gateway 8080:8080
```

Web UI: http://127.0.0.1:8080 (user `admin`).

### Login (first time)

Get your cluster's auto-generated admin password (it is per-laptop, NOT
shared):

- macOS/Linux: `kubectl get secret -n openfaas basic-auth -o jsonpath="{.data.basic-auth-password}" | base64 --decode`
- Windows PowerShell:
  ```powershell
  $p = kubectl get secret -n openfaas basic-auth -o jsonpath="{.data.basic-auth-password}"
  [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($p))
  ```

Then: `faas-cli login --username admin --password-stdin` (pipe the decoded
password in, or run `faas-cli login` and paste when prompted).

Store the password in a password manager. NEVER commit it or share it.

## 6. Deploy the project functions

The function images are published on Docker Hub under
`mmendonca30/`, so NO local build is needed to deploy. From the
`Functions/` folder of this repo:

```
faas-cli deploy
```
After every faas-cli deploy, so that the scaling for the function is overwritten, incase it get removed:
```
foreach ($f in "low-cpu-use","medium-cpu","heavy-cpu","variable-work") {
  kubectl label deploy $f -n openfaas-fn com.openfaas.scale.min=0 com.openfaas.scale.max=5 --overwrite
}
```
Kubernetes pulls the published images automatically. Invoke one to confirm:

```
echo "test" | faas-cli invoke low-cpu-use
```

(The FIRST invoke of each function is slower: the cluster pulls the image
from Docker Hub. That is normal, and it is the cold start the project
studies. Second invocations are warm and fast.)

## Building a function

### Publishing images (normal path: let CI do it)

Any change pushed to `main` under `Functions/` is built and published to
Docker Hub automatically by GitHub Actions (`.github/workflows/build-and-push.yml`).
You do not need to build or push manually. Wait for the Actions tab to show a
green tick, then `faas-cli deploy` as usual.

Requires no setup on your machine beyond a GitHub account.

### Testing changes locally before pushing (the dev loop)

To test a handler change on your own minikube before opening a PR:

    minikube docker-env | Invoke-Expression      # PowerShell
    # macOS/Linux bash/zsh: eval $(minikube docker-env)
    docker build -t mmendonca30/<function>:latest Functions/build/<function>
    faas-cli deploy
    echo "test" | faas-cli invoke <function>

The locally built image shadows the Docker Hub one inside your own minikube
(same tag, imagePullPolicy IfNotPresent), so only YOU see the change until it
is merged and CI publishes it.

### If you must build or push manually

- ALL images shared with the team or deployed to AKS/Cloud Run must be
  `linux/amd64` (team rule 2). On an Intel/AMD machine plain `docker build`
  produces amd64; on an Apple Silicon Mac it does NOT. The safe command on
  any machine is:

      docker buildx build --platform linux/amd64 -t mmendonca30/<function>:latest Functions/build/<function>

- Prefer CI for publishing. Only push manually if GitHub Actions is
  unavailable, and use the buildx command above.

### Build-context layout (why the folders look like this)

The template's `requirements.txt` (which includes flask) must sit at the
build-context ROOT; the function's own `requirements.txt` (if any) goes
inside `function/`. Reversing these produces containers that crash with
`No module named 'flask'`. If a function has no requirements, an EMPTY
`requirements.txt` must still exist at the root (the Dockerfile COPYs it).

Windows note: `faas-cli up` (the BUILD step) fails on Windows with
`unsupported protocol scheme "c"` (v0.18.18 bug). Use the docker commands
above instead. macOS/Linux users may use `faas-cli up`.


## 7. Daily workflow

- Start: Docker Desktop running, `minikube start ...` (step 3),
  `kubectl port-forward -n openfaas svc/gateway 8080:8080`
- End: Ctrl+C the port-forward, then `minikube stop`
  (cluster state persists between stops)
- Code changes to functions: edit handler, build + push (Section 6),
  `faas-cli deploy`
- All repo changes via pull requests to `main`.

## Troubleshooting (things I had to troubleshoot)

- `minikube` not recognised after install: PATH only reloads in NEW
  terminal windows.
- `minikube start` hangs: check Docker Desktop is actually running first.
- arkade `Error: env-var HOME, not set` (Windows cmd): run
  `set HOME=%USERPROFILE%` in that window first.
- arkade fails extracting helm on Windows: use the manual helm commands
  above instead.
- `faas-cli up` on Windows fails with `unsupported protocol scheme "c"`:
  known v0.18.18 bug; use the manual build steps in Section 6.
- Deploy fails with `the Community Edition license agreement only allows
  public images`: the image name must point at a PUBLIC Docker Hub repo.
- Function pods in `CrashLoopBackOff`: check
  `kubectl logs -n openfaas-fn <pod-name>`. `No module named 'flask'`
  means the template requirements.txt was not at the build-context root
  (see Section 6).
- Invoke times out right after a deploy: the image is still being pulled
  from Docker Hub; wait and retry. Check pod status with
  `kubectl get pods -n openfaas-fn`.
- Gateway unreachable after restarting the laptop: the port-forward does
  not survive shutdowns; re-run it (Section 5).
- Windows Smart App Control blocks a downloaded faas-cli exe: use a
  version that runs; the security setting to override it is permanent, so
  prefer the working binary.
- Windows line endings breaking container entrypoints: this repo enforces
  LF via `.gitattributes`; do not override it in your editor.



