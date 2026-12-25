"""Report only the hosts used by local settings; never source an environment file."""
import argparse
from pathlib import Path
import re

from verify_hosts import ROOT, hostname, production_identifiers, production_match


DATABASE_NAMES = {"SUPABASE_POOLER_URL", "DATABASE_URL"}
BACKEND_NAMES = {"SUPABASE_URL", "QDRANT_URL", "QDRANT_COLLECTION"} | DATABASE_NAMES
FRONTEND_NAMES = {"NEXT_PUBLIC_BACKEND_URL", "NEXT_PUBLIC_SUPABASE_URL"}


def read_settings(path: Path, names: set[str]) -> dict[str, str]:
    settings = {}
    try:
        with path.open() as source:
            for line in source:
                match = re.match(r"^\s*(?:export\s+)?([A-Za-z_]+)\s*=\s*(.*?)\s*$", line)
                if not match or match[1].upper() not in names:
                    continue
                if match[1].upper() in DATABASE_NAMES and match[1] not in DATABASE_NAMES:
                    continue
                value = match[2]
                if value.startswith(("'", '"')):
                    end = value.find(value[0], 1)
                    value = value[1:end] if end != -1 else value
                else:
                    value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
                settings[match[1].upper()] = value
    except FileNotFoundError:
        # Missing default files report unset; explicit paths are checked by main.
        pass
    return settings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path)
    parser.add_argument("--frontend-file", type=Path)
    args = parser.parse_args()
    for explicit in (args.file, args.frontend_file):
        if explicit is not None and not explicit.is_file():
            print("env: error: explicit settings file does not exist")
            return 2
    try:
        backend = read_settings(args.file or ROOT / "backend/.env", BACKEND_NAMES)
        frontend = read_settings(args.frontend_file or ROOT / "frontend/.env.local", FRONTEND_NAMES)
    except (OSError, UnicodeError):
        print("env: error: settings file could not be read")
        return 2
    try:
        identifiers = production_identifiers()
    except OSError:
        print("env: FAIL: production host list unavailable")
        return 1
    database = "SUPABASE_POOLER_URL" if backend.get("SUPABASE_POOLER_URL") else "DATABASE_URL"
    rows = [("SUPABASE_URL", backend), (database, backend), ("QDRANT_URL", backend),
            ("NEXT_PUBLIC_BACKEND_URL", frontend), ("NEXT_PUBLIC_SUPABASE_URL", frontend)]
    unsafe = False
    for name, settings in rows:
        url = settings.get(name, "")
        host = hostname(url)
        if not url:
            print(f"{name}: unset not production")
            continue
        if not host:
            print(f"{name}: unreadable production")
            unsafe = True
            continue
        match = production_match(url, identifiers)
        production = match is not None
        project_text = " (production project)" if match == "username" else ""
        collection_text = ""
        if name == "QDRANT_URL":
            collection = settings.get("QDRANT_COLLECTION") or "documents"
            valid_collection = bool(re.fullmatch(r"[a-zA-Z0-9_-]{1,255}", collection))
            production = production or collection == "documents" or not valid_collection
            collection_text = f" (collection={collection if valid_collection else 'unset'})"
        unsafe = unsafe or production
        print(f"{name}: {host}{collection_text}{project_text} {'production' if production else 'not production'}")
    return int(unsafe)


if __name__ == "__main__":
    raise SystemExit(main())
