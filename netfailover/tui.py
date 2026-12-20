"""
Terminal User Interface (TUI) Dashboard.
Provides a real-time colorized terminal monitor for network interfaces,
latencies, Wi-Fi status, and failover events.
"""

import os
import sys
import time
import socket
from datetime import datetime
from typing import List, Dict, Any

from .failover_service import FailoverService, ServiceState


# ANSI Color Codes
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
RED = "\033[31m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
BLUE = "\033[34m"
MAGENTA = "\033[35m"
CYAN = "\033[36m"
WHITE = "\033[37m"
BG_BLUE = "\033[44m"
BG_GREEN = "\033[42m"
BG_RED = "\033[41m"
BG_YELLOW = "\033[43m"


def clear_screen():
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


def signal_bar(signal_percent: int) -> str:
    if signal_percent >= 75:
        return f"{GREEN}▂▄▆█ {signal_percent}%{RESET}"
    elif signal_percent >= 50:
        return f"{YELLOW}▂▄▆_ {signal_percent}%{RESET}"
    elif signal_percent >= 25:
        return f"{YELLOW}▂▄__ {signal_percent}%{RESET}"
    else:
        return f"{RED}▂___ {signal_percent}%{RESET}"


class Dashboard:
    def __init__(self, service: FailoverService):
        self.service = service
        self.hostname = socket.gethostname()

    def render(self):
        clear_screen()
        summary = self.service.get_summary()
        state_str = summary["state"]
        active_iface = summary["active_interface"] or "Unknown"

        # State banner
        if state_str == ServiceState.ETHERNET_PRIMARY.value:
            state_badge = f"{BG_GREEN}{WHITE}{BOLD} ETHERNET PRIMARY (NORMAL) {RESET}"
        elif state_str == ServiceState.FAILOVER_WIFI.value:
            state_badge = f"{BG_YELLOW}{WHITE}{BOLD} FAILOVER ACTIVE (WI-FI) {RESET}"
        elif state_str == ServiceState.ALL_DOWN.value:
            state_badge = f"{BG_RED}{WHITE}{BOLD} ALL INTERFACES DOWN {RESET}"
        else:
            state_badge = f"{BG_BLUE}{WHITE}{BOLD} {state_str} {RESET}"

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # HEADER
        print(f"{BOLD}╔════════════════════════════════════════════════════════════════════════════════════════════╗{RESET}")
        print(f"{BOLD}║ {CYAN}NETWORK FAILOVER & CONNECTOR MONITOR{RESET}{' ' * 24}{DIM}{now_str}{RESET} {BOLD}║{RESET}")
        print(f"{BOLD}║ Host: {WHITE}{self.hostname:<18}{RESET} Active Gateway Device: {BOLD}{MAGENTA}{active_iface:<12}{RESET} Status: {state_badge} {BOLD}║{RESET}")
        print(f"{BOLD}╠════════════════════════════════════════════════════════════════════════════════════════════╣{RESET}")

        # HARDWARE CONNECTORS SECTION
        print(f"{BOLD}║ {YELLOW}DETECTED NETWORK CONNECTORS & INTERFACES{RESET}{' ' * 48}{BOLD}║{RESET}")
        print(f"{BOLD}╟────────────────────────────────────────────────────────────────────────────────────────────╢{RESET}")
        header_line = f"║ {'IFACE':<15} {'TYPE':<10} {'CARRIER':<9} {'IP ADDRESS':<17} {'METRIC':<8} {'INTERNET':<12} {'LATENCY':<9} ║"
        print(f"{BOLD}{header_line}{RESET}")
        print(f"{BOLD}╟────────────────────────────────────────────────────────────────────────────────────────────╢{RESET}")

        devs = summary.get("all_hardware_devices", [])
        healths = summary.get("health_status", {})

        for d in devs:
            name = d["name"]
            dev_type = d["type"].upper()
            carrier_str = f"{GREEN}UP{RESET}" if d["carrier"] else f"{RED}DOWN{RESET}"
            ips = d["ips"][0] if d["ips"] else "--"
            metric = str(d["metric"]) if d["metric"] is not None else "--"

            h = healths.get(name)
            if h:
                if h["is_healthy"]:
                    status_str = f"{GREEN}● ONLINE{RESET}"
                    lat_str = f"{h['latency_ms']:.1f}ms"
                else:
                    status_str = f"{RED}✕ OFFLINE{RESET}"
                    lat_str = "--"
            else:
                status_str = f"{DIM}? UNKNOWN{RESET}"
                lat_str = "--"

            # Marker if currently active outbound dev
            marker = f"{CYAN}➜{RESET} " if name == active_iface else "  "
            display_name = (marker + name)[:20]

            # Format line safely
            # Note: ANSI colors add non-printing bytes, so we format uncolored fields
            type_field = f"{dev_type:<10}"
            carrier_field = f"{'UP' if d['carrier'] else 'DOWN':<9}"
            carrier_disp = f"{GREEN}UP{RESET}      " if d['carrier'] else f"{RED}DOWN{RESET}    "
            ip_field = f"{ips:<17}"
            metric_field = f"{metric:<8}"
            status_disp = f"{GREEN}● ONLINE{RESET} " if (h and h["is_healthy"]) else f"{RED}✕ OFFLINE{RESET}"
            lat_field = f"{lat_str:<9}"

            print(f"║ {marker}{name:<13} {type_field} {carrier_disp} {ip_field} {metric_field} {status_disp} {lat_field} ║")

        print(f"{BOLD}╠════════════════════════════════════════════════════════════════════════════════════════════╣{RESET}")

        # WI-FI STATUS & SCAN SECTION
        wifi_dev = summary.get("wifi_device")
        wifi_iface_name = wifi_dev["name"] if wifi_dev else "None"
        connected_ssid = self.service.wifi_manager.get_connected_ssid(wifi_iface_name) if wifi_dev else None
        connected_display = f"{GREEN}{connected_ssid}{RESET}" if connected_ssid else f"{DIM}Disconnected{RESET}"

        print(f"{BOLD}║ {YELLOW}WI-FI ADAPTER:{RESET} {CYAN}{wifi_iface_name}{RESET} | Connected SSID: {connected_display:<40}{BOLD}║{RESET}")
        print(f"{BOLD}╟────────────────────────────────────────────────────────────────────────────────────────────╢{RESET}")

        scanned_nets = self.service.wifi_manager.get_cached_networks()
        if scanned_nets:
            print(f"║ Available SSIDs nearby ({len(scanned_nets)} found):{' ' * 53}║")
            for net in scanned_nets[:5]:
                in_use_mark = f"{GREEN}*{RESET}" if net.in_use else " "
                sig = signal_bar(net.signal)
                sec = (net.security or "OPEN")[:12]
                line_str = f"║   {in_use_mark} {net.ssid:<25} Ch:{net.channel:<3} Sec:{sec:<12} Signal:{sig}"
                print(f"{line_str:<104}║")
        else:
            print(f"║ {DIM}No nearby Wi-Fi networks in current scan cache (scanning in background...){RESET}{' ' * 14}║")

        print(f"{BOLD}╠════════════════════════════════════════════════════════════════════════════════════════════╣{RESET}")

        # RECENT EVENTS LOG
        print(f"{BOLD}║ {YELLOW}RECENT ACTIVITY & FAILOVER EVENTS{RESET}{' ' * 55}{BOLD}║{RESET}")
        print(f"{BOLD}╟────────────────────────────────────────────────────────────────────────────────────────────╢{RESET}")

        events = summary.get("recent_events", [])
        if events:
            for ev in events[-6:]:
                ts = ev["timestamp"].split(" ")[1] if " " in ev["timestamp"] else ev["timestamp"]
                ev_type = ev["event_type"]
                msg = ev["message"]

                # Color based on event type
                if "FAILOVER" in ev_type or "LOST" in ev_type:
                    col = RED
                elif "RECOVER" in ev_type or "SUCCESS" in ev_type or "PRIMARY" in ev_type:
                    col = GREEN
                elif "HOTPLUG" in ev_type:
                    col = CYAN
                else:
                    col = WHITE

                log_entry = f"║ [{ts}] {col}{ev_type:<18}{RESET} {msg}"
                print(f"{log_entry:<101}║")
        else:
            print(f"║ {DIM}No events recorded yet.{RESET}{' ' * 67}║")

        print(f"{BOLD}╚════════════════════════════════════════════════════════════════════════════════════════════╝{RESET}")
        print(f"{DIM}Press Ctrl+C to exit monitor mode | Updating every {self.service.check_interval}s{RESET}")

    def loop(self, refresh_rate: float = 2.0):
        """
        Run continuous render loop.
        """
        try:
            while True:
                self.service.step()
                self.render()
                time.sleep(refresh_rate)
        except KeyboardInterrupt:
            clear_screen()
            print(f"{GREEN}Exited Network Monitor.{RESET}")
