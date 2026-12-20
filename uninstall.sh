#!/usr/bin/env bash
# NetFailover Uninstallation Script
set -e

echo "=== Uninstalling NetFailover Service & CLI ==="

if [ "$EUID" -ne 0 ]; then
    echo "[!] Please run uninstall.sh with sudo:"
    echo "    sudo ./uninstall.sh"
    exit 1
fi

if systemctl is-active --quiet net-failover.service; then
    echo "[-] Stopping net-failover service..."
    systemctl stop net-failover.service
fi

if systemctl is-enabled --quiet net-failover.service 2>/dev/null; then
    echo "[-] Disabling net-failover service..."
    systemctl disable net-failover.service
fi

rm -f /etc/systemd/system/net-failover.service
systemctl daemon-reload
echo "[+] Removed /etc/systemd/system/net-failover.service"

rm -f /usr/local/bin/net-failover
echo "[+] Removed /usr/local/bin/net-failover"

read -p "Do you want to delete configuration in /etc/net-failover? [y/N]: " confirm
if [[ "$confirm" =~ ^[yY]$ ]]; then
    rm -rf /etc/net-failover
    echo "[+] Removed /etc/net-failover"
fi

echo "=== NetFailover Uninstallation Complete ==="
