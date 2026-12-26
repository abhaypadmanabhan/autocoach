"""An in-memory PostgREST behind the real `postgrest` client.

Patch it in as `supabase_admin` and the test sees the HTTP requests the code
really sends, with the server behaviour that matters for a daily counter: an
upsert overwrites an existing row unless it asks for `ignore-duplicates`."""

import json
from collections import defaultdict
from datetime import datetime, timezone
from itertools import count

import httpx
from postgrest import SyncPostgrestClient

_NOT_FILTERS = {"select", "order", "limit", "offset", "on_conflict", "columns"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


#: Column defaults of the live schema (backend/alembic/schema/live_public.json).
_DEFAULTS = {
    "user_daily_usage": lambda: {"sprints_used": 0, "quizzes_used": 0, "extra_quizzes": 0},
    "quiz_sessions": lambda: {"session_type": "standard", "created_at": _now()},
}


def _matches(row: dict, column: str, condition: str) -> bool:
    operator, _, operand = condition.partition(".")
    value = row.get(column)
    if operator == "not":
        return not _matches(row, column, operand)
    if operator == "is":
        return value is None if operand.lower() in {"null", "none"} else str(value).lower() == operand
    if value is None:
        return False
    if operator == "eq":
        return str(value) == operand
    if operator == "in":
        return str(value) in [v.strip('"') for v in operand.strip("()").split(",")]
    if operator in {"gte", "lt"}:
        # Only timestamps are range-filtered here; compare them as instants.
        left, right = datetime.fromisoformat(str(value)), datetime.fromisoformat(operand)
        return left >= right if operator == "gte" else left < right
    raise NotImplementedError(f"filter {operator!r} is not modelled")


class FakePostgrest:
    def __init__(self, **tables: list[dict]):
        self.tables: dict[str, list[dict]] = defaultdict(list, tables)
        self.requests: list[httpx.Request] = []
        self.rpc_handlers: dict = {}
        #: Called with each request before it is served; raise or change
        #: `tables` here to model an outage or another worker.
        self.before = lambda request: None
        self._ids = count(1)
        self._client = SyncPostgrestClient(
            "http://postgrest.test",
            http_client=httpx.Client(
                base_url="http://postgrest.test", transport=httpx.MockTransport(self._serve)
            ),
        )

    def table(self, name: str):
        return self._client.table(name)

    def rpc(self, name: str, params: dict):
        return self._client.rpc(name, params)

    def sent(self, method: str, table: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == method and r.url.path == f"/{table}"]

    def _serve(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.before(request)
        if request.url.path.startswith("/rpc/"):
            name = request.url.path.removeprefix("/rpc/")
            return httpx.Response(200, json=self.rpc_handlers[name](json.loads(request.content)))
        table = request.url.path.strip("/")
        filters = [(k, v) for k, v in request.url.params.multi_items() if k not in _NOT_FILTERS]
        rows = [r for r in self.tables[table] if all(_matches(r, k, v) for k, v in filters)]

        if request.method == "POST":
            return self._insert(request, table)
        if request.method == "PATCH":
            for row in rows:
                row.update(json.loads(request.content))
        elif request.method == "DELETE":
            self.tables[table] = [r for r in self.tables[table] if r not in rows]

        total = len(rows)
        for term in reversed((request.url.params.get("order") or "").split(",")):
            if term:
                column, _, direction = term.partition(".")
                rows = sorted(rows, key=lambda r: r[column], reverse=direction.startswith("desc"))
        if limit := request.url.params.get("limit"):
            rows = rows[: int(limit)]
        if "pgrst.object" in request.headers.get("accept", ""):
            if len(rows) != 1:
                return httpx.Response(406, json={
                    "code": "PGRST116", "hint": None,
                    "details": f"The result contains {len(rows)} rows",
                    "message": "Cannot coerce the result to a single JSON object",
                })
            return httpx.Response(200, json=rows[0])
        return httpx.Response(200, json=rows, headers={"content-range": f"0-0/{total}"})

    def _insert(self, request: httpx.Request, table: str) -> httpx.Response:
        key = [c.strip() for c in request.url.params.get("on_conflict", "id").split(",")]
        prefer = request.headers.get("prefer", "")
        body = json.loads(request.content)
        written = []
        for sent in body if isinstance(body, list) else [body]:
            existing = next(
                (r for r in self.tables[table] if all(k in sent and r.get(k) == sent[k] for k in key)),
                None,
            )
            if existing is None:
                defaults = {"id": f"row-{next(self._ids)}", **_DEFAULTS.get(table, dict)()}
                written.append({**defaults, **sent})
                self.tables[table].append(written[-1])
            elif "resolution=merge-duplicates" in prefer:
                existing.update(sent)
                written.append(existing)
            elif "resolution=ignore-duplicates" not in prefer:
                return httpx.Response(409, json={
                    "code": "23505", "hint": None, "details": None, "message": "duplicate key",
                })
        return httpx.Response(201, json=written)
