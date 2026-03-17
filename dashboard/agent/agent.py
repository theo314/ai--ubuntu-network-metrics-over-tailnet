#!/usr/bin/env python3
"""
OGTLimited Monitoring Agent
Runs on each monitored machine. Exposes GET /metrics over Tailscale (port 9090).
The central dashboard polls this endpoint to collect node metrics.

Config: agent.json in the same directory (optional — safe defaults are used).
Env overrides: AGENT_PORT, AGENT_TOKEN, AGENT_LABEL
"""

import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

# ─── Load config ─────────────────────────────────────────────────────────────

_DIR = Path(__file__).parent


def _load_cfg() -> dict:
    cfg_file = _DIR / "agent.json"
    if cfg_file.exists():
        try:
            return json.loads(cfg_file.read_text())
        except Exception:
            pass
    return {}


CFG = _load_cfg()

AGENT_PORT   = int(os.environ.get("AGENT_PORT",  CFG.get("port",  9090)))
AGENT_TOKEN  = os.environ.get("AGENT_TOKEN",  CFG.get("token", ""))
AGENT_LABEL  = os.environ.get("AGENT_LABEL",  CFG.get("label", "unknown-node"))
AGENT_TYPE   = CFG.get("type", "generic")          # "openclaw" | "generic"
SERVICE_NAME = CFG.get("service_name", "openclaw-gateway.service")
GATEWAY_URL  = CFG.get("gateway_url",  "http://localhost:18789")

# Paths (all relative to the machine this agent runs on)
OPENCLAW_CONFIG   = Path.home() / ".openclaw" / "openclaw.json"
OPENCLAW_WORKSPACE = Path.home() / ".openclaw" / "workspace"
SKILLS_DIR        = OPENCLAW_WORKSPACE / "skills"
CLAUDE_DIR        = Path.home() / ".claude"

app = FastAPI(title=f"OGTLimited Agent [{AGENT_LABEL}]", docs_url=None, redoc_url=None)

# ─── Auth middleware ──────────────────────────────────────────────────────────

@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    if request.url.path == "/health":
        return await call_next(request)
    if AGENT_TOKEN:
        token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if token != AGENT_TOKEN:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
    return await call_next(request)


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _run(cmd: str, timeout: int = 5) -> tuple[int, str, str]:
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except subprocess.TimeoutExpired:
        return -1, "", "timeout"
    except Exception as e:
        return -1, "", str(e)


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except Exception:
        return {}


def _ts_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ago(iso_ts: Optional[str]) -> Optional[float]:
    if not iso_ts:
        return None
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds()
    except Exception:
        return None


def _openclaw_token() -> Optional[str]:
    cfg = _read_json(OPENCLAW_CONFIG)
    try:
        return cfg["gateway"]["auth"]["token"]
    except (KeyError, TypeError):
        return None


# ─── Collectors ───────────────────────────────────────────────────────────────

def collect_system() -> dict:
    """CPU, RAM, disk, network, uptime — all from /proc."""
    # CPU (two-sample delta)
    cpu_pct: Optional[float] = None
    try:
        def _cpu():
            with open("/proc/stat") as f:
                line = f.readline()
            vals = list(map(int, line.split()[1:]))
            return vals[3], sum(vals)  # idle, total
        i1, t1 = _cpu()
        time.sleep(0.2)
        i2, t2 = _cpu()
        d_idle, d_total = i2 - i1, t2 - t1
        cpu_pct = round(100.0 * (1 - d_idle / d_total), 1) if d_total else 0.0
    except Exception:
        pass

    # RAM
    ram: dict = {}
    try:
        mem_map: dict[str, int] = {}
        with open("/proc/meminfo") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    mem_map[parts[0].rstrip(":")] = int(parts[1])
        total_kb = mem_map.get("MemTotal", 0)
        avail_kb = mem_map.get("MemAvailable", 0)
        used_kb  = total_kb - avail_kb
        ram = {
            "total_mb": round(total_kb / 1024, 1),
            "used_mb":  round(used_kb  / 1024, 1),
            "free_mb":  round(avail_kb / 1024, 1),
            "pct":      round(100.0 * used_kb / total_kb, 1) if total_kb else 0,
        }
    except Exception:
        pass

    # Disk
    disk: dict = {}
    rc, out, _ = _run("df -B1 / | tail -1")
    if rc == 0:
        parts = out.split()
        if len(parts) >= 3:
            try:
                total_b = int(parts[1])
                used_b  = int(parts[2])
                disk = {
                    "total_gb": round(total_b / 1e9, 1),
                    "used_gb":  round(used_b  / 1e9, 1),
                    "free_gb":  round((total_b - used_b) / 1e9, 1),
                    "pct":      round(100.0 * used_b / total_b, 1) if total_b else 0,
                }
            except Exception:
                pass

    # Network
    net: dict = {}
    try:
        with open("/proc/net/dev") as f:
            lines = f.readlines()
        rx, tx = 0, 0
        for line in lines[2:]:
            parts = line.split()
            if len(parts) >= 10 and parts[0].rstrip(":") != "lo":
                rx += int(parts[1])
                tx += int(parts[9])
        net = {"rx_mb": round(rx / 1e6, 2), "tx_mb": round(tx / 1e6, 2)}
    except Exception:
        pass

    # Uptime + load
    uptime_str, load_avg = "", ""
    try:
        with open("/proc/uptime") as f:
            secs = float(f.read().split()[0])
        d = int(secs // 86400)
        h = int((secs % 86400) // 3600)
        m = int((secs % 3600) // 60)
        uptime_str = f"{d}d {h}h {m}m"
    except Exception:
        pass
    try:
        with open("/proc/loadavg") as f:
            parts = f.read().split()
        load_avg = f"{parts[0]} {parts[1]} {parts[2]}"
    except Exception:
        pass

    return {
        "cpu_pct":  cpu_pct,
        "ram":      ram,
        "disk":     disk,
        "net":      net,
        "uptime":   uptime_str,
        "load_avg": load_avg,
    }


def collect_tailscale() -> dict:
    rc, ip, _ = _run("tailscale ip -4")
    tailscale_ip = ip if rc == 0 else None

    connected, self_hostname, peers = False, "", []
    rc2, out, _ = _run("tailscale status --json", timeout=8)
    if rc2 == 0 and out:
        try:
            ts = json.loads(out)
            connected      = ts.get("BackendState") == "Running"
            self_hostname  = ts.get("Self", {}).get("HostName", "")
            for _, p in ts.get("Peer", {}).items():
                peers.append({
                    "hostname": p.get("HostName", ""),
                    "online":   p.get("Online", False),
                    "ip":       (p.get("TailscaleIPs") or [None])[0],
                })
        except Exception:
            pass

    return {
        "connected":    connected,
        "tailscale_ip": tailscale_ip,
        "self_hostname": self_hostname,
        "peer_count":   len(peers),
        "peers":        peers,
    }


def collect_service() -> dict:
    """Monitors the configured systemd service (SERVICE_NAME)."""
    rc, out, _ = _run(f"systemctl is-active {SERVICE_NAME}")
    active = out == "active"

    rc2, out2, _ = _run(
        f"systemctl show {SERVICE_NAME} "
        "--property=ActiveEnterTimestamp,NRestarts"
    )
    props: dict[str, str] = {}
    for line in out2.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            props[k] = v

    # HTTP health probe (OpenClaw-specific — gracefully skipped if not present)
    http_ok = False
    http_body: dict = {}
    if AGENT_TYPE == "openclaw":
        token = _openclaw_token()
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            import urllib.request
            req = urllib.request.Request(f"{GATEWAY_URL}/health", headers=headers)
            with urllib.request.urlopen(req, timeout=3) as resp:
                http_ok = resp.status == 200
                try:
                    http_body = json.loads(resp.read().decode("utf-8", errors="replace"))
                except Exception:
                    http_body = {}
        except Exception as e:
            http_body = {"error": str(e)}

    return {
        "service_name":  SERVICE_NAME,
        "active":        active,
        "last_restart":  props.get("ActiveEnterTimestamp", ""),
        "restart_count": props.get("NRestarts", "0"),
        "http_ok":       http_ok,
        "http_body":     http_body,
    }


def collect_openclaw_session() -> dict:
    """OpenClaw session state — only meaningful on openclaw-type agents."""
    if AGENT_TYPE != "openclaw":
        return {}

    token = _openclaw_token()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    session_data: dict = {}
    try:
        import urllib.request
        req = urllib.request.Request(f"{GATEWAY_URL}/", headers=headers)
        with urllib.request.urlopen(req, timeout=3) as resp:
            try:
                session_data = json.loads(resp.read().decode("utf-8", errors="replace"))
            except Exception:
                pass
    except Exception as e:
        session_data = {"error": str(e)}

    # Fallback: parse session JSON files
    session_dir = OPENCLAW_WORKSPACE / "sessions"
    last_message_ts = session_data.get("last_message_timestamp")
    model           = session_data.get("model", "gpt-5.2")
    context_pct     = session_data.get("context_pct")
    compaction_count = session_data.get("compaction_count", 0)
    queue_depth     = session_data.get("queue_depth", 0)
    bot_online      = session_data.get("bot_online", False)
    active_session_id = session_data.get("session_id", "")

    if session_dir.exists():
        for sf in sorted(session_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:3]:
            try:
                d = _read_json(sf)
                if not active_session_id:
                    active_session_id = d.get("session_id", sf.stem)
                if not model:
                    model = d.get("model", "")
                if not last_message_ts:
                    last_message_ts = d.get("last_message_timestamp") or d.get("last_message_ts")
                if context_pct is None:
                    context_pct = d.get("context_pct")
                compaction_count = compaction_count or d.get("compaction_count", 0)
                queue_depth      = queue_depth      or d.get("queue_depth", 0)
                bot_online       = bot_online       or d.get("bot_online", False)
            except Exception:
                pass

    # Message counts from journal
    today_str = datetime.now().strftime("%Y-%m-%d")
    _, jout_today, _ = _run(
        f'journalctl -u {SERVICE_NAME} --since "{today_str}" '
        '--no-pager -q 2>/dev/null | grep -ic "message\\|telegram\\|received" || true',
        timeout=8,
    )
    _, jout_week, _ = _run(
        f'journalctl -u {SERVICE_NAME} --since "7 days ago" '
        '--no-pager -q 2>/dev/null | grep -ic "message\\|telegram\\|received" || true',
        timeout=8,
    )

    def _safe_int(s: str) -> int:
        try:
            return int(s)
        except ValueError:
            return 0

    return {
        "bot_online":        bot_online,
        "active_session_id": active_session_id,
        "model":             model or "gpt-5.2",
        "context_pct":       context_pct,
        "compaction_count":  compaction_count,
        "queue_depth":       queue_depth,
        "last_message_ts":   last_message_ts,
        "messages_today":    _safe_int(jout_today),
        "messages_week":     _safe_int(jout_week),
    }


def collect_claude_code() -> dict:
    """Last Claude Code session from ~/.claude/ directory."""
    session_files = list(CLAUDE_DIR.glob("**/*.jsonl")) if CLAUDE_DIR.exists() else []
    projects_dir = CLAUDE_DIR / "projects"
    if projects_dir.exists():
        session_files += list(projects_dir.glob("**/*.jsonl"))

    latest_ts: Optional[float] = None
    latest_file: Optional[Path] = None
    for sf in session_files:
        try:
            mtime = sf.stat().st_mtime
            if latest_ts is None or mtime > latest_ts:
                latest_ts, latest_file = mtime, sf
        except Exception:
            pass

    session_id, last_prompt, last_cwd = "", "", ""
    if latest_file:
        session_id = latest_file.stem
        try:
            for line in reversed(latest_file.read_text(errors="replace").splitlines()):
                try:
                    entry = json.loads(line)
                    if entry.get("type") == "user" and not last_prompt:
                        content = entry.get("message", {}).get("content", "")
                        if isinstance(content, list):
                            for block in content:
                                if isinstance(block, dict) and block.get("type") == "text":
                                    last_prompt = block.get("text", "")[:200]
                                    break
                        elif isinstance(content, str):
                            last_prompt = content[:200]
                    if not last_cwd:
                        last_cwd = entry.get("cwd") or entry.get("workingDirectory") or ""
                    if last_prompt and last_cwd:
                        break
                except Exception:
                    pass
        except Exception:
            pass

    rc, ps_out, _ = _run("pgrep -fa 'claude' | grep -v grep | head -3")
    currently_running = rc == 0 and bool(ps_out)

    return {
        "last_session_id":    session_id,
        "last_run_timestamp": (
            datetime.fromtimestamp(latest_ts, tz=timezone.utc).isoformat()
            if latest_ts else None
        ),
        "last_prompt":        last_prompt,
        "last_cwd":           last_cwd,
        "currently_running":  currently_running,
        "session_count":      len(set(str(f) for f in session_files)),
    }


def collect_api_health() -> dict:
    """Cost/error estimates from OpenClaw journal + Claude session files."""
    if AGENT_TYPE != "openclaw":
        return {}

    rc, logs, _ = _run(
        f'journalctl -u {SERVICE_NAME} --since "24 hours ago" '
        '--no-pager -q --output=short-iso 2>/dev/null | tail -500',
        timeout=10,
    )

    openai_last: Optional[str] = None
    openai_cost = 0.0
    openai_errors = 0
    anthropic_last: Optional[str] = None
    anthropic_cost = 0.0
    anthropic_errors = 0

    cost_re = re.compile(r"cost[:\s]+\$?([\d.]+)", re.IGNORECASE)
    ts_re   = re.compile(r"^(\d{4}-\d{2}-\d{2}T[\d:+\-Z.]+)")
    current_ts = ""

    for line in logs.splitlines():
        m = ts_re.match(line)
        if m:
            current_ts = m.group(1)
        lower = line.lower()
        cost_m = cost_re.search(line)
        cost_v = float(cost_m.group(1)) if cost_m else 0.0

        if "openai" in lower or "gpt" in lower:
            if "error" in lower or "failed" in lower:
                openai_errors += 1
            else:
                openai_last = current_ts or openai_last
                openai_cost += cost_v

        if "anthropic" in lower or "claude" in lower:
            if "error" in lower or "failed" in lower:
                anthropic_errors += 1
            else:
                anthropic_last = current_ts or anthropic_last
                anthropic_cost += cost_v

    # Claude session files for Anthropic cost
    all_sessions = list(CLAUDE_DIR.glob("**/*.jsonl")) if CLAUDE_DIR.exists() else []
    run_cost = 0.0
    for sf in sorted(all_sessions, key=lambda p: p.stat().st_mtime, reverse=True)[:5]:
        try:
            for line in sf.read_text(errors="replace").splitlines():
                entry = json.loads(line)
                usage = entry.get("usage") or entry.get("costUSD") or {}
                if isinstance(usage, dict):
                    c = usage.get("cost", 0) or usage.get("totalCost", 0)
                    run_cost += float(c) if c else 0.0
                elif isinstance(usage, (int, float)):
                    run_cost += float(usage)
        except Exception:
            pass
    if run_cost:
        anthropic_cost += run_cost

    def _stale(ts: Optional[str]) -> bool:
        if not ts:
            return True
        age = _ago(ts)
        return age is None or age > 86400

    return {
        "openai": {
            "last_call":       openai_last,
            "daily_cost_usd":  round(openai_cost, 4),
            "error_count_24h": openai_errors,
            "stale":           _stale(openai_last),
        },
        "anthropic": {
            "last_call":         anthropic_last,
            "daily_cost_usd":    round(anthropic_cost, 4),
            "last_run_cost_usd": round(run_cost, 4),
            "stale":             _stale(anthropic_last),
        },
    }


def collect_skills() -> dict:
    """Installed skills from ~/.openclaw/workspace/skills/."""
    if not SKILLS_DIR.exists():
        return {"installed": [], "count": 0, "last_used_skill": "", "last_used_ts": ""}

    skills = []
    for item in sorted(SKILLS_DIR.iterdir()):
        if item.is_dir():
            meta = _read_json(item / "skill.json") or _read_json(item / "meta.json")
            try:
                last_mod = datetime.fromtimestamp(item.stat().st_mtime, tz=timezone.utc).isoformat()
            except Exception:
                last_mod = None
            skills.append({
                "name":          item.name,
                "description":   meta.get("description", ""),
                "last_modified": last_mod,
            })

    last_skill, last_ts = "", ""
    rc, jout, _ = _run(
        f'journalctl -u {SERVICE_NAME} --since "7 days ago" '
        '--no-pager -q 2>/dev/null | grep -i "skill" | tail -5',
        timeout=8,
    )
    skill_re = re.compile(r"skill[:\s]+([a-z_\-]+)", re.IGNORECASE)
    ts_re    = re.compile(r"^(\d{4}-\d{2}-\d{2}T[\d:+\-Z.]+)")
    for line in reversed(jout.splitlines()):
        m = skill_re.search(line)
        if m:
            last_skill = m.group(1)
            ts_m = ts_re.match(line)
            last_ts = ts_m.group(1) if ts_m else ""
            break

    return {
        "installed":        skills,
        "count":            len(skills),
        "last_used_skill":  last_skill,
        "last_used_ts":     last_ts,
    }


def collect_activity() -> list[dict]:
    """Last 10 events from the monitored service's journal."""
    rc, logs, _ = _run(
        f'journalctl -u {SERVICE_NAME} --since "7 days ago" '
        '--no-pager -q --output=short-iso 2>/dev/null | tail -200',
        timeout=10,
    )

    events: list[dict] = []
    ts_re  = re.compile(r"^(\d{4}-\d{2}-\d{2}T[\d:+\-Z.]+)\s+\S+\s+\S+\[[\d]+\]:\s+(.*)")
    kw_map = [
        ("message received", "telegram_message"),
        ("telegram",         "telegram_event"),
        ("claude code",      "claude_invoked"),
        ("claude",           "claude_event"),
        ("skill",            "skill_used"),
        ("restart",          "service_restart"),
        ("started",          "service_start"),
        ("stopped",          "service_stop"),
        ("error",            "error"),
        ("compaction",       "compaction"),
        ("session",          "session_event"),
    ]

    for line in reversed(logs.splitlines()):
        m = ts_re.match(line)
        if not m:
            continue
        ts, msg = m.group(1), m.group(2)
        etype = "info"
        for kw, et in kw_map:
            if kw in msg.lower():
                etype = et
                break
        events.append({"timestamp": ts, "type": etype, "message": msg[:200]})
        if len(events) >= 10:
            break

    if not events:
        rc2, out2, _ = _run(f"systemctl is-active {SERVICE_NAME}")
        events.append({
            "timestamp": _ts_now(),
            "type":      "service_status",
            "message":   f"{SERVICE_NAME} is {out2 or 'unknown'}",
        })

    return events[:10]


# ─── Endpoints ────────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    return {"status": "ok", "agent": AGENT_LABEL, "type": AGENT_TYPE}


@app.get("/metrics")
def get_metrics():
    """Return all available metrics for this node."""
    data: dict = {
        "agent_label": AGENT_LABEL,
        "agent_type":  AGENT_TYPE,
        "collected_at": _ts_now(),
    }

    # Always collected
    data["system"]    = collect_system()
    data["tailscale"] = collect_tailscale()
    data["service"]   = collect_service()

    # OpenClaw-specific
    if AGENT_TYPE == "openclaw":
        data["openclaw_session"] = collect_openclaw_session()
        data["api_health"]       = collect_api_health()
        data["skills"]           = collect_skills()

    # Claude Code present on this machine?
    if CLAUDE_DIR.exists():
        data["claude_code"] = collect_claude_code()

    # Activity feed (journal)
    data["activity"] = collect_activity()

    return JSONResponse(content=data)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("agent:app", host="0.0.0.0", port=AGENT_PORT, reload=False)
