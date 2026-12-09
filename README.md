# Frontier Scaler Cluster (CS411 Project 3)
I tried to have nice charts in several places but they wont work right in github.

Environment: macOS, Docker Desktop, kind cluster `frontier-studio` (context `kind-frontier-studio`), namespace `frontier-studio`, Python venv in `.venv`.

## Architecture

- **Gateway** (`gateway/`): receives `/work`, applies a per client IP token bucket (burst 40, refill 20/s), and forwards accepted requests to `http://worker-service/work`. Rejected requests get HTTP 429 before reaching a worker.
- **Worker** (`worker/`): does a deliberately CPU bound calculation on `/work` so the HPA has real CPU to react to. `/healthz` serves the probes.
- **HPA** (`worker-hpa`): scales `worker-deployment` from 1 to 4 replicas on average CPU utilization relative to the 100m request.
- **`recover/`** (Milestone 1): the 3 replica API used for the first recovery test. It runs in the same namespace but is independent of the gateway and worker.
- **`images/`** (Lab 12): the image thumbnail function. It runs on its own with Functions Framework on port 8082. I did not connect it to the gateway

## Reproduce from a fresh cluster

These work on mac but probably wont work on windows since I had to translate all of the powershell commands to use in the mac terminal.

```bash
# 0. Python environment
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python tools/preflight.py                     

# 1. Cluster and namespace
kind create cluster --name frontier-studio --config kind.yaml
kubectl config use-context kind-frontier-studio
kubectl apply -f namespace.yaml

# 2. Milestone 1 API
docker build -t frontier-recover:studio recover
kind load docker-image frontier-recover:studio --name frontier-studio
kubectl -n frontier-studio apply -f recover/deployment.yaml -f recover/service.yaml

# 3. Build and load the gateway and worker
docker build -t frontier-gateway:studio gateway
docker build -t frontier-worker:studio worker
kind load docker-image frontier-gateway:studio --name frontier-studio
kind load docker-image frontier-worker:studio --name frontier-studio

# 4. Check and apply the manifests, wait for rollouts, test
python tools/check_manifests.py cluster       
kubectl -n frontier-studio apply -f k8s/
kubectl -n frontier-studio rollout status deploy/gateway-deployment --timeout=120s
kubectl -n frontier-studio rollout status deploy/worker-deployment --timeout=120s
curl -i http://localhost:18081/work            

# 5. Metrics
python tools/setup_metrics.py
kubectl -n frontier-studio top pods
kubectl -n frontier-studio get hpa
```

**Metrics-server certificate exception:** `tools/setup_metrics.py` installs metrics server v0.9.1 with `--kubelet-insecure-tls`, because kind's kubelets use self signed certificates. This skips TLS verification between metrics server and the kubelet.

### Load, scaling, rate-limit and recovery commands

Terminal A: HPA and Deployment every 15 s (time, CPU, desired, Ready):
```bash
while true; do date "+%H:%M:%S"; kubectl -n frontier-studio get hpa worker-hpa --no-headers; kubectl -n frontier-studio get deployment worker-deployment --no-headers; echo; sleep 15; done 
```

Terminal B: bounded load test:
```bash
date "+%H:%M:%S load start" 
python tools/load.py http://localhost:18081/work --seconds 120 --clients 4 --interval 0.2 
date "+%H:%M:%S load end" 
```

Rate limit burst, then a normal request:
```bash
python tools/load.py http://localhost:18081/work --seconds 10 --clients 20 --interval 0
curl -i http://localhost:18081/work
```

Worker replacement under load. Watch with UIDs in one terminal, load in a second, delete in a third:
```bash
kubectl -n frontier-studio get pods -l app=worker -w -o 'custom-columns=NAME:.metadata.name,UID:.metadata.uid,READY:.status.containerStatuses[0].ready,PHASE:.status.phase'
python tools/load.py http://localhost:18081/work --seconds 90 --clients 2 --interval 0.4
WORKER=$(kubectl -n frontier-studio get pods -l app=worker -o jsonpath='{.items[0].metadata.name}')
kubectl -n frontier-studio get pod $WORKER -o jsonpath='{.metadata.uid}'
kubectl -n frontier-studio delete pod $WORKER
curl -i http://localhost:18081/work
```

## Settings and why I chose them

**Probes.** I kept the supplied probe settings for the gateway and worker, because my runs showed they fit:
- **Readiness** checks `/healthz` 3 s after startup, then every 5 s. A Pod only gets traffic once it passes. The Go programs start almost immediately: new workers were Ready 5 to 6 s after being created (14:03:10 - 14:03:15 and 14:08:18 - 14:08:24).
- **Liveness** checks `/healthz` 5 s after startup, then every 10 s, and restarts the container only after 3 failures in a row. No worker was restarted during load.

**Requests and limits** (supplied values, kept):

| | CPU request | CPU limit | Memory request | Memory limit |
| worker        | 100m      | 500m  | 64Mi  | 128Mi |
| gateway       | 50m       | 200m  | 32Mi  | 64Mi |

The HPA percentage is measured against the CPU **request**: a worker using 263m on a 100m request shows as 263%. The 500m limit caps how much CPU one worker can take. The gateway only forwards requests, so it needs less (it used 1m CPU at baseline).

**HPA: min 1, max 4, target 50% CPU.**
- **Min 1:** an idle worker used 1% of its request, so one is enough with no load.
- **50% target:** my baseline (1%) is far below it and load (263%) is far above it, so the HPA scales on real load and stays still at idle.
- **Max 4:** 4 × 500m = at most 2 CPUs for workers, which fits on my laptop. CPU stayed at 59–91% even with 4 workers, so the cap was the limit. All 2132 requests still succeeded.

**Rate limiter** (supplied values, kept): each gateway Pod gives each client IP a burst of 40 requests, refilling at 20 per second. The 2 gateways don't share buckets. Clients behind a proxy or NAT can share one bucket. 

## Results

Scaling runs are from **Dec 1, 2026**; recovery and rate limit runs are from **Dec 9, 2026**

### Baseline (Dec 1, 09:43:59), `evidence/project3/baseline.txt`
Workers, gateways and API Pods all at 1m CPU; worker 5Mi memory. HPA `cpu: 1%/50%`, 1 replica.

### Load and autoscaling (Dec 1), `load-run1.txt`, `hpa-watch.txt`
Load: 120 s, 4 clients, 0.2 s interval, 09:53:49–09:56:01.
**2132 accepted, 0 limited, 0 failed, about 17.8 requests/s.**

| Time | HPA CPU / target | Desired | Ready | Note |

| 09:53:35 | 1% / 50% | 1 | 1/1 | before load |
| 09:54:36 | 36% / 50% | 1 | 1/1 | load rising |
| 09:54:51 | 263% / 50% | 4 | 4/4 | scaled to the max |
| 09:55:36 | 87% / 50% | 4 | 4/4 | load spread over 4 workers |
| 09:56:37 | 59% / 50% | 4 | 4/4 | last reading above target |
| 09:57:07 | 1% / 50% | 4 | 4/4 | idle, held by stabilization window |
| 10:01:40 | 1% / 50% | 2 | 2/2 | scale-down starts |
| 10:01:55 | 1% / 50% | 1 | 1/1 | back to baseline |

Scale-down came about 5 minutes after the last reading above target, which matches the HPA's default 5-minute scale down stabilization window. In this 15 s sample, desired and Ready always matched.

### Rate limiting (Dec 9, 14:21:37), `ratelimit.txt`
10 s, 20 clients, no interval: **239 accepted, 0 limited, 0 failed (about 24 requests/s)**, then `curl` returned **HTTP 200** at 14:21:47.

No 429s happened because `load.py` waits for each response before sending again, so throughput was capped by worker CPU (~24 requests/s). Split across 2 gateways, that's about 12 requests/s per gateway bucket, under the 20/s refill. In this setup, worker capacity is reached before the admission limit.



### Worker replacement under load (Dec 9), `recovery-*.txt`
`recovery-before.txt` (captured just before 14:01:48): 2 gateways, 3 API Pods and 1 worker, all Ready; HPA 1%/50%.

Control run with no deletion (`recovery-load.txt`): 90 s, 2 clients, 0.4 s interval, ending 14:04:16: **422 accepted, 0 limited, 0 failed**. During this run the HPA added a second worker: `fj6cn` was created at 14:03:10 and Ready at 14:03:15 (desired 2, Ready 1 for about 5 s).

Replacement run (`recovery-load2.txt`, `recovery-delete.txt`, `recovery-watch.txt`, `recovery-after.txt`), load 14:08:00–14:09:30:

| Time | Event |

| 14:08:18 | deleted `worker-deployment-7bdf77cd49-fj6cn`, UID `17a42912-71b9-4dfd-a241-6992932675e0` (Ready workers 2 → 1) |
| 14:08:18 | replacement `worker-deployment-7bdf77cd49-pm6vx` created, UID `c7d4917d-09bb-48c7-a2f6-66e16d631b83` |
| 14:08:24 | replacement Ready (back to 2 Ready, about 6 s) |
| 14:09:30 | load finished: **422 accepted, 0 limited, 0 failed** |
| 14:09:47 | `curl /work`: **HTTP 200**; workers `pm6vx` and `wdjhv` (UID `9ce9bc17-…`) both Ready |

No requests failed because the second worker (`wdjhv`) kept serving, and the Service only routes to Ready Pods. Both runs got the same 422 accepted requests, with and without the deletion.

The deleted Pod showed phase `Failed` while terminating because of Kubernetes.

## Cloud Phase Gate


- **Deployment run:** I built `frontier-gateway:studio` and `frontier-worker:studio`, loaded them into `kind-frontier-studio`, applied `k8s/`, waited for both rollouts, and got HTTP 200 with a JSON result from `/work` 

- **Load or failure observation:** During 90 s of load, I deleted worker `fj6cn` (UID 17a42912…) at 14:08:18. Its replacement `pm6vx` (UID c7d4917d…) was Ready at 14:08:24. The load test recorded 422 accepted and 0 failed, because the other worker kept serving while the new one started.
- **Health signal:** the readiness probe on `/healthz`. The new worker's READY went from `false` to `true` 6 s after creation, and only then did the Service send it traffic.
- **Configuration choice:** I set the HPA target to 50% CPU because my idle baseline was 1% and sustained load reached 263%. With that target, the HPA scaled up within about a minute of load starting and returned to 1 worker about 6 minutes after load ended, without changing replicas at idle.

## Evidence

| Assignment | Evidence |

| Milestone 1 | `evidence/recovery-first.json`, `requests-first.csv`, `evidence/recovery-second.json`, `requests-second.csv`, `evidence/recovery.json`, `requests.csv`

| Lab 12 | `images/logic-test-output.txt`, `images/local-function.json`, `images/dimensions.txt`, `evidence/sample.png.png` 
| Project 3 baseline | `evidence/project3/baseline.txt` 
| Project 3 load and scaling | `evidence/project3/load-run1.txt`, `evidence/project3/hpa-watch.txt` 
| Project 3 rate limit | `evidence/project3/ratelimit.txt` 
| Project 3 recovery | `evidence/project3/recovery-before.txt`, `recovery-watch.txt`, `recovery-delete.txt`, `recovery-load.txt`, `recovery-load2.txt`, `recovery-after.txt` 

| Final verification | `evidence/project3/final-verification.txt` from the submitted commit 







From before project 3
## Image function

Commands for mac

```bash
python -m pip install -r requirements.txt
python images/test_handler.py
# Terminal A
python -m functions_framework --source images/main.py --target scale_http --host 127.0.0.1 --port 8082
# Terminal B
python images/make_sample.py
python images/upload.py images/sample.png --key uploads/sample.png
python images/verify_local.py
```

Results:
- Logic tests: 7 passed, IMAGE_LOGIC_OK
- Upload response: SCALE_OK, output key thumbnails/uploads/sample.png.png
- Dimensions: input 500×400 → output 128×102 PNG
- `verify_local.py`: all PASSED
- Environment: macOS, Python 3.14.10















# Frontier Scaler Cluster

We’ll build this project over the remaining weeks: run an API in Kubernetes, process image uploads, then add a gateway and workers that scale under load. Keep everything in one repository.

The project is our final assessment. There is no final exam or showcase.

## Getting started

Extract this ZIP and open `FrontierStudio` in VS Code. You should see `kind.yaml`, `recover/` and `requirements.txt` in the top-level folder. Use your own Git repository. If you already started, keep your work.

You need Git, Docker Desktop (Linux containers), kind, kubectl and Python 3.12. Start Docker Desktop, then run these commands in PowerShell from the project folder:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe tools/preflight.py
.\.venv\Scripts\Activate.ps1
```

Wait for `HOST_PREFLIGHT_OK`. If activation is blocked, use `.\.venv\Scripts\python.exe` instead of `python` in later commands. Go builds inside Docker. Installation help is in `docs/CS411 Student Setup Checklist.pdf`.

## Today

Follow the slides in order. We’ll pause together after setup, the container test, the cluster deployment and the saved commit.

1. Build and run the API in `recover/`. Check for `APP_READY`.
2. Deploy three Ready Pods in `frontier-studio` and test the Service.
3. Run `python tools/recovery.py --inject`. Read the JSON and CSV in `evidence/`. Copy them before another run overwrites them.
4. Add your working commands and results to this README, then commit your manifests and evidence. The evidence folder is ignored, so use `git add -f` for the required JSON/CSV. Keep credentials, kubeconfig and `.venv` out of Git.

The Milestone 1 handout in `docs/` lists the full submission. Keep failed results so you can explain what you fixed.

## What comes next

- **Nov 18:** Milestone 1 due .
- **Nov 17–19:** Add the image handler in `images/`. Lab 12 is due Nov 25.
- **Nov 24:** Add the gateway, workers and autoscaling. No class Nov 26.
- **Dec 2, 11:59 PM Central:** Project 3 and the individual Cloud Phase Gate are due.
- **Dec 3–4:** Test and refine the project. Fresh verification is due Dec 4 at 11:59 PM Central.

Keep `recover/` when you add the next part. See `docs/Project_3_Scaler_Cluster.pdf` for project requirements and grading.



## Image function

Commands for mac

```bash
python -m pip install -r requirements.txt
python images/test_handler.py
# Terminal A
python -m functions_framework --source images/main.py --target scale_http --host 127.0.0.1 --port 8082
# Terminal B
python images/make_sample.py
python images/upload.py images/sample.png --key uploads/sample.png
python images/verify_local.py
```

Results:
- Logic tests: 7 passed, IMAGE_LOGIC_OK
- Upload response: SCALE_OK, output key thumbnails/uploads/sample.png.png
- Dimensions: input 500×400 → output 128×102 PNG
- `verify_local.py`: all PASSED
- Environment: macOS, Python 3.14.10
