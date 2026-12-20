"""
Configuration manager for Network Failover Application.
"""

import json
import os
from typing import Dict, Any, List

DEFAULT_CONFIG: Dict[str, Any] = {
    # Preferred interface names (leave empty "" for automatic hardware detection)
    "preferred_ethernet_interface": "",
    "preferred_wifi_interface": "",

    # Check intervals & timeouts (in seconds)
    "check_interval_seconds": 3,
    "recovery_check_interval_seconds": 2,
    "probe_timeout_seconds": 2,

    # Debounce / Hysteresis thresholds
    # Number of consecutive failed checks before switching to Wi-Fi
    "failover_consecutive_failures": 2,
    # Number of consecutive successful checks on Ethernet before switching back
    "failback_consecutive_successes": 3,

    # Internet health check targets (IPs for ICMP ping)
    "ping_targets": [
        "8.8.8.8",        # Google Public DNS
        "1.1.1.1",        # Cloudflare DNS
        "9.9.9.9",        # Quad9 DNS
        "208.67.222.222"  # OpenDNS
    ],

    # Optional HTTP captive portal / connection check
    "use_http_probe": True,
    "http_probe_url": "http://connectivitycheck.gstatic.com/generate_204",

    # Wi-Fi auto-discovery and reconnect
    "auto_connect_known_wifi": True,
    "wifi_scan_interval_seconds": 30,
    "wifi_reconnect_interval_seconds": 10,
    "wifi_reconnect_failures": 2,
    "wifi_reconnect_retries": 1,
    "wifi_connect_wait_seconds": 5,
    "wifi_failed_cooldown_seconds": 60,
    "saved_wifi_networks": [
        {
            "ssid": "dosen.jarkom",
            "password": ""
        }
    ],

    # Routing metrics (lower metric = higher priority in Linux kernel)
    "metrics": {
        "ethernet_primary": 100,
        "ethernet_standby": 2000,
        "wifi_primary": 50,
        "wifi_standby": 600
    },

    # Logging
    "log_level": "INFO",
    "log_file": "/var/log/net-failover.log"
}


def resolve_config_path(config_path: str = None) -> str:
    """
    Resolve which configuration file path should be used.
    Returns the first existing file, or the explicit/local config.json path.
    """
    if config_path:
        return config_path

    search_paths = [
        os.path.join(os.getcwd(), "config.json"),
        "/etc/net-failover/config.json",
        os.path.expanduser("~/.config/net-failover/config.json")
    ]

    for p in search_paths:
        if p and os.path.isfile(p):
            return p

    return os.path.join(os.getcwd(), "config.json")


def load_config(config_path: str = None) -> Dict[str, Any]:
    """
    Load configuration from path or search default locations.
    Falls back to DEFAULT_CONFIG if no file is found.
    """
    config = json.loads(json.dumps(DEFAULT_CONFIG))

    found_file = resolve_config_path(config_path)
    if found_file and os.path.isfile(found_file):
        try:
            with open(found_file, "r", encoding="utf-8") as f:
                user_cfg = json.load(f)
                # Merge nested dictionaries
                for k, v in user_cfg.items():
                    if isinstance(v, dict) and k in config and isinstance(config[k], dict):
                        config[k].update(v)
                    else:
                        config[k] = v
        except Exception as e:
            print(f"[WARN] Failed to read config file {found_file}: {e}. Using defaults.")

    return config


def save_config(config: Dict[str, Any], config_path: str = None) -> str:
    """
    Save configuration dictionary back to JSON file.
    Returns the path written.
    """
    target_path = resolve_config_path(config_path)
    parent = os.path.dirname(os.path.abspath(target_path))
    if parent and not os.path.exists(parent):
        os.makedirs(parent, exist_ok=True)
    with open(target_path, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)
        f.write("\n")
    return target_path
