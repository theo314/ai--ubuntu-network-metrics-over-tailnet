#!/usr/bin/env python3
"""
OGTLimited System Health Dashboard — Backend
FastAPI server collecting metrics from all monitored services.
"""

import asyncio
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

app = FastAPI(title="OGTLimited Health Dashboard", docs_url=None, redoc_url=None)

# ─── Paths ───────────────────────────────────────────────────────────────────
OPENCLAW_CONFIG = Path.home() / ".openclaw" / "openclaw.json"
OPENCLAW_WORKSPACE = Path.home() / ".openclaw" / "workspace"
SKILLS_DIR = OPENCLAW_WORKSPACE / "skills"
CLAUDE_DIR = Path.home() / ".claude"
AGENT_DIR = Path.home() / "agent"
GATEWAY_URL = "http://localhost:18789"

# ─── Helpers ─────────────────────────────────────────────────────────────────

def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except Exception:
        return {}


def _run(cmd: str, timeout: int = 5) -> tuple[int, str, str]:
    try:
        r = subprocess.run(
            cmd, shell=True, capture_output=True, text=True, timeout=timeout
        )
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except subprocess.TimeoutExpired:
        return -1, "", "timeout"
    except Exception as e:
        return -1, "", str(e)


def _ts_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _age_seconds(iso_ts: str) -> Optional[float]:
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds()
    except Exception:
        return None


def _get_openclaw_token() -> Optional[str]:
    cfg = _read_json(OPENCLAW_CONFIG)
    try:
        return cfg["gateway"]["auth"]["token"]
    except (KeyError, TypeError):
        return None


# ─── Data collectors ─────────────────────────────────────────────────────────

def collect_service_health() -> dict:
    """OpenClaw gateway systemctl + /health endpoint status."""
    rc, out, _ = _run("systemctl is-active openclaw-gateway.service")
    systemd_active = out == "active"

    rc2, out2, _ = _run(
        "systemctl show openclaw-gateway.service "
        "--property=ActiveEnterTimestamp,ExecMainStartTimestamp,NRestarts"
    )
    props: dict[str, str] = {}
    for line in out2.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            props[k] = v

    last_restart = props.get("ActiveEnterTimestamp", "")
    nrestarts = props.get("NRestarts", "0")

    # HTTP health probe
    gateway_http_ok = False
    gateway_status_body: dict = {}
    token = _get_openclaw_token()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        import urllib.request
        req = urllib.request.Request(
            f"{GATEWAY_URL}/health",
            headers=headers,
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            gateway_http_ok = resp.status == 200
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                gateway_status_body = json.loads(raw)
            except Exception:
                gateway_status_body = {"raw": raw[:200]}
    except Exception as e:
        gateway_status_body = {"error": str(e)}

    return {
        "systemd_active": systemd_active,
        "last_restart": last_restart,
        "restart_count": nrestarts,
        "http_ok": gateway_http_ok,
        "http_body": gateway_status_body,
    }


def collect_tailscale() -> dict:
    """Tailscale connectivity and peer info."""
    rc, ip, _ = _run("tailscale ip -4")
    tailscale_ip = ip if rc == 0 else None

    rc2, status_out, _ = _run("tailscale status --json", timeout=8)
    peers = []
    connected = False
    self_hostname = ""
    if rc2 == 0 and status_out:
        try:
            ts_data = json.loads(status_out)
            connected = ts_data.get("BackendState") == "Running"
            self_hostname = ts_data.get("Self", {}).get("HostName", "")
            peer_map = ts_data.get("Peer", {})
            for _, peer in peer_map.items():
                peers.append({
                    "hostname": peer.get("HostName", ""),
                    "online": peer.get("Online", False),
                    "ip": peer.get("TailscaleIPs", [None])[0],
                })
        except Exception:
            pass

    return {
        "connected": connected,
        "tailscale_ip": tailscale_ip,
        "self_hostname": self_hostname,
        "peers": peers,
        "peer_count": len(peers),
    }


def collect_claude_code() -> dict:
    """Last Claude Code session from ~/.claude/ directory."""
    session_files = list(CLAUDE_DIR.glob("**/*.jsonl")) if CLAUDE_DIR.exists() else []
    # Also check for projects subdirectory
    projects_dir = CLAUDE_DIR / "projects"
    if projects_dir.exists():
        session_files += list(projects_dir.glob("**/*.jsonl"))

    latest_ts: Optional[float] = None
    latest_file: Optional[Path] = None
    latest_session_id = ""
    last_prompt = ""
    last_cwd = ""

    for sf in session_files:
        try:
            mtime = sf.stat().st_mtime
            if latest_ts is None or mtime > latest_ts:
                latest_ts = mtime
                latest_file = sf
        except Exception:
            pass

    if latest_file:
        latest_session_id = latest_file.stem
        try:
            lines = latest_file.read_text(errors="replace").strip().splitlines()
            for line in reversed(lines):
                try:
                    entry = json.loads(line)
                    if entry.get("type") == "user" and isinstance(
                        entry.get("message"), dict
                    ):
                        content = entry["message"].get("content", "")
                        if isinstance(content, list):
                            for block in content:
                                if isinstance(block, dict) and block.get("type") == "text":
                                    last_prompt = block.get("text", "")[:200]
                                    break
                        elif isinstance(content, str):
                            last_prompt = content[:200]
                        if last_prompt:
                            break
                    # Try to get cwd from tool results
                    if not last_cwd:
                        cwd_candidate = entry.get("cwd", "") or entry.get("workingDirectory", "")
                        if cwd_candidate:
                            last_cwd = cwd_candidate
                except Exception:
                    pass
        except Exception:
            pass

    # Is Claude Code currently running?
    rc, ps_out, _ = _run("pgrep -fa 'claude' | grep -v grep | head -5")
    currently_running = rc == 0 and bool(ps_out)

    last_ts = (
        datetime.fromtimestamp(latest_ts, tz=timezone.utc).isoformat()
        if latest_ts
        else None
    )

    return {
        "last_session_id": latest_session_id,
        "last_run_timestamp": last_ts,
        "last_prompt": last_prompt,
        "last_cwd": last_cwd or str(AGENT_DIR),
        "currently_running": currently_running,
        "session_count": len(set(session_files)),
    }


def collect_openclaw_session() -> dict:
    """OpenClaw session state from gateway API + session files."""
    token = _get_openclaw_token()
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    session_data: dict = {}
    try:
        import urllib.request
        req = urllib.request.Request(f"{GATEWAY_URL}/", headers=headers)
        with urllib.request.urlopen(req, timeout=3) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                session_data = json.loads(raw)
            except Exception:
                session_data = {"raw": raw[:300]}
    except Exception as e:
        session_data = {"error": str(e)}

    # Parse session files for additional context
    session_dir = OPENCLAW_WORKSPACE / "sessions"
    last_message_ts = None
    active_session_id = session_data.get("session_id", "")
    model = session_data.get("model", "gpt-5.2")
    context_pct = session_data.get("context_pct", None)
    compaction_count = session_data.get("compaction_count", 0)
    queue_depth = session_data.get("queue_depth", 0)
    bot_online = session_data.get("bot_online", False)

    if session_dir.exists():
        session_files = sorted(session_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for sf in session_files[:3]:
            try:
                data = _read_json(sf)
                if not active_session_id:
                    active_session_id = data.get("session_id", sf.stem)
                if not model:
                    model = data.get("model", "")
                lm = data.get("last_message_timestamp") or data.get("last_message_ts")
                if lm and not last_message_ts:
                    last_message_ts = lm
                if context_pct is None:
                    context_pct = data.get("context_pct")
                compaction_count = compaction_count or data.get("compaction_count", 0)
                queue_depth = queue_depth or data.get("queue_depth", 0)
                bot_online = bot_online or data.get("bot_online", False)
            except Exception:
                pass

    # Count today's messages from journal
    today_str = datetime.now().strftime("%Y-%m-%d")
    rc, jout, _ = _run(
        f'journalctl -u openclaw-gateway.service --since "{today_str}" '
        f'--no-pager -q 2>/dev/null | grep -ic "message\\|telegram\\|received" || true',
        timeout=8,
    )
    msgs_today = 0
    try:
        msgs_today = int(jout)
    except ValueError:
        pass

    rc2, jout2, _ = _run(
        'journalctl -u openclaw-gateway.service --since "7 days ago" '
        '--no-pager -q 2>/dev/null | grep -ic "message\\|telegram\\|received" || true',
        timeout=8,
    )
    msgs_week = 0
    try:
        msgs_week = int(jout2)
    except ValueError:
        pass

    return {
        "bot_online": bot_online,
        "active_session_id": active_session_id,
        "model": model or "gpt-5.2",
        "context_pct": context_pct,
        "compaction_count": compaction_count,
        "queue_depth": queue_depth,
        "last_message_ts": last_message_ts,
        "messages_today": msgs_today,
        "messages_week": msgs_week,
        "gateway_response": session_data,
    }


def collect_api_health() -> dict:
    """API health — OpenAI and Anthropic cost/error estimates from logs."""
    # Parse journalctl for OpenAI and Anthropic API usage lines
    rc, logs, _ = _run(
        'journalctl -u openclaw-gateway.service --since "24 hours ago" '
        '--no-pager -q --output=short-iso 2>/dev/null | tail -500',
        timeout=10,
    )

    openai_last_call: Optional[str] = None
    openai_daily_cost: float = 0.0
    openai_errors: int = 0
    anthropic_last_call: Optional[str] = None
    anthropic_daily_cost: float = 0.0
    anthropic_errors: int = 0

    # Patterns — adapt to actual OpenClaw log format
    cost_pattern = re.compile(r"cost[:\s]+\$?([\d.]+)", re.IGNORECASE)
    ts_pattern = re.compile(r"^(\d{4}-\d{2}-\d{2}T[\d:+\-Z.]+)")

    current_ts = ""
    for line in logs.splitlines():
        ts_m = ts_pattern.match(line)
        if ts_m:
            current_ts = ts_m.group(1)

        lower = line.lower()
        cost_m = cost_pattern.search(line)
        cost_val = float(cost_m.group(1)) if cost_m else 0.0

        if "openai" in lower or "gpt" in lower:
            if "error" in lower or "failed" in lower:
                openai_errors += 1
            else:
                openai_last_call = current_ts or openai_last_call
                openai_daily_cost += cost_val

        if "anthropic" in lower or "claude" in lower:
            if "error" in lower or "failed" in lower:
                anthropic_errors += 1
            else:
                anthropic_last_call = current_ts or anthropic_last_call
                anthropic_daily_cost += cost_val

    # Also check Claude session files for Anthropic cost
    claude_sessions = list(CLAUDE_DIR.glob("**/*.jsonl")) if CLAUDE_DIR.exists() else []
    projects_dir = CLAUDE_DIR / "projects"
    if projects_dir.exists():
        claude_sessions += list(projects_dir.glob("**/*.jsonl"))

    anthropic_run_cost: float = 0.0
    for sf in sorted(claude_sessions, key=lambda p: p.stat().st_mtime, reverse=True)[:5]:
        try:
            for line in sf.read_text(errors="replace").splitlines():
                entry = json.loads(line)
                usage = entry.get("usage") or entry.get("costUSD") or {}
                if isinstance(usage, dict):
                    cost = usage.get("cost", 0) or usage.get("totalCost", 0)
                    anthropic_run_cost += float(cost) if cost else 0.0
                elif isinstance(usage, (int, float)):
                    anthropic_run_cost += float(usage)
        except Exception:
            pass

    if anthropic_run_cost > 0:
        anthropic_daily_cost += anthropic_run_cost

    # Determine staleness
    openai_stale = True
    if openai_last_call:
        age = _age_seconds(openai_last_call)
        openai_stale = age is None or age > 86400

    anthropic_stale = True
    if anthropic_last_call:
        age = _age_seconds(anthropic_last_call)
        anthropic_stale = age is None or age > 86400

    return {
        "openai": {
            "last_call": openai_last_call,
            "daily_cost_usd": round(openai_daily_cost, 4),
            "error_count_24h": openai_errors,
            "stale": openai_stale,
        },
        "anthropic": {
            "last_call": anthropic_last_call,
            "daily_cost_usd": round(anthropic_daily_cost, 4),
            "last_run_cost_usd": round(anthropic_run_cost, 4),
            "stale": anthropic_stale,
        },
    }


def collect_system_resources() -> dict:
    """Raw OS metrics from /proc — no AWS metadata."""
    # CPU usage (single sample delta via /proc/stat)
    cpu_pct: Optional[float] = None
    try:
        def _read_cpu():
            with open("/proc/stat") as f:
                line = f.readline()
            vals = list(map(int, line.split()[1:]))
            idle = vals[3]
            total = sum(vals)
            return idle, total

        idle1, total1 = _read_cpu()
        time.sleep(0.2)
        idle2, total2 = _read_cpu()
        d_idle = idle2 - idle1
        d_total = total2 - total1
        cpu_pct = round(100.0 * (1 - d_idle / d_total), 1) if d_total else 0.0
    except Exception:
        pass

    # RAM
    ram: dict = {}
    try:
        with open("/proc/meminfo") as f:
            mem_lines = f.readlines()
        mem_map: dict[str, int] = {}
        for ml in mem_lines:
            parts = ml.split()
            if len(parts) >= 2:
                key = parts[0].rstrip(":")
                mem_map[key] = int(parts[1])
        total_kb = mem_map.get("MemTotal", 0)
        avail_kb = mem_map.get("MemAvailable", 0)
        used_kb = total_kb - avail_kb
        ram = {
            "total_mb": round(total_kb / 1024, 1),
            "used_mb": round(used_kb / 1024, 1),
            "free_mb": round(avail_kb / 1024, 1),
            "pct": round(100.0 * used_kb / total_kb, 1) if total_kb else 0,
        }
    except Exception:
        pass

    # Disk (/)
    disk: dict = {}
    rc, df_out, _ = _run("df -B1 / | tail -1")
    if rc == 0:
        parts = df_out.split()
        if len(parts) >= 5:
            try:
                total_b = int(parts[1])
                used_b = int(parts[2])
                disk = {
                    "total_gb": round(total_b / 1e9, 1),
                    "used_gb": round(used_b / 1e9, 1),
                    "free_gb": round((total_b - used_b) / 1e9, 1),
                    "pct": round(100.0 * used_b / total_b, 1) if total_b else 0,
                }
            except Exception:
                pass

    # Network (bytes in/out from /proc/net/dev)
    net: dict = {}
    try:
        with open("/proc/net/dev") as f:
            net_lines = f.readlines()
        rx_total = 0
        tx_total = 0
        for nl in net_lines[2:]:
            parts = nl.split()
            if len(parts) >= 10:
                iface = parts[0].rstrip(":")
                if iface in ("lo",):
                    continue
                rx_total += int(parts[1])
                tx_total += int(parts[9])
        net = {
            "rx_mb": round(rx_total / 1e6, 2),
            "tx_mb": round(tx_total / 1e6, 2),
        }
    except Exception:
        pass

    # Uptime
    uptime_str = ""
    try:
        with open("/proc/uptime") as f:
            secs = float(f.read().split()[0])
        days = int(secs // 86400)
        hrs = int((secs % 86400) // 3600)
        mins = int((secs % 3600) // 60)
        uptime_str = f"{days}d {hrs}h {mins}m"
    except Exception:
        pass

    # Load average
    load_avg = ""
    try:
        with open("/proc/loadavg") as f:
            parts = f.read().split()
        load_avg = f"{parts[0]} {parts[1]} {parts[2]}"
    except Exception:
        pass

    return {
        "cpu_pct": cpu_pct,
        "ram": ram,
        "disk": disk,
        "net": net,
        "uptime": uptime_str,
        "load_avg": load_avg,
    }


def collect_skills() -> dict:
    """List installed skills from ~/.openclaw/workspace/skills/."""
    skills = []
    if SKILLS_DIR.exists():
        for item in sorted(SKILLS_DIR.iterdir()):
            if item.is_dir():
                meta_file = item / "skill.json"
                if not meta_file.exists():
                    meta_file = item / "meta.json"
                meta = _read_json(meta_file) if meta_file.exists() else {}
                # Get last modified time
                try:
                    mtime = item.stat().st_mtime
                    last_used = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
                except Exception:
                    last_used = None
                skills.append({
                    "name": item.name,
                    "description": meta.get("description", ""),
                    "last_modified": last_used,
                })

    # Try to parse last-used skill from journal
    last_used_skill = ""
    last_used_ts = ""
    rc, jout, _ = _run(
        'journalctl -u openclaw-gateway.service --since "7 days ago" '
        '--no-pager -q 2>/dev/null | grep -i "skill" | tail -5',
        timeout=8,
    )
    skill_pattern = re.compile(r"skill[:\s]+([a-z_\-]+)", re.IGNORECASE)
    ts_pattern = re.compile(r"^(\d{4}-\d{2}-\d{2}T[\d:+\-Z.]+)")
    for line in reversed(jout.splitlines()):
        m = skill_pattern.search(line)
        if m:
            last_used_skill = m.group(1)
            ts_m = ts_pattern.match(line)
            if ts_m:
                last_used_ts = ts_m.group(1)
            break

    return {
        "installed": skills,
        "count": len(skills),
        "last_used_skill": last_used_skill,
        "last_used_ts": last_used_ts,
    }


def collect_activity_feed() -> list[dict]:
    """Last 10 events from journalctl openclaw logs."""
    rc, logs, _ = _run(
        'journalctl -u openclaw-gateway.service --since "7 days ago" '
        '--no-pager -q --output=short-iso 2>/dev/null | tail -200',
        timeout=10,
    )

    events = []
    ts_pattern = re.compile(r"^(\d{4}-\d{2}-\d{2}T[\d:+\-Z.]+)\s+\S+\s+\S+\[[\d]+\]:\s+(.*)")
    ts_fallback = re.compile(r"^(\w{3}\s+\d+\s+[\d:]+)\s+\S+\s+\S+\[[\d]+\]:\s+(.*)")

    keywords = [
        ("message received", "telegram_message"),
        ("telegram", "telegram_event"),
        ("claude code", "claude_invoked"),
        ("claude", "claude_event"),
        ("skill", "skill_used"),
        ("restart", "service_restart"),
        ("started", "service_start"),
        ("stopped", "service_stop"),
        ("error", "error"),
        ("compaction", "compaction"),
        ("session", "session_event"),
        ("gateway", "gateway_event"),
    ]

    for line in reversed(logs.splitlines()):
        m = ts_pattern.match(line)
        if not m:
            m = ts_fallback.match(line)
        if not m:
            continue
        ts, msg = m.group(1), m.group(2)
        lower_msg = msg.lower()
        event_type = "info"
        for kw, etype in keywords:
            if kw in lower_msg:
                event_type = etype
                break
        events.append({"timestamp": ts, "type": event_type, "message": msg[:200]})
        if len(events) >= 10:
            break

    # If no journal events, synthesise one from service status
    if not events:
        rc2, out2, _ = _run("systemctl is-active openclaw-gateway.service")
        events.append({
            "timestamp": _ts_now(),
            "type": "service_status",
            "message": f"openclaw-gateway is {out2 or 'unknown'}",
        })

    return events[:10]


# ─── API endpoints ────────────────────────────────────────────────────────────

@app.get("/api/metrics")
async def get_metrics():
    """Collect all metrics and return as JSON."""
    loop = asyncio.get_event_loop()

    # Run blocking collectors in thread pool to avoid blocking event loop
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {
            "service": loop.run_in_executor(pool, collect_service_health),
            "tailscale": loop.run_in_executor(pool, collect_tailscale),
            "claude_code": loop.run_in_executor(pool, collect_claude_code),
            "openclaw_session": loop.run_in_executor(pool, collect_openclaw_session),
            "api_health": loop.run_in_executor(pool, collect_api_health),
            "system": loop.run_in_executor(pool, collect_system_resources),
            "skills": loop.run_in_executor(pool, collect_skills),
            "activity": loop.run_in_executor(pool, collect_activity_feed),
        }
        results = {}
        for key, fut in futs.items():
            try:
                results[key] = await fut
            except Exception as e:
                results[key] = {"error": str(e)}

    results["collected_at"] = _ts_now()
    return JSONResponse(content=results)


@app.get("/", response_class=HTMLResponse)
async def serve_index():
    index_path = Path(__file__).parent / "index.html"
    if index_path.exists():
        return HTMLResponse(content=index_path.read_text())
    return HTMLResponse(content="<h1>Dashboard not found</h1>", status_code=404)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host="0.0.0.0", port=8080, reload=False)
