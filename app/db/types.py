from __future__ import annotations

from sqlalchemy import JSON
from sqlalchemy.dialects.postgresql import JSONB

# Uses native JSONB on PostgreSQL (indexable, binary) and standard JSON on SQLite (for tests).
JSONVariant = JSON().with_variant(JSONB(), "postgresql")
