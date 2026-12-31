"""Lightweight URL/SSRF validation helpers for external LLM and MCP endpoints."""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

_BLOCKED_METADATA_HOSTS = {
    "169.254.169.254",
    "metadata.google.internal",
    "metadata.goog",
    "100.100.100.200",
}


def validate_outbound_url(url: str, *, allow_loopback: bool = False) -> str:
    """Validate HTTP(S) outbound target URL and block cloud metadata / dangerous schemes."""
    clean = (url or "").strip()
    parsed = urlparse(clean)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Endpoint URL must use http:// or https:// with a valid hostname.")

    host = parsed.hostname.lower().strip("[]")
    if host in _BLOCKED_METADATA_HOSTS:
        raise ValueError("Endpoint host is blocked (cloud metadata protection).")

    try:
        ip = ipaddress.ip_address(host)
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            raise ValueError("Endpoint IP range is blocked (link-local/multicast/unspecified).")
        if (ip.is_loopback or ip.is_private) and not allow_loopback:
            raise ValueError("Private/loopback endpoint URLs are not allowed for this target.")
    except ValueError as exc:
        if "blocked" in str(exc) or "not allowed" in str(exc):
            raise
        # Non-IP hostname: allow standard DNS name except obvious localhost when disallowed
        if not allow_loopback and host in {"localhost", "0.0.0.0"}:
            raise ValueError("Loopback hostname is not allowed for this target.")

    return clean
