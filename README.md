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

### Central hub
| Endpoint | Description |
|---|---|
| `GET /` | Dashboard UI |
| `GET /api/metrics` | All agents aggregated (used by frontend) |
| `GET /api/agents` | Agent list + online status |
| `GET /api/agents/{name}` | Single agent metrics |
| `POST /api/refresh` | Force immediate poll |

### Agent
| Endpoint | Description |
|---|---|
| `GET /health` | Liveness check (no auth required) |
| `GET /metrics` | All local metrics |
