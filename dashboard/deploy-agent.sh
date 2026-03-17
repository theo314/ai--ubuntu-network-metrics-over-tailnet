#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# OGTLimited — Deploy monitoring agent to a remote machine over SSH
#
# Usage:
#   ./deploy-agent.sh <ssh-target> [options]
#
# Examples:
#   ./deploy-agent.sh ubuntu@100.64.0.10
#   ./deploy-agent.sh ubuntu@100.64.0.10 --label my-openclaw --type openclaw
#   ./deploy-agent.sh ubuntu@100.64.0.10 --port 9091 --token mysecret
#
# Options:
#   --label   AGENT_LABEL  (default: hostname of remote)
#   --type    AGENT_TYPE   generic | openclaw  (default: generic)
#   --port    AGENT_PORT   (default: 9090)
#   --token   AGENT_TOKEN  (default: empty — Tailscale handles auth)
#   --service SERVICE_NAME systemd service to monitor (default: openclaw-gateway.service)
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

SSH_TARGET="${1:-}"
if [[ -z "$SSH_TARGET" ]]; then
  echo "Usage: $0 <ssh-target> [--label name] [--type generic|openclaw] [--port 9090] [--token secret]"
  exit 1
fi
shift

# Defaults
LABEL=""
TYPE="generic"
PORT="9090"
TOKEN=""
SERVICE="openclaw-gateway.service"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --label)   LABEL="$2";   shift 2 ;;
    --type)    TYPE="$2";    shift 2 ;;
    --port)    PORT="$2";    shift 2 ;;
    --token)   TOKEN="$2";   shift 2 ;;
    --service) SERVICE="$2"; shift 2 ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENT_DIR="${SCRIPT_DIR}/agent"
REMOTE_DIR="/home/ubuntu/ogt-agent"

echo "==> OGTLimited Agent Deploy"
echo "    Target : ${SSH_TARGET}"
echo "    Type   : ${TYPE}"
echo "    Port   : ${PORT}"

# 1. Get remote hostname if label not set
if [[ -z "$LABEL" ]]; then
  LABEL=$(ssh "$SSH_TARGET" hostname 2>/dev/null || echo "unknown-node")
fi
echo "    Label  : ${LABEL}"

# 2. Copy agent files
echo ""
echo "==> Copying agent files to ${SSH_TARGET}:${REMOTE_DIR}..."
ssh "$SSH_TARGET" "mkdir -p ${REMOTE_DIR}"
scp "${AGENT_DIR}/agent.py"          "${SSH_TARGET}:${REMOTE_DIR}/agent.py"
scp "${AGENT_DIR}/requirements.txt"  "${SSH_TARGET}:${REMOTE_DIR}/requirements.txt"
scp "${AGENT_DIR}/ogt-agent.service" "${SSH_TARGET}:${REMOTE_DIR}/ogt-agent.service"

# 3. Write agent.json on the remote
echo ""
echo "==> Writing agent.json..."
ssh "$SSH_TARGET" "cat > ${REMOTE_DIR}/agent.json" <<JSON
{
  "label":        "${LABEL}",
  "type":         "${TYPE}",
  "port":         ${PORT},
  "token":        "${TOKEN}",
  "service_name": "${SERVICE}",
  "gateway_url":  "http://localhost:18789"
}
JSON

# 4. Install Python venv + deps
echo ""
echo "==> Installing Python venv and dependencies..."
ssh "$SSH_TARGET" bash <<'REMOTE'
set -euo pipefail
cd ~/ogt-agent
python3 -m venv venv
./venv/bin/pip install --quiet --upgrade pip
./venv/bin/pip install --quiet -r requirements.txt
echo "    Dependencies installed."
REMOTE

# 5. Install and start systemd service
echo ""
echo "==> Installing systemd service..."
ssh "$SSH_TARGET" bash <<REMOTE
set -euo pipefail
cd ~/ogt-agent
# Patch service file with correct home dir
sed "s|/home/ubuntu|${HOME}|g" ogt-agent.service | sudo tee /etc/systemd/system/ogt-agent.service > /dev/null
sudo systemctl daemon-reload
sudo systemctl enable ogt-agent
sudo systemctl restart ogt-agent
sleep 2
sudo systemctl status ogt-agent --no-pager -l || true
REMOTE

# 6. Get Tailscale IP of remote
echo ""
REMOTE_TS_IP=$(ssh "$SSH_TARGET" "tailscale ip -4 2>/dev/null || echo '<tailscale-ip>'")
echo "============================================================"
echo " Agent deployed!"
echo " Agent endpoint : http://${REMOTE_TS_IP}:${PORT}/metrics"
echo ""
echo " Add to central/agents.json:"
echo '   {'
echo "     \"name\":  \"${LABEL}\","
echo "     \"label\": \"${LABEL}\","
echo "     \"type\":  \"${TYPE}\","
echo "     \"host\":  \"${REMOTE_TS_IP}\","
echo "     \"port\":  ${PORT},"
echo "     \"token\": \"${TOKEN}\""
echo '   }'
echo "============================================================"
