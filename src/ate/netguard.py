"""Keep a network-facing Atë from being used to reach the machine's own network.

An API that fetches any URL a caller sends can be asked for http://127.0.0.1:..., a router
page or a cloud metadata address. `private_reason` says why a URL must not be fetched.

Limit: the name is resolved here and again by the HTTP client, so a hostile DNS server could
answer differently the second time. Run Atë on a network you trust, and keep the API token on.
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit


def private_reason(url: str) -> str | None:
    """Why this URL points at a non-public address, or None when it is fine (or unresolvable)."""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    if not host:
        return None
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError):
            return None  # the fetch itself will report that the name does not resolve
        addresses = []
        for info in infos:
            try:
                addresses.append(ipaddress.ip_address(info[4][0].split("%")[0]))
            except ValueError:
                continue
    for address in addresses:
        mapped = getattr(address, "ipv4_mapped", None)
        if not (mapped or address).is_global:
            return f"{host} points at a non-public address ({address}); refused"
    return None
