"""Bootstrapped schemas must not run historical downgrade DDL."""
from pathlib import Path
from unittest.mock import MagicMock, call

from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest


BACKEND = Path(__file__).resolve().parents[1]
config = Config(str(BACKEND / "alembic.ini"))
config.set_main_option("script_location", str(BACKEND / "alembic"))
HISTORICAL = [revision for revision in ScriptDirectory.from_config(config).walk_revisions()
              if revision.revision != "000000000001"]


@pytest.mark.parametrize("revision", HISTORICAL, ids=lambda revision: revision.revision)
def test_historical_downgrades_refuse_bootstrap_before_ddl(monkeypatch, revision):
    operations = MagicMock()
    operations.get_bind.return_value.info = {"autocoach_live_baseline": True}
    monkeypatch.setattr(revision.module, "op", operations)
    with pytest.raises(RuntimeError, match="live baseline is retained"):
        revision.module.downgrade()
    assert operations.method_calls == [call.get_bind()]
