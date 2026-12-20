#!/usr/bin/env python3
"""
NetFailover - Automatic Ethernet & Wi-Fi Network Connector Switcher & Monitor.

Usage:
  python3 main.py run           # Run background failover engine
  python3 main.py monitor       # Live interactive visual terminal dashboard
  python3 main.py status        # One-shot summary of all connectors and health
  python3 main.py test          # Run detailed diagnostic reachability tests
  python3 main.py scan-wifi     # Scan and list nearby Wi-Fi SSIDs
  python3 main.py save-wifi     # Save a Wi-Fi SSID & password to config.json
  python3 main.py list-wifi     # List saved & known Wi-Fi networks
  python3 main.py remove-wifi   # Remove a saved Wi-Fi SSID from config.json
  python3 main.py switch-wifi   # Manually trigger switch to Wi-Fi
  python3 main.py switch-eth    # Manually trigger switch to Ethernet
"""

import sys
import os
import argparse
import logging
import json
import signal

# Add current directory to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from netfailover.config import load_config, save_config, resolve_config_path
from netfailover.failover_service import FailoverService
from netfailover.device_scanner import DeviceScanner
from netfailover.wifi_scanner import WifiManager
from netfailover.health_checker import HealthChecker
from netfailover.route_manager import RouteManager
from netfailover.tui import Dashboard


def setup_logger(log_level: str = "INFO", log_file: str = ""):
    level = getattr(logging, log_level.upper(), logging.INFO)
    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )

    handlers = [logging.StreamHandler(sys.stdout)]

    if log_file:
        try:
            # Ensure dir exists
            log_dir = os.path.dirname(log_file)
            if log_dir and not os.path.exists(log_dir):
                os.makedirs(log_dir, exist_ok=True)
            fh = logging.FileHandler(log_file)
            fh.setFormatter(formatter)
            handlers.append(fh)
        except Exception:
            pass  # Fall back to stdout if permission denied

    logging.basicConfig(level=level, handlers=handlers)


def cmd_run(args, config):
    is_dry_run = args.dry_run or (os.geteuid() != 0)
    if os.geteuid() != 0 and not args.dry_run:
        print("[NOTICE] Running unprivileged: automatic route switching requires root.")
        print("         Defaulting to dry-run/simulation mode. Use 'sudo' for real failover.")
        is_dry_run = True

    setup_logger(config.get("log_level", "INFO"), config.get("log_file", ""))
    service = FailoverService(config, dry_run=is_dry_run)

    def handle_sig(sig, frame):
        service.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    service.run()


def cmd_monitor(args, config):
    # Monitor runs in dry-run mode so it works without root
    service = FailoverService(config, dry_run=True)
    dashboard = Dashboard(service)
    refresh = float(args.refresh or config.get("check_interval_seconds", 2))
    dashboard.loop(refresh_rate=refresh)


def cmd_status(args, config):
    scanner = DeviceScanner()
    devs = scanner.scan()
    rm = RouteManager()
    active_dev = rm.get_active_outbound_device()
    wifi_mgr = WifiManager()

    print("\n================== NETWORK CONNECTORS STATUS ==================")
    print(f"Current Kernel Active Outbound Device: {active_dev}\n")

    for d in devs:
        status_line = f"[{d.device_type.upper()}] {d.name:<15}"
        carrier_str = "UP" if d.carrier else "DOWN"
        ip_str = ", ".join(d.ips) if d.ips else "No IP"
        gw_str = d.gateway or "None"
        metric_str = str(d.metric) if d.metric is not None else "--"
        print(f"  Interface : {d.name} ({d.device_type})")
        print(f"    Link Carrier : {carrier_str} (state: {d.operstate})")
        print(f"    MAC Address  : {d.mac_address}")
        print(f"    IP Address   : {ip_str}")
        print(f"    Gateway      : {gw_str} (Metric: {metric_str})")
        if d.is_wireless:
            ssid = wifi_mgr.get_connected_ssid(d.name)
            print(f"    Wi-Fi SSID   : {ssid or 'Not connected'}")
        print()

    print("Default Routes in Routing Table:")
    for r in rm.get_default_routes():
        print(f"  default via {r.get('gateway')} dev {r.get('dev')} metric {r.get('metric')}")
    print("===============================================================\n")


def cmd_test(args, config):
    print("\nRunning comprehensive diagnostics on all hardware connectors...")
    scanner = DeviceScanner()
    devs = scanner.scan()
    hc = HealthChecker(
        ping_targets=config.get("ping_targets", ["8.8.8.8", "1.1.1.1"]),
        timeout_seconds=2.0
    )

    ready_devs = [d.name for d in devs if d.is_link_ready]
    print(f"Detected {len(devs)} hardware interface(s), {len(ready_devs)} link-ready: {ready_devs}")

    results = hc.check_interfaces_parallel(ready_devs)

    print("\nProbe Results:")
    for iface, h in results.items():
        if h.is_healthy:
            print(f"  [PASS] {iface:<15} Internet Reachable! Latency: {h.latency_ms:.1f}ms (target: {h.target} [{h.method}])")
        else:
            print(f"  [FAIL] {iface:<15} Internet Unreachable. Error: {h.error}")

    rm = RouteManager()
    active_dev = rm.get_active_outbound_device()
    print(f"\nActive Outbound Device: {active_dev}")
    print("Diagnostic complete.\n")


def cmd_scan_wifi(args, config):
    print("Scanning nearby Wi-Fi networks (this takes a few seconds)...")
    mgr = WifiManager()
    nets = mgr.scan_networks(force=True, timeout=10, rescan=True)
    if not nets:
        print("No Wi-Fi networks found or Wi-Fi adapter is busy/unmanaged.")
        return

    print(f"\nFound {len(nets)} network(s):")
    print(f"{'SSID':<30} {'SIGNAL':<10} {'CHAN':<6} {'SECURITY':<15} {'IN-USE'}")
    print("-" * 70)
    for n in nets:
        in_use_mark = "*" if n.in_use else ""
        print(f"{n.ssid:<30} {str(n.signal)+'%':<10} {n.channel:<6} {n.security:<15} {in_use_mark}")
    print()


def cmd_save_wifi(args, config):
    ssid = args.ssid.strip()
    if not ssid:
        print("[ERROR] SSID cannot be empty.")
        sys.exit(1)

    saved = list(config.get("saved_wifi_networks", []))
    updated = False
    for entry in saved:
        if entry.get("ssid") == ssid:
            entry["password"] = args.password
            if args.hidden:
                entry["hidden"] = True
            updated = True
            break

    if not updated:
        new_entry = {"ssid": ssid, "password": args.password}
        if args.hidden:
            new_entry["hidden"] = True
        saved.append(new_entry)

    config["saved_wifi_networks"] = saved
    written_path = save_config(config, getattr(args, "config", None))
    action = "Updated" if updated else "Saved"
    pwd_info = "with password" if args.password else "without password (open / NetworkManager profile)"
    print(f"[OK] {action} Wi-Fi '{ssid}' ({pwd_info}) in {written_path}")


def cmd_remove_wifi(args, config):
    ssid = args.ssid.strip()
    saved = list(config.get("saved_wifi_networks", []))
    new_saved = [e for e in saved if e.get("ssid") != ssid]
    if len(new_saved) == len(saved):
        print(f"[WARN] Wi-Fi SSID '{ssid}' not found in saved_wifi_networks.")
        return

    config["saved_wifi_networks"] = new_saved
    written_path = save_config(config, getattr(args, "config", None))
    print(f"[OK] Removed Wi-Fi '{ssid}' from {written_path}")


def cmd_list_wifi(args, config):
    cfg_path = resolve_config_path(getattr(args, "config", None))
    saved = config.get("saved_wifi_networks", [])
    print(f"\n=== Saved Wi-Fi Networks ({cfg_path}) ===")
    if saved:
        for idx, entry in enumerate(saved, start=1):
            ssid = entry.get("ssid", "")
            pwd = entry.get("password", "")
            if args.show_passwords:
                pwd_disp = pwd if pwd else "(empty)"
            else:
                pwd_disp = "********" if pwd else "(empty / open)"
            hidden_tag = " [hidden]" if entry.get("hidden") else ""
            print(f"  {idx}. {ssid:<30} password: {pwd_disp}{hidden_tag}")
    else:
        print("  (none configured)")

    mgr = WifiManager(saved_networks=saved)
    nm_profiles = mgr.get_known_nm_connections()
    print("\n=== Known NetworkManager Wi-Fi Profiles ===")
    if nm_profiles:
        for idx, prof in enumerate(nm_profiles, start=1):
            print(f"  {idx}. SSID: {prof['ssid']:<28} (profile: {prof['name']})")
    else:
        print("  (none detected)")
    print()


def cmd_switch_wifi(args, config):
    if os.geteuid() != 0 and not args.dry_run:
        print("[ERROR] Route switching requires root privileges. Please run with sudo:")
        print(f"        sudo python3 {sys.argv[0]} switch-wifi")
        sys.exit(1)

    scanner = DeviceScanner()
    devs = scanner.scan()
    wifi = scanner.get_candidate_wifi(devs)
    eth = scanner.get_candidate_ethernet(devs)

    if not wifi:
        print("[ERROR] No Wi-Fi adapter found!")
        sys.exit(1)

    rm = RouteManager(dry_run=args.dry_run)
    ok = rm.switch_to_wifi(
        wifi_dev=wifi.name,
        eth_dev=eth.name if eth else None
    )
    if ok:
        print(f"[OK] Successfully switched default routing to Wi-Fi adapter ({wifi.name})")
    else:
        print("[ERROR] Failed to switch routing to Wi-Fi.")


def cmd_switch_eth(args, config):
    if os.geteuid() != 0 and not args.dry_run:
        print("[ERROR] Route switching requires root privileges. Please run with sudo:")
        print(f"        sudo python3 {sys.argv[0]} switch-eth")
        sys.exit(1)

    scanner = DeviceScanner()
    devs = scanner.scan()
    wifi = scanner.get_candidate_wifi(devs)
    eth = scanner.get_candidate_ethernet(devs)

    if not eth:
        print("[ERROR] No Ethernet interface found!")
        sys.exit(1)

    rm = RouteManager(dry_run=args.dry_run)
    ok = rm.switch_to_ethernet(
        eth_dev=eth.name,
        wifi_dev=wifi.name if wifi else None
    )
    if ok:
        print(f"[OK] Successfully switched default routing back to Ethernet ({eth.name})")
    else:
        print("[ERROR] Failed to switch routing to Ethernet.")


def main():
    common_parser = argparse.ArgumentParser(add_help=False)
    common_parser.add_argument("-c", "--config", default=argparse.SUPPRESS, help="Path to config.json file")
    common_parser.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS, help="Simulate route changes without applying them")

    parser = argparse.ArgumentParser(
        description="Automatic Ethernet & Wi-Fi Network Connector Switcher & Monitor"
    )
    parser.add_argument("-c", "--config", default=None, help="Path to config.json file")
    parser.add_argument("--dry-run", action="store_true", default=False, help="Simulate route changes without applying them")

    subparsers = parser.add_subparsers(dest="command", help="Available subcommands")

    # run
    subparsers.add_parser("run", parents=[common_parser], help="Run the background failover daemon")

    # monitor
    p_mon = subparsers.add_parser("monitor", parents=[common_parser], help="Interactive live visual dashboard")
    p_mon.add_argument("-r", "--refresh", type=float, default=2.0, help="Refresh interval in seconds")

    # status
    subparsers.add_parser("status", parents=[common_parser], help="Print summary of connectors and health")

    # test
    subparsers.add_parser("test", parents=[common_parser], help="Test reachability on all interfaces")

    # scan-wifi
    subparsers.add_parser("scan-wifi", parents=[common_parser], help="Scan nearby Wi-Fi SSIDs")

    # save-wifi
    p_save_wifi = subparsers.add_parser("save-wifi", parents=[common_parser], help="Save or update a known Wi-Fi SSID and password")
    p_save_wifi.add_argument("ssid", help="Wi-Fi SSID name")
    p_save_wifi.add_argument("-p", "--password", default="", help="Wi-Fi password (leave empty for open network or existing NM profile)")
    p_save_wifi.add_argument("--hidden", action="store_true", help="Mark SSID as hidden network")

    # list-wifi
    p_list_wifi = subparsers.add_parser("list-wifi", parents=[common_parser], help="List saved config Wi-Fi networks and known NetworkManager profiles")
    p_list_wifi.add_argument("--show-passwords", action="store_true", help="Display saved passwords in plaintext")

    # remove-wifi
    p_rm_wifi = subparsers.add_parser("remove-wifi", parents=[common_parser], help="Remove a Wi-Fi SSID from saved_wifi_networks")
    p_rm_wifi.add_argument("ssid", help="Wi-Fi SSID name to remove")

    # switch-wifi
    subparsers.add_parser("switch-wifi", parents=[common_parser], help="Manually route traffic via Wi-Fi")

    # switch-eth
    subparsers.add_parser("switch-eth", parents=[common_parser], help="Manually route traffic via Ethernet")

    args = parser.parse_args()

    config = load_config(args.config)

    cmd = args.command or "run"

    if cmd == "run":
        cmd_run(args, config)
    elif cmd == "monitor":
        cmd_monitor(args, config)
    elif cmd == "status":
        cmd_status(args, config)
    elif cmd == "test":
        cmd_test(args, config)
    elif cmd == "scan-wifi":
        cmd_scan_wifi(args, config)
    elif cmd == "save-wifi":
        cmd_save_wifi(args, config)
    elif cmd == "list-wifi":
        cmd_list_wifi(args, config)
    elif cmd == "remove-wifi":
        cmd_remove_wifi(args, config)
    elif cmd == "switch-wifi":
        cmd_switch_wifi(args, config)
    elif cmd == "switch-eth":
        cmd_switch_eth(args, config)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
