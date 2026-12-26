"""The database clients are shared by every worker thread."""
from app.core import supabase as clients


def test_shared_clients_do_not_multiplex_worker_threads_over_one_http2_connection():
    # Measured on staging on 2026-12-26: with the library's default HTTP/2 client, 24 threads making
    # 960 small reads lost 161 of them to protocol errors; with HTTP/1.1 all 2,880 of three runs succeeded.
    for client in (clients.supabase_admin, clients.supabase_public):
        shared = client.options.httpx_client
        assert shared is not None
        assert shared._transport._pool._http2 is False
        assert shared._transport._pool._retries == 2
        assert shared._transport._pool._max_keepalive_connections == 40
        assert client.postgrest.session is shared
        assert client.storage.session is shared
        assert shared.follow_redirects is True
        assert shared.timeout.read == 120
    assert clients.supabase_admin.options.httpx_client is not clients.supabase_public.options.httpx_client
