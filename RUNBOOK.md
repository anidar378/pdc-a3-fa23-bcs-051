# CSC334 PDC Assignment-3 ("Deadline Night") Runbook
**Student:** MUHAMMAD AAYAN DAR (`FA23-BCS-051`)

> **Prerequisites:** Place the unmodified starter files (`corpus.py`, `dashboard.html`, `make_access.sh`, `grader-access.yaml`, `selfcheck.py`) alongside `FA23-BCS-051.json` in this directory (`/Users/apple/pdc-a3-fa23-bcs-051`) before building the Docker image or running end-to-end checks.

---

## 1. Run Locally & Verify All 5 Examples in `FA23-BCS-051.json`

### A. Verify `checker.py` directly against all 5 examples
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python3 checker.py

python3 - <<'EOF'
import json
from corpus import make_reports
from checker import fingerprints, compare

with open("FA23-BCS-051.json") as f:
    cfg = json.load(f)

for ex in cfg["examples"]:
    seed, count = ex["seed"], ex["reports"]
    prints = [fingerprints(r) for r in make_reports(seed, count)]
    got = compare(prints, 0, len(prints))
    assert got == ex["result"], f"Failed seed={seed}: {got} != {ex['result']}"
    print(f"PASS seed={seed}, reports={count}: {got}")
EOF
```

### B. Test `coordinator.py` + `helper.py` locally
Open **Terminal 1** (coordinator):
```bash
source .venv/bin/activate
rm -f state.db
python3 coordinator.py
```

Open **Terminal 2** (2 local helpers):
```bash
source .venv/bin/activate
POD_NAME=local-h1 NODE_NAME=local python3 helper.py &
POD_NAME=local-h2 NODE_NAME=local python3 helper.py &
```

Open **Terminal 3** (submit and poll job):
```bash
curl -s http://localhost:8000/whoami
JOB_ID=$(curl -s -X POST http://localhost:8000/jobs \
  -H "Content-Type: application/json" \
  -d '{"seed": 1, "reports": 60}' | python3 -c "import sys,json; print(json.load(sys.stdin)['job_id'])")
echo "Job ID: $JOB_ID"
while true; do
  RESP=$(curl -s http://localhost:8000/jobs/$JOB_ID)
  echo "$RESP"
  echo "$RESP" | grep -q '"status": "done"' && break
  sleep 1
done
```

---

## 2. Build & Push Public Docker Image

Replace `<YOUR_DOCKERHUB_USER>` with your Docker Hub username (and also update `k8s.yaml` to match):

```bash
export DOCKERHUB_USER=<YOUR_DOCKERHUB_USER>
sed -i.bak "s|<YOUR_DOCKERHUB_USER>|${DOCKERHUB_USER}|g" k8s.yaml

docker login
docker build --platform linux/amd64 -t ${DOCKERHUB_USER}/pdc-a3-fa23-bcs-051:v1 .
docker push ${DOCKERHUB_USER}/pdc-a3-fa23-bcs-051:v1
```
*(Increment `:v1` -> `:v2`, `:v3`, ... on every code change and update `k8s.yaml` accordingly.)*

---

## 3. Set Up k3s on Two Ubuntu `t3.medium` EC2 Instances

Ensure your EC2 Security Group allows:
- Inbound TCP `22` (SSH)
- Inbound TCP `8000` (checker LoadBalancer/NodePort)
- Inbound TCP `6443` (k3s API server, between master/worker and your client)
- All intra-VPC traffic between the two instances (TCP `10250`, UDP `8472` VXLAN, etc.)

### On Master EC2 (`pdc-fa23-bcs-051-master`)
```bash
curl -sfL https://get.k3s.io | sh -s - server \
  --node-name pdc-fa23-bcs-051-master \
  --tls-san <MASTER_ELASTIC_IP>

sudo cat /var/lib/rancher/k3s/server/node-token
```

### On Worker EC2 (`pdc-fa23-bcs-051-worker`)
```bash
curl -sfL https://get.k3s.io | K3S_URL=https://<MASTER_PRIVATE_IP>:6443 \
  K3S_TOKEN=<NODE_TOKEN_FROM_MASTER> \
  sh -s - agent --node-name pdc-fa23-bcs-051-worker
```

### Verify nodes & deploy `k8s.yaml` (on Master)
```bash
sudo kubectl get nodes -o wide
# Expect: pdc-fa23-bcs-051-master and pdc-fa23-bcs-051-worker both Ready

sudo kubectl create namespace pdc --dry-run=client -o yaml | sudo kubectl apply -f -
sudo kubectl apply -f k8s.yaml
sudo kubectl get all -n pdc -o wide
```

---

## 4. Grader Access & Self-Check

On the master node (or wherever your kubeconfig points to the cluster):
```bash
bash make_access.sh <MASTER_ELASTIC_IP>
python3 selfcheck.py FA23-BCS-051.json access.txt
```

---

## 5. "Life Without Kubernetes" Plain `docker run` Experiment

Run everything manually with plain Docker containers on one host to contrast with Kubernetes:
```bash
docker network create pdc-net || true

# Start coordinator
docker run -d --name pdc-coord --network pdc-net -p 8000:8000 \
  -e DB_PATH=/data/state.db -v pdc-data:/data \
  ${DOCKERHUB_USER}/pdc-a3-fa23-bcs-051:v1 python -u coordinator.py

# Start 2 manual helpers
docker run -d --name pdc-h1 --network pdc-net --cpus="0.5" \
  -e COORDINATOR_URL=http://pdc-coord:8000 -e POD_NAME=docker-h1 -e NODE_NAME=docker-host \
  ${DOCKERHUB_USER}/pdc-a3-fa23-bcs-051:v1 python -u helper.py

docker run -d --name pdc-h2 --network pdc-net --cpus="0.5" \
  -e COORDINATOR_URL=http://pdc-coord:8000 -e POD_NAME=docker-h2 -e NODE_NAME=docker-host \
  ${DOCKERHUB_USER}/pdc-a3-fa23-bcs-051:v1 python -u helper.py

# Kill one helper mid-job to observe 20s reassignment vs no auto-restart:
# docker rm -f pdc-h1
# Cleanup afterwards:
docker rm -f pdc-coord pdc-h1 pdc-h2
docker network rm pdc-net
```

---

## 6. Personal Failure Diary Experiment (`:wrong` tag + Rollback)

1. Submit a large job (e.g., `seed=5, reports=3000`):
   ```bash
   JOB_ID=$(curl -s -X POST http://<MASTER_ELASTIC_IP>:8000/jobs \
     -H "Content-Type: application/json" \
     -d '{"seed": 5, "reports": 3000}' | python3 -c "import sys,json; print(json.load(sys.stdin)['job_id'])")
   echo "Started job: $JOB_ID"
   ```
2. While the job is running, break the `helper` Deployment with a nonexistent image tag `:wrong`:
   ```bash
   sudo kubectl set image deployment/helper helper=${DOCKERHUB_USER}/pdc-a3-fa23-bcs-051:wrong -n pdc
   ```
3. Observe what happens (`ImagePullBackOff` / `ErrImagePull` on new pods while existing rollout stalls, and any in-flight tasks from terminated pods are reassigned after 20s):
   ```bash
   sudo kubectl get pods -n pdc -o wide
   sudo kubectl describe deployment helper -n pdc
   curl -s http://<MASTER_ELASTIC_IP>:8000/jobs/$JOB_ID
   ```
4. Revert back to `:v1` using rollout undo and watch the remaining tasks finish:
   ```bash
   sudo kubectl rollout undo deployment/helper -n pdc
   sudo kubectl rollout status deployment/helper -n pdc
   curl -s http://<MASTER_ELASTIC_IP>:8000/jobs/$JOB_ID
   ```

---

## 7. Measure Speedup with 1, 2, and 4 Helpers

Use a consistent workload (e.g., `seed=4, reports=1500` or `seed=5, reports=3000`) and time from `POST /jobs` until `status == "done"`:

```bash
for REPLICAS in 1 2 4; do
  echo "=== Testing with $REPLICAS helper(s) ==="
  sudo kubectl scale deployment/helper --replicas=$REPLICAS -n pdc
  sudo kubectl rollout status deployment/helper -n pdc

  python3 - <<'EOF'
import json, time, requests

URL = "http://<MASTER_ELASTIC_IP>:8000"
t0 = time.perf_counter()
job_id = requests.post(f"{URL}/jobs", json={"seed": 4, "reports": 1500}).json()["job_id"]
while True:
    data = requests.get(f"{URL}/jobs/{job_id}").json()
    if data["status"] == "done":
        dt = time.perf_counter() - t0
        print(f"job={job_id} done in {dt:.2f}s | tasks={data['tasks_total']} | helpers={data['helpers']}")
        break
    time.sleep(0.5)
EOF
done

# Restore 4 replicas as required by k8s.yaml
sudo kubectl scale deployment/helper --replicas=4 -n pdc
```

---

## 8. Private GitHub Repo Setup (`pdc-a3-fa23-bcs-051`)

```bash
git init
git add checker.py coordinator.py helper.py requirements.txt Dockerfile k8s.yaml RUNBOOK.md FA23-BCS-051.json
git commit -m "CSC334 PDC Assignment 3 - FA23-BCS-051"
gh repo create pdc-a3-fa23-bcs-051 --private --source=. --remote=origin --push
# Then add qasimalik@gmail.com as collaborator in GitHub Settings -> Collaborators
```
