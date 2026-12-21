"""HTTP transport for cumulative statistics records."""

import http.client
import ipaddress
import json
import re
from contextlib import closing
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from math import ceil
from urllib.parse import urlsplit


def endpoint_parts(url):
    error = "Use an HTTPS collector URL ending in /attempts, or HTTP on loopback."
    # urlsplit removes some control characters before parsing. Never turn
    # a malformed explicit destination into a different valid receiver.
    if not url or any(not c.isprintable() or c.isspace() or c in "\\?#" for c in url):
        raise ValueError(error)
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
        if not host or parts.path != "/attempts" or port == 0:
            raise ValueError
        if parts.scheme != "https" and not (
            parts.scheme == "http" and host in {"localhost", "127.0.0.1", "::1"}
        ):
            raise ValueError
        authority = parts.netloc
        if port is not None:
            authority = authority.rsplit(":", 1)[0]
        if ":" in host:
            if authority.lower() != f"[{host}]" or "%" in host:
                raise ValueError
            ipaddress.IPv6Address(host)
        else:
            if authority.lower() != host:
                raise ValueError
            host = host.encode("idna").decode("ascii").lower()
            name = host.removesuffix(".")
            if len(name) > 253 or not all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in name.split(".")
            ):
                raise ValueError
            if re.fullmatch(r"[0-9.]+", name):
                ipaddress.IPv4Address(name)
            parts = parts._replace(netloc=host if port is None else f"{host}:{port}")
    except ValueError:
        raise ValueError(error) from None
    return parts


def _retry_after(value):
    if not value:
        return None
    value = value.strip()
    if value.isascii() and value.isdecimal():
        return int(value) if len(value) <= 9 else 30 * 86400
    try:
        until = parsedate_to_datetime(value)
        return max(0, ceil((until - datetime.now(UTC)).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        return None


def post(url, row):
    from dct.integrations.stats_consent import collector_available

    parts = endpoint_parts(url)
    if not collector_available(url):
        return 503, 86400
    connection = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    # With a missing port http.client parses the final IPv6 component as a port.
    port = parts.port if parts.port is not None else connection.default_port
    with closing(connection(parts.hostname, port, timeout=2)) as client:
        client.request("POST", parts.path, json.dumps(row).encode(), {"Content-Type": "application/json", "X-DCT-Delivery": "hybrid-1"})
        response = client.getresponse()
        return response.status, _retry_after(response.getheader("Retry-After"))
