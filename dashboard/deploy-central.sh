#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# OGTLimited — Deploy the central dashboard hub on any Linux VM
# Run this on the machine that will host the dashboard (your "control" VM).
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CENTRAL_DIR="${SCRIPT_DIR}/central"
INSTALL_DIR="${HOME}/ogt-dashboard"
SERVICE_NAME="ogt-dashboard"

echo "==> OGTLimited Central Dashboard Deploy"
echo "    Source : ${CENTRAL_DIR}"
echo "    Install: ${INSTALL_DIR}"

# 1. Copy files
echo ""
echo "==> Copying files..."
mkdir -p "${INSTALL_DIR}/central"
cp "${CENTRAL_DIR}/server.py"          "${INSTALL_DIR}/central/"
cp "${CENTRAL_DIR}/index.html"         "${INSTALL_DIR}/central/"
cp "${CENTRAL_DIR}/requirements.txt"   "${INSTALL_DIR}/central/"
cp "${CENTRAL_DIR}/ogt-dashboard.service" "${INSTALL_DIR}/central/"

# Copy agents.json only if it doesn't already exist (don't overwrite user edits)
if [[ ! -f "${INSTALL_DIR}/central/agents.json" ]]; then
  cp "${CENTRAL_DIR}/agents.json" "${INSTALL_DIR}/central/"
  echo "    Copied agents.json — edit it to add your agents!"
else
  echo "    Keeping existing agents.json (not overwriting)"
fi

# 2. Python venv
echo ""
echo "==> Setting up Python venv..."
cd "${INSTALL_DIR}/central"
python3 -m venv venv
./venv/bin/pip install --quiet --upgrade pip
./venv/bin/pip install --quiet -r requirements.txt
echo "    Dependencies installed."

# 3. Systemd service
echo ""
echo "==> Installing systemd service..."
sed "s|/home/ubuntu|${HOME}|g" "${INSTALL_DIR}/central/ogt-dashboard.service" \
  | sudo tee "/etc/systemd/system/${SERVICE_NAME}.service" > /dev/null
sudo systemctl daemon-reload
sudo systemctl enable "${SERVICE_NAME}"
sudo systemctl restart "${SERVICE_NAME}"
sleep 2
sudo systemctl status "${SERVICE_NAME}" --no-pager -l || true

# 4. Done
TS_IP=$(tailscale ip -4 2>/dev/null || echo "<tailscale-ip>")
echo ""
echo "============================================================"
echo " Central dashboard deployed!"
echo " Access at  : http://${TS_IP}:8080"
echo " Agents file: ${INSTALL_DIR}/central/agents.json"
echo " Logs       : journalctl -u ${SERVICE_NAME} -f"
echo ""
echo " Next: deploy agents to your bots with:"
echo "   ./deploy-agent.sh ubuntu@<bot-tailscale-ip> --type openclaw"
echo "   Then add the agent's IP to agents.json and restart the dashboard."
echo "============================================================"
