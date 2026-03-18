#!/usr/bin/env python3
"""
OGTLimited Central Dashboard Hub
Polls registered monitoring agents, aggregates metrics, serves the dashboard UI.
Also hosts the project management board (SQLite-backed Kanban).

Agent registry: agents.json (same directory as this file)
Board database: board.db (SQLite, auto-created)
Port: 8080 (configurable via SERVER_PORT env var)
"""

import asyncio
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

app = FastAPI(title="OGTLimited Central Dashboard", docs_url=None, redoc_url=None)

_DIR = Path(__file__).parent
AGENTS_FILE = _DIR / "agents.json"
DB_PATH     = _DIR / "board.db"
SERVER_PORT = int(os.environ.get("SERVER_PORT", 8080))

# ─── SQLite setup ─────────────────────────────────────────────────────────────

def init_db() -> None:
    with get_db() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS projects (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            name        TEXT    NOT NULL,
            description TEXT    DEFAULT '',
            color       TEXT    DEFAULT '#00ff88',
            created_at  TEXT    NOT NULL
        );

        CREATE TABLE IF NOT EXISTS tasks (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            title       TEXT    NOT NULL,
            description TEXT    DEFAULT '',
            status      TEXT    NOT NULL DEFAULT 'backlog',
            priority    TEXT    NOT NULL DEFAULT 'medium',
            assigned_to TEXT    DEFAULT '',
            created_by  TEXT    DEFAULT '',
            created_at  TEXT    NOT NULL,
            updated_at  TEXT    NOT NULL
        );

        CREATE TABLE IF NOT EXISTS reports (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id     INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            agent       TEXT    NOT NULL,
            report_type TEXT    NOT NULL DEFAULT 'progress',
            title       TEXT    DEFAULT '',
            body        TEXT    DEFAULT '',
            created_at  TEXT    NOT NULL
        );
        """)


@contextmanager
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _row(row) -> dict:
    return dict(row) if row else {}


def _rows(rows) -> list[dict]:
    return [dict(r) for r in rows]


# ─── Agent registry ───────────────────────────────────────────────────────────

def _load_agents() -> list[dict]:
    if not AGENTS_FILE.exists():
        return []
    try:
        data = json.loads(AGENTS_FILE.read_text())
        return data.get("agents", [])
    except Exception:
        return []


def _ts_now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ─── Metric cache ─────────────────────────────────────────────────────────────
_cache: dict[str, dict] = {}
CACHE_TTL = 90


def _is_stale(name: str) -> bool:
    entry = _cache.get(name)
    if not entry:
        return True
    return (time.monotonic() - entry["fetched_at"]) > CACHE_TTL


# ─── Agent polling ────────────────────────────────────────────────────────────

async def _poll_agent(agent: dict, client: httpx.AsyncClient) -> None:
    name    = agent["name"]
    host    = agent["host"]
    port    = agent.get("port", 9090)
    token   = agent.get("token", "")
    timeout = agent.get("timeout_seconds", 8)

    url     = f"http://{host}:{port}/metrics"
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    try:
        resp = await client.get(url, headers=headers, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        _cache[name] = {
            "data":       data,
            "fetched_at": time.monotonic(),
            "online":     True,
            "error":      None,
        }
    except Exception as e:
        existing = _cache.get(name, {})
        _cache[name] = {
            "data":       existing.get("data", {}),
            "fetched_at": existing.get("fetched_at", 0),
            "online":     False,
            "error":      str(e),
        }


async def poll_all_agents() -> None:
    agents = _load_agents()
    if not agents:
        return
    async with httpx.AsyncClient() as client:
        await asyncio.gather(*[_poll_agent(a, client) for a in agents])


async def _background_poller():
    while True:
        try:
            await poll_all_agents()
        except Exception:
            pass
        interval = 30
        try:
            cfg = json.loads(AGENTS_FILE.read_text())
            interval = cfg.get("poll_interval_seconds", 30)
        except Exception:
            pass
        await asyncio.sleep(interval)


@app.on_event("startup")
async def startup():
    init_db()
    asyncio.create_task(_background_poller())


# ─── Fleet API ────────────────────────────────────────────────────────────────

@app.get("/api/agents")
async def list_agents():
    agents = _load_agents()
    result = []
    for a in agents:
        name  = a["name"]
        entry = _cache.get(name, {})
        result.append({
            "name":      name,
            "label":     a.get("label", name),
            "type":      a.get("type", "generic"),
            "host":      a["host"],
            "port":      a.get("port", 9090),
            "online":    entry.get("online", False),
            "error":     entry.get("error"),
            "last_seen": (
                datetime.fromtimestamp(entry["fetched_at"], tz=timezone.utc).isoformat()
                if entry.get("fetched_at") else None
            ),
            "stale":     _is_stale(name),
        })
    return JSONResponse({"agents": result, "collected_at": _ts_now()})


@app.get("/api/agents/{name}")
async def get_agent_metrics(name: str):
    entry = _cache.get(name)
    if entry is None:
        return JSONResponse({"error": "agent not found or not yet polled"}, status_code=404)
    return JSONResponse({
        "name":    name,
        "online":  entry["online"],
        "error":   entry.get("error"),
        "stale":   _is_stale(name),
        "metrics": entry.get("data", {}),
    })


@app.get("/api/metrics")
async def all_metrics():
    agents = _load_agents()
    result: dict[str, Any] = {}
    for a in agents:
        name  = a["name"]
        entry = _cache.get(name, {})
        result[name] = {
            "label":     a.get("label", name),
            "type":      a.get("type", "generic"),
            "online":    entry.get("online", False),
            "stale":     _is_stale(name),
            "error":     entry.get("error"),
            "last_seen": (
                datetime.fromtimestamp(entry["fetched_at"], tz=timezone.utc).isoformat()
                if entry.get("fetched_at") else None
            ),
            "metrics":   entry.get("data", {}),
        }
    return JSONResponse({"agents": result, "collected_at": _ts_now()})


@app.post("/api/refresh")
async def force_refresh():
    asyncio.create_task(poll_all_agents())
    return JSONResponse({"status": "refresh triggered"})


# ─── Board API — Projects ─────────────────────────────────────────────────────

class ProjectIn(BaseModel):
    name:        str
    description: str = ""
    color:       str = "#00ff88"


@app.get("/api/board/projects")
async def get_projects():
    with get_db() as db:
        rows = _rows(db.execute(
            "SELECT p.*, COUNT(t.id) AS task_count "
            "FROM projects p LEFT JOIN tasks t ON t.project_id = p.id "
            "GROUP BY p.id ORDER BY p.created_at DESC"
        ).fetchall())
    return JSONResponse(rows)


@app.post("/api/board/projects")
async def create_project(body: ProjectIn):
    with get_db() as db:
        cur = db.execute(
            "INSERT INTO projects (name, description, color, created_at) VALUES (?,?,?,?)",
            (body.name.strip(), body.description.strip(), body.color, _ts_now()),
        )
        row = _row(db.execute("SELECT * FROM projects WHERE id=?", (cur.lastrowid,)).fetchone())
    return JSONResponse(row, status_code=201)


@app.delete("/api/board/projects/{pid}")
async def delete_project(pid: int):
    with get_db() as db:
        db.execute("DELETE FROM projects WHERE id=?", (pid,))
    return JSONResponse({"deleted": pid})


# ─── Board API — Tasks ────────────────────────────────────────────────────────

VALID_STATUSES   = {"proposed", "backlog", "in_progress", "review", "done"}
VALID_PRIORITIES = {"low", "medium", "high", "critical"}


class TaskIn(BaseModel):
    title:       str
    description: str  = ""
    status:      str  = "backlog"
    priority:    str  = "medium"
    assigned_to: str  = ""
    created_by:  str  = "human"


class TaskUpdate(BaseModel):
    title:       Optional[str] = None
    description: Optional[str] = None
    status:      Optional[str] = None
    priority:    Optional[str] = None
    assigned_to: Optional[str] = None


def _task_with_report_count(db, task_id: int) -> dict:
    row = db.execute(
        "SELECT t.*, COUNT(r.id) AS report_count "
        "FROM tasks t LEFT JOIN reports r ON r.task_id = t.id "
        "WHERE t.id=? GROUP BY t.id",
        (task_id,),
    ).fetchone()
    return _row(row)


@app.get("/api/board/projects/{pid}/tasks")
async def get_tasks(pid: int):
    with get_db() as db:
        rows = _rows(db.execute(
            "SELECT t.*, COUNT(r.id) AS report_count "
            "FROM tasks t LEFT JOIN reports r ON r.task_id = t.id "
            "WHERE t.project_id=? GROUP BY t.id ORDER BY t.updated_at DESC",
            (pid,),
        ).fetchall())
    # Group by status
    grouped: dict[str, list] = {s: [] for s in ["proposed", "backlog", "in_progress", "review", "done"]}
    for row in rows:
        grouped.setdefault(row["status"], []).append(row)
    return JSONResponse(grouped)


@app.post("/api/board/projects/{pid}/tasks")
async def create_task(pid: int, body: TaskIn):
    # Validate project exists
    with get_db() as db:
        if not db.execute("SELECT id FROM projects WHERE id=?", (pid,)).fetchone():
            raise HTTPException(404, "project not found")
        status = body.status if body.status in VALID_STATUSES else "backlog"
        now = _ts_now()
        cur = db.execute(
            "INSERT INTO tasks (project_id, title, description, status, priority, "
            "assigned_to, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (pid, body.title.strip(), body.description.strip(), status,
             body.priority, body.assigned_to.strip(), body.created_by.strip(), now, now),
        )
        row = _task_with_report_count(db, cur.lastrowid)
    return JSONResponse(row, status_code=201)


@app.put("/api/board/tasks/{tid}")
async def update_task(tid: int, body: TaskUpdate):
    with get_db() as db:
        task = db.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        if not task:
            raise HTTPException(404, "task not found")
        task = dict(task)
        if body.title       is not None: task["title"]       = body.title.strip()
        if body.description is not None: task["description"] = body.description.strip()
        if body.status      is not None and body.status in VALID_STATUSES:
            task["status"] = body.status
        if body.priority    is not None and body.priority in VALID_PRIORITIES:
            task["priority"] = body.priority
        if body.assigned_to is not None: task["assigned_to"] = body.assigned_to.strip()
        task["updated_at"] = _ts_now()
        db.execute(
            "UPDATE tasks SET title=?, description=?, status=?, priority=?, "
            "assigned_to=?, updated_at=? WHERE id=?",
            (task["title"], task["description"], task["status"], task["priority"],
             task["assigned_to"], task["updated_at"], tid),
        )
        row = _task_with_report_count(db, tid)
    return JSONResponse(row)


@app.delete("/api/board/tasks/{tid}")
async def delete_task(tid: int):
    with get_db() as db:
        db.execute("DELETE FROM tasks WHERE id=?", (tid,))
    return JSONResponse({"deleted": tid})


@app.post("/api/board/tasks/{tid}/approve")
async def approve_task(tid: int):
    """Approve a PROPOSED task → moves to backlog. Approve a REVIEW task → moves to done."""
    with get_db() as db:
        task = db.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        if not task:
            raise HTTPException(404, "task not found")
        new_status = "backlog" if task["status"] == "proposed" else "done"
        now = _ts_now()
        db.execute("UPDATE tasks SET status=?, updated_at=? WHERE id=?", (new_status, now, tid))
        row = _task_with_report_count(db, tid)
    return JSONResponse(row)


# ─── Board API — Reports ──────────────────────────────────────────────────────

VALID_REPORT_TYPES = {"proposal", "progress", "completion", "comment"}


class ReportIn(BaseModel):
    agent:       str
    report_type: str  = "progress"
    title:       str  = ""
    body:        str  = ""


@app.get("/api/board/tasks/{tid}/reports")
async def get_reports(tid: int):
    with get_db() as db:
        rows = _rows(db.execute(
            "SELECT * FROM reports WHERE task_id=? ORDER BY created_at DESC",
            (tid,),
        ).fetchall())
    return JSONResponse(rows)


@app.post("/api/board/tasks/{tid}/reports")
async def post_report(tid: int, body: ReportIn):
    with get_db() as db:
        task = db.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        if not task:
            raise HTTPException(404, "task not found")
        now = _ts_now()
        rtype = body.report_type if body.report_type in VALID_REPORT_TYPES else "progress"
        cur = db.execute(
            "INSERT INTO reports (task_id, agent, report_type, title, body, created_at) "
            "VALUES (?,?,?,?,?,?)",
            (tid, body.agent.strip(), rtype, body.title.strip(), body.body.strip(), now),
        )
        # Auto-advance task status on completion report
        if rtype == "completion" and task["status"] not in ("review", "done"):
            db.execute("UPDATE tasks SET status='review', updated_at=? WHERE id=?", (now, tid))
        else:
            db.execute("UPDATE tasks SET updated_at=? WHERE id=?", (now, tid))
        report = _row(db.execute("SELECT * FROM reports WHERE id=?", (cur.lastrowid,)).fetchone())
        task_row = _task_with_report_count(db, tid)
    return JSONResponse({"report": report, "task": task_row}, status_code=201)


# ─── Bot shortcut API ─────────────────────────────────────────────────────────

class BotTaskIn(BaseModel):
    project_id:  int
    title:       str
    description: str  = ""
    priority:    str  = "medium"
    agent:       str  = ""
    proposed:    bool = True


@app.post("/api/bot/task")
async def bot_create_task(body: BotTaskIn):
    """Simplified endpoint for bots to propose or create tasks."""
    with get_db() as db:
        if not db.execute("SELECT id FROM projects WHERE id=?", (body.project_id,)).fetchone():
            raise HTTPException(404, "project not found")
        status = "proposed" if body.proposed else "backlog"
        now = _ts_now()
        cur = db.execute(
            "INSERT INTO tasks (project_id, title, description, status, priority, "
            "assigned_to, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (body.project_id, body.title.strip(), body.description.strip(), status,
             body.priority, body.agent.strip(), body.agent.strip() or "bot", now, now),
        )
        task_id = cur.lastrowid
        # Auto-create a proposal report
        if body.description:
            db.execute(
                "INSERT INTO reports (task_id, agent, report_type, title, body, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (task_id, body.agent or "bot", "proposal", "Task proposed", body.description, now),
            )
        row = _task_with_report_count(db, task_id)
    return JSONResponse(row, status_code=201)


# ─── Serve UI ─────────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def serve_index():
    index = _DIR / "index.html"
    if index.exists():
        return HTMLResponse(content=index.read_text())
    return HTMLResponse("<h1>index.html not found</h1>", status_code=404)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host="0.0.0.0", port=SERVER_PORT, reload=False)
