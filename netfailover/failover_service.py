"""
Failover Service Engine.
Coordinates device discovery, parallel health checks, debounced state transitions,
automatic route switching between Ethernet and Wi-Fi adapters,
and automatic Wi-Fi reconnection / multi-SSID fallback when Wi-Fi drops.
"""

import time
import logging
import threading
from enum import Enum
from typing import Dict, Any, Optional, List, Callable
from datetime import datetime

from .device_scanner import DeviceScanner, NetworkDevice
from .wifi_scanner import WifiManager
from .health_checker import HealthChecker, InterfaceHealth
from .route_manager import RouteManager

logger = logging.getLogger("netfailover.service")


class ServiceState(Enum):
    INITIALIZING = "INITIALIZING"
    ETHERNET_PRIMARY = "ETHERNET_PRIMARY"
    FAILOVER_WIFI = "FAILOVER_WIFI"
    ALL_DOWN = "ALL_DOWN"


class FailoverEvent:
    def __init__(self, event_type: str, message: str, details: Optional[Dict[str, Any]] = None):
        self.timestamp = datetime.now()
        self.event_type = event_type
        self.message = message
        self.details = details or {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "timestamp": self.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
            "event_type": self.event_type,
            "message": self.message,
            "details": self.details
        }

    def __repr__(self) -> str:
        return f"[{self.timestamp.strftime('%H:%M:%S')}] [{self.event_type}] {self.message}"


class FailoverService:
    def __init__(self, config: Dict[str, Any], dry_run: bool = False):
        self.config = config
        self.dry_run = dry_run

        self.device_scanner = DeviceScanner(
            preferred_ethernet=config.get("preferred_ethernet_interface", ""),
            preferred_wifi=config.get("preferred_wifi_interface", "")
        )

        self.wifi_manager = WifiManager(
            saved_networks=config.get("saved_wifi_networks", []),
            dry_run=dry_run
        )

        self.health_checker = HealthChecker(
            ping_targets=config.get("ping_targets", ["8.8.8.8", "1.1.1.1"]),
            timeout_seconds=config.get("probe_timeout_seconds", 2.0),
            use_http_probe=config.get("use_http_probe", True),
            http_url=config.get("http_probe_url", "http://connectivitycheck.gstatic.com/generate_204")
        )

        metrics_cfg = config.get("metrics", {})
        self.route_manager = RouteManager(
            eth_primary_metric=metrics_cfg.get("ethernet_primary", 100),
            eth_standby_metric=metrics_cfg.get("ethernet_standby", 2000),
            wifi_primary_metric=metrics_cfg.get("wifi_primary", 50),
            wifi_standby_metric=metrics_cfg.get("wifi_standby", 600),
            dry_run=dry_run
        )

        self.check_interval = config.get("check_interval_seconds", 3)
        self.failover_threshold = config.get("failover_consecutive_failures", 2)
        self.failback_threshold = config.get("failback_consecutive_successes", 3)
        self.auto_connect_wifi = config.get("auto_connect_known_wifi", True)
        self.wifi_scan_interval = config.get("wifi_scan_interval_seconds", 30)
        self.wifi_reconnect_interval = config.get("wifi_reconnect_interval_seconds", 10)
        self.wifi_reconnect_threshold = config.get("wifi_reconnect_failures", 2)
        self.wifi_reconnect_retries = config.get("wifi_reconnect_retries", 1)
        self.wifi_connect_wait_seconds = config.get("wifi_connect_wait_seconds", 5)
        self.wifi_failed_cooldown_seconds = config.get("wifi_failed_cooldown_seconds", 60)

        # Runtime state
        self.state = ServiceState.INITIALIZING
        self.active_interface: Optional[str] = None
        self.eth_failure_count = 0
        self.eth_success_count = 0
        self.wifi_failure_count = 0
        self.current_wifi_ssid: Optional[str] = None
        self.events: List[FailoverEvent] = []
        self._max_events = 50

        self.devices: List[NetworkDevice] = []
        self.current_eth: Optional[NetworkDevice] = None
        self.current_wifi: Optional[NetworkDevice] = None
        self.health_status: Dict[str, InterfaceHealth] = {}

        self._running = False
        self._lock = threading.Lock()
        self._last_wifi_scan = 0.0
        self._last_wifi_reconnect = 0.0
        self.callbacks: List[Callable[[ServiceState, str], None]] = []

    def add_event(self, event_type: str, message: str, details: Optional[Dict[str, Any]] = None):
        evt = FailoverEvent(event_type, message, details)
        with self._lock:
            self.events.append(evt)
            if len(self.events) > self._max_events:
                self.events.pop(0)
        logger.info(f"[{event_type}] {message}")

    def register_callback(self, cb: Callable[[ServiceState, str], None]):
        self.callbacks.append(cb)

    def _notify_callbacks(self, state: ServiceState, msg: str):
        for cb in self.callbacks:
            try:
                cb(state, msg)
            except Exception:
                pass

    def update_hardware(self):
        """
        Scan hardware devices and identify candidates.
        """
        added, removed = self.device_scanner.check_hotplug_events()
        if added:
            self.add_event("HOTPLUG_ADDED", f"New network interface(s) detected: {', '.join(added)}")
        if removed:
            self.add_event("HOTPLUG_REMOVED", f"Network interface(s) removed: {', '.join(removed)}")

        self.devices = self.device_scanner.scan()
        self.current_eth = self.device_scanner.get_candidate_ethernet(self.devices)
        self.current_wifi = self.device_scanner.get_candidate_wifi(self.devices)

    def _activate_wifi_route(self) -> bool:
        if not self.current_wifi:
            return False
        return self.route_manager.switch_to_wifi(
            wifi_dev=self.current_wifi.name,
            wifi_gw=self.current_wifi.gateway,
            eth_dev=self.current_eth.name if self.current_eth else None,
            eth_gw=self.current_eth.gateway if self.current_eth else None
        )

    def _activate_ethernet_route(self) -> bool:
        if not self.current_eth:
            return False
        return self.route_manager.switch_to_ethernet(
            eth_dev=self.current_eth.name,
            eth_gw=self.current_eth.gateway,
            wifi_dev=self.current_wifi.name if self.current_wifi else None,
            wifi_gw=self.current_wifi.gateway if self.current_wifi else None
        )

    def _attempt_wifi_recovery(self) -> bool:
        """
        Attempt to reconnect the dropped Wi-Fi network, and if unavailable or
        without internet, fall back to other known/saved Wi-Fi networks.
        """
        if not self.current_wifi or not self.auto_connect_wifi:
            return False

        wifi_name = self.current_wifi.name
        now = time.time()
        self._last_wifi_reconnect = now
        self._last_wifi_scan = now

        prev_ssid = self.current_wifi_ssid or self.wifi_manager.last_connected_ssid
        self.add_event(
            "WIFI_RECONNECTING",
            f"Attempting Wi-Fi reconnect/fallback on {wifi_name}"
            + (f" (last SSID: '{prev_ssid}')" if prev_ssid else "")
        )

        def _check_wifi_internet(iface: str) -> bool:
            health = self.health_checker.check_interface(iface)
            return bool(health and health.is_healthy)

        ok, new_ssid, msg = self.wifi_manager.reconnect_or_fallback(
            wifi_iface=wifi_name,
            last_ssid=prev_ssid,
            health_check_fn=_check_wifi_internet,
            max_same_retries=self.wifi_reconnect_retries,
            connect_wait_seconds=self.wifi_connect_wait_seconds,
            cooldown_seconds=self.wifi_failed_cooldown_seconds
        )

        if ok:
            self.current_wifi_ssid = new_ssid
            self.wifi_failure_count = 0
            # Refresh device state so newly assigned IP/gateway is picked up
            self.update_hardware()
            if prev_ssid and new_ssid and new_ssid != prev_ssid:
                self.add_event(
                    "WIFI_SWITCHED",
                    f"Switched Wi-Fi on {wifi_name} from '{prev_ssid}' to '{new_ssid}'",
                    details={"previous_ssid": prev_ssid, "new_ssid": new_ssid}
                )
            else:
                self.add_event(
                    "WIFI_RECONNECTED",
                    f"{msg} on {wifi_name}",
                    details={"ssid": new_ssid}
                )
            return True

        self.add_event(
            "WIFI_RECOVERY_FAILED",
            f"Wi-Fi reconnect/fallback failed on {wifi_name}: {msg}"
        )
        return False

    def step(self):
        """
        Execute one iteration of the failover detection and switching loop.
        """
        self.update_hardware()

        now = time.time()
        # Periodic background Wi-Fi standby reconnect while Ethernet is primary
        if (
            self.state == ServiceState.ETHERNET_PRIMARY
            and self.current_wifi
            and self.auto_connect_wifi
        ):
            if now - self._last_wifi_scan > self.wifi_scan_interval:
                self._last_wifi_scan = now
                if not self.current_wifi.carrier or not self.current_wifi.has_ip:
                    reconnected = self.wifi_manager.auto_reconnect(self.current_wifi.name)
                    if reconnected:
                        self.current_wifi_ssid = (
                            self.wifi_manager.last_connected_ssid
                            or self.wifi_manager.get_connected_ssid(self.current_wifi.name)
                        )
                        self.add_event(
                            "WIFI_RECONNECTED",
                            f"Reconnected standby Wi-Fi on {self.current_wifi.name}"
                            + (f" ('{self.current_wifi_ssid}')" if self.current_wifi_ssid else "")
                        )

        # Determine which interfaces need probing
        probe_ifaces = []
        eth_name = self.current_eth.name if self.current_eth else None
        wifi_name = self.current_wifi.name if self.current_wifi else None

        if self.current_eth and self.current_eth.is_link_ready:
            probe_ifaces.append(self.current_eth.name)
        if self.current_wifi and self.current_wifi.is_link_ready:
            probe_ifaces.append(self.current_wifi.name)

        # Run health checks in parallel
        health_results = self.health_checker.check_interfaces_parallel(probe_ifaces)
        with self._lock:
            self.health_status = health_results

        eth_health = health_results.get(eth_name) if eth_name else None
        wifi_health = health_results.get(wifi_name) if wifi_name else None

        eth_ok = bool(eth_health and eth_health.is_healthy)
        wifi_ok = bool(wifi_health and wifi_health.is_healthy)

        # Track connected SSID while Wi-Fi is up
        if wifi_ok and self.current_wifi and self.auto_connect_wifi:
            ssid = self.wifi_manager.get_connected_ssid(self.current_wifi.name)
            if ssid:
                self.current_wifi_ssid = ssid

        # Update actual outbound interface detected by kernel
        actual_active = self.route_manager.get_active_outbound_device()
        self.active_interface = actual_active

        # STATE MACHINE TRANSITIONS
        if self.state == ServiceState.INITIALIZING:
            if eth_ok:
                self.state = ServiceState.ETHERNET_PRIMARY
                self._activate_ethernet_route()
                self.active_interface = eth_name
                self.add_event("INIT_SUCCESS", f"Ethernet ({eth_name}) online and established as primary")
            elif wifi_ok:
                self.state = ServiceState.FAILOVER_WIFI
                self._activate_wifi_route()
                self.active_interface = wifi_name
                self.add_event("INIT_FAILOVER", f"Ethernet offline on start; Wi-Fi ({wifi_name}) established as primary")
            elif self.current_wifi and self.auto_connect_wifi and self._attempt_wifi_recovery():
                self.state = ServiceState.FAILOVER_WIFI
                self._activate_wifi_route()
                self.active_interface = self.current_wifi.name if self.current_wifi else wifi_name
                self.add_event(
                    "INIT_FAILOVER",
                    f"Ethernet offline on start; connected Wi-Fi ({self.active_interface}) to '{self.current_wifi_ssid}'"
                )
            else:
                self.state = ServiceState.ALL_DOWN
                self.add_event("INIT_WARNING", "Neither Ethernet nor Wi-Fi currently has internet connectivity")

        elif self.state == ServiceState.ETHERNET_PRIMARY:
            if eth_ok:
                if self.eth_failure_count > 0:
                    logger.info(f"Ethernet probe succeeded. Resetting failure count from {self.eth_failure_count}.")
                self.eth_failure_count = 0
            else:
                self.eth_failure_count += 1
                reason = eth_health.error if eth_health else "No carrier / interface linkdown"
                logger.warning(f"Ethernet probe failed ({self.eth_failure_count}/{self.failover_threshold}): {reason}")

                if self.eth_failure_count >= self.failover_threshold:
                    self.add_event(
                        "ETHERNET_LOST",
                        f"Ethernet ({eth_name}) lost internet access after {self.eth_failure_count} failed checks"
                    )
                    # Check if Wi-Fi is ready, or attempt Wi-Fi reconnect/fallback
                    wifi_ready = wifi_ok
                    if not wifi_ready and self.current_wifi and self.auto_connect_wifi:
                        wifi_ready = self._attempt_wifi_recovery()
                        wifi_name = self.current_wifi.name if self.current_wifi else wifi_name

                    if wifi_ready:
                        ok = self._activate_wifi_route()
                        if ok:
                            self.state = ServiceState.FAILOVER_WIFI
                            self.active_interface = wifi_name
                            self.eth_failure_count = 0
                            self.eth_success_count = 0
                            self.wifi_failure_count = 0
                            self.add_event("FAILOVER_TRIGGERED", f"Switched default route to Wi-Fi adapter ({wifi_name})")
                            self._notify_callbacks(self.state, f"Failover to {wifi_name}")
                    else:
                        self.state = ServiceState.ALL_DOWN
                        self.add_event("ALL_DOWN", "Ethernet failed and Wi-Fi adapter has no internet connectivity!")
                        self._notify_callbacks(self.state, "All connections down")

        elif self.state == ServiceState.FAILOVER_WIFI:
            # We are on Wi-Fi. Check if Ethernet recovered!
            if eth_ok:
                self.eth_success_count += 1
                logger.info(f"Ethernet recovery probe passed ({self.eth_success_count}/{self.failback_threshold})")

                if self.eth_success_count >= self.failback_threshold:
                    self.add_event(
                        "ETHERNET_RECOVERED",
                        f"Ethernet ({eth_name}) verified online after {self.eth_success_count} successful checks"
                    )
                    ok = self._activate_ethernet_route()
                    if ok:
                        self.state = ServiceState.ETHERNET_PRIMARY
                        self.active_interface = eth_name
                        self.eth_failure_count = 0
                        self.eth_success_count = 0
                        self.wifi_failure_count = 0
                        self.add_event("FAILBACK_TRIGGERED", f"Restored default route back to Ethernet ({eth_name})")
                        self._notify_callbacks(self.state, f"Failback to {eth_name}")
                        return
            else:
                self.eth_success_count = 0

            # Verify Wi-Fi connectivity; if dropped, retry current Wi-Fi and fallback to other known Wi-Fi networks
            if wifi_ok:
                if self.wifi_failure_count > 0:
                    logger.info(f"Wi-Fi probe succeeded. Resetting Wi-Fi failure count from {self.wifi_failure_count}.")
                self.wifi_failure_count = 0
            else:
                hard_wifi_loss = (
                    not self.current_wifi
                    or not self.current_wifi.is_link_ready
                    or not self.current_wifi.has_ip
                )
                self.wifi_failure_count += 1
                reason = wifi_health.error if wifi_health else "No carrier / disconnected"
                logger.warning(
                    f"Wi-Fi probe failed ({self.wifi_failure_count}/{self.wifi_reconnect_threshold}): {reason}"
                )

                if hard_wifi_loss or self.wifi_failure_count >= self.wifi_reconnect_threshold:
                    self.add_event(
                        "WIFI_LOST",
                        f"Wi-Fi adapter ({wifi_name}) lost connectivity while in failover mode!"
                    )
                    if self.current_wifi and self.auto_connect_wifi and self._attempt_wifi_recovery():
                        wifi_name = self.current_wifi.name if self.current_wifi else wifi_name
                        self._activate_wifi_route()
                        self.active_interface = wifi_name
                        self.state = ServiceState.FAILOVER_WIFI
                        self._notify_callbacks(
                            self.state,
                            f"Wi-Fi recovered on {wifi_name} ({self.current_wifi_ssid or 'unknown'})"
                        )
                    else:
                        self.state = ServiceState.ALL_DOWN
                        self.wifi_failure_count = 0
                        self._notify_callbacks(self.state, "Wi-Fi lost during failover")

        elif self.state == ServiceState.ALL_DOWN:
            # Continuously search for any connector that works
            if eth_ok:
                self.add_event("RECOVERY", f"Ethernet ({eth_name}) gained internet access!")
                self._activate_ethernet_route()
                self.state = ServiceState.ETHERNET_PRIMARY
                self.active_interface = eth_name
                self.eth_failure_count = 0
                self.wifi_failure_count = 0
                self._notify_callbacks(self.state, f"Recovered on {eth_name}")
            elif wifi_ok:
                self.add_event("RECOVERY", f"Wi-Fi adapter ({wifi_name}) gained internet access!")
                self._activate_wifi_route()
                self.state = ServiceState.FAILOVER_WIFI
                self.active_interface = wifi_name
                self.wifi_failure_count = 0
                self._notify_callbacks(self.state, f"Recovered on {wifi_name}")
            elif (
                self.current_wifi
                and self.auto_connect_wifi
                and (now - self._last_wifi_reconnect >= self.wifi_reconnect_interval)
            ):
                if self._attempt_wifi_recovery():
                    wifi_name = self.current_wifi.name if self.current_wifi else wifi_name
                    self._activate_wifi_route()
                    self.state = ServiceState.FAILOVER_WIFI
                    self.active_interface = wifi_name
                    self.add_event(
                        "RECOVERY",
                        f"Wi-Fi adapter ({wifi_name}) recovered on '{self.current_wifi_ssid}'!"
                    )
                    self._notify_callbacks(
                        self.state,
                        f"Recovered on {wifi_name} ({self.current_wifi_ssid or 'unknown'})"
                    )

    def run(self):
        """
        Run the main monitoring loop indefinitely.
        """
        self._running = True
        logger.info("Starting Network Failover Service...")
        self.add_event("SERVICE_START", "Network Failover Service started")

        try:
            while self._running:
                self.step()
                time.sleep(self.check_interval)
        except KeyboardInterrupt:
            logger.info("Service stopping due to KeyboardInterrupt...")
        finally:
            self.stop()

    def stop(self):
        self._running = False
        self.add_event("SERVICE_STOP", "Network Failover Service stopped")
        logger.info("Network Failover Service stopped.")

    def get_summary(self) -> Dict[str, Any]:
        """
        Return structured status summary of the service.
        """
        with self._lock:
            return {
                "state": self.state.value,
                "active_interface": self.active_interface,
                "current_wifi_ssid": self.current_wifi_ssid,
                "ethernet_device": self.current_eth.to_dict() if self.current_eth else None,
                "wifi_device": self.current_wifi.to_dict() if self.current_wifi else None,
                "all_hardware_devices": [d.to_dict() for d in self.devices],
                "health_status": {k: v.to_dict() for k, v in self.health_status.items()},
                "eth_failure_count": self.eth_failure_count,
                "eth_success_count": self.eth_success_count,
                "wifi_failure_count": self.wifi_failure_count,
                "recent_events": [e.to_dict() for e in self.events]
            }
