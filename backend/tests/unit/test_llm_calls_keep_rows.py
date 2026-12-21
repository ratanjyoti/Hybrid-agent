"""llm_calls rows outlive their run and session (QA pages-config-01, ADR 0042): the schema side."""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from app.db.models import LlmCall

BACKEND = Path(__file__).resolve().parents[2]


def test_llm_calls_links_are_cleared_not_cascaded() -> None:
    table = LlmCall.__table__
    fks = {fk.parent.name: fk for fk in table.foreign_keys}
    # user_id (ADR 0047) says whose monthly limit a call counts towards.
    assert {name: fk.ondelete for name, fk in fks.items()} == {
        "run_id": "SET NULL",
        "session_id": "SET NULL",
        "user_id": "SET NULL",
    }
    assert table.c.run_id.nullable and table.c.session_id.nullable
    assert not table.c.project_id.foreign_keys  # keeps a deleted project's id for the Usage filter


def test_the_migration_is_on_the_one_line_of_history() -> None:
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))
    rev = script.get_revision("3f6338bec6cb")
    assert rev is not None and rev.down_revision == "7c1e2b9d0a10"
    heads = script.get_heads()
    assert len(heads) == 1, f"two migrations share a parent, so alembic upgrade head would fail: {heads}"
    assert "3f6338bec6cb" in {r.revision for r in script.walk_revisions("base", heads[0])}
