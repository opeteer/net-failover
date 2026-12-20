"""
Wi-Fi Scanner and Connection Manager.
Handles Wi-Fi scanning, signal strength monitoring,
automatic reconnection, and multi-SSID fallback to saved/known networks.
"""

import json
import logging
import subprocess
import threading
import time
from typing import List, Dict, Optional, Any, Callable, Tuple

logger = logging.getLogger("netfailover.wifi")


def _split_nmcli_terse(line: str) -> List[str]:
    """Split a terse (`-t`) nmcli output line respecting escaped colons (`\\:`)."""
    placeholder = "__NMCLI_COLON__"
    escaped = line.replace(r"\:", placeholder)
    return [part.replace(placeholder, ":") for part in escaped.split(":")]


class WifiNetwork:
    def __init__(
        self,
        bssid: str,
        ssid: str,
        signal: int,
        channel: int,
        security: str,
        in_use: bool = False
    ):
        self.bssid = bssid
        self.ssid = ssid
        self.signal = signal
        self.channel = channel
        self.security = security
        self.in_use = in_use

    def to_dict(self) -> Dict[str, Any]:
        return {
            "bssid": self.bssid,
            "ssid": self.ssid,
            "signal": self.signal,
            "channel": self.channel,
            "security": self.security,
            "in_use": self.in_use
        }

    def __repr__(self) -> str:
        star = "*" if self.in_use else " "
        return f"<WifiNetwork {star} '{self.ssid}' ({self.signal}%) sec={self.security}>"


class WifiManager:
    def __init__(
        self,
        saved_networks: Optional[List[Dict[str, str]]] = None,
        dry_run: bool = False
    ):
        self.saved_networks = saved_networks or []
        self.dry_run = dry_run
        self._cached_scan: List[WifiNetwork] = []
        self._last_scan_time: float = 0.0
        self._is_scanning: bool = False
        self._lock = threading.Lock()
        self.last_connected_ssid: Optional[str] = None
        self._failed_ssids: Dict[str, float] = {}

    def _get_connection_ssid(self, conn_id: str, by_uuid: bool = False) -> Optional[str]:
        """Resolve the actual Wi-Fi SSID for a NetworkManager connection profile."""
        try:
            cmd = ["nmcli", "-g", "802-11-wireless.ssid", "connection", "show"]
            if by_uuid:
                cmd.extend(["uuid", conn_id])
            else:
                cmd.append(conn_id)
            res = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=5
            )
            if res.returncode == 0:
                ssid = res.stdout.strip()
                if ssid and ssid != "--":
                    return ssid
        except Exception:
            pass
        return None

    def get_connected_ssid(self, wifi_iface: str) -> Optional[str]:
        """
        Check which SSID is currently connected on the specified Wi-Fi interface.
        """
        try:
            res = subprocess.run(
                ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=True,
                timeout=5
            )
            for line in res.stdout.strip().splitlines():
                parts = _split_nmcli_terse(line)
                if len(parts) >= 4 and parts[0] == wifi_iface:
                    state = parts[2]
                    conn = parts[3]
                    if state == "connected" and conn and conn != "--":
                        ssid = self._get_connection_ssid(conn) or conn
                        self.last_connected_ssid = ssid
                        return ssid
        except Exception:
            pass
        return None

    def get_known_nm_connections(self) -> List[Dict[str, str]]:
        """
        Return all saved 802-11-wireless NetworkManager profiles along with their actual SSIDs.
        """
        profiles: List[Dict[str, str]] = []
        try:
            res = subprocess.run(
                ["nmcli", "-t", "-f", "NAME,TYPE,UUID", "connection", "show"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=5
            )
            if res.returncode != 0:
                return profiles

            for line in res.stdout.strip().splitlines():
                parts = _split_nmcli_terse(line)
                if len(parts) >= 3 and parts[1] == "802-11-wireless":
                    conn_name = parts[0]
                    uuid = parts[2]
                    ssid = self._get_connection_ssid(uuid, by_uuid=True) or conn_name
                    profiles.append({
                        "name": conn_name,
                        "uuid": uuid,
                        "ssid": ssid
                    })
        except Exception:
            pass
        return profiles

    def scan_networks(
        self,
        force: bool = False,
        timeout: int = 10,
        rescan: bool = False
    ) -> List[WifiNetwork]:
        """
        Scan available Wi-Fi networks using nmcli.
        Thread-safe and caches results.
        """
        now = time.time()
        with self._lock:
            # If recent scan exists and force is False, return cache
            if not force and (now - self._last_scan_time < 20) and self._cached_scan:
                return list(self._cached_scan)

            if self._is_scanning:
                return list(self._cached_scan)
            self._is_scanning = True

        networks: List[WifiNetwork] = []
        try:
            base_cmd = [
                "nmcli", "-t",
                "-f", "BSSID,SSID,CHAN,SIGNAL,SECURITY,IN-USE",
                "dev", "wifi", "list"
            ]
            res = None
            if force and rescan:
                try:
                    res = subprocess.run(
                        base_cmd + ["--rescan", "yes"],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        timeout=timeout
                    )
                except Exception:
                    res = None

            if res is None or res.returncode != 0 or not res.stdout.strip():
                res = subprocess.run(
                    base_cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=timeout
                )

            if res.returncode == 0:
                best_by_ssid: Dict[str, WifiNetwork] = {}
                for line in res.stdout.strip().splitlines():
                    subparts = _split_nmcli_terse(line)
                    if len(subparts) >= 6:
                        bssid = subparts[0]
                        ssid = subparts[1].strip()
                        chan_str = subparts[2]
                        signal_str = subparts[3]
                        security = subparts[4].strip()
                        in_use_str = subparts[5].strip()

                        if not ssid or ssid == "--":
                            continue

                        signal = int(signal_str) if signal_str.isdigit() else 0
                        channel = int(chan_str) if chan_str.isdigit() else 0
                        in_use = (in_use_str == "*")

                        candidate = WifiNetwork(
                            bssid=bssid,
                            ssid=ssid,
                            signal=signal,
                            channel=channel,
                            security=security,
                            in_use=in_use
                        )

                        existing = best_by_ssid.get(ssid)
                        if existing is None:
                            best_by_ssid[ssid] = candidate
                        elif candidate.in_use and not existing.in_use:
                            best_by_ssid[ssid] = candidate
                        elif not existing.in_use and candidate.signal > existing.signal:
                            best_by_ssid[ssid] = candidate

                networks = sorted(
                    best_by_ssid.values(),
                    key=lambda n: (n.in_use, n.signal),
                    reverse=True
                )
        except Exception:
            pass
        finally:
            with self._lock:
                self._is_scanning = False
                if networks:
                    self._cached_scan = networks
                    self._last_scan_time = now

        return networks

    def trigger_async_scan(self):
        """Trigger background Wi-Fi scan without blocking."""
        t = threading.Thread(target=self.scan_networks, args=(True,), daemon=True)
        t.start()

    def get_cached_networks(self) -> List[WifiNetwork]:
        with self._lock:
            return list(self._cached_scan)

    def disconnect(self, wifi_iface: str) -> bool:
        """Disconnect the Wi-Fi interface cleanly before retrying/reconnecting."""
        if self.dry_run:
            logger.info(f"[DRY-RUN] Executing: nmcli device disconnect {wifi_iface}")
            return False

        try:
            res = subprocess.run(
                ["nmcli", "device", "disconnect", wifi_iface],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10
            )
            return res.returncode == 0
        except Exception as e:
            logger.debug(f"Error disconnecting {wifi_iface}: {e}")
            return False

    def _wait_for_interface_ip(self, wifi_iface: str, timeout: float = 5.0) -> bool:
        """Wait briefly for the Wi-Fi interface to receive an IPv4 address via DHCP."""
        if timeout <= 0:
            return True

        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                res = subprocess.run(
                    ["ip", "-j", "-4", "addr", "show", "dev", wifi_iface],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=3
                )
                if res.returncode == 0 and res.stdout.strip():
                    data = json.loads(res.stdout)
                    for item in data:
                        for addr in item.get("addr_info", []):
                            if addr.get("family") == "inet" and addr.get("local"):
                                return True
            except Exception:
                pass
            time.sleep(0.5)
        return False

    def connect_to_ssid(
        self,
        wifi_iface: str,
        ssid: str,
        password: str = "",
        nm_conn_name: Optional[str] = None
    ) -> bool:
        """
        Connect to a specific Wi-Fi SSID on interface.
        Uses explicit password when provided; otherwise prefers an existing
        NetworkManager profile (which may hold a stored password) before
        falling back to open `nmcli dev wifi connect`.
        """
        if self.dry_run:
            logger.info(f"[DRY-RUN] Would connect Wi-Fi ({wifi_iface}) to SSID '{ssid}'")
            return False

        try:
            # If no explicit password was supplied and a NetworkManager profile exists,
            # try bringing up the stored NM profile first.
            if not password and nm_conn_name:
                up_res = subprocess.run(
                    ["nmcli", "connection", "up", nm_conn_name, "ifname", wifi_iface],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=20
                )
                if up_res.returncode == 0:
                    self.last_connected_ssid = ssid
                    return True
                logger.debug(
                    f"nmcli connection up '{nm_conn_name}' failed: {up_res.stderr.strip()}"
                )

            cmd = ["nmcli", "dev", "wifi", "connect", ssid, "ifname", wifi_iface]
            if password:
                cmd.extend(["password", password])
            res = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=20
            )
            if res.returncode == 0:
                self.last_connected_ssid = ssid
                return True
            logger.warning(
                f"Failed to connect Wi-Fi ({wifi_iface}) to '{ssid}': {res.stderr.strip()}"
            )
            return False
        except Exception as e:
            logger.warning(f"Exception connecting Wi-Fi ({wifi_iface}) to '{ssid}': {e}")
            return False

    def _try_candidate(
        self,
        wifi_iface: str,
        ssid: str,
        password: str = "",
        nm_conn_name: Optional[str] = None,
        disconnect_first: bool = False,
        connect_wait_seconds: float = 5.0,
        health_check_fn: Optional[Callable[[str], bool]] = None
    ) -> Tuple[bool, str]:
        """Connect to a candidate SSID and optionally verify IP + internet reachability."""
        if disconnect_first:
            self.disconnect(wifi_iface)
            if not self.dry_run and connect_wait_seconds > 0:
                time.sleep(min(1.0, connect_wait_seconds))

        connected = self.connect_to_ssid(
            wifi_iface,
            ssid,
            password=password,
            nm_conn_name=nm_conn_name
        )
        if not connected:
            return False, "connection failed"

        self._wait_for_interface_ip(wifi_iface, timeout=connect_wait_seconds)

        if health_check_fn is not None:
            try:
                if not health_check_fn(wifi_iface):
                    return False, "connected but no internet access"
            except Exception as e:
                return False, f"health check error: {e}"

        self.last_connected_ssid = ssid
        self._failed_ssids.pop(ssid, None)
        return True, "ok"

    def _build_candidates(
        self,
        available_ssids: Dict[str, WifiNetwork],
        nm_profiles: List[Dict[str, str]],
        exclude_ssid: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """
        Build ordered list of known Wi-Fi candidates:
        1. Configured `saved_wifi_networks` (preserving config priority order)
        2. Other saved NetworkManager Wi-Fi profiles (sorted by strongest signal)
        """
        nm_by_ssid: Dict[str, str] = {}
        for prof in nm_profiles:
            ssid = prof.get("ssid")
            if ssid and ssid not in nm_by_ssid:
                nm_by_ssid[ssid] = prof["name"]

        candidates: List[Dict[str, Any]] = []
        seen = set()
        if exclude_ssid:
            seen.add(exclude_ssid)

        # 1. Saved networks from config.json (SSID + password)
        for entry in self.saved_networks:
            ssid = (entry.get("ssid") or "").strip()
            if not ssid or ssid in seen:
                continue
            is_hidden = bool(entry.get("hidden", False))
            if available_ssids and ssid not in available_ssids and not is_hidden:
                continue
            seen.add(ssid)
            candidates.append({
                "ssid": ssid,
                "password": entry.get("password", ""),
                "nm_conn_name": nm_by_ssid.get(ssid),
                "source": "config",
                "signal": available_ssids[ssid].signal if ssid in available_ssids else 0
            })

        # 2. Other known NetworkManager Wi-Fi profiles visible nearby
        nm_candidates: List[Dict[str, Any]] = []
        for prof in nm_profiles:
            ssid = (prof.get("ssid") or "").strip()
            if not ssid or ssid in seen:
                continue
            if available_ssids and ssid not in available_ssids:
                continue
            seen.add(ssid)
            nm_candidates.append({
                "ssid": ssid,
                "password": "",
                "nm_conn_name": prof["name"],
                "source": "nmcli",
                "signal": available_ssids[ssid].signal if ssid in available_ssids else 0
            })

        nm_candidates.sort(key=lambda c: c["signal"], reverse=True)
        candidates.extend(nm_candidates)
        return candidates

    def reconnect_or_fallback(
        self,
        wifi_iface: str,
        last_ssid: Optional[str] = None,
        health_check_fn: Optional[Callable[[str], bool]] = None,
        max_same_retries: int = 1,
        connect_wait_seconds: float = 5.0,
        cooldown_seconds: float = 60.0
    ) -> Tuple[bool, Optional[str], str]:
        """
        Recover a dropped Wi-Fi connection:
        1. Retry reconnecting to the current/last connected SSID first.
        2. If that fails (cannot connect or no internet), try other saved Wi-Fi
           networks from config.json (with SSID & password) and other known
           NetworkManager Wi-Fi profiles.
        Returns (success, connected_ssid, message).
        """
        now = time.time()
        # Prune expired failure cooldowns
        self._failed_ssids = {
            s: ts for s, ts in self._failed_ssids.items()
            if (now - ts) < cooldown_seconds
        }

        curr_ssid = self.get_connected_ssid(wifi_iface)
        retry_ssid = curr_ssid or last_ssid or self.last_connected_ssid

        available = self.scan_networks(force=True, rescan=True)
        available_ssids = {n.ssid: n for n in available}

        nm_profiles = self.get_known_nm_connections()
        nm_by_ssid: Dict[str, str] = {}
        for prof in nm_profiles:
            ssid = prof.get("ssid")
            if ssid and ssid not in nm_by_ssid:
                nm_by_ssid[ssid] = prof["name"]

        saved_by_ssid: Dict[str, Dict[str, Any]] = {}
        for entry in self.saved_networks:
            ssid = (entry.get("ssid") or "").strip()
            if ssid and ssid not in saved_by_ssid:
                saved_by_ssid[ssid] = entry

        attempted_any = False

        # Helper to run Phase 1 (retry same SSID) + Phase 2 (fallback to other known SSIDs)
        def _run_attempt(ignore_cooldown: bool) -> Tuple[bool, Optional[str], str]:
            nonlocal attempted_any

            # Phase 1: Retry current/last SSID first
            if retry_ssid and max_same_retries > 0:
                is_known = (retry_ssid in saved_by_ssid) or (retry_ssid in nm_by_ssid)
                is_hidden = bool(saved_by_ssid.get(retry_ssid, {}).get("hidden", False))
                is_visible = (not available_ssids) or (retry_ssid in available_ssids) or is_hidden
                in_cooldown = (retry_ssid in self._failed_ssids) and not ignore_cooldown

                if is_known and is_visible and not in_cooldown:
                    pwd = saved_by_ssid.get(retry_ssid, {}).get("password", "")
                    nm_name = nm_by_ssid.get(retry_ssid)
                    for attempt_idx in range(max_same_retries):
                        attempted_any = True
                        logger.info(
                            f"Retrying Wi-Fi connection to '{retry_ssid}' on {wifi_iface} "
                            f"(attempt {attempt_idx + 1}/{max_same_retries})..."
                        )
                        ok, reason = self._try_candidate(
                            wifi_iface=wifi_iface,
                            ssid=retry_ssid,
                            password=pwd,
                            nm_conn_name=nm_name,
                            disconnect_first=(curr_ssid == retry_ssid or attempt_idx > 0),
                            connect_wait_seconds=connect_wait_seconds,
                            health_check_fn=health_check_fn
                        )
                        if ok:
                            return True, retry_ssid, f"Reconnected to Wi-Fi '{retry_ssid}'"
                        logger.warning(f"Retry to Wi-Fi '{retry_ssid}' failed: {reason}")
                    self._failed_ssids[retry_ssid] = time.time()

            # Phase 2: Try other known Wi-Fi networks (config saved + NM profiles)
            other_candidates = self._build_candidates(
                available_ssids=available_ssids,
                nm_profiles=nm_profiles,
                exclude_ssid=retry_ssid
            )
            for cand in other_candidates:
                ssid = cand["ssid"]
                if not ignore_cooldown and ssid in self._failed_ssids:
                    continue
                attempted_any = True
                logger.info(
                    f"Trying fallback Wi-Fi '{ssid}' (source={cand['source']}, "
                    f"signal={cand['signal']}%) on {wifi_iface}..."
                )
                ok, reason = self._try_candidate(
                    wifi_iface=wifi_iface,
                    ssid=ssid,
                    password=cand["password"],
                    nm_conn_name=cand["nm_conn_name"],
                    disconnect_first=False,
                    connect_wait_seconds=connect_wait_seconds,
                    health_check_fn=health_check_fn
                )
                if ok:
                    return True, ssid, f"Switched Wi-Fi to known network '{ssid}'"
                logger.warning(f"Fallback Wi-Fi '{ssid}' failed: {reason}")
                self._failed_ssids[ssid] = time.time()

            return False, None, "All known Wi-Fi networks failed or unreachable"

        ok, connected_ssid, msg = _run_attempt(ignore_cooldown=False)
        if ok:
            return ok, connected_ssid, msg

        # If every known candidate was skipped because of recent cooldown,
        # clear cooldown and try all available known networks again.
        if not attempted_any and self._failed_ssids:
            logger.info("All known Wi-Fi networks were in cooldown; clearing cooldown and retrying all.")
            self._failed_ssids.clear()
            return _run_attempt(ignore_cooldown=True)

        return False, None, msg

    def auto_reconnect(self, wifi_iface: str) -> bool:
        """
        Attempt to connect to a known network if not currently connected.
        """
        curr = self.get_connected_ssid(wifi_iface)
        if curr:
            return True  # Already connected

        ok, _, _ = self.reconnect_or_fallback(
            wifi_iface=wifi_iface,
            last_ssid=self.last_connected_ssid,
            health_check_fn=None,
            max_same_retries=1,
            connect_wait_seconds=3.0
        )
        return ok
