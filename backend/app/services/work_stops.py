"""A budget stop or deleted account is never an outage to route around."""
from fastapi import HTTPException

from app.services.llm import SpendCapReached


def propagate_stop(error: BaseException) -> None:
    if isinstance(error, SpendCapReached) or (
        isinstance(error, HTTPException) and error.status_code == 401
    ):
        raise error
