"""
Automated Unit and Simulation Tests for NetFailover.
Tests state machine transitions, failover logic, debounce thresholds,
and recovery mechanisms.
"""

import tempfile
import unittest
from unittest.mock import MagicMock, patch
import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from netfailover.config import load_config, save_config
from netfailover.failover_service import FailoverService, ServiceState
from netfailover.device_scanner import NetworkDevice
from netfailover.health_checker import InterfaceHealth
from netfailover.wifi_scanner import WifiManager, WifiNetwork


class TestNetFailover(unittest.TestCase):

    def setUp(self):
        self.config = {
            "check_interval_seconds": 1,
            "probe_timeout_seconds": 1,
            "failover_consecutive_failures": 2,
            "failback_consecutive_successes": 3,
            "ping_targets": ["8.8.8.8"],
            "use_http_probe": False,
            "auto_connect_known_wifi": False,
            "metrics": {
                "ethernet_primary": 100,
                "ethernet_standby": 2000,
                "wifi_primary": 50,
                "wifi_standby": 600
            }
        }
        self.service = FailoverService(self.config, dry_run=True)

        self.mock_eth = NetworkDevice(
            name="enp2s0",
            device_type="ethernet",
            is_wireless=False,
            operstate="up",
            carrier=True,
            ips=["172.23.29.103"],
            gateway="172.23.29.126",
            metric=100
        )
        self.mock_wifi = NetworkDevice(
            name="wlxaca7f178a7ee",
            device_type="wifi",
            is_wireless=True,
            operstate="up",
            carrier=True,
            ips=["172.23.29.100"],
            gateway="172.23.29.126",
            metric=600
        )

    def test_initialization_with_ethernet_online(self):
        """Test initial state transitions to ETHERNET_PRIMARY when Ethernet is healthy."""
        self.service.device_scanner.scan = MagicMock(return_value=[self.mock_eth, self.mock_wifi])
        self.service.health_checker.check_interfaces_parallel = MagicMock(return_value={
            "enp2s0": InterfaceHealth("enp2s0", is_healthy=True, latency_ms=25.0, target="8.8.8.8"),
            "wlxaca7f178a7ee": InterfaceHealth("wlxaca7f178a7ee", is_healthy=True, latency_ms=80.0, target="8.8.8.8")
        })

        self.service.step()
        self.assertEqual(self.service.state, ServiceState.ETHERNET_PRIMARY)
        self.assertEqual(self.service.active_interface, "enp2s0")

    def test_failover_to_wifi_after_consecutive_failures(self):
        """Test Ethernet failure triggers failover to Wi-Fi only after reaching threshold."""
        self.service.device_scanner.scan = MagicMock(return_value=[self.mock_eth, self.mock_wifi])

        # Step 1: Normal startup
        self.service.health_checker.check_interfaces_parallel = MagicMock(return_value={
            "enp2s0": InterfaceHealth("enp2s0", is_healthy=True, latency_ms=25.0),
            "wlxaca7f178a7ee": InterfaceHealth("wlxaca7f178a7ee", is_healthy=True, latency_ms=80.0)
        })
        self.service.step()
        self.assertEqual(self.service.state, ServiceState.ETHERNET_PRIMARY)

        # Step 2: First Ethernet failure (threshold is 2, so should remain ETHERNET_PRIMARY)
        self.service.health_checker.check_interfaces_parallel = MagicMock(return_value={
            "enp2s0": InterfaceHealth("enp2s0", is_healthy=False, error="timeout"),
            "wlxaca7f178a7ee": InterfaceHealth("wlxaca7f178a7ee", is_healthy=True, latency_ms=80.0)
        })
        self.service.step()
        self.assertEqual(self.service.state, ServiceState.ETHERNET_PRIMARY)
        self.assertEqual(self.service.eth_failure_count, 1)

        # Step 3: Second Ethernet failure (threshold reached -> triggers FAILOVER_WIFI!)
        self.service.step()
        self.assertEqual(self.service.state, ServiceState.FAILOVER_WIFI)
        self.assertEqual(self.service.active_interface, "wlxaca7f178a7ee")

        # Verify event was recorded
        event_types = [e.event_type for e in self.service.events]
        self.assertIn("FAILOVER_TRIGGERED", event_types)

    def test_failback_to_ethernet_after_consecutive_successes(self):
        """Test Ethernet recovery switches back to Ethernet after 3 consecutive successes."""
        self.service.device_scanner.scan = MagicMock(return_value=[self.mock_eth, self.mock_wifi])

        # Start directly in FAILOVER_WIFI state
        self.service.state = ServiceState.FAILOVER_WIFI
        self.service.active_interface = "wlxaca7f178a7ee"

        # Mock Ethernet succeeding, Wi-Fi healthy
        healthy_eth = {
            "enp2s0": InterfaceHealth("enp2s0", is_healthy=True, latency_ms=20.0),
            "wlxaca7f178a7ee": InterfaceHealth("wlxaca7f178a7ee", is_healthy=True, latency_ms=75.0)
        }
        self.service.health_checker.check_interfaces_parallel = MagicMock(return_value=healthy_eth)

        # Step 1: 1st success
        self.service.step()
        self.assertEqual(self.service.state, ServiceState.FAILOVER_WIFI)
        self.assertEqual(self.service.eth_success_count, 1)

        # Step 2: 2nd success
        self.service.step()
        self.assertEqual(self.service.state, ServiceState.FAILOVER_WIFI)
        self.assertEqual(self.service.eth_success_count, 2)

        # Step 3: 3rd success (threshold reached -> FAILBACK to Ethernet!)
        self.service.step()
        self.assertEqual(self.service.state, ServiceState.ETHERNET_PRIMARY)
        self.assertEqual(self.service.active_interface, "enp2s0")

        event_types = [e.event_type for e in self.service.events]
        self.assertIn("FAILBACK_TRIGGERED", event_types)

    def test_intermittent_ethernet_glitch_does_not_flap(self):
        """Verify that 1 failed packet followed by a good one does not trigger failover (anti-flapping)."""
        self.service.device_scanner.scan = MagicMock(return_value=[self.mock_eth, self.mock_wifi])

        # Initial online
        self.service.health_checker.check_interfaces_parallel = MagicMock(return_value={
            "enp2s0": InterfaceHealth("enp2s0", is_healthy=True),
            "wlxaca7f178a7ee": InterfaceHealth("wlxaca7f178a7ee", is_healthy=True)
        })
        self.service.step()
        self.assertEqual(self.service.state, ServiceState.ETHERNET_PRIMARY)

        # 1 glitch
        self.service.health_checker.check_interfaces_parallel = MagicMock(return_value={
            "enp2s0": InterfaceHealth("enp2s0", is_healthy=False),
            "wlxaca7f178a7ee": InterfaceHealth("wlxaca7f178a7ee", is_healthy=True)
        })
        self.service.step()
        self.assertEqual(self.service.eth_failure_count, 1)
        self.assertEqual(self.service.state, ServiceState.ETHERNET_PRIMARY)

        # Recover immediately
        self.service.health_checker.check_interfaces_parallel = MagicMock(return_value={
            "enp2s0": InterfaceHealth("enp2s0", is_healthy=True),
            "wlxaca7f178a7ee": InterfaceHealth("wlxaca7f178a7ee", is_healthy=True)
        })
        self.service.step()
        self.assertEqual(self.service.eth_failure_count, 0)
        self.assertEqual(self.service.state, ServiceState.ETHERNET_PRIMARY)

    def test_wifi_drop_in_failover_triggers_immediate_reconnect_and_switch(self):
        """When running on Wi-Fi and connection drops, service retries and switches to another known Wi-Fi."""
        cfg = dict(self.config)
        cfg["auto_connect_known_wifi"] = True
        cfg["wifi_reconnect_failures"] = 2
        cfg["saved_wifi_networks"] = [
            {"ssid": "dosen.jarkom", "password": ""},
            {"ssid": "OfficeBackup", "password": "secret123"}
        ]
        service = FailoverService(cfg, dry_run=True)
        service.state = ServiceState.FAILOVER_WIFI
        service.active_interface = "wlxaca7f178a7ee"
        service.current_wifi_ssid = "dosen.jarkom"

        disconnected_wifi = NetworkDevice(
            name="wlxaca7f178a7ee",
            device_type="wifi",
            is_wireless=True,
            operstate="down",
            carrier=False,
            ips=[],
            gateway=None,
            metric=None
        )
        reconnected_wifi = NetworkDevice(
            name="wlxaca7f178a7ee",
            device_type="wifi",
            is_wireless=True,
            operstate="up",
            carrier=True,
            ips=["192.168.1.50"],
            gateway="192.168.1.1",
            metric=600
        )

        # First scan sees Wi-Fi disconnected; after recovery, update_hardware sees reconnected Wi-Fi
        service.device_scanner.scan = MagicMock(
            side_effect=[
                [self.mock_eth, disconnected_wifi],  # check_hotplug_events in step
                [self.mock_eth, disconnected_wifi],  # scan in step
                [self.mock_eth, reconnected_wifi],   # check_hotplug_events in _attempt_wifi_recovery
                [self.mock_eth, reconnected_wifi],   # scan in _attempt_wifi_recovery
            ]
        )
        service.health_checker.check_interfaces_parallel = MagicMock(return_value={
            "enp2s0": InterfaceHealth("enp2s0", is_healthy=False, error="timeout")
        })
        service.wifi_manager.reconnect_or_fallback = MagicMock(
            return_value=(True, "OfficeBackup", "Switched Wi-Fi to known network 'OfficeBackup'")
        )

        service.step()

        service.wifi_manager.reconnect_or_fallback.assert_called_once()
        self.assertEqual(service.state, ServiceState.FAILOVER_WIFI)
        self.assertEqual(service.current_wifi_ssid, "OfficeBackup")
        self.assertEqual(service.active_interface, "wlxaca7f178a7ee")
        event_types = [e.event_type for e in service.events]
        self.assertIn("WIFI_LOST", event_types)
        self.assertIn("WIFI_SWITCHED", event_types)

    def test_wifi_no_internet_debounces_then_recovers(self):
        """When Wi-Fi stays associated but loses internet, service debounces then runs reconnect/fallback."""
        cfg = dict(self.config)
        cfg["auto_connect_known_wifi"] = True
        cfg["wifi_reconnect_failures"] = 2
        service = FailoverService(cfg, dry_run=True)
        service.state = ServiceState.FAILOVER_WIFI
        service.active_interface = "wlxaca7f178a7ee"
        service.current_wifi_ssid = "dosen.jarkom"

        service.device_scanner.scan = MagicMock(return_value=[self.mock_eth, self.mock_wifi])
        service.health_checker.check_interfaces_parallel = MagicMock(return_value={
            "enp2s0": InterfaceHealth("enp2s0", is_healthy=False, error="timeout"),
            "wlxaca7f178a7ee": InterfaceHealth("wlxaca7f178a7ee", is_healthy=False, error="no internet")
        })
        service.wifi_manager.reconnect_or_fallback = MagicMock(
            return_value=(True, "dosen.jarkom", "Reconnected to Wi-Fi 'dosen.jarkom'")
        )

        # 1st failure: below threshold (2), no reconnect yet
        service.step()
        self.assertEqual(service.wifi_failure_count, 1)
        service.wifi_manager.reconnect_or_fallback.assert_not_called()

        # 2nd failure: hits threshold -> reconnect/fallback triggered
        service.step()
        service.wifi_manager.reconnect_or_fallback.assert_called_once()
        self.assertEqual(service.state, ServiceState.FAILOVER_WIFI)
        self.assertEqual(service.wifi_failure_count, 0)
        event_types = [e.event_type for e in service.events]
        self.assertIn("WIFI_RECONNECTED", event_types)

    def test_all_down_retries_wifi_recovery_periodically(self):
        """When in ALL_DOWN, service periodically retries Wi-Fi reconnect/fallback and recovers."""
        cfg = dict(self.config)
        cfg["auto_connect_known_wifi"] = True
        cfg["wifi_reconnect_interval_seconds"] = 0
        service = FailoverService(cfg, dry_run=True)
        service.state = ServiceState.ALL_DOWN

        service.device_scanner.scan = MagicMock(return_value=[self.mock_eth, self.mock_wifi])
        service.health_checker.check_interfaces_parallel = MagicMock(return_value={
            "enp2s0": InterfaceHealth("enp2s0", is_healthy=False, error="down"),
            "wlxaca7f178a7ee": InterfaceHealth("wlxaca7f178a7ee", is_healthy=False, error="down")
        })
        service.wifi_manager.reconnect_or_fallback = MagicMock(
            return_value=(True, "BackupNet", "Switched Wi-Fi to known network 'BackupNet'")
        )

        service.step()
        service.wifi_manager.reconnect_or_fallback.assert_called_once()
        self.assertEqual(service.state, ServiceState.FAILOVER_WIFI)
        self.assertEqual(service.current_wifi_ssid, "BackupNet")

    def test_ethernet_failover_attempts_wifi_recovery_when_wifi_is_down(self):
        """When Ethernet fails and standby Wi-Fi is down, service attempts Wi-Fi recovery before ALL_DOWN."""
        cfg = dict(self.config)
        cfg["auto_connect_known_wifi"] = True
        cfg["failover_consecutive_failures"] = 1
        service = FailoverService(cfg, dry_run=True)
        service.state = ServiceState.ETHERNET_PRIMARY
        service.active_interface = "enp2s0"

        service.device_scanner.scan = MagicMock(return_value=[self.mock_eth, self.mock_wifi])
        service.health_checker.check_interfaces_parallel = MagicMock(return_value={
            "enp2s0": InterfaceHealth("enp2s0", is_healthy=False, error="down"),
            "wlxaca7f178a7ee": InterfaceHealth("wlxaca7f178a7ee", is_healthy=False, error="down")
        })
        service.wifi_manager.reconnect_or_fallback = MagicMock(
            return_value=(True, "BackupNet", "Switched Wi-Fi to known network 'BackupNet'")
        )

        service.step()
        service.wifi_manager.reconnect_or_fallback.assert_called_once()
        self.assertEqual(service.state, ServiceState.FAILOVER_WIFI)
        self.assertEqual(service.current_wifi_ssid, "BackupNet")


class TestWifiManagerFallback(unittest.TestCase):

    def _make_networks(self, specs):
        return [
            WifiNetwork(bssid=f"AA:BB:CC:DD:EE:0{i}", ssid=ssid, signal=sig, channel=6, security="WPA2")
            for i, (ssid, sig) in enumerate(specs)
        ]

    def test_retries_current_ssid_then_falls_back_to_saved_wifi_with_password(self):
        """Retries current SSID first; if it has no internet, falls back to another saved SSID with its password."""
        mgr = WifiManager(
            saved_networks=[
                {"ssid": "dosen.jarkom", "password": ""},
                {"ssid": "BackupWiFi", "password": "mypassword"}
            ],
            dry_run=False
        )
        mgr.get_connected_ssid = MagicMock(return_value="dosen.jarkom")
        mgr.scan_networks = MagicMock(return_value=self._make_networks([
            ("dosen.jarkom", 80),
            ("BackupWiFi", 70),
            ("UnknownAP", 95)
        ]))
        mgr.get_known_nm_connections = MagicMock(return_value=[
            {"name": "dosen.jarkom", "uuid": "u1", "ssid": "dosen.jarkom"}
        ])
        mgr.disconnect = MagicMock(return_value=True)
        mgr._wait_for_interface_ip = MagicMock(return_value=True)

        attempts = []

        def fake_connect(iface, ssid, password="", nm_conn_name=None):
            attempts.append((ssid, password, nm_conn_name))
            return True

        mgr.connect_to_ssid = MagicMock(side_effect=fake_connect)

        # First health check (dosen.jarkom retry) fails; second (BackupWiFi) succeeds!
        health_check = MagicMock(side_effect=[False, True])

        ok, new_ssid, msg = mgr.reconnect_or_fallback(
            wifi_iface="wlx0",
            last_ssid="dosen.jarkom",
            health_check_fn=health_check,
            max_same_retries=1,
            connect_wait_seconds=0,
            cooldown_seconds=60
        )

        self.assertTrue(ok)
        self.assertEqual(new_ssid, "BackupWiFi")
        mgr.disconnect.assert_called_once_with("wlx0")
        self.assertEqual(attempts, [
            ("dosen.jarkom", "", "dosen.jarkom"),
            ("BackupWiFi", "mypassword", None)
        ])

    def test_falls_back_to_strongest_known_nm_profile_when_config_ssids_fail(self):
        """When saved_wifi_networks fail, tries known NetworkManager profiles ordered by strongest signal."""
        mgr = WifiManager(
            saved_networks=[{"ssid": "PrimaryWiFi", "password": "pw1"}],
            dry_run=False
        )
        mgr.get_connected_ssid = MagicMock(return_value=None)
        mgr.scan_networks = MagicMock(return_value=self._make_networks([
            ("PrimaryWiFi", 85),
            ("WeakKnown", 35),
            ("StrongKnown", 90)
        ]))
        mgr.get_known_nm_connections = MagicMock(return_value=[
            {"name": "Auto WeakKnown", "uuid": "u2", "ssid": "WeakKnown"},
            {"name": "Auto StrongKnown", "uuid": "u3", "ssid": "StrongKnown"}
        ])
        mgr._wait_for_interface_ip = MagicMock(return_value=True)

        attempts = []

        def fake_connect(iface, ssid, password="", nm_conn_name=None):
            attempts.append((ssid, nm_conn_name))
            return ssid == "StrongKnown"

        mgr.connect_to_ssid = MagicMock(side_effect=fake_connect)

        ok, new_ssid, _ = mgr.reconnect_or_fallback(
            wifi_iface="wlx0",
            last_ssid="PrimaryWiFi",
            health_check_fn=lambda iface: True,
            max_same_retries=1,
            connect_wait_seconds=0
        )

        self.assertTrue(ok)
        self.assertEqual(new_ssid, "StrongKnown")
        self.assertEqual(attempts, [
            ("PrimaryWiFi", None),
            ("StrongKnown", "Auto StrongKnown")
        ])

    def test_cooldown_skips_recently_failed_and_resets_when_all_exhausted(self):
        """Failed SSIDs enter cooldown; if all known SSIDs are in cooldown, cooldown resets so recovery continues."""
        mgr = WifiManager(
            saved_networks=[
                {"ssid": "NetA", "password": "a"},
                {"ssid": "NetB", "password": "b"}
            ],
            dry_run=False
        )
        mgr.get_connected_ssid = MagicMock(return_value=None)
        mgr.scan_networks = MagicMock(return_value=self._make_networks([
            ("NetA", 80),
            ("NetB", 75)
        ]))
        mgr.get_known_nm_connections = MagicMock(return_value=[])
        mgr._wait_for_interface_ip = MagicMock(return_value=True)

        # Round 1: Both fail -> both enter cooldown
        mgr.connect_to_ssid = MagicMock(return_value=False)
        ok1, ssid1, _ = mgr.reconnect_or_fallback("wlx0", last_ssid="NetA", connect_wait_seconds=0)
        self.assertFalse(ok1)
        self.assertIsNone(ssid1)
        self.assertIn("NetA", mgr._failed_ssids)
        self.assertIn("NetB", mgr._failed_ssids)

        # Round 2: All in cooldown -> should clear cooldown and retry, now NetA recovers!
        mgr.connect_to_ssid = MagicMock(side_effect=lambda iface, ssid, **kw: ssid == "NetA")
        ok2, ssid2, _ = mgr.reconnect_or_fallback("wlx0", last_ssid="NetA", connect_wait_seconds=0)
        self.assertTrue(ok2)
        self.assertEqual(ssid2, "NetA")

    def test_config_save_and_load_saved_wifi_networks(self):
        """Verify saving and loading saved_wifi_networks round-trips cleanly."""
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            cfg = load_config(cfg_path)
            cfg["saved_wifi_networks"].append({"ssid": "LabWiFi", "password": "lab-password"})
            save_config(cfg, cfg_path)

            reloaded = load_config(cfg_path)
            ssids = {n["ssid"]: n["password"] for n in reloaded["saved_wifi_networks"]}
            self.assertEqual(ssids.get("LabWiFi"), "lab-password")
            self.assertIn("wifi_reconnect_interval_seconds", reloaded)
            self.assertIn("wifi_reconnect_failures", reloaded)


if __name__ == "__main__":
    unittest.main()
