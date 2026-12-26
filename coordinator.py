"""Fault-tolerant Flask coordinator backed by SQLite for FA23-BCS-051."""

import json
import os
import sqlite3
import threading
import time
import uuid

from flask import Flask, jsonify, request, send_from_directory

STUDENT_ID = "FA23-BCS-051"
REASSIGN_TIMEOUT_SEC = 20.0
TOP_K = 5
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DB_PATH", "./state.db")

app = Flask(__name__)
db_lock = threading.Lock()


def get_conn() -> sqlite3.Connection:
    """Open a SQLite connection with row access by column name."""
    db_dir = os.path.dirname(os.path.abspath(DB_PATH))
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Initialize SQLite schema if it does not exist."""
    with db_lock:
        with get_conn() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    seed INTEGER NOT NULL,
                    reports INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    tasks_total INTEGER NOT NULL,
                    tasks_done INTEGER NOT NULL DEFAULT 0,
                    compared INTEGER NOT NULL DEFAULT 0,
                    flagged INTEGER NOT NULL DEFAULT 0,
                    top_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    first_idx INTEGER NOT NULL,
                    last_idx INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    assigned_at REAL,
                    pod_name TEXT,
                    node_name TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS helper_stats (
                    job_id TEXT NOT NULL,
                    pod_name TEXT NOT NULL,
                    node_name TEXT NOT NULL,
                    tasks INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (job_id, pod_name)
                )
                """
            )
            conn.commit()


def split_balanced_tasks(reports: int) -> list[tuple[int, int]]:
    """Split [0, reports - 1) into 20..200 tasks with roughly equal pair counts."""
    if reports <= 1:
        return [(0, 0)]

    max_rows = reports - 1
    if max_rows < 20:
        num_tasks = max_rows
    else:
        num_tasks = min(200, max(20, reports // 15))

    total_pairs = reports * (reports - 1) // 2
    target_pairs = total_pairs / num_tasks

    tasks: list[tuple[int, int]] = []
    first = 0
    acc_pairs = 0

    for i in range(max_rows):
        acc_pairs += max_rows - i
        remaining_rows = max_rows - (i + 1)
        remaining_tasks = num_tasks - len(tasks) - 1

        if remaining_tasks == 0:
            tasks.append((first, max_rows))
            break

        if acc_pairs >= target_pairs or remaining_rows <= remaining_tasks:
            tasks.append((first, i + 1))
            first = i + 1
            acc_pairs = 0

    return tasks


def merge_top(existing: list[list[int]], incoming: list[list[int]]) -> list[list[int]]:
    """Merge two top-pair lists and keep the highest TOP_K [i, j, score] entries."""
    seen: dict[tuple[int, int], int] = {}
    for pair in existing + incoming:
        i, j, s = int(pair[0]), int(pair[1]), int(pair[2])
        key = (i, j)
        if key not in seen or s > seen[key]:
            seen[key] = s
    merged = [[i, j, s] for (i, j), s in seen.items()]
    merged.sort(key=lambda item: (-item[2], item[0], item[1]))
    return merged[:TOP_K]


init_db()


@app.get("/")
def index():
    """Serve the assignment dashboard."""
    return send_from_directory(BASE_DIR, "dashboard.html")


@app.get("/whoami")
def whoami():
    """Return student identity for verification and k8s health probes."""
    return jsonify({"student_id": STUDENT_ID})


@app.post("/jobs")
def create_job():
    """Create a new plagiarism check job and split it into balanced SQLite tasks."""
    data = request.get_json(silent=True) or {}
    if "seed" not in data or "reports" not in data:
        return jsonify({"error": "seed and reports are required"}), 400

    seed = int(data["seed"])
    reports = int(data["reports"])
    if reports < 2:
        return jsonify({"error": "reports must be >= 2"}), 400

    job_id = uuid.uuid4().hex[:12]
    ranges = split_balanced_tasks(reports)
    now = time.time()

    with db_lock:
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO jobs (job_id, seed, reports, status, tasks_total, created_at)
                VALUES (?, ?, ?, 'running', ?, ?)
                """,
                (job_id, seed, reports, len(ranges), now),
            )
            conn.executemany(
                """
                INSERT INTO tasks (job_id, first_idx, last_idx, status)
                VALUES (?, ?, ?, 'pending')
                """,
                [(job_id, first, last) for first, last in ranges],
            )
            conn.commit()

    return jsonify({"job_id": job_id})


@app.get("/jobs/<job_id>")
def get_job(job_id: str):
    """Return current job progress, per-helper stats, and final result when done."""
    with db_lock:
        with get_conn() as conn:
            job = conn.execute(
                "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if job is None:
                return jsonify({"error": "job not found"}), 404

            helper_rows = conn.execute(
                "SELECT pod_name, node_name, tasks FROM helper_stats WHERE job_id = ?",
                (job_id,),
            ).fetchall()

    helpers = {
        row["pod_name"]: {"node": row["node_name"], "tasks": row["tasks"]}
        for row in helper_rows
    }

    result = None
    if job["status"] == "done":
        result = {
            "compared": job["compared"],
            "flagged": job["flagged"],
            "top": json.loads(job["top_json"]),
        }

    return jsonify(
        {
            "status": job["status"],
            "tasks_done": job["tasks_done"],
            "tasks_total": job["tasks_total"],
            "helpers": helpers,
            "result": result,
        }
    )


@app.post("/next")
def next_task():
    """Assign an unassigned task or reassign one stuck in-progress for >= 20s."""
    now = time.time()
    cutoff = now - REASSIGN_TIMEOUT_SEC

    with db_lock:
        with get_conn() as conn:
            row = conn.execute(
                """
                SELECT t.task_id, t.job_id, t.first_idx, t.last_idx, j.seed, j.reports
                FROM tasks t
                JOIN jobs j ON j.job_id = t.job_id
                WHERE t.status = 'pending'
                   OR (t.status = 'running' AND t.assigned_at <= ?)
                ORDER BY CASE WHEN t.status = 'pending' THEN 0 ELSE 1 END, t.task_id ASC
                LIMIT 1
                """,
                (cutoff,),
            ).fetchone()

            if row is None:
                return jsonify({})

            conn.execute(
                """
                UPDATE tasks
                SET status = 'running', assigned_at = ?
                WHERE task_id = ?
                """,
                (now, row["task_id"]),
            )
            conn.commit()

            return jsonify(
                {
                    "task_id": row["task_id"],
                    "job_id": row["job_id"],
                    "seed": row["seed"],
                    "reports": row["reports"],
                    "first": row["first_idx"],
                    "last": row["last_idx"],
                }
            )


@app.post("/finish")
def finish_task():
    """Record a task result; only the first answer for a task_id is accepted."""
    data = request.get_json(silent=True) or {}
    task_id = data.get("task_id")
    job_id = data.get("job_id")
    compared = int(data.get("compared", 0))
    flagged = int(data.get("flagged", 0))
    top = data.get("top", [])
    pod_name = str(data.get("pod_name") or "unknown")
    node_name = str(data.get("node_name") or "unknown")

    if task_id is None or job_id is None:
        return jsonify({"error": "task_id and job_id are required"}), 400

    with db_lock:
        with get_conn() as conn:
            task = conn.execute(
                "SELECT status FROM tasks WHERE task_id = ? AND job_id = ?",
                (task_id, job_id),
            ).fetchone()
            if task is None:
                return jsonify({"error": "task not found"}), 404

            # First answer counts: ignore duplicate/late submissions.
            if task["status"] == "done":
                return jsonify({"ok": True, "ignored": True})

            conn.execute(
                """
                UPDATE tasks
                SET status = 'done', pod_name = ?, node_name = ?
                WHERE task_id = ?
                """,
                (pod_name, node_name, task_id),
            )

            conn.execute(
                """
                INSERT INTO helper_stats (job_id, pod_name, node_name, tasks)
                VALUES (?, ?, ?, 1)
                ON CONFLICT(job_id, pod_name) DO UPDATE SET
                    node_name = excluded.node_name,
                    tasks = helper_stats.tasks + 1
                """,
                (job_id, pod_name, node_name),
            )

            job = conn.execute(
                """
                SELECT tasks_done, tasks_total, compared, flagged, top_json
                FROM jobs WHERE job_id = ?
                """,
                (job_id,),
            ).fetchone()

            new_done = job["tasks_done"] + 1
            new_compared = job["compared"] + compared
            new_flagged = job["flagged"] + flagged
            new_top = merge_top(json.loads(job["top_json"]), top)
            new_status = "done" if new_done >= job["tasks_total"] else "running"

            conn.execute(
                """
                UPDATE jobs
                SET tasks_done = ?, compared = ?, flagged = ?, top_json = ?, status = ?
                WHERE job_id = ?
                """,
                (
                    new_done,
                    new_compared,
                    new_flagged,
                    json.dumps(new_top),
                    new_status,
                    job_id,
                ),
            )
            conn.commit()

    return jsonify({"ok": True})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, threaded=True)
