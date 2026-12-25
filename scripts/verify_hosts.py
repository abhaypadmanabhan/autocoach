"""Shared, output-safe host parsing for the staging checks."""
import ipaddress
from pathlib import Path
import re
from typing import Literal
from urllib.parse import unquote, urlsplit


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


def production_match(value: str, identifiers: list[str]) -> Literal["host", "username"] | None:
    """Identify production without returning any URL credentials or project reference."""
    try:
        username = unquote(urlsplit(value).username or "").lower()
    except ValueError:
        return None
    host = hostname(value) or ""
    if any(identifier in host for identifier in identifiers):
        return "host"
    # Supabase poolers share hosts; the project reference is in postgres.<ref>.
    if any(identifier in username for identifier in identifiers):
        return "username"
    return None
