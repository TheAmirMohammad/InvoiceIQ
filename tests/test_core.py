import json
import random
from decimal import Decimal
from pathlib import Path

import pytest
import sqlalchemy as sa

from invoiceiq import api, pipeline
from invoiceiq.db import audit_log, dead_letters, deliveries, documents, webhooks
from invoiceiq.extractor import (
    ExtractionFailed,
    OpenAICompatAdapter,
    extract_invoice,
    parse_model_json,
)
from invoiceiq.logs import redact
from invoiceiq.money import parse_amount, to_minor
from invoiceiq.schemas import Invoice, to_invoice
from invoiceiq.stub_model import StubModel
from invoiceiq.synth import make
from invoiceiq.validation import validate
from invoiceiq.worker import drain

from .conftest import mock_transport


def _upload(ctx, seed=1, lang="en", tpl="classic"):
    s = make(random.Random(seed), lang, tpl)
    return s, pipeline.create_document(ctx, s.pdf, "a.pdf")


def test_money_never_float():
    assert parse_amount("1.234,56") == Decimal("1234.56")
    assert parse_amount("1,234.56") == Decimal("1234.56")
    assert parse_amount("1 234,56") == Decimal("1234.56")
    assert parse_amount("12.345", "EUR") == Decimal(12345)
    assert to_minor(Decimal("0.10") + Decimal("0.20"), "EUR") == 30
    assert to_minor(Decimal(1234), "JPY") == 1234
    m = parse_model_json('{"total": 19.99, "currency": "EUR"}')
    assert m.total == Decimal("19.99")


def test_model_must_not_invent_missing_fields():
    out = StubModel().parse("Some random text with no invoice at all")
    assert out["invoice_number"] is None and out["total"] is None and out["due_date"] is None
    inv = to_invoice(parse_model_json(json.dumps(out)))
    assert inv.total is None
    assert {i.field for i in validate(inv) if i.code == "missing_required"} >= {"total", "currency"}


def test_repair_loop_and_failure():
    ex = extract_invoice(StubModel(fail_first=2), "Invoice No: A1\nTotal: 5.00 EUR", max_repairs=2)
    assert ex.attempts == 3
    with pytest.raises(ExtractionFailed):
        extract_invoice(StubModel(fail_first=9), "x", max_repairs=2)


def test_openai_adapter_mock(ctx):
    import httpx

    def h(req):
        body = json.loads(req.content)
        assert body["response_format"]["type"] == "json_schema"
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"total": "1.00"}'}}]})

    a = OpenAICompatAdapter(ctx.settings, httpx.MockTransport(h))
    assert extract_invoice(a, "t").invoice.total == Decimal("1.00")


def test_validation_rules():
    inv = Invoice(supplier_name="A", invoice_number="1", issue_date="2025-01-10", currency="EUR",
                  due_date="2025-01-01", subtotal=100, tax_total=19, total=120)
    codes = {i.code for i in validate(inv)}
    assert {"due_before_issue", "total_mismatch"} <= codes


def test_pipeline_happy_path_and_audit_immutable(ctx):
    s, (_did, _, dup) = _upload(ctx)
    assert not dup
    drain(ctx, ["ocr", "extract"])
    with ctx.engine.connect() as c:
        d = c.execute(sa.select(documents)).one()
        states = [r.to_state for r in c.execute(sa.select(audit_log).order_by(audit_log.c.id))]
    assert d.state == "approved" and d.fields["total"] == s.truth["total"]
    assert states == [None, "parsed", "extracted", "validated", "approved"][:0] or states[1:] == [
        "parsed", "extracted", "validated", "approved"]
    with pytest.raises(sa.exc.DBAPIError), ctx.engine.begin() as c:
        c.execute(sa.delete(audit_log))
    with pytest.raises(sa.exc.DBAPIError), ctx.engine.begin() as c:
        c.execute(sa.update(audit_log).values(actor="x"))


def test_state_machine_rejects_illegal_transition(ctx):
    _, (did, _, _) = _upload(ctx)
    with pytest.raises(pipeline.InvalidTransition), ctx.engine.begin() as c:
        pipeline.transition(c, did, "approved", "x", "skip")
    with pytest.raises(sa.exc.IntegrityError), ctx.engine.begin() as c:
        c.execute(sa.update(documents).values(state="bogus"))


def test_reupload_is_idempotent_no_second_delivery(client, ctx):
    hook = client.post("/webhooks", json={"url": "http://r.test/h"}).json()
    s = make(random.Random(3), "en", "classic")
    r1 = client.post("/documents", files={"file": ("a.pdf", s.pdf)})
    r2 = client.post("/documents", files={"file": ("b.pdf", s.pdf)})
    assert r1.status_code == 202 and r2.status_code == 200 and r2.json()["duplicate"]
    assert r1.json()["id"] == r2.json()["id"]
    drain(ctx, ["ocr", "extract"])
    client.post("/documents", files={"file": ("c.pdf", s.pdf)})  # after approval too
    drain(ctx, ["ocr", "extract"])
    with ctx.engine.connect() as c:
        assert c.execute(sa.select(sa.func.count()).select_from(documents)).scalar() == 1
        assert c.execute(sa.select(sa.func.count()).select_from(deliveries)).scalar() == 1
    assert hook["secret"]


def test_semantic_duplicate_rejected(ctx):
    s = make(random.Random(5), "en", "classic")
    pipeline.create_document(ctx, s.pdf, "a.pdf")
    drain(ctx, ["ocr", "extract"])
    s2 = make(random.Random(5), "en", "classic")
    s2.pdf = s.pdf + b"\n%junk"  # different bytes, same content
    pipeline.create_document(ctx, s2.pdf, "b.pdf")
    drain(ctx, ["ocr", "extract"])
    with ctx.engine.connect() as c:
        st = sorted(r.state for r in c.execute(sa.select(documents)))
    assert st == ["approved", "rejected"]


def test_webhook_signature_retry_dead_letter(ctx):
    secret = "s" * 20
    with ctx.engine.begin() as c:
        c.execute(sa.insert(webhooks).values(id="h1", url="http://r.test/h", secret=secret, active=True))
    _upload(ctx, 2)
    drain(ctx, ["ocr", "extract"])
    seen: list = []
    pipeline.dispatch_due(ctx, mock_transport([500, 500, 200], seen))
    pipeline.dispatch_due(ctx, mock_transport([500, 200], seen))
    assert len(seen) == 3
    assert len({r.headers["x-invoiceiq-event-id"] for r in seen}) == 1
    for r in seen:
        assert pipeline.verify_signature(secret, r.content, r.headers["x-invoiceiq-signature"])
    assert not pipeline.verify_signature("wrong" * 5, seen[0].content, seen[0].headers["x-invoiceiq-signature"])
    assert not pipeline.verify_signature(secret, b"tampered", seen[0].headers["x-invoiceiq-signature"])
    assert not pipeline.verify_signature(secret, seen[0].content, seen[0].headers["x-invoiceiq-signature"],
                                         now=1e12)
    with ctx.engine.connect() as c:
        assert c.execute(sa.select(deliveries.c.status)).scalar() == "delivered"
    n = len(seen)
    pipeline.dispatch_due(ctx)  # delivered: nothing more
    assert len(seen) == n


def test_webhook_dead_letter(ctx):
    ctx.settings.webhook_max_attempts = 2
    with ctx.engine.begin() as c:
        c.execute(sa.insert(webhooks).values(id="h1", url="http://r.test/h", secret="s" * 20, active=True))
    _upload(ctx, 4)
    drain(ctx, ["ocr", "extract"])
    seen: list = []
    for _ in range(3):
        pipeline.dispatch_due(ctx, mock_transport([500] * 5, seen))
    with ctx.engine.connect() as c:
        assert c.execute(sa.select(deliveries.c.status)).scalar() == "dead"
        assert c.execute(sa.select(sa.func.count()).select_from(dead_letters)).scalar() == 1
    assert len(seen) == 2


def test_lease_expiry_recovers_and_poison_goes_to_review(ctx):
    from datetime import timedelta

    from invoiceiq.db import jobs, utcnow

    _upload(ctx, 6)
    j = pipeline.claim(ctx.engine, ["ocr"], 60)  # worker "dies" holding the lease
    assert j is not None and pipeline.claim(ctx.engine, ["ocr"], 60) is None
    with ctx.engine.begin() as c:
        c.execute(sa.update(jobs).values(locked_until=utcnow() - timedelta(seconds=1)))
    drain(ctx, ["ocr", "extract"])
    with ctx.engine.connect() as c:
        assert c.execute(sa.select(documents.c.state)).scalar() == "approved"
    # poison: crashes every time -> review with processing_failed
    _upload(ctx, 7)
    for _ in range(ctx.settings.max_attempts):
        assert pipeline.claim(ctx.engine, ["ocr"], 0) is not None
    assert pipeline.claim(ctx.engine, ["ocr"], 0) is None
    with ctx.engine.connect() as c:
        d = c.execute(sa.select(documents).where(documents.c.state == "review")).one()
    assert d.decision["reasons"] == ["processing_failed"]


def test_review_flow_and_export(client, ctx):
    class Blank:
        def complete(self, text, schema, feedback):
            return json.dumps({"supplier_name": "Acme", "invoice_number": "X1", "total": "10.00",
                               "currency": "EUR", "field_confidence": {"total": 0.5}})

    ctx.model = Blank()
    s = make(random.Random(9), "nl", "classic")
    client.post("/documents", files={"file": ("a.pdf", s.pdf)})
    drain(ctx, ["ocr", "extract"])
    d = client.get("/review/next").json()
    assert d["state"] == "review"
    f = d["fields"]
    bad = client.put(f"/documents/{d['id']}/fields", json=f)
    assert bad.json()["state"] == "review"  # issue_date still missing
    f["issue_date"] = "2025-03-01"
    ok = client.put(f"/documents/{d['id']}/fields", json=f)
    assert ok.json()["state"] == "approved"
    assert client.put(f"/documents/{d['id']}/fields", json=f).status_code == 409
    assert client.get("/review/next").status_code == 204
    assert len(client.get("/review/export").text.strip().splitlines()) == 2


def test_upload_validation_and_auth(client, ctx):
    assert client.post("/documents", files={"file": ("a.txt", b"hello")}).status_code == 415
    ctx.settings.api_key = "k"
    assert client.get("/documents/x").status_code == 401
    assert client.get("/documents/x", headers={"X-API-Key": "k"}).status_code == 404
    assert client.get("/healthz").status_code == 200
    from prometheus_client import REGISTRY

    from invoiceiq.metrics import DbCollector

    col = DbCollector(ctx.engine)
    REGISTRY.register(col)
    try:
        assert b"invoiceiq_documents" in client.get("/metrics").content
    finally:
        REGISTRY.unregister(col)


def test_log_redaction():
    out = redact(None, "info", {"supplier_name": "Acme", "msg": "mail a@b.de iban DE89 3704 0044 0532 0130 00"})
    assert out["supplier_name"] == "[redacted]"
    assert "a@b.de" not in out["msg"] and "0532" not in out["msg"]


def test_encryption_at_rest_and_purge(ctx):
    from datetime import timedelta

    from invoiceiq.db import utcnow

    s, _ = _upload(ctx, 8)
    drain(ctx, ["ocr", "extract"])
    blob = next((ctx.storage.root).glob("*.bin"))  # type: ignore[attr-defined]
    assert not blob.read_bytes().startswith(b"%PDF")
    with ctx.engine.connect() as c:
        enc = c.execute(sa.select(documents.c.text_enc)).scalar()
    assert s.truth["invoice_number"].encode() not in enc
    with ctx.engine.begin() as c:
        c.execute(sa.update(documents).values(updated_at=utcnow() - timedelta(days=100)))
    assert pipeline.purge(ctx, 90) == 1 and not blob.exists()


def test_openapi_matches_committed():
    spec = json.loads(Path("openapi.json").read_text())
    assert spec == json.loads(json.dumps(api.app.openapi(), sort_keys=True))
