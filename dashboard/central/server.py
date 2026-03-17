#!/usr/bin/env python3
"""
OGTLimited Central Dashboard Hub
Polls registered monitoring agents, aggregates metrics, serves the dashboard UI.

Agent registry: agents.json (same directory as this file)
Port: 8080 (configurable via SERVER_PORT env var)
"""

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

app = FastAPI(title="OGTLimited Central Dashboard", docs_url=None, redoc_url=None)

_DIR = Path(__file__).parent
AGENTS_FILE = _DIR / "agents.json"
SERVER_PORT = int(os.environ.get("SERVER_PORT", 8080))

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
# { agent_name: {"data": {...}, "fetched_at": float, "online": bool, "error": str|None} }
_cache: dict[str, dict] = {}

CACHE_TTL = 90  # seconds — data older than this is shown as stale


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
    """Poll all registered agents concurrently."""
    agents = _load_agents()
    if not agents:
        return
    async with httpx.AsyncClient() as client:
        await asyncio.gather(*[_poll_agent(a, client) for a in agents])


# ─── Background refresh task ─────────────────────────────────────────────────

async def _background_poller():
    while True:
        try:
            await poll_all_agents()
        except Exception:
            pass
        agents_cfg = _load_agents()
        interval = 30
        try:
            cfg = json.loads(AGENTS_FILE.read_text())
            interval = cfg.get("poll_interval_seconds", 30)
        except Exception:
            pass
        await asyncio.sleep(interval)


@app.on_event("startup")
async def startup():
    # Initial poll then keep polling in background
    asyncio.create_task(_background_poller())


# ─── API Endpoints ────────────────────────────────────────────────────────────

@app.get("/api/agents")
async def list_agents():
    """Return agent registry with online status (no metric data)."""
    agents = _load_agents()
    result = []
    for a in agents:
        name  = a["name"]
        entry = _cache.get(name, {})
        result.append({
            "name":          name,
            "label":         a.get("label", name),
            "type":          a.get("type", "generic"),
            "host":          a["host"],
            "port":          a.get("port", 9090),
            "online":        entry.get("online", False),
            "error":         entry.get("error"),
            "last_seen":     (
                datetime.fromtimestamp(entry["fetched_at"], tz=timezone.utc).isoformat()
                if entry.get("fetched_at") else None
            ),
            "stale":         _is_stale(name),
        })
    return JSONResponse({"agents": result, "collected_at": _ts_now()})


@app.get("/api/agents/{name}")
async def get_agent_metrics(name: str):
    """Return cached metrics for a single agent."""
    entry = _cache.get(name)
    if entry is None:
        return JSONResponse({"error": "agent not found or not yet polled"}, status_code=404)
    return JSONResponse({
        "name":      name,
        "online":    entry["online"],
        "error":     entry.get("error"),
        "stale":     _is_stale(name),
        "metrics":   entry.get("data", {}),
    })


@app.get("/api/metrics")
async def all_metrics():
    """Return all agents' cached metrics in one response (used by the frontend)."""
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
    """Trigger an immediate poll of all agents."""
    asyncio.create_task(poll_all_agents())
    return JSONResponse({"status": "refresh triggered"})


@app.get("/", response_class=HTMLResponse)
async def serve_index():
    index = _DIR / "index.html"
    if index.exists():
        return HTMLResponse(content=index.read_text())
    return HTMLResponse("<h1>index.html not found</h1>", status_code=404)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host="0.0.0.0", port=SERVER_PORT, reload=False)
