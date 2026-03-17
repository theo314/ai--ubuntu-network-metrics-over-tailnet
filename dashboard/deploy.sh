#!/usr/bin/env bash
# OGTLimited Dashboard — Deployment Script
# Run as the ubuntu user on the EC2 instance
set -euo pipefail

DASHBOARD_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_NAME="ogt-dashboard"
SERVICE_FILE="${DASHBOARD_DIR}/${SERVICE_NAME}.service"
SYSTEM_SERVICE="/etc/systemd/system/${SERVICE_NAME}.service"

echo "==> OGTLimited Dashboard Deployment"
echo "    Source dir : ${DASHBOARD_DIR}"

# 1. Create Python venv and install dependencies
echo ""
echo "==> Creating Python virtual environment..."
cd "${DASHBOARD_DIR}"
python3 -m venv venv
./venv/bin/pip install --quiet --upgrade pip
./venv/bin/pip install --quiet -r requirements.txt
echo "    Dependencies installed."

# 2. Verify server.py and index.html exist
echo ""
echo "==> Verifying files..."
for f in server.py index.html; do
  if [[ ! -f "${DASHBOARD_DIR}/${f}" ]]; then
    echo "    ERROR: ${f} not found in ${DASHBOARD_DIR}"
    exit 1
  fi
  echo "    OK: ${f}"
done

# 3. Copy systemd service file and update paths
echo ""
echo "==> Installing systemd service..."
# Replace placeholder username if needed
sed "s|/home/ubuntu|${HOME}|g" "${SERVICE_FILE}" | sudo tee "${SYSTEM_SERVICE}" > /dev/null
echo "    Installed to ${SYSTEM_SERVICE}"

# 4. Reload systemd and enable service
echo ""
echo "==> Enabling and starting ${SERVICE_NAME}..."
sudo systemctl daemon-reload
sudo systemctl enable "${SERVICE_NAME}"
sudo systemctl restart "${SERVICE_NAME}"

# 5. Show status
sleep 2
echo ""
echo "==> Service status:"
sudo systemctl status "${SERVICE_NAME}" --no-pager -l || true

# 6. Get Tailscale IP for access URL
echo ""
TSIP=$(tailscale ip -4 2>/dev/null || echo "<tailscale-ip>")
echo "============================================"
echo " Dashboard is running!"
echo " Access at: http://${TSIP}:8080"
echo " Logs:      journalctl -u ${SERVICE_NAME} -f"
echo "============================================"
