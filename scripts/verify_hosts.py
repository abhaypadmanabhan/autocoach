"""Shared, output-safe host parsing for the staging checks."""
import ipaddress
from pathlib import Path
import re
from typing import Literal
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parents[1]
# SQLAlchemy's authority grammar: user excludes ':'/'/', password ends at the first
# '@'; '#', '/', '?', '[' and ']' remain password characters. Use the same grammar
# without requiring SQLAlchemy on a laptop, then validate the entire host for output.
URL = re.compile(
    r"[\w+]+://(?:(?P<username>[^:/]*)(?::[^@]*)?@)?"
    r"(?:\[(?P<ipv6>[^/?]+)\]|(?P<host>[^/:?]*))"
    r"(?::(?P<port>[^/?]*))?(?:/[^?]*)?(?:\?.*)?", re.ASCII)


def _target(value: str) -> tuple[str, str] | None:
    if any(ord(character) < 32 for character in value):
        return None
    match = URL.fullmatch(value)
    if not match:
        return None
    end = match.end("ipv6") if match["ipv6"] else match.end("host")
    if "@" in value[end:]:
        return None
    try:
        if match["port"] and not 0 <= int(match["port"]) <= 65535:
            return None
        host = match["ipv6"] or match["host"] or ""
        try:
            host = str(ipaddress.ip_address(host))
        except ValueError:
            host = host.lower().rstrip(".")
            if (not host or len(host) > 253 or any(not re.fullmatch(
                    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split("."))):
                return None
        return host, unquote(match["username"] or "").lower()
    except ValueError:
        return None


def hostname(value: str) -> str | None:
    target = _target(value)
    return target[0] if target else None


def production_identifiers() -> list[str]:
    # A missing guard file is an error, never permission to run against any host.
    return [value for line in (ROOT / "backend/production_hosts.txt").read_text().splitlines()
            if (value := line.split("#", 1)[0].strip().lower())]


def production_match(value: str, identifiers: list[str]) -> Literal["host", "username", "unreadable"] | None:
    """Identify production without returning any URL credentials or project reference."""
    target = _target(value)
    if not target:
        return "unreadable" if value.strip() else None
    host, username = target
    if any(identifier in host for identifier in identifiers):
        return "host"
    # Supabase poolers share hosts; the project reference is in postgres.<ref>.
    if any(identifier in username for identifier in identifiers):
        return "username"
    return None
