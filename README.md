# OGTLimited System Health Dashboard

Dark-themed tactical dashboard for the OGTLimited AI stack running on Ubuntu EC2, accessible over Tailscale.

## What It Monitors

| Panel | Data Source |
|---|---|
| OpenClaw Gateway | `systemctl` + `localhost:18789/health` |
| Tailscale | `tailscale status --json` / `tailscale ip -4` |
| Claude Code | `~/.claude/**/*.jsonl` session files |
| Telegram Bot | OpenClaw session files + journalctl |
| OpenClaw Session | Gateway API `localhost:18789/` + session JSON |
| OpenAI API | Journalctl log parsing (cost, errors) |
| Anthropic API | Claude session files (cost per run) |
| CPU / RAM / Disk | `/proc/stat`, `/proc/meminfo`, `df` |
| Network | `/proc/net/dev` |
| Skills | `~/.openclaw/workspace/skills/` |
| Activity Feed | `journalctl -u openclaw-gateway.service` |

## Architecture

```
dashboard/
├── server.py              # FastAPI backend — all data collection
├── index.html             # Single-file frontend — dark tactical UI
├── requirements.txt       # Python deps (fastapi, uvicorn, httpx)
├── ogt-dashboard.service  # systemd unit file
├── deploy.sh              # One-shot deployment script
└── README.md
```

- **Backend**: FastAPI, single `server.py`, parallel async collection
- **Frontend**: Pure HTML/JS, no build step, dark `#0a0a0a` background, `#00ff88` green accents
- **Port**: `0.0.0.0:8080` — reachable over Tailscale
- **Auth**: None required (Tailscale handles network security)
- **Refresh**: Auto every 30s + manual button

## Quick Deploy

### Prerequisites

```bash
# On the EC2 instance
sudo apt-get install -y python3-venv python3-pip
```

### Deploy

```bash
# Clone / copy files to the EC2
cd ~/agent
git clone <this-repo> .   # or copy files manually

# Run the deploy script
chmod +x dashboard/deploy.sh
./dashboard/deploy.sh
```

### Manual step-by-step

```bash
# 1. Set up venv
cd ~/agent/dashboard
python3 -m venv venv
./venv/bin/pip install -r requirements.txt

# 2. Install systemd service
sudo cp ogt-dashboard.service /etc/systemd/system/
# Edit User= and WorkingDirectory= if your home dir is not /home/ubuntu
sudo nano /etc/systemd/system/ogt-dashboard.service

# 3. Enable and start
sudo systemctl daemon-reload
sudo systemctl enable ogt-dashboard
sudo systemctl start ogt-dashboard

# 4. Check it's running
sudo systemctl status ogt-dashboard
journalctl -u ogt-dashboard -f

# 5. Get your Tailscale IP
tailscale ip -4
# Then open: http://<tailscale-ip>:8080
```

## Managing the Service

```bash
# View logs
journalctl -u ogt-dashboard -f

# Restart after code changes
sudo systemctl restart ogt-dashboard

# Stop
sudo systemctl stop ogt-dashboard

# Disable autostart
sudo systemctl disable ogt-dashboard
```

## OpenClaw Auth Token

The backend automatically reads `~/.openclaw/openclaw.json` → `gateway.auth.token`
and includes it in API calls to `localhost:18789`. No manual configuration needed.

## Customisation

- **Port**: Change `port=8080` in `server.py` `__main__` block + update the service file
- **Refresh interval**: Change `countdown = 30` in `index.html`
- **Colour scheme**: CSS variables at top of `index.html` — `:root { --green: #00ff88; ... }`
