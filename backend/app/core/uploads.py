"""Backend-chosen, single-use upload paths with atomic storage budgets."""
from dataclasses import dataclass
from decimal import Decimal
import re
import unicodedata
from uuid import UUID, uuid4

from fastapi import HTTPException

from app.core.limits import LimitReached, _rpc, _unavailable, limit_value, plan_of


@dataclass(frozen=True)
class UploadGrant:
    upload_id: str
    user_id: str
    file_path: str
    declared_bytes: int
    status: str
    expires_at: str
    document_id: str | None = None

    @property
    def id(self) -> str:
        return self.upload_id


def _grant(row: dict) -> UploadGrant:
    return UploadGrant(str(row["id"]), str(row["user_id"]), row["file_path"],
                       int(row["declared_bytes"]), row["status"], row["expires_at"], row.get("document_id"))


def _not_authorised() -> HTTPException:
    return HTTPException(403, detail={"error": "upload_not_authorised",
        "message": "This upload was not started from the app. Please upload the file again."})


def _storage_full(scope: str, limit_bytes: int) -> HTTPException:
    detail = {"error": "storage_full", "scope": scope}
    if scope == "user":
        detail.update(limit_bytes=limit_bytes,
            message="Your storage is full. Everything you already added still works; new uploads are paused.")
    else:
        detail["message"] = "AutoCoach is not taking new uploads right now. Everything you already added still works."
    return HTTPException(403, detail=detail)


def authorize(user_id: str | UUID, filename: str, file_type: str, file_size: int, consent: bool,
              *, ingestion_cost_usd: Decimal | float | str = "0.05") -> UploadGrant:
    uid = str(UUID(str(user_id)))
    ext = file_type.lower()
    if ext not in {"pdf", "pptx"} or not filename.lower().endswith(f".{ext}"):
        raise HTTPException(400, detail="Choose a PDF or PPTX file.")
    if file_size <= 0 or file_size > limit_value("file_bytes"):
        raise HTTPException(400, detail="Choose a file up to 20 MB.")
    stem = unicodedata.normalize("NFKD", filename.rsplit(".", 1)[0]).encode("ascii", "ignore").decode()
    stem = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")[:100] or "document"
    gid = str(uuid4())
    cost = Decimal(str(ingestion_cost_usd))
    if not cost.is_finite() or cost <= 0:
        raise ValueError("ingestion cost must be positive and finite")
    plan = plan_of(uid)
    result = _rpc("stage2_upload_authorize", {"p_user": uid, "p_id": gid,
        "p_path": f"{uid}/{gid}/{stem}.{ext}", "p_bytes": file_size,
        "p_consent": consent, "p_admin": "admin" if plan == "admin" else None,
        "p_ingestion_cost": str(cost)})
    if not isinstance(result, dict) or "allowed" not in result:
        raise _unavailable()
    if result["allowed"]:
        return _grant(result)
    error = result.get("error")
    if error == "consent_required":
        raise HTTPException(403, detail={"error": error,
            "message": "Before your first upload, confirm that AutoCoach may send this file to outside AI companies. They may not train on it."})
    if error in {"documents", "upload"}:
        raise LimitReached(error, int(result["limit"]))
    if error == "storage_full":
        raise _storage_full(result["scope"], int(result["limit"]))
    if error == "spend_cap_reached":
        from app.core.spend import SpendStopped
        raise SpendStopped("Monthly model budget has no room")
    raise _not_authorised()


def complete(user_id: str | UUID, upload_id: str | UUID, file_path: str,
             *, document_id: str | UUID | None = None) -> UploadGrant:
    result = _rpc("stage2_upload_complete", {"p_user": str(user_id), "p_id": str(upload_id),
        "p_path": file_path, "p_document": str(document_id) if document_id else None})
    if not isinstance(result, dict) or not result.get("allowed"):
        raise _not_authorised()
    return _grant(result)


def chunks_room(user_id: str | UUID, new_chunks: int) -> None:
    plan = plan_of(user_id)
    result = _rpc("stage2_chunks_room", {"p_user": str(user_id), "p_chunks": new_chunks,
        "p_admin": "admin" if plan == "admin" else None})
    if not isinstance(result, dict) or "allowed" not in result:
        raise _unavailable()
    if not result["allowed"]:
        raise _storage_full(result["scope"], limit_value("stored_bytes", plan))


def expire() -> list[str]:
    return list(_rpc("stage2_upload_expire", {}))


def cancel(user_id: str | UUID, upload_id: str | UUID) -> None:
    """Refund a pending grant only when its signed link never left the backend.

    Use after signed-link creation failed before delivery. A delivered or
    abandoned upload must wait for its two-hour expiry: cancel cannot revoke
    a signed link that the client already has.
    """
    result = _rpc("stage2_upload_cancel", {"p_user": str(user_id), "p_id": str(upload_id)})
    if not isinstance(result, dict) or not result.get("allowed"):
        raise _not_authorised()


def reject(user_id: str | UUID, upload_id: str | UUID) -> bool:
    """Release a grant whose file the backend refused and has already removed.

    The document slot and its bytes are free at once. The daily upload stays
    counted. Returns False when there was nothing to release.
    """
    result = _rpc("stage2_upload_reject", {"p_user": str(user_id), "p_id": str(upload_id)})
    return isinstance(result, dict) and bool(result.get("allowed"))
