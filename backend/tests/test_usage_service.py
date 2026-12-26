"""Every plan uses the same atomic counter and finite document limit."""
from unittest.mock import MagicMock
import pytest
from fastapi import HTTPException
from app.core import limits
from app.services import usage, abuse_controls
from app.config import Settings

@pytest.mark.parametrize("plan,cap", [("free",2),("pro",60),("admin",200)])
def test_document_gate_uses_plan_value(monkeypatch, plan, cap):
    monkeypatch.setattr(limits, "plan_of", lambda uid: plan)
    value = MagicMock(return_value=cap)
    monkeypatch.setattr(limits, "limit_value", value)
    db = MagicMock()
    db.table.return_value.select.return_value.eq.return_value.execute.return_value.data = [{"id": i} for i in range(cap)]
    monkeypatch.setattr(abuse_controls, "supabase_admin", db)
    with pytest.raises(HTTPException) as error:
        abuse_controls.enforce_max_documents("u", 1)
    assert error.value.status_code == 429
    assert error.value.detail == f"Document limit reached ({cap}). Please delete a document or upgrade your plan."
    value.assert_called_once_with("documents", plan)

@pytest.mark.parametrize("helper,key", [(usage.consume_quiz_usage_or_429,"quiz"),(usage.enforce_review_limit_or_429,"review")])
def test_usage_helpers_never_bypass_count(monkeypatch, helper, key):
    consume=MagicMock(return_value=7)
    monkeypatch.setattr(limits,"consume",consume)
    assert helper("u") == 7
    consume.assert_called_once_with("u",key,day=None)

def test_settings_parses_admin_emails_to_normalized_set():
    cfg=Settings(_env_file=None,qdrant_url="http://test",qdrant_api_key="test",admin_emails=" Owner@Example.com,second@example.com, ,OWNER@example.com ")
    assert cfg.get_admin_emails()=={"owner@example.com","second@example.com"}
