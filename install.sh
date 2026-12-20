#!/usr/bin/env bash
# NetFailover Installation & Setup Script
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "=== Installing NetFailover Service & CLI ==="

if [ "$EUID" -ne 0 ]; then
    echo "[!] Please run install.sh with sudo:"
    echo "    sudo ./install.sh"
    exit 1
fi

# Ensure python3 is available
if ! command -v python3 &>/dev/null; then
    echo "[!] python3 is required but not installed. Aborting."
    exit 1
fi

# 1. Create global configuration directory
mkdir -p /etc/net-failover
if [ ! -f "$SCRIPT_DIR/config.json" ] && [ -f "$SCRIPT_DIR/config.example.json" ]; then
    cp "$SCRIPT_DIR/config.example.json" "$SCRIPT_DIR/config.json"
    echo "[+] Created local config.json from config.example.json"
fi
if [ ! -f /etc/net-failover/config.json ]; then
    cp "$SCRIPT_DIR/config.json" /etc/net-failover/config.json
    echo "[+] Configuration copied to /etc/net-failover/config.json"
else
    echo "[i] Existing /etc/net-failover/config.json kept."
fi

# 2. Install executable to /usr/local/bin/net-failover
ln -sf "$SCRIPT_DIR/main.py" /usr/local/bin/net-failover
chmod +x "$SCRIPT_DIR/main.py"
echo "[+] CLI command linked to /usr/local/bin/net-failover"

# 3. Install, enable on boot, and start/restart systemd service
cp "$SCRIPT_DIR/net-failover.service" /etc/systemd/system/net-failover.service
systemctl daemon-reload
systemctl enable net-failover.service
systemctl restart net-failover.service
echo "[+] Systemd service net-failover.service installed, enabled for boot, and started."

echo ""
echo "=== Installation Successful! ==="
echo "You can manage the service with:"
echo "  sudo systemctl start net-failover       # Start failover service"
echo "  sudo systemctl status net-failover      # View service status"
echo "  journalctl -u net-failover -f           # View live failover logs"
echo ""
echo "You can run the interactive monitor anytime with:"
echo "  net-failover monitor"
echo "Or check status with:"
echo "  net-failover status"
echo "  net-failover test"
