# CSC334 PDC Assignment-3 ("Deadline Night") — Project Report

**Student Name:** MUHAMMAD AAYAN DAR  
**Student ID:** `FA23-BCS-051`  
**Docker Hub Image:** `aayan123456/pdc-a3-fa23-bcs-051:v1` (Public)  
**GitHub Repository:** `pdc-a3-fa23-bcs-051`  
**Cluster Master Elastic IP:** `44.212.168.144`  

---

## 1. Architecture Overview

The system is a fault-tolerant, distributed plagiarism checker deployed on a 2-node `k3s` Kubernetes cluster (`v1.37.4+k3s1`) in namespace `pdc`:

- **Master Node (`pdc-fa23-bcs-051-master`):** AWS EC2 `c7i-flex.large` (2 vCPU, 4 GB RAM, Ubuntu 24.04.5 LTS), Elastic IP `44.212.168.144`, Private IP `172.31.13.246`. Runs the k3s control plane, the `coordinator` pod (pinned via `nodeSelector`), and 2 of the 4 `helper` pods.
- **Worker Node (`pdc-fa23-bcs-051-worker`):** AWS EC2 `c7i-flex.large` (2 vCPU, 4 GB RAM, Ubuntu 24.04.5 LTS), Private IP `172.31.7.255`. Runs the remaining 2 `helper` pods.
- **Coordinator (`coordinator.py`):** Flask server on port `8000` backed by SQLite (`/data/state.db`) on a `1Gi` `PersistentVolumeClaim` (`coordinator-data`), protected by a single `threading.Lock()`. Exposes `GET /`, `GET /whoami`, `POST /jobs`, `GET /jobs/<job_id>`, `POST /next`, and `POST /finish`.
- **Helpers (`helper.py`):** 4 stateless worker pods (`cpu` limit `500m` each) polling `http://checker:8000/next`, caching 3-gram fingerprints per `(seed, reports)`, running `checker.compare()`, and submitting results to `POST /finish`.

---

## 2. Plagiarism Rules & Verification (`FA23-BCS-051.json`)

Implemented in `checker.py`:
1. **`clean(text)`:** Lowercases text, extracts `[a-z0-9]+` tokens, and removes every token containing a digit (e.g., `5g`, `covid19`, `2026`).
2. **`fingerprints(text)`:** Returns a `set` of all consecutive 3-word tuples (3-grams).
3. **`score(a, b)`:** Computes `1000 * common // (len(a) + len(b) - common)` (returns `0` if denominator is `0`).
4. **`limit`:** Flags pairs with `score >= 500`.

All 5 verification examples in `FA23-BCS-051.json` were verified inside the `aayan123456/pdc-a3-fa23-bcs-051:v1` container with exact matches:

| Seed | Reports | Pairs Compared | Flagged | Top Pair `[i, j, score]` | Status |
|---:|---:|---:|---:|---|---|
| 1 | 60 | 1,770 | 1 | `[30, 39, 538]` | PASS |
| 2 | 300 | 44,850 | 3 | `[63, 65, 591]` | PASS |
| 3 | 600 | 179,700 | 3 | `[4, 6, 738]` | PASS |
| 4 | 1500 | 1,124,250 | 17 | `[638, 655, 710]` | PASS |
| 5 | 3000 | 4,498,500 | 34 | `[286, 2077, 844]` | PASS |

### Live Dashboard Screenshot (`seed=4, reports=1500`)
![Live Dashboard Screenshot](screenshots/01-dashboard-done.png)

---

## 3. Full `selfcheck.py` Results (8 / 8 Marks)

Running `python3 selfcheck.py FA23-BCS-051.json access.txt` against the live cluster achieved **8 of 8** automated marks:

| Section | Check | Result | Marks |
|---|---|---|---:|
| **CLUSTER** | `two nodes` | `pdc-fa23-bcs-051-master` & `pdc-fa23-bcs-051-worker` Ready (`k3s`) | 0.5 / 0.5 |
| **CLUSTER** | `objects` | `coordinator` with PVC on master, `helper` Deployment | 0.5 / 0.5 |
| **CLUSTER** | `probes and limits` | `readinessProbe`, `livenessProbe`, and `500m` CPU limit set | 0.5 / 0.5 |
| **CLUSTER** | `spread` | 4 helper pods spread across both nodes | 0.5 / 0.5 |
| **ANSWERS** | `small job` | 300 reports: answer is correct | 1.0 / 1.0 |
| **ANSWERS** | `big job` | 1500 reports in 3 s: answer is correct | 1.0 / 1.0 |
| **SPEED** | `speedup 2 helpers` | 38.7 s (1) -> 19.9 s (2) = **1.94x** (full marks >= 1.4x) | 1.0 / 1.0 |
| **SPEED** | `speedup 4 helpers` | 38.7 s (1) -> 12.8 s (4) = **3.01x** (full marks >= 2.2x) | 1.0 / 1.0 |
| **CRASHES** | `helpers die` | Killed 2 of 4 helper pods after 24 tasks; answer is correct | 0.5 / 0.5 |
| **CRASHES** | `coordinator dies` | Killed coordinator after 21 tasks; SQLite PVC recovered; answer is correct | 0.5 / 0.5 |
| **CRASHES** | `worker node lost` | Cordoned & evicted all pods on worker after 22 tasks; answer is correct | 1.0 / 1.0 |

![Full selfcheck.py Output](screenshots/02-selfcheck-8-of-8.png)

---

## 4. Speedup & Load Balancing Analysis

- **Balanced Task Splitting:** In `coordinator.py`, `split_balanced_tasks(reports)` divides `[0, reports - 1)` into 20–200 tasks by **pair count** (`N - 1 - i` pairs per row `i`) rather than equal row count, preventing early rows from creating straggler tasks.
- **Measured Speedup (`3000` reports = `4,498,500` pairs):**
  - **1 helper:** `38.7 s` (baseline `1.00x`)
  - **2 helpers:** `19.9 s` (**`1.94x`** speedup)
  - **4 helpers:** `12.8 s` (**`3.01x`** speedup)

---

## 5. Fault Tolerance & Personal Failure Diary

### Fault-Tolerance Mechanisms
- **20-Second Reassignment:** If a helper pod crashes or is evicted mid-task, `POST /next` reassigns any `running` task whose `assigned_at` timestamp is `>= 20` seconds old.
- **First Answer Counts:** `POST /finish` ignores late/duplicate submissions if `tasks.status == 'done'`.
- **Coordinator Crash Recovery:** State is persisted in SQLite at `/data/state.db` on PVC `coordinator-data`, so killing the `coordinator` pod preserves all completed tasks and job metadata.

### Personal Failure Diary Experiment (`:wrong` tag + Rollback)
During a `seed=5, reports=3000` job (`JOB_ID=58319132f9f8`), the `helper` Deployment image was updated to a nonexistent tag:
```bash
sudo kubectl set image deployment/helper helper=aayan123456/pdc-a3-fa23-bcs-051:wrong -n pdc
```
- **Observed Behavior:** Kubernetes created new ReplicaSet pods (`helper-6845bdfc7c-k4ctr` on master, `helper-6845bdfc7c-xdcd6` on worker) which entered `ErrImagePull` / `ImagePullBackOff`. Because the `RollingUpdate` strategy kept existing healthy `:v1` pods running while the new pods failed readiness, the remaining `:v1` helpers completed all 200 tasks (`4,498,500` pairs, `34` flagged) with zero data loss.
- **Recovery:** Running `sudo kubectl rollout undo deployment/helper -n pdc` immediately rolled the Deployment back to `aayan123456/pdc-a3-fa23-bcs-051:v1` and restored all 4 `Running` helper pods across both nodes.

![Cluster Nodes and Failure Diary](screenshots/03-cluster-and-failure-diary.png)
