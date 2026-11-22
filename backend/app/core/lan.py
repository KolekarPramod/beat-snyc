"""LAN helpers: interface discovery, access URLs, private-network checks."""
from __future__ import annotations

import ipaddress
import socket

import psutil

from app.core.config import get_settings

_VIRTUAL_PREFIXES = ("docker", "br-", "veth", "virbr", "lo", "tun", "tap", "zt", "vmnet", "cni", "flannel")

PRIVATE_NETWORKS = [
    ipaddress.ip_network(n)
    for n in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "100.64.0.0/10",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
]


def lan_ips() -> list[str]:
    """IPv4 addresses of physical-looking interfaces (excludes docker/bridges)."""
    ips: list[str] = []
    stats = psutil.net_if_stats()
    for name, addrs in psutil.net_if_addrs().items():
        if name.startswith(_VIRTUAL_PREFIXES):
            continue
        if name in stats and not stats[name].isup:
            continue
        for a in addrs:
            if a.family == socket.AF_INET and not a.address.startswith("127."):
                ips.append(a.address)
    return sorted(set(ips))


def access_urls(port: int | None = None, scheme: str | None = None) -> dict[str, list[str] | str]:
    s = get_settings()
    port = port or s.port
    scheme = scheme or ("https" if s.ssl_certfile else "http")
    return {
        "local": f"{scheme}://localhost:{port}",
        "lan": [f"{scheme}://{ip}:{port}" for ip in lan_ips()],
    }


def allowed_origins() -> list[str]:
    s = get_settings()
    hosts = ["localhost", "127.0.0.1", *lan_ips()]
    origins = [f"{sch}://{h}:{p}" for h in hosts for p in (5173, s.port) for sch in ("http", "https")]
    origins += [o.strip() for o in s.extra_origins.split(",") if o.strip()]
    return origins


def _extra_networks() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    out = []
    for n in get_settings().allow_networks.split(","):
        n = n.strip()
        if n:
            try:
                out.append(ipaddress.ip_network(n, strict=False))
            except ValueError:
                continue
    return out


def is_allowed_client(host: str | None) -> bool:
    if not host:
        return False
    if host in ("testclient", "testserver"):  # Starlette test client
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in n for n in PRIVATE_NETWORKS + _extra_networks())
