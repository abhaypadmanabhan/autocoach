import logging
import os
import httpx
from supabase import create_client, Client, ClientOptions

from app.config import get_settings

logger = logging.getLogger(__name__)

settings = get_settings()

SUPABASE_VERSION = "unknown"
try:
    import supabase

    SUPABASE_VERSION = getattr(supabase, "__version__", "unknown")
except Exception:
    pass


def _get_supabase_url() -> str:
    """Get Supabase URL from env, with fallback to settings."""
    return os.environ.get("SUPABASE_URL") or settings.supabase_url


def _get_supabase_secret_key() -> str:
    """Get Supabase secret key from env, with fallback to settings."""
    return os.environ.get("SUPABASE_SECRET_KEY") or settings.supabase_secret_key


def _get_supabase_publishable_key() -> str:
    """Get Supabase publishable key from env, with fallback to settings."""
    return (
        os.environ.get("SUPABASE_PUBLISHABLE_KEY") or settings.supabase_publishable_key
    )


supabase_url = _get_supabase_url()
supabase_secret_key = _get_supabase_secret_key()
supabase_publishable_key = _get_supabase_publishable_key()

def _shared_client(key: str) -> Client:
    """One client serves every worker thread, so it must not multiplex them over one connection.

    The library's default is HTTP/2. Measured on staging on 2026-12-26: 24 threads making 960 small
    reads through one HTTP/2 client lost 161 of them to protocol errors, which reached students as
    HTTP 500. With HTTP/1.1 each request takes its own pooled connection: 2,880 of 2,880 succeeded.
    A connection that cannot be opened is tried twice more (nothing has been sent yet, so this is
    safe for writes), and as many connections are kept open as a worker has threads (40).
    Timeout and redirects repeat the library's own database defaults.
    """
    transport = httpx.HTTPTransport(http2=False, retries=2,
        limits=httpx.Limits(max_connections=100, max_keepalive_connections=40))
    return create_client(supabase_url, key, options=ClientOptions(
        httpx_client=httpx.Client(transport=transport, timeout=120, follow_redirects=True)))


# Admin client: Uses the secret key, bypasses RLS (Row Level Security)
# Use this for backend operations that need full database access
# e.g., creating users, admin operations, background jobs
supabase_admin: Client = _shared_client(supabase_secret_key)

# Public client: Uses the publishable (anon) key, respects RLS policies
# Use this when you want to respect the database's Row Level Security
# e.g., operations on behalf of authenticated users, respecting their permissions
supabase_public: Client = _shared_client(supabase_publishable_key)
