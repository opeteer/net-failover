"""
Route Manager.
Manages kernel default route metrics and gateway failover transitions
using iproute2 (ip route).
"""

import subprocess
import json
import logging
from typing import Optional, Dict, Any, List

logger = logging.getLogger("netfailover.route")


class RouteManager:
    def __init__(
        self,
        eth_primary_metric: int = 100,
        eth_standby_metric: int = 2000,
        wifi_primary_metric: int = 50,
        wifi_standby_metric: int = 600,
        dry_run: bool = False
    ):
        self.eth_primary_metric = eth_primary_metric
        self.eth_standby_metric = eth_standby_metric
        self.wifi_primary_metric = wifi_primary_metric
        self.wifi_standby_metric = wifi_standby_metric
        self.dry_run = dry_run
        self.simulated_active: Optional[str] = None

    def get_active_outbound_device(self, target_ip: str = "8.8.8.8") -> Optional[str]:
        """
        Query which interface the Linux kernel actually routes outbound traffic through right now.
        """
        if self.dry_run and self.simulated_active:
            return self.simulated_active

        try:
            res = subprocess.run(
                ["ip", "-j", "route", "get", target_ip],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=True
            )
            data = json.loads(res.stdout)
            if data and len(data) > 0:
                return data[0].get("dev")
        except Exception as e:
            logger.debug(f"Error querying active outbound route: {e}")
        return None

    def get_default_routes(self) -> List[Dict[str, Any]]:
        """
        Get all default routes currently in the kernel routing table.
        """
        routes = []
        try:
            res = subprocess.run(
                ["ip", "-j", "route", "show", "default"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=True
            )
            routes = json.loads(res.stdout)
        except Exception as e:
            logger.debug(f"Error reading default routes: {e}")
        return routes

    def find_interface_gateway(self, iface: str) -> Optional[str]:
        """
        Find gateway IP for a specific interface.
        """
        # 1. Check default routes
        for r in self.get_default_routes():
            if r.get("dev") == iface and r.get("gateway"):
                return r.get("gateway")

        # 2. Check all routes for this device
        try:
            res = subprocess.run(
                ["ip", "-j", "route", "show", "dev", iface],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            )
            for r in json.loads(res.stdout):
                if r.get("gateway"):
                    return r.get("gateway")
        except Exception:
            pass

        # 3. Check nmcli if available
        try:
            res = subprocess.run(
                ["nmcli", "-g", "IP4.GATEWAY", "dev", "show", iface],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            )
            gw = res.stdout.strip()
            if gw and gw != "--":
                return gw
        except Exception:
            pass

        return None

    def _exec_ip_cmd(self, args: List[str]) -> bool:
        cmd = ["ip"] + args
        cmd_str = " ".join(cmd)
        if self.dry_run:
            logger.info(f"[DRY-RUN] Executing: {cmd_str}")
            return True

        try:
            res = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            )
            if res.returncode != 0:
                err = res.stderr.strip()
                # Ignore 'File exists' or 'No such process' for idempotent changes
                if "File exists" in err or "No such process" in err:
                    logger.debug(f"Command '{cmd_str}' notice: {err}")
                    return True
                logger.error(f"Failed '{cmd_str}': {err}")
                return False
            return True
        except Exception as e:
            logger.error(f"Exception executing '{cmd_str}': {e}")
            return False

    def flush_route_cache(self):
        self._exec_ip_cmd(["route", "flush", "cache"])

    def switch_to_wifi(
        self,
        wifi_dev: str,
        wifi_gw: Optional[str] = None,
        eth_dev: Optional[str] = None,
        eth_gw: Optional[str] = None
    ) -> bool:
        """
        Perform failover: make Wi-Fi the highest priority default gateway.
        """
        logger.info(f"==> Initiating FAILOVER to Wi-Fi adapter: {wifi_dev}")

        if not wifi_gw:
            wifi_gw = self.find_interface_gateway(wifi_dev)

        if not wifi_gw:
            logger.error(f"Cannot switch to {wifi_dev}: No gateway found!")
            return False

        # 1. Set Wi-Fi default route with highest priority (lowest metric)
        ok1 = self._exec_ip_cmd([
            "route", "replace", "default",
            "via", wifi_gw,
            "dev", wifi_dev,
            "metric", str(self.wifi_primary_metric)
        ])

        # 2. Lower Ethernet priority (raise metric) if Ethernet exists
        if eth_dev:
            if not eth_gw:
                eth_gw = self.find_interface_gateway(eth_dev)
            if eth_gw:
                self._exec_ip_cmd([
                    "route", "replace", "default",
                    "via", eth_gw,
                    "dev", eth_dev,
                    "metric", str(self.eth_standby_metric)
                ])

        self.flush_route_cache()
        if self.dry_run:
            self.simulated_active = wifi_dev
        logger.info(f"==> Successfully switched default route to Wi-Fi ({wifi_dev}) metric {self.wifi_primary_metric}")
        return ok1

    def switch_to_ethernet(
        self,
        eth_dev: str,
        eth_gw: Optional[str] = None,
        wifi_dev: Optional[str] = None,
        wifi_gw: Optional[str] = None
    ) -> bool:
        """
        Perform failback: restore Ethernet as primary default gateway.
        """
        logger.info(f"==> Initiating FAILBACK to Ethernet interface: {eth_dev}")

        if not eth_gw:
            eth_gw = self.find_interface_gateway(eth_dev)

        if not eth_gw:
            logger.error(f"Cannot switch to {eth_dev}: No gateway found!")
            return False

        # 1. Restore Ethernet default route with high priority (metric 100)
        ok1 = self._exec_ip_cmd([
            "route", "replace", "default",
            "via", eth_gw,
            "dev", eth_dev,
            "metric", str(self.eth_primary_metric)
        ])

        # 2. Remove temporary high-priority Wi-Fi route or reset metric to standby
        if wifi_dev:
            # Delete temporary metric 50 if present
            self._exec_ip_cmd([
                "route", "del", "default",
                "dev", wifi_dev,
                "metric", str(self.wifi_primary_metric)
            ])
            # Ensure standby metric is in place
            if not wifi_gw:
                wifi_gw = self.find_interface_gateway(wifi_dev)
            if wifi_gw:
                self._exec_ip_cmd([
                    "route", "replace", "default",
                    "via", wifi_gw,
                    "dev", wifi_dev,
                    "metric", str(self.wifi_standby_metric)
                ])

        self.flush_route_cache()
        if self.dry_run:
            self.simulated_active = eth_dev
        logger.info(f"==> Successfully restored default route to Ethernet ({eth_dev}) metric {self.eth_primary_metric}")
        return ok1
