"""Schema (SQLAlchemy Core), engine factory, and the append-only audit log guard."""

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy import event

md = sa.MetaData()


def utcnow() -> datetime:
    """Naive UTC (portable across SQLite/PostgreSQL)."""
    return datetime.now(UTC).replace(tzinfo=None)


STATES = ("uploaded", "parsed", "extracted", "validated", "review", "approved", "rejected")

documents = sa.Table(
    "documents", md,
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("sha256", sa.String(64), nullable=False, unique=True),
    sa.Column("filename", sa.String(255), nullable=False),
    sa.Column("content_type", sa.String(64), nullable=False),
    sa.Column("storage_key", sa.String(255), nullable=False),
    sa.Column("state", sa.String(16), nullable=False, index=True),
    sa.Column("text_enc", sa.LargeBinary),  # encrypted extracted text
    sa.Column("text_source", sa.String(8)),  # pdf | ocr
    sa.Column("ocr_quality", sa.Float),
    sa.Column("fields", sa.JSON),  # Invoice (minor units)
    sa.Column("field_confidence", sa.JSON),
    sa.Column("validation", sa.JSON),  # list of issues
    sa.Column("decision", sa.JSON),  # {decision, score, reasons}
    sa.Column("error", sa.Text),
    sa.Column("purged_at", sa.DateTime),
    sa.Column("created_at", sa.DateTime, nullable=False, default=utcnow),
    sa.Column("updated_at", sa.DateTime, nullable=False, default=utcnow),
    sa.CheckConstraint(
        "state IN ('uploaded','parsed','extracted','validated','review','approved','rejected')",
        name="ck_documents_state",
    ),
)

audit_log = sa.Table(
    "audit_log", md,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("document_id", sa.String(36), nullable=False, index=True),
    sa.Column("ts", sa.DateTime, nullable=False, default=utcnow),
    sa.Column("actor", sa.String(64), nullable=False),
    sa.Column("event", sa.String(64), nullable=False),
    sa.Column("from_state", sa.String(16)),
    sa.Column("to_state", sa.String(16)),
    sa.Column("detail", sa.JSON),
)

jobs = sa.Table(
    "jobs", md,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("queue", sa.String(16), nullable=False),  # ocr | extract
    sa.Column("kind", sa.String(16), nullable=False),  # parse | extract
    sa.Column("document_id", sa.String(36), nullable=False),
    sa.Column("status", sa.String(8), nullable=False, default="queued"),  # queued|running|done|dead
    sa.Column("attempts", sa.Integer, nullable=False, default=0),
    sa.Column("max_attempts", sa.Integer, nullable=False, default=3),
    sa.Column("available_at", sa.DateTime, nullable=False, default=utcnow),
    sa.Column("locked_until", sa.DateTime),
    sa.Column("last_error", sa.Text),
    sa.Column("created_at", sa.DateTime, nullable=False, default=utcnow),
    sa.UniqueConstraint("document_id", "kind", name="uq_jobs_document_kind"),
    sa.Index("ix_jobs_claim", "queue", "status", "available_at"),
)

webhooks = sa.Table(
    "webhooks", md,
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("url", sa.String(500), nullable=False),
    sa.Column("secret", sa.String(128), nullable=False),
    sa.Column("active", sa.Boolean, nullable=False, default=True),
    sa.Column("created_at", sa.DateTime, nullable=False, default=utcnow),
)

deliveries = sa.Table(
    "deliveries", md,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("event_id", sa.String(36), nullable=False, unique=True),  # idempotency key
    sa.Column("document_id", sa.String(36), nullable=False, index=True),
    sa.Column("webhook_id", sa.String(36), nullable=False),
    sa.Column("payload", sa.JSON, nullable=False),
    sa.Column("status", sa.String(10), nullable=False, default="pending"),  # pending|delivered|dead
    sa.Column("attempts", sa.Integer, nullable=False, default=0),
    sa.Column("next_attempt_at", sa.DateTime, nullable=False, default=utcnow),
    sa.Column("last_status", sa.Integer),
    sa.Column("last_error", sa.Text),
    sa.Column("created_at", sa.DateTime, nullable=False, default=utcnow),
    # one delivery per (document, endpoint), ever: re-processing cannot double-deliver
    sa.UniqueConstraint("document_id", "webhook_id", name="uq_delivery_doc_hook"),
)

dead_letters = sa.Table(
    "dead_letters", md,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("delivery_id", sa.Integer, nullable=False),
    sa.Column("document_id", sa.String(36), nullable=False),
    sa.Column("webhook_id", sa.String(36), nullable=False),
    sa.Column("payload", sa.JSON, nullable=False),
    sa.Column("last_error", sa.Text),
    sa.Column("ts", sa.DateTime, nullable=False, default=utcnow),
)

corrections = sa.Table(
    "corrections", md,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("document_id", sa.String(36), nullable=False, index=True),
    sa.Column("ts", sa.DateTime, nullable=False, default=utcnow),
    sa.Column("reviewer", sa.String(64), nullable=False),
    sa.Column("before", sa.JSON),
    sa.Column("after", sa.JSON, nullable=False),
)


def make_engine(url: str) -> sa.Engine:
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    if url.startswith("sqlite"):
        eng = sa.create_engine(url, connect_args={"timeout": 30})

        @event.listens_for(eng, "connect")
        def _pragmas(dbapi_conn, _):  # type: ignore[no-untyped-def]
            dbapi_conn.execute("PRAGMA journal_mode=WAL")
            dbapi_conn.execute("PRAGMA busy_timeout=30000")

        return eng
    return sa.create_engine(url, pool_pre_ping=True)


_PG_AUDIT = """
CREATE OR REPLACE FUNCTION audit_log_immutable() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION 'audit_log is append-only'; END; $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS audit_log_no_change ON audit_log;
CREATE TRIGGER audit_log_no_change BEFORE UPDATE OR DELETE ON audit_log
FOR EACH ROW EXECUTE FUNCTION audit_log_immutable();
"""
_SQLITE_AUDIT = [
    ("CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log "
    "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END"),
    ("CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log "
    "BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END"),
]


def init_db(engine: sa.Engine) -> None:
    md.create_all(engine)
    with engine.begin() as c:
        if engine.dialect.name == "postgresql":
            c.execute(sa.text("SELECT pg_advisory_xact_lock(8472)"))  # concurrent bootstraps
            c.execute(sa.text(_PG_AUDIT))
        else:
            for stmt in _SQLITE_AUDIT:
                c.execute(sa.text(stmt))
