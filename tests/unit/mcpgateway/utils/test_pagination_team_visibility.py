# -*- coding: utf-8 -*-
"""Tests for team visibility pagination fast path."""

# Standard
import asyncio
from datetime import datetime

# Third-Party
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# First-Party
from mcpgateway.utils.pagination import encode_cursor, unified_paginate


class _Base(DeclarativeBase):
    """Base class for local test mappings."""

    pass


class _VisibleItem(_Base):
    """Minimal mapped item for compiling visibility pagination SQL."""

    __tablename__ = "visible_items"

    id: Mapped[str] = mapped_column(sa.String, primary_key=True)
    team_id: Mapped[str] = mapped_column(sa.String)
    owner_email: Mapped[str] = mapped_column(sa.String)
    visibility: Mapped[str] = mapped_column(sa.String)
    enabled: Mapped[bool] = mapped_column(sa.Boolean)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime)


class _Item:
    """Simple row object returned by the DB stub."""

    def __init__(self, item_id: str, created_at: datetime):
        """Initialize an item with cursor fields."""
        self.id = item_id
        self.created_at = created_at


class _Result:
    """Minimal SQLAlchemy result stub."""

    def __init__(self, rows):
        """Store rows returned by the stub."""
        self._rows = rows

    def all(self):
        """Return all rows."""
        return self._rows

    def scalars(self):
        """Return the scalar-result stub."""
        return self


class _Dialect:
    """DB dialect stub."""

    name = "postgresql"


class _Bind:
    """DB bind stub."""

    dialect = _Dialect()


class _Db:
    """Capture executed statements without touching a real database."""

    bind = _Bind()

    def __init__(self):
        """Initialize captured statement storage."""
        self.statements = []
        self._created = datetime(2026, 1, 1, 12, 0, 0)

    def execute(self, statement):
        """Capture the statement and return one extra ordered object."""
        self.statements.append(statement)
        return _Result([_Item("3", self._created), _Item("2", self._created), _Item("1", self._created)])


def _base_query():
    """Build a representative team-scoped query with fast-path metadata."""
    base_query = sa.select(_VisibleItem).where(_VisibleItem.enabled.is_(True)).order_by(_VisibleItem.created_at.desc(), _VisibleItem.id.desc())
    scoped_query = base_query.where(
        sa.or_(
            _VisibleItem.visibility == "public",
            sa.and_(_VisibleItem.team_id == "team-1", _VisibleItem.visibility == "team"),
            sa.and_(_VisibleItem.team_id == "team-1", _VisibleItem.owner_email == "owner@test.com", _VisibleItem.visibility == "private"),
        )
    )
    return scoped_query.execution_options(
        team_visibility_fast_filter={
            "base_query": base_query,
            "model": _VisibleItem,
            "team_id": "team-1",
            "user_email": "owner@test.com",
        }
    )


def test_team_visibility_fast_path_uses_branch_limited_union_and_scoped_fetch():
    """Postgres fast path uses a branch-limited ID subquery in a scoped fetch."""
    db = _Db()
    unified_result = asyncio.run(unified_paginate(db, _base_query(), limit=2))
    items, next_cursor = unified_result

    assert [item.id for item in items] == ["3", "2"]
    assert next_cursor is not None
    assert len(unified_result) == 2
    assert len(db.statements) == 1

    compiled = str(db.statements[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert compiled.count("UNION ALL") == 2
    assert compiled.count("LIMIT 3") == 4
    assert "visible_items.id IN (SELECT" in compiled
    assert "visible_items.visibility = 'public'" in compiled
    assert "visible_items.visibility = 'team'" in compiled
    assert "visible_items.visibility = 'private'" in compiled


def test_team_visibility_fast_path_applies_cursor_to_union_branches():
    """Cursor continuation is pushed into every visibility branch."""
    db = _Db()
    cursor = encode_cursor({"created_at": datetime(2026, 1, 1, 12, 0, 0).isoformat(), "id": "3"})

    asyncio.run(unified_paginate(db, _base_query(), cursor=cursor, limit=2))

    compiled = str(db.statements[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert compiled.count("visible_items.created_at < '2026-01-01 12:00:00'") == 3
    assert compiled.count("visible_items.id < '3'") == 3
