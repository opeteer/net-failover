"""
Device Scanner for Network Connectors and Hardware Interfaces.
Discovers physical Ethernet and Wi-Fi adapters dynamically,
checking their hardware status, carrier, IP addresses, and routing info.
"""

import os
import json
import subprocess
from typing import List, Dict, Optional, Any


class NetworkDevice:
    def __init__(
        self,
        name: str,
        device_type: str,  # 'ethernet', 'wifi', or 'other'
        is_wireless: bool,
        operstate: str,
        carrier: bool,
        mac_address: str = "",
        speed_mbps: Optional[int] = None,
        ips: Optional[List[str]] = None,
        gateway: Optional[str] = None,
        metric: Optional[int] = None,
        driver: str = "",
        model: str = ""
    ):
        self.name = name
        self.device_type = device_type
        self.is_wireless = is_wireless
        self.operstate = operstate
        self.carrier = carrier
        self.mac_address = mac_address
        self.speed_mbps = speed_mbps
        self.ips = ips or []
        self.gateway = gateway
        self.metric = metric
        self.driver = driver
        self.model = model

    @property
    def has_ip(self) -> bool:
        return len(self.ips) > 0

    @property
    def is_link_ready(self) -> bool:
        return self.carrier and self.operstate.lower() in ("up", "unknown", "dormant")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "type": self.device_type,
            "is_wireless": self.is_wireless,
            "operstate": self.operstate,
            "carrier": self.carrier,
            "mac_address": self.mac_address,
            "speed_mbps": self.speed_mbps,
            "ips": self.ips,
            "gateway": self.gateway,
            "metric": self.metric,
            "driver": self.driver,
            "model": self.model,
            "is_ready": self.is_link_ready and self.has_ip
        }

    def __repr__(self) -> str:
        return f"<NetworkDevice {self.name} ({self.device_type}) carrier={self.carrier} ips={self.ips} gw={self.gateway} metric={self.metric}>"


class DeviceScanner:
    def __init__(self, preferred_ethernet: str = "", preferred_wifi: str = ""):
        self.preferred_ethernet = preferred_ethernet
        self.preferred_wifi = preferred_wifi
        self._last_devices: Dict[str, NetworkDevice] = {}

    def _read_sysfs(self, path: str, default: str = "") -> str:
        try:
            with open(path, "r", encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            return default

    def _get_driver_and_model(self, iface: str) -> (str, str):
        driver = ""
        model = ""
        driver_path = f"/sys/class/net/{iface}/device/driver"
        if os.path.islink(driver_path):
            driver = os.path.basename(os.readlink(driver_path))

        # Check vendor / product if USB or PCI
        product_path = f"/sys/class/net/{iface}/device/product"
        if os.path.exists(product_path):
            model = self._read_sysfs(product_path)
        return driver, model

    def _query_ip_addresses(self) -> Dict[str, List[str]]:
        addr_map = {}
        try:
            res = subprocess.run(
                ["ip", "-j", "addr", "show"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=True
            )
            data = json.loads(res.stdout)
            for item in data:
                ifname = item.get("ifname")
                v4_list = [
                    a.get("local")
                    for a in item.get("addr_info", [])
                    if a.get("family") == "inet" and a.get("local")
                ]
                addr_map[ifname] = v4_list
        except Exception:
            pass
        return addr_map

    def _query_routes(self) -> Dict[str, Dict[str, Any]]:
        route_map = {}
        try:
            res = subprocess.run(
                ["ip", "-j", "route", "show"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=True
            )
            data = json.loads(res.stdout)
            for r in data:
                if r.get("dst") == "default":
                    dev = r.get("dev")
                    metric = r.get("metric", 0)
                    gw = r.get("gateway")
                    if dev:
                        if dev not in route_map or metric < route_map[dev]["metric"]:
                            route_map[dev] = {
                                "gateway": gw,
                                "metric": metric
                            }
        except Exception:
            pass
        return route_map

    def scan(self) -> List[NetworkDevice]:
        """
        Scan all network interfaces, filtering for physical hardware connectors.
        """
        devices: List[NetworkDevice] = []
        addr_map = self._query_ip_addresses()
        route_map = self._query_routes()

        if not os.path.exists("/sys/class/net"):
            return devices

        for iface in sorted(os.listdir("/sys/class/net")):
            # Ignore loopback and obvious virtuals without hardware backing
            if iface == "lo":
                continue

            device_sysfs = f"/sys/class/net/{iface}/device"
            # Physical hardware interfaces must have a /device link in sysfs
            if not os.path.exists(device_sysfs):
                continue

            wireless_sysfs = f"/sys/class/net/{iface}/wireless"
            is_wireless = os.path.exists(wireless_sysfs)

            # Check operstate and carrier
            operstate = self._read_sysfs(f"/sys/class/net/{iface}/operstate", "unknown")
            carrier_str = self._read_sysfs(f"/sys/class/net/{iface}/carrier", "0")
            carrier = (carrier_str == "1")

            mac_address = self._read_sysfs(f"/sys/class/net/{iface}/address", "")
            speed_str = self._read_sysfs(f"/sys/class/net/{iface}/speed", "")
            speed_mbps = int(speed_str) if speed_str.isdigit() else None

            driver, model = self._get_driver_and_model(iface)

            dev_type = "wifi" if is_wireless else "ethernet"
            ips = addr_map.get(iface, [])

            dev_route = route_map.get(iface, {})
            gateway = dev_route.get("gateway")
            metric = dev_route.get("metric")

            device = NetworkDevice(
                name=iface,
                device_type=dev_type,
                is_wireless=is_wireless,
                operstate=operstate,
                carrier=carrier,
                mac_address=mac_address,
                speed_mbps=speed_mbps,
                ips=ips,
                gateway=gateway,
                metric=metric,
                driver=driver,
                model=model
            )
            devices.append(device)

        self._last_devices = {d.name: d for d in devices}
        return devices

    def check_hotplug_events(self) -> (List[str], List[str]):
        """
        Returns (added_devices, removed_devices) compared to previous scan.
        """
        prev_names = set(self._last_devices.keys())
        current_devices = self.scan()
        curr_names = set(d.name for d in current_devices)

        added = list(curr_names - prev_names)
        removed = list(prev_names - curr_names)
        return added, removed

    def get_candidate_ethernet(self, devices: List[NetworkDevice]) -> Optional[NetworkDevice]:
        """
        Find best Ethernet candidate.
        If preferred_ethernet is set and present, use it.
        Otherwise return first Ethernet with carrier, or first Ethernet overall.
        """
        eth_candidates = [d for d in devices if d.device_type == "ethernet"]
        if not eth_candidates:
            return None

        if self.preferred_ethernet:
            for d in eth_candidates:
                if d.name == self.preferred_ethernet:
                    return d

        # Prioritize with carrier and IP
        for d in eth_candidates:
            if d.carrier and d.has_ip:
                return d

        # Prioritize with carrier
        for d in eth_candidates:
            if d.carrier:
                return d

        return eth_candidates[0]

    def get_candidate_wifi(self, devices: List[NetworkDevice]) -> Optional[NetworkDevice]:
        """
        Find best Wi-Fi candidate.
        If preferred_wifi is set and present, use it.
        Otherwise return first Wi-Fi with carrier, or first Wi-Fi overall.
        """
        wifi_candidates = [d for d in devices if d.is_wireless]
        if not wifi_candidates:
            return None

        if self.preferred_wifi:
            for d in wifi_candidates:
                if d.name == self.preferred_wifi:
                    return d

        # Prioritize with carrier and IP
        for d in wifi_candidates:
            if d.carrier and d.has_ip:
                return d

        # Prioritize with carrier
        for d in wifi_candidates:
            if d.carrier:
                return d

        return wifi_candidates[0]
