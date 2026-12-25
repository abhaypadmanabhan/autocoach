"""Shared, output-safe host parsing for the staging checks."""
import ipaddress
from pathlib import Path
import re
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]


def hostname(value: str) -> str | None:
    try:
        host = urlsplit(value).hostname
        if not host:
            return None
        try:
            return str(ipaddress.ip_address(host))
        except ValueError:
            if len(host) <= 253 and re.fullmatch(r"[a-zA-Z0-9.-]+", host):
                return host.lower().rstrip(".")
    except ValueError:
        pass
    return None


def production_identifiers() -> list[str]:
    # A missing guard file is an error, never permission to run against any host.
    return [value for line in (ROOT / "backend/production_hosts.txt").read_text().splitlines()
            if (value := line.split("#", 1)[0].strip().lower())]


def is_production(host: str, identifiers: list[str]) -> bool:
    # The file includes Supabase's project id, which also appears in pooler hosts.
    return any(identifier in host for identifier in identifiers)
