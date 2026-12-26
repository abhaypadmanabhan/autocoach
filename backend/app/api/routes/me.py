"""Private download and resumable account removal."""
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from typing import Literal

from app.api.routes.documents import require_write_limit
from app.services.account_data import export_account, request_deletion

router = APIRouter()


class DeleteRequest(BaseModel):
    confirm: Literal["DELETE"]


@router.get("/export")
def export(user_id: UUID = Depends(require_write_limit)):
    day = datetime.now(timezone.utc).date().isoformat()
    return JSONResponse(export_account(str(user_id)), headers={
        "Content-Disposition": f'attachment; filename="autocoach-export-{day}.json"',
        "Cache-Control": "no-store"})


@router.delete("")
def delete(payload: DeleteRequest, authorization: str = Header(...),
           user_id: UUID = Depends(require_write_limit)):
    return request_deletion(str(user_id), authorization[len("Bearer "):])
