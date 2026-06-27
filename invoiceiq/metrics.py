import sqlalchemy as sa
from prometheus_client import Counter, Histogram
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

from .db import STATES, documents, jobs

TRANSITIONS = Counter("invoiceiq_document_transitions_total", "Document state transitions", ["to_state"])
UPLOADS = Counter("invoiceiq_uploads_total", "Uploads", ["duplicate"])
JOBS = Counter("invoiceiq_jobs_total", "Jobs processed", ["kind", "result"])
JOB_SECONDS = Histogram("invoiceiq_job_duration_seconds", "Job duration", ["kind"])
REPAIRS = Counter("invoiceiq_extraction_repairs_total", "Extractions that needed a repair retry")
WEBHOOKS = Counter("invoiceiq_webhook_deliveries_total", "Webhook attempts", ["result"])
HTTP_SECONDS = Histogram("invoiceiq_http_request_duration_seconds", "HTTP latency",
                         ["method", "route", "status"])


class DbCollector(Collector):
    """Gauges read from the database at scrape time (API process only)."""

    def __init__(self, engine: sa.Engine):
        self.engine = engine

    def collect(self):  # type: ignore[no-untyped-def]
        docs = GaugeMetricFamily("invoiceiq_documents", "Documents by state", labels=["state"])
        depth = GaugeMetricFamily("invoiceiq_queue_depth", "Pending jobs", labels=["queue"])
        try:
            with self.engine.connect() as c:
                counts = dict(c.execute(
                    sa.select(documents.c.state, sa.func.count()).group_by(documents.c.state)).all())
                for st in STATES:
                    docs.add_metric([st], counts.get(st, 0))
                for q, n in c.execute(sa.select(jobs.c.queue, sa.func.count()).where(
                        jobs.c.status.in_(("queued", "running"))).group_by(jobs.c.queue)).all():
                    depth.add_metric([q], n)
        except sa.exc.SQLAlchemyError:
            pass
        yield docs
        yield depth
