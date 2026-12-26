"""Reserve whole features; each model call draws a ceiling and settles real cost.

After a crash, expiry charges unsettled draws at their ceilings and returns the
unused part. A slow quiz can reserve again after its old allocation expires.
"""
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

import sentry_sdk
from fastapi import HTTPException

from app.core.supabase import supabase_admin
from app.services.llm import SpendCapReached

logger = logging.getLogger(__name__)


class SpendStopped(SpendCapReached):
    """The shared budget refused work, including a database outage."""


class _SpendDatabaseUnavailable(SpendStopped):
    """Distinguish an unknown database outcome from a known budget refusal."""


_active: ContextVar["Reservation | None"] = ContextVar("spend_reservation", default=None)
_draw: ContextVar[tuple[str, str] | None] = ContextVar("spend_draw", default=None)


def _money(value: Decimal | float | int | str) -> str:
    number = Decimal(str(value))
    if not number.is_finite() or number < 0:
        raise ValueError("cost must be a finite nonnegative amount")
    return str(number)


def _call(name: str, params: dict) -> object:
    try:
        result = supabase_admin.rpc(name, params).execute().data
    except Exception as error:
        logger.error("Spend database call %s failed (%s)", name, type(error).__name__)
        raise _SpendDatabaseUnavailable("Shared spend budget is unavailable") from None
    if isinstance(result, dict) and result.get("error") == "account_deleted":
        raise HTTPException(401, detail="This account has been deleted.")
    if result is None or (isinstance(result, dict) and not result.get("allowed")):
        raise SpendStopped("Shared spend budget has no room")
    if isinstance(result, dict):
        if result.get("over"):
            logger.error("Model cost exceeded its draw ceiling; recorded the ceiling")
        for mark in (50, 80):
            if result.get(f"alert{mark}"):
                message = f"Monthly model budget reached {mark}%"
                logger.error(message)
                if sentry_sdk.is_initialized():
                    sentry_sdk.capture_message(message, level="error")
    return result


@dataclass(frozen=True)
class Reservation:
    id: str
    user_id: str
    feature: str
    ref: str
    reserved: Decimal

    def draw(self, max_cost_usd: Decimal | float | str) -> None:
        if _draw.get() is not None:
            raise SpendStopped("Settle the current draw before making another call")
        result = _call("stage2_spend_draw", {"p_id": self.id, "p_maximum": _money(max_cost_usd)})
        _draw.set((self.id, result["draw_id"]))

    def settle(self, actual_cost_usd: Decimal | float | str) -> None:
        pending = _draw.get()
        if pending is None or pending[0] != self.id:
            raise SpendStopped("There is no matching model draw")
        actual = _money(actual_cost_usd)
        try:
            _call("stage2_spend_settle", {"p_id": self.id, "p_draw": pending[1], "p_actual": actual})
        except _SpendDatabaseUnavailable:
            logger.error("Paid model cost could not settle; expiry will charge any outstanding draw ceiling")
        finally:
            _draw.set(None)

    def close(self) -> None:
        if _call("stage2_spend_close", {"p_id": self.id}) is not True:
            raise SpendStopped("Outstanding model draw keeps this reservation open")


def reserve(user_id: str | UUID, feature: str, ref: str, amount_usd: Decimal | float | str,
            *, expires_in: int = 7200) -> Reservation:
    result = _call("stage2_spend_reserve", {"p_user": str(user_id), "p_feature": feature,
        "p_ref": str(ref), "p_amount": _money(amount_usd), "p_ttl": expires_in})
    return Reservation(str(result["id"]), str(user_id), feature, str(ref), Decimal(str(result["reserved"])))


@contextmanager
def reservation(user_id: str | UUID, feature: str, ref: str, amount_usd: Decimal | float | str,
                *, close_on_exit: bool = True, expires_in: int = 7200):
    """Use close_on_exit=False for a quiz that spans requests; close at its end.

    Reusing the same user/feature/ref binds the original open reservation without
    reserving twice. Background tasks must enter their own context explicitly.
    """
    item = reserve(user_id, feature, ref, amount_usd, expires_in=expires_in)
    token = _active.set(item)
    draw_token = _draw.set(None)
    try:
        yield item
    finally:
        _active.reset(token)
        _draw.reset(draw_token)
        if close_on_exit:
            try:
                item.close()
            except Exception as error:
                logger.error("Reservation close failed; expiry will reconcile (%s)", type(error).__name__)


def current() -> Reservation | None:
    return _active.get()


def draw(max_cost_usd: Decimal | float | str) -> None:
    item = current()
    if item is None:
        raise SpendStopped("A reservation is required before a model call")
    item.draw(max_cost_usd)


def settle(actual_cost_usd: Decimal | float | str) -> None:
    item = current()
    if item is None:
        raise SpendStopped("A reservation is required to settle a model call")
    item.settle(actual_cost_usd)


def release_expired() -> int:
    return int(_call("stage2_spend_expire", {}))


def forget(user_id: str | UUID) -> int:
    """Reconcile and remove closed rows, returning how many user rows remain.

    Stop new account work first. Repeat until zero: a concurrent open reservation
    survives this pass and is reconciled by the next one.
    """
    return int(_call("stage2_spend_forget", {"p_user": str(user_id)}))
