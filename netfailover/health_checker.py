"""
Internet Health Checker.
Probes specific network interfaces for verified internet reachability
using parallel ICMP ping and HTTP fallback.
"""

import subprocess
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Dict, Optional, Tuple, Any


class InterfaceHealth:
    def __init__(
        self,
        iface: str,
        is_healthy: bool,
        latency_ms: float = 0.0,
        target: Optional[str] = None,
        method: str = "none",
        error: Optional[str] = None,
        timestamp: float = 0.0
    ):
        self.iface = iface
        self.is_healthy = is_healthy
        self.latency_ms = latency_ms
        self.target = target
        self.method = method
        self.error = error
        self.timestamp = timestamp or time.time()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "iface": self.iface,
            "is_healthy": self.is_healthy,
            "latency_ms": round(self.latency_ms, 2),
            "target": self.target,
            "method": self.method,
            "error": self.error,
            "timestamp": self.timestamp
        }

    def __repr__(self) -> str:
        status = "ONLINE" if self.is_healthy else "OFFLINE"
        lat = f"{self.latency_ms:.1f}ms" if self.is_healthy else "--"
        return f"<InterfaceHealth {self.iface}: {status} ({lat} via {self.target} [{self.method}])>"


class HealthChecker:
    def __init__(
        self,
        ping_targets: Optional[List[str]] = None,
        timeout_seconds: float = 2.0,
        use_http_probe: bool = True,
        http_url: str = "http://connectivitycheck.gstatic.com/generate_204"
    ):
        self.ping_targets = ping_targets or ["8.8.8.8", "1.1.1.1", "9.9.9.9"]
        self.timeout_seconds = timeout_seconds
        self.use_http_probe = use_http_probe
        self.http_url = http_url

    def _ping_target(self, iface: str, target: str) -> Tuple[bool, float]:
        """
        Send a single ICMP echo packet bound to `iface`.
        """
        timeout_int = max(1, int(self.timeout_seconds))
        cmd = [
            "ping",
            "-c", "1",
            f"-W{timeout_int}",
            "-I", iface,
            target
        ]
        try:
            start_t = time.time()
            res = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=self.timeout_seconds + 0.5
            )
            if res.returncode == 0:
                match = re.search(r"time=([\d.]+)\s*ms", res.stdout)
                if match:
                    return True, float(match.group(1))
                return True, (time.time() - start_t) * 1000.0
        except Exception:
            pass
        return False, 0.0

    def _http_probe(self, iface: str) -> Tuple[bool, float]:
        """
        Fallback HTTP connectivity check bound to `iface`.
        """
        if not self.use_http_probe or not self.http_url:
            return False, 0.0

        timeout_str = str(int(self.timeout_seconds))
        cmd = [
            "curl",
            "--interface", iface,
            "-sI",
            "--connect-timeout", timeout_str,
            self.http_url
        ]
        try:
            start_t = time.time()
            res = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=self.timeout_seconds + 1.0
            )
            duration_ms = (time.time() - start_t) * 1000.0
            if "204" in res.stdout or "200" in res.stdout:
                return True, duration_ms
        except Exception:
            pass
        return False, 0.0

    def check_interface(self, iface: str) -> InterfaceHealth:
        """
        Check if internet is reachable through this interface.
        Tries ping targets in sequence or parallel, then falls back to HTTP.
        """
        now = time.time()
        # Try ping targets
        for target in self.ping_targets:
            ok, latency = self._ping_target(iface, target)
            if ok:
                return InterfaceHealth(
                    iface=iface,
                    is_healthy=True,
                    latency_ms=latency,
                    target=target,
                    method="icmp",
                    timestamp=now
                )

        # Fallback to HTTP
        if self.use_http_probe:
            ok, latency = self._http_probe(iface)
            if ok:
                return InterfaceHealth(
                    iface=iface,
                    is_healthy=True,
                    latency_ms=latency,
                    target="http-probe",
                    method="http",
                    timestamp=now
                )

        return InterfaceHealth(
            iface=iface,
            is_healthy=False,
            latency_ms=0.0,
            target=None,
            method="none",
            error="All ping and HTTP probes failed",
            timestamp=now
        )

    def check_interfaces_parallel(self, ifaces: List[str]) -> Dict[str, InterfaceHealth]:
        """
        Probe multiple interfaces simultaneously.
        """
        results: Dict[str, InterfaceHealth] = {}
        if not ifaces:
            return results

        with ThreadPoolExecutor(max_workers=len(ifaces)) as executor:
            future_to_iface = {
                executor.submit(self.check_interface, iface): iface
                for iface in ifaces
            }
            for future in as_completed(future_to_iface):
                iface = future_to_iface[future]
                try:
                    results[iface] = future.result()
                except Exception as e:
                    results[iface] = InterfaceHealth(
                        iface=iface,
                        is_healthy=False,
                        error=str(e)
                    )
        return results
