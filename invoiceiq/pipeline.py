"""State machine, queue, stage handlers, review, and webhook outbox/dispatch."""

import hashlib
import hmac
import json
import os
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta

import httpx
import sqlalchemy as sa
from cryptography.fernet import Fernet
from sqlalchemy.exc import IntegrityError

from . import metrics
from .config import Settings
from .db import audit_log, corrections, dead_letters, deliveries, documents, jobs, utcnow, webhooks
from .extractor import ModelAdapter, extract_invoice
from .logs import log
from .routing import route
from .schemas import Invoice, to_invoice
from .storage import Storage
from .textextract import OcrEngine, extract_text
from .validation import Issue, validate

TERMINAL = ("approved", "rejected")
ALLOWED = {
    "uploaded": {"parsed", "review"},
    "parsed": {"extracted", "review"},
    "extracted": {"validated", "review"},
    "validated": {"approved", "review", "rejected"},
    "review": {"approved", "rejected"},
}
QUEUE_FOR = {"parse": "ocr", "extract": "extract"}


class InvalidTransition(Exception):
    pass


@dataclass
class Ctx:
    settings: Settings
    engine: sa.Engine
    storage: Storage
    cipher: Fernet
    model: ModelAdapter
    ocr: OcrEngine


# ---------- state machine ----------
def transition(c: sa.Connection, doc_id: str, to: str, actor: str, event: str,
               detail: dict | None = None, **cols: object) -> None:
    """Compare-and-set state change + audit row, in the caller's transaction."""
    frm = [s for s, tos in ALLOWED.items() if to in tos]
    cur = c.execute(sa.select(documents.c.state).where(documents.c.id == doc_id)).scalar_one()
    r = c.execute(sa.update(documents).where(documents.c.id == doc_id, documents.c.state.in_(frm))
                  .values(state=to, updated_at=utcnow(), **cols))
    if r.rowcount != 1:
        raise InvalidTransition(f"{doc_id}: {cur} -> {to}")
    c.execute(sa.insert(audit_log).values(document_id=doc_id, actor=actor, event=event,
                                          from_state=cur, to_state=to, detail=detail))
    metrics.TRANSITIONS.labels(to).inc()


def audit(c: sa.Connection, doc_id: str, actor: str, event: str, detail: dict | None = None) -> None:
    c.execute(sa.insert(audit_log).values(document_id=doc_id, actor=actor, event=event, detail=detail))


# ---------- queue ----------
def enqueue(c: sa.Connection, kind: str, doc_id: str, max_attempts: int) -> None:
    c.execute(sa.insert(jobs).values(queue=QUEUE_FOR[kind], kind=kind, document_id=doc_id,
                                     status="queued", max_attempts=max_attempts))


def claim(engine: sa.Engine, queues: list[str], lease_s: int) -> sa.Row | None:
    """Claim one job. Expired leases (killed workers) are reclaimable; compare-and-set on attempts."""
    with engine.begin() as c:
        now = utcnow()
        q = (sa.select(jobs).where(jobs.c.queue.in_(queues), sa.or_(
            sa.and_(jobs.c.status == "queued", jobs.c.available_at <= now),
            sa.and_(jobs.c.status == "running", jobs.c.locked_until < now)))
            .order_by(jobs.c.available_at, jobs.c.id).limit(1).with_for_update(skip_locked=True))
        row = c.execute(q).first()
        if row is None:
            return None
        if row.attempts >= row.max_attempts:  # poison pill: crashed/failed too often
            c.execute(sa.update(jobs).where(jobs.c.id == row.id, jobs.c.attempts == row.attempts)
                      .values(status="dead", last_error=row.last_error or "lease expired repeatedly"))
            _dead_to_review(c, row.document_id, row.last_error or "worker crashed repeatedly")
            return None
        r = c.execute(sa.update(jobs).where(jobs.c.id == row.id, jobs.c.attempts == row.attempts)
                      .values(status="running", attempts=row.attempts + 1,
                              locked_until=now + timedelta(seconds=lease_s)))
        return c.execute(sa.select(jobs).where(jobs.c.id == row.id)).first() if r.rowcount else None


def _dead_to_review(c: sa.Connection, doc_id: str, err: str) -> None:
    st = c.execute(sa.select(documents.c.state).where(documents.c.id == doc_id)).scalar_one()
    if st in ALLOWED:
        transition(c, doc_id, "review", "system", "processing_failed", {"error": err[:500]},
                   error=err[:500], decision={"decision": "review", "score": 0.0,
                                              "reasons": ["processing_failed"]})


def run_one(ctx: Ctx, queues: list[str]) -> bool:
    job = claim(ctx.engine, queues, ctx.settings.lease_seconds)
    if job is None:
        return False
    t0 = time.perf_counter()
    try:
        {"parse": handle_parse, "extract": handle_extract}[job.kind](ctx, job.document_id)
        with ctx.engine.begin() as c:
            c.execute(sa.update(jobs).where(jobs.c.id == job.id).values(status="done", locked_until=None))
        result = "ok"
    except Exception as e:  # noqa: BLE001 - any failure must requeue or dead-letter the job
        err = f"{type(e).__name__}: {e}"[:500]
        with ctx.engine.begin() as c:
            if job.attempts >= job.max_attempts:
                c.execute(sa.update(jobs).where(jobs.c.id == job.id)
                          .values(status="dead", last_error=err, locked_until=None))
                _dead_to_review(c, job.document_id, err)
            else:
                c.execute(sa.update(jobs).where(jobs.c.id == job.id).values(
                    status="queued", last_error=err, locked_until=None,
                    available_at=utcnow() + timedelta(seconds=min(2 ** job.attempts, 30))))
        log.warning("job_failed", job_id=job.id, kind=job.kind, error=err)
        result = "error"
    metrics.JOBS.labels(job.kind, result).inc()
    metrics.JOB_SECONDS.labels(job.kind).observe(time.perf_counter() - t0)
    return True


# ---------- stage handlers (idempotent: they no-op if the document already moved on) ----------
def _state(ctx: Ctx, doc_id: str) -> sa.Row:
    with ctx.engine.connect() as c:
        return c.execute(sa.select(documents).where(documents.c.id == doc_id)).one()


def _chaos(point: str) -> None:
    """Test hook: INVOICEIQ_HANG_AT=<point> sleeps so a test can SIGKILL the worker mid-document."""
    if os.environ.get("INVOICEIQ_HANG_AT") == point:
        time.sleep(float(os.environ.get("INVOICEIQ_HANG_SECONDS", "60")))


def handle_parse(ctx: Ctx, doc_id: str) -> None:
    d = _state(ctx, doc_id)
    if d.state != "uploaded":
        return
    pt = extract_text(ctx.storage.get(d.storage_key), d.content_type, ctx.ocr)
    _chaos("parse")
    with ctx.engine.begin() as c:
        transition(c, doc_id, "parsed", "worker", "parsed", {"source": pt.source, "quality": pt.quality},
                   text_enc=ctx.cipher.encrypt(pt.text.encode()), text_source=pt.source,
                   ocr_quality=pt.quality)
        enqueue(c, "extract", doc_id, ctx.settings.max_attempts)


def _norm(s: str | None) -> str:
    return "".join(ch for ch in (s or "").lower() if ch.isalnum())


def is_duplicate(c: sa.Connection, doc_id: str, inv: Invoice) -> bool:
    if not (inv.supplier_name and inv.invoice_number and inv.total is not None):
        return False
    rows = c.execute(sa.select(documents.c.fields).where(
        documents.c.id != doc_id, documents.c.state.in_(("approved", "review", "validated")),
        documents.c.fields.is_not(None))).scalars()
    for f in rows:
        f = f if isinstance(f, dict) else json.loads(f)
        if (_norm(f.get("invoice_number")) == _norm(inv.invoice_number)
                and _norm(f.get("supplier_name")) == _norm(inv.supplier_name)
                and f.get("total") == inv.total and f.get("currency") == inv.currency):
            return True
    return False


def handle_extract(ctx: Ctx, doc_id: str) -> None:
    d = _state(ctx, doc_id)
    if d.state != "parsed":
        return
    text = ctx.cipher.decrypt(d.text_enc).decode()
    ex = extract_invoice(ctx.model, text, ctx.settings.max_repairs)
    if ex.attempts > 1:
        metrics.REPAIRS.inc()
    _chaos("extract")
    inv = to_invoice(ex.invoice)
    conf = ex.invoice.field_confidence
    with ctx.engine.begin() as c:
        transition(c, doc_id, "extracted", "worker", "extracted", {"attempts": ex.attempts},
                   fields=json.loads(inv.model_dump_json()), field_confidence=conf)
        issues = validate(inv)
        dup = is_duplicate(c, doc_id, inv)
        if dup:
            issues.append(Issue("duplicate_invoice", "error", "invoice_number",
                                "same supplier, number, total and currency already processed"))
        transition(c, doc_id, "validated", "worker", "validated", None,
                   validation=[i.dict() for i in issues])
        dec = route(inv, issues, conf, d.ocr_quality if d.ocr_quality is not None else 1.0,
                    ctx.settings.approve_threshold, dup)
        _apply_decision(ctx, c, doc_id, dec, inv)


def _apply_decision(ctx: Ctx, c: sa.Connection, doc_id: str, dec: dict, inv: Invoice) -> None:
    to = {"approve": "approved", "review": "review", "reject": "rejected"}[dec["decision"]]
    transition(c, doc_id, to, "worker", f"routed_{dec['decision']}", dec, decision=dec)
    if to == "approved":
        emit_deliveries(c, doc_id, inv)


# ---------- review ----------
def apply_correction(ctx: Ctx, doc_id: str, new: Invoice, reviewer: str) -> tuple[str, list[Issue]]:
    """Store the correction, re-validate, approve if clean. Raises InvalidTransition if not in review."""
    issues = validate(new)
    errors = [i for i in issues if i.severity == "error"]
    with ctx.engine.begin() as c:
        row = c.execute(sa.select(documents.c.state, documents.c.fields).where(
            documents.c.id == doc_id)).one()
        if row.state != "review":
            raise InvalidTransition(f"{doc_id} is {row.state}, not review")
        c.execute(sa.insert(corrections).values(document_id=doc_id, reviewer=reviewer,
                                                before=row.fields,
                                                after=json.loads(new.model_dump_json())))
        c.execute(sa.update(documents).where(documents.c.id == doc_id).values(
            fields=json.loads(new.model_dump_json()), validation=[i.dict() for i in issues],
            updated_at=utcnow()))
        audit(c, doc_id, reviewer, "corrected", {"errors": [i.code for i in errors]})
        if errors:
            return "review", issues
        transition(c, doc_id, "approved", reviewer, "approved_by_review", None,
                   decision={"decision": "approve", "score": 1.0, "reasons": ["human_review"]})
        emit_deliveries(c, doc_id, new)
    return "approved", issues


# ---------- webhooks ----------
def sign(secret: str, body: bytes, ts: int) -> str:
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def verify_signature(secret: str, body: bytes, header: str, tolerance: int = 300,
                     now: float | None = None) -> bool:
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        ts = int(parts["t"])
    except (ValueError, KeyError):
        return False
    if abs((now if now is not None else time.time()) - ts) > tolerance:
        return False
    return hmac.compare_digest(sign(secret, body, ts), header)


def emit_deliveries(c: sa.Connection, doc_id: str, inv: Invoice) -> None:
    """Transactional outbox: one row per (document, endpoint); the unique constraint makes it exactly-once."""
    for hook in c.execute(sa.select(webhooks.c.id).where(webhooks.c.active.is_(True))).scalars():
        try:
            with c.begin_nested():
                eid = str(uuid.uuid4())
                c.execute(sa.insert(deliveries).values(
                    event_id=eid, document_id=doc_id, webhook_id=hook,
                    payload={"event_id": eid, "type": "document.approved", "document_id": doc_id,
                             "fields": json.loads(inv.model_dump_json())}))
        except IntegrityError:
            pass  # already queued/delivered for this endpoint


def dispatch_due(ctx: Ctx, transport: httpx.BaseTransport | None = None, limit: int = 20) -> int:
    s, n = ctx.settings, 0
    with httpx.Client(timeout=s.webhook_timeout, transport=transport) as client:
        while n < limit:
            with ctx.engine.begin() as c:  # claim: push next_attempt_at out so a crash retries later
                now = utcnow()
                row = c.execute(sa.select(deliveries).where(
                    deliveries.c.status == "pending", deliveries.c.next_attempt_at <= now)
                    .order_by(deliveries.c.id).limit(1).with_for_update(skip_locked=True)).first()
                if row is None:
                    break
                r = c.execute(sa.update(deliveries).where(
                    deliveries.c.id == row.id, deliveries.c.attempts == row.attempts).values(
                    attempts=row.attempts + 1,
                    next_attempt_at=now + timedelta(seconds=s.webhook_timeout + 30)))
                if r.rowcount != 1:
                    continue
                hook = c.execute(sa.select(webhooks).where(webhooks.c.id == row.webhook_id)).one()
            n += 1
            body = json.dumps(row.payload, sort_keys=True, separators=(",", ":")).encode()
            status, err = None, None
            try:
                resp = client.post(hook.url, content=body, headers={
                    "Content-Type": "application/json",
                    "X-InvoiceIQ-Event-Id": row.event_id,  # stable across retries: receiver dedupes
                    "X-InvoiceIQ-Signature": sign(hook.secret, body, int(time.time()))})
                status = resp.status_code
                if not 200 <= status < 300:
                    err = f"HTTP {status}"
            except httpx.HTTPError as e:
                err = f"{type(e).__name__}: {e}"[:300]
            with ctx.engine.begin() as c:
                attempts = row.attempts + 1
                if err is None:
                    c.execute(sa.update(deliveries).where(deliveries.c.id == row.id).values(
                        status="delivered", last_status=status, last_error=None))
                    metrics.WEBHOOKS.labels("delivered").inc()
                elif attempts >= s.webhook_max_attempts:
                    c.execute(sa.update(deliveries).where(deliveries.c.id == row.id).values(
                        status="dead", last_status=status, last_error=err))
                    c.execute(sa.insert(dead_letters).values(
                        delivery_id=row.id, document_id=row.document_id,
                        webhook_id=row.webhook_id, payload=row.payload, last_error=err))
                    metrics.WEBHOOKS.labels("dead").inc()
                else:
                    c.execute(sa.update(deliveries).where(deliveries.c.id == row.id).values(
                        last_status=status, last_error=err, next_attempt_at=utcnow() + timedelta(
                            seconds=s.webhook_backoff_base * 2 ** (attempts - 1))))
                    metrics.WEBHOOKS.labels("retry").inc()
    return n


# ---------- ingestion ----------
def sniff(data: bytes) -> str | None:
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


def create_document(ctx: Ctx, data: bytes, filename: str) -> tuple[str, str, bool]:
    """Returns (id, state, duplicate). Same bytes -> same document, never a second pipeline run."""
    ctype = sniff(data)
    if ctype is None:
        raise ValueError("unsupported file type (PDF, PNG or JPEG only)")
    sha = hashlib.sha256(data).hexdigest()

    def existing() -> sa.Row | None:
        with ctx.engine.connect() as c:
            return c.execute(sa.select(documents.c.id, documents.c.state).where(
                documents.c.sha256 == sha)).first()

    if (row := existing()) is not None:
        metrics.UPLOADS.labels("true").inc()
        return row.id, row.state, True
    doc_id = str(uuid.uuid4())
    key = f"{doc_id}.bin"
    ctx.storage.put(key, data)
    try:
        with ctx.engine.begin() as c:
            c.execute(sa.insert(documents).values(
                id=doc_id, sha256=sha, filename=os.path.basename(filename)[:255],
                content_type=ctype, storage_key=key, state="uploaded"))
            audit(c, doc_id, "api", "uploaded", {"bytes": len(data)})
            enqueue(c, "parse", doc_id, ctx.settings.max_attempts)
    except IntegrityError:  # lost a race with a concurrent identical upload
        ctx.storage.delete(key)
        row = existing()
        assert row is not None
        metrics.UPLOADS.labels("true").inc()
        return row.id, row.state, True
    metrics.UPLOADS.labels("false").inc()
    return doc_id, "uploaded", False


# ---------- retention ----------
def purge(ctx: Ctx, days: int) -> int:
    """Delete originals + extracted text of terminal documents older than `days`."""
    cutoff = utcnow() - timedelta(days=days)
    n = 0
    with ctx.engine.begin() as c:
        rows = c.execute(sa.select(documents.c.id, documents.c.storage_key).where(
            documents.c.state.in_(TERMINAL), documents.c.updated_at < cutoff,
            documents.c.purged_at.is_(None))).all()
        for r in rows:
            ctx.storage.delete(r.storage_key)
            c.execute(sa.update(documents).where(documents.c.id == r.id).values(
                text_enc=None, purged_at=utcnow()))
            audit(c, r.id, "system", "purged", {"retention_days": days})
            n += 1
    return n
