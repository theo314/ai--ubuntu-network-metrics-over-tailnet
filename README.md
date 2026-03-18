# OGTLimited System Health Dashboard

Distributed monitoring for the OGTLimited AI stack.
Central dashboard runs on **any Linux VM** and polls lightweight agents deployed to each monitored machine over Tailscale.

```
                    ┌─────────────────────────────────┐
                    │   Central Dashboard (port 8080)  │
                    │   Any Linux VM on your Tailnet   │
                    └──────────┬──────────────┬────────┘
                               │ HTTP poll    │ HTTP poll
                    ┌──────────▼──┐    ┌──────▼──────────┐
                    │  ogt-agent  │    │   ogt-agent      │
                    │  port 9090  │    │   port 9090      │
                    │  OpenClaw   │    │   Other bot VM   │
                    │  EC2        │    │                  │
                    └─────────────┘    └──────────────────┘
```

## Layout

```
dashboard/
├── central/                    # Central dashboard hub
│   ├── server.py               # FastAPI — polls agents, serves UI
│   ├── index.html              # Dark tactical multi-agent frontend
│   ├── agents.json             # Agent registry (you edit this)
│   ├── requirements.txt
│   └── ogt-dashboard.service  # systemd unit (port 8080)
├── agent/                      # Monitoring agent (deployed to each bot)
│   ├── agent.py                # FastAPI — exposes /metrics for local node
│   ├── agent.json              # Per-agent config (type, service name, port)
│   ├── requirements.txt
│   └── ogt-agent.service       # systemd unit (port 9090)
├── deploy-central.sh           # Deploy dashboard hub on this VM
└── deploy-agent.sh             # SSH-deploy an agent to a remote machine
```

## Quick Start

### Step 1 — Deploy the central dashboard (on your control VM)

```bash
git clone <this-repo>
cd ai--ubuntu-network-metrics-over-tailnet/dashboard
chmod +x deploy-central.sh
./deploy-central.sh
```

Dashboard runs at `http://<tailscale-ip>:8080`.

---

### Step 2 — Deploy an agent to each monitored machine

```bash
# OpenClaw EC2
./deploy-agent.sh ubuntu@<openclaw-tailscale-ip> \
  --label "OpenClaw EC2" \
  --type  openclaw \
  --port  9090

# Another bot VM
./deploy-agent.sh ubuntu@<bot-tailscale-ip> \
  --label "My Other Bot" \
  --type  generic \
  --port  9090
```

The script prints the exact JSON block to add to `agents.json`.

---

### Step 3 — Register agents in agents.json

Edit `~/ogt-dashboard/central/agents.json` on the central VM:

```json
{
  "poll_interval_seconds": 30,
  "agents": [
    {
      "name":    "ogt-openclaw-ec2",
      "label":   "OpenClaw EC2",
      "type":    "openclaw",
      "host":    "100.64.0.10",
      "port":    9090,
      "token":   ""
    },
    {
      "name":    "my-other-bot",
      "label":   "My Other Bot",
      "type":    "generic",
      "host":    "100.64.0.11",
      "port":    9090,
      "token":   ""
    }
  ]
}
```

Then restart: `sudo systemctl restart ogt-dashboard`

---

## What Each Agent Reports

| Metric | All agents | openclaw only |
|---|---|---|
| CPU, RAM, Disk, Network | ✓ | ✓ |
| Uptime, load avg | ✓ | ✓ |
| Tailscale status + peers | ✓ | ✓ |
| Monitored service health | ✓ | ✓ |
| Activity feed (journalctl) | ✓ | ✓ |
| Claude Code sessions | if `~/.claude` exists | ✓ |
| OpenClaw gateway status + HTTP health | | ✓ |
| Telegram bot / session state | | ✓ |
| OpenAI + Anthropic API cost | | ✓ |
| Installed skills | | ✓ |

## Agent Configuration (agent.json)

| Key | Default | Description |
|---|---|---|
| `label` | `"unknown-node"` | Display name in dashboard |
| `type` | `"generic"` | `"openclaw"` or `"generic"` |
| `port` | `9090` | Port the agent listens on |
| `token` | `""` | Optional auth token (Tailscale handles network security) |
| `service_name` | `"openclaw-gateway.service"` | systemd service to monitor |
| `gateway_url` | `"http://localhost:18789"` | OpenClaw HTTP gateway |

Can also be set via env vars: `AGENT_PORT`, `AGENT_TOKEN`, `AGENT_LABEL`.

## Managing Services

```bash
# Central dashboard
sudo systemctl status ogt-dashboard
sudo systemctl restart ogt-dashboard
journalctl -u ogt-dashboard -f

# Agent (on each monitored machine)
sudo systemctl status ogt-agent
sudo systemctl restart ogt-agent
journalctl -u ogt-agent -f
```

## API Endpoints

### Fleet (central hub)
| Endpoint | Description |
|---|---|
| `GET /` | Dashboard UI (tabbed: Fleet Health + Project Board) |
| `GET /api/metrics` | All agents aggregated |
| `GET /api/agents` | Agent list + online status |
| `GET /api/agents/{name}` | Single agent metrics |
| `POST /api/refresh` | Force immediate poll |

### Project Board
| Endpoint | Description |
|---|---|
| `GET /api/board/projects` | List all projects |
| `POST /api/board/projects` | Create project `{name, description?, color?}` |
| `DELETE /api/board/projects/{id}` | Delete project + tasks |
| `GET /api/board/projects/{id}/tasks` | Tasks grouped by status column |
| `POST /api/board/projects/{id}/tasks` | Create task (human) |
| `PUT /api/board/tasks/{id}` | Update task (move status, edit fields) |
| `DELETE /api/board/tasks/{id}` | Delete task |
| `POST /api/board/tasks/{id}/approve` | Approve: proposed→backlog, review→done |
| `GET /api/board/tasks/{id}/reports` | Reports for a task |
| `POST /api/board/tasks/{id}/reports` | Post report — `completion` auto-moves to review |
| `POST /api/bot/task` | Bot shortcut: propose or create a task |

### Bot API quick reference

```bash
# Propose work (appears in PROPOSED column for human approval)
curl -X POST http://<central>:8080/api/bot/task \
  -H 'Content-Type: application/json' \
  -d '{"project_id":1,"title":"Add retry logic","priority":"high","agent":"ogt-openclaw-ec2","proposed":true}'

# Post a progress update
curl -X POST http://<central>:8080/api/board/tasks/42/reports \
  -H 'Content-Type: application/json' \
  -d '{"agent":"ogt-openclaw-ec2","report_type":"progress","title":"Retry implemented","body":"## Done\n- Exponential backoff added\n\n## Next\n- Deploy to staging"}'

# Submit completion report (auto-moves task → REVIEW for human approval)
curl -X POST http://<central>:8080/api/board/tasks/42/reports \
  -H 'Content-Type: application/json' \
  -d '{"agent":"ogt-openclaw-ec2","report_type":"completion","title":"Retry deployed","body":"## Summary\n...\n## Files changed\n- skills/web-search/search.py"}'
```

### Agent (per monitored machine)
| Endpoint | Description |
|---|---|
| `GET /health` | Liveness check (no auth required) |
| `GET /metrics` | All local metrics |

---

## Project Board Workflow

```
Bot proposes task  →  PROPOSED  →  Human approves  →  BACKLOG
                                 Human rejects   →  (deleted)

Human assigns  →  IN PROGRESS  →  Bot posts completion report  →  REVIEW
                                                                      ↓
                                                          Human accepts  →  DONE
```

**Report types:**
- `proposal` — auto-created when a bot calls `/api/bot/task`
- `progress` — bot posts an update (task stays in current column)
- `completion` — bot signals work is done (task auto-moves to REVIEW)
- `comment` — human or bot adds a note (no status change)
