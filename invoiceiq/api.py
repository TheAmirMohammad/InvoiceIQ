import json
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Any
from urllib.parse import urlparse

import sqlalchemy as sa
from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, generate_latest
from pydantic import BaseModel

from . import metrics
from .context import build_ctx
from .db import audit_log, corrections, deliveries, documents, utcnow, webhooks
from .logs import configure_logging, log
from .pipeline import Ctx, InvalidTransition, apply_correction, create_document
from .schemas import Invoice

_ctx: Ctx | None = None


def ctx() -> Ctx:
    global _ctx
    if _ctx is None:
        _ctx = build_ctx()
        REGISTRY.register(metrics.DbCollector(_ctx.engine))
    return _ctx


@asynccontextmanager
async def lifespan(_app: FastAPI):  # type: ignore[no-untyped-def]
    configure_logging()
    ctx()
    yield


def require_key(request: Request, x_api_key: Annotated[str | None, Header()] = None) -> None:
    key = ctx().settings.api_key
    if key and not secrets.compare_digest(x_api_key or "", key):
        raise HTTPException(401, "invalid or missing X-API-Key")


app = FastAPI(title="InvoiceIQ", version="0.1.0", lifespan=lifespan,
              description="Invoice extraction pipeline: upload, validate, review, webhook.")
Auth = Depends(require_key)


@app.middleware("http")
async def timing(request: Request, call_next):  # type: ignore[no-untyped-def]
    t0 = time.perf_counter()
    resp = await call_next(request)
    route = request.scope.get("route")
    metrics.HTTP_SECONDS.labels(request.method, getattr(route, "path", "unmatched"),
                                str(resp.status_code)).observe(time.perf_counter() - t0)
    return resp


class UploadOut(BaseModel):
    id: str
    state: str
    duplicate: bool


class WebhookIn(BaseModel):
    url: str
    secret: str | None = None


class WebhookOut(BaseModel):
    id: str
    url: str
    secret: str


def _doc_out(d: sa.Row, audit_rows: list[Any], dels: list[Any]) -> dict:
    return {"id": d.id, "filename": d.filename, "state": d.state, "text_source": d.text_source,
            "ocr_quality": d.ocr_quality, "fields": d.fields, "amounts_unit": "minor units",
            "field_confidence": d.field_confidence, "validation": d.validation,
            "decision": d.decision, "error": d.error,
            "created_at": d.created_at.isoformat(), "updated_at": d.updated_at.isoformat(),
            "audit": [{"ts": a.ts.isoformat(), "actor": a.actor, "event": a.event,
                       "from": a.from_state, "to": a.to_state} for a in audit_rows],
            "deliveries": [{"webhook_id": x.webhook_id, "event_id": x.event_id, "status": x.status,
                            "attempts": x.attempts} for x in dels]}


@app.get("/healthz")
def healthz() -> dict:
    try:
        with ctx().engine.connect() as c:
            c.execute(sa.text("SELECT 1"))
    except sa.exc.SQLAlchemyError as e:
        raise HTTPException(503, "database unavailable") from e
    return {"status": "ok"}


@app.get("/metrics", include_in_schema=False)
def prom() -> Response:
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)


@app.post("/documents", status_code=202, response_model=UploadOut, dependencies=[Auth])
async def upload(response: Response, file: Annotated[UploadFile, File()]) -> UploadOut:
    c = ctx()
    data = await file.read(c.settings.max_upload_bytes + 1)
    if len(data) > c.settings.max_upload_bytes:
        raise HTTPException(413, "file too large")
    try:
        doc_id, state, dup = create_document(c, data, file.filename or "upload")
    except ValueError as e:
        raise HTTPException(415, str(e)) from e
    if dup:
        response.status_code = 200
    log.info("upload", document_id=doc_id, duplicate=dup)
    return UploadOut(id=doc_id, state=state, duplicate=dup)


@app.get("/documents/{doc_id}", dependencies=[Auth])
def get_document(doc_id: str) -> dict:
    with ctx().engine.connect() as c:
        d = c.execute(sa.select(documents).where(documents.c.id == doc_id)).first()
        if d is None:
            raise HTTPException(404, "not found")
        a = c.execute(sa.select(audit_log).where(audit_log.c.document_id == doc_id)
                      .order_by(audit_log.c.id)).all()
        dl = c.execute(sa.select(deliveries).where(deliveries.c.document_id == doc_id)).all()
    return _doc_out(d, list(a), list(dl))


@app.get("/review/next", dependencies=[Auth], responses={204: {"description": "queue empty"}})
def review_next() -> Any:
    with ctx().engine.connect() as c:
        d = c.execute(sa.select(documents).where(documents.c.state == "review")
                      .order_by(documents.c.updated_at, documents.c.id).limit(1)).first()
        if d is None:
            return Response(status_code=204)
        a = c.execute(sa.select(audit_log).where(audit_log.c.document_id == d.id)
                      .order_by(audit_log.c.id)).all()
    return _doc_out(d, list(a), [])


@app.put("/documents/{doc_id}/fields", dependencies=[Auth])
def put_fields(doc_id: str, fields: Invoice, x_reviewer: Annotated[str, Header()] = "reviewer") -> dict:
    try:
        state, issues = apply_correction(ctx(), doc_id, fields, x_reviewer[:64])
    except InvalidTransition as e:
        raise HTTPException(409, str(e)) from e
    except sa.exc.NoResultFound as e:
        raise HTTPException(404, "not found") from e
    return {"state": state, "validation": [i.dict() for i in issues]}


@app.get("/review/export", dependencies=[Auth], response_class=PlainTextResponse)
def export_eval_set() -> str:
    """JSONL evaluation set: model output vs human-corrected fields, with the document text."""
    c = ctx()
    out = []
    with c.engine.connect() as conn:
        rows = conn.execute(sa.select(corrections, documents.c.text_enc).join(
            documents, documents.c.id == corrections.c.document_id)
            .order_by(corrections.c.id)).all()
    for r in rows:
        text = c.cipher.decrypt(r.text_enc).decode() if r.text_enc else None
        out.append(json.dumps({"document_id": r.document_id, "text": text,
                               "model_fields": r.before, "corrected_fields": r.after}))
    return "\n".join(out) + ("\n" if out else "")


@app.post("/webhooks", status_code=201, response_model=WebhookOut, dependencies=[Auth])
def register_webhook(body: WebhookIn) -> WebhookOut:
    u = urlparse(body.url)
    if u.scheme not in ("http", "https") or not u.netloc:
        raise HTTPException(422, "url must be http(s)")
    if body.secret is not None and len(body.secret) < 16:
        raise HTTPException(422, "secret must be at least 16 characters")
    hid, secret = str(uuid.uuid4()), body.secret or secrets.token_urlsafe(32)
    with ctx().engine.begin() as c:
        c.execute(sa.insert(webhooks).values(id=hid, url=body.url, secret=secret, active=True,
                                             created_at=utcnow()))
    return WebhookOut(id=hid, url=body.url, secret=secret)


_PAGE = """<!doctype html><meta charset=utf-8><title>InvoiceIQ review</title>
<body style="font:14px system-ui;max-width:900px;margin:2rem auto">
<h1>Review queue</h1><label>API key <input id=k type=password></label>
<button onclick=load()>Next document</button><pre id=m></pre>
<p>Amounts are integer minor units (cents). Edit the JSON, then save.</p>
<textarea id=f rows=24 style="width:100%;font:12px monospace"></textarea><br>
<button onclick=save()>Save corrections</button>
<script>
let id=null;const h=()=>({'X-API-Key':k.value});
async function load(){const r=await fetch('/review/next',{headers:h()});
if(r.status==204){m.textContent='Queue empty';f.value='';id=null;return}
const d=await r.json();id=d.id;
m.textContent=d.id+'\\nreasons: '+JSON.stringify(d.decision&&d.decision.reasons)+
'\\nissues: '+JSON.stringify(d.validation);f.value=JSON.stringify(d.fields||{},null,2)}
async function save(){if(!id)return;
const r=await fetch('/documents/'+id+'/fields',{method:'PUT',headers:{...h(),'Content-Type':'application/json'},body:f.value});
m.textContent=r.status+' '+await r.text()}
</script>"""


@app.get("/review", response_class=HTMLResponse, include_in_schema=False)
def review_page() -> str:
    return _PAGE


