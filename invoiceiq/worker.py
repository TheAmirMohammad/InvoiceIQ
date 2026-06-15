import time

from prometheus_client import start_http_server

from .logs import log
from .pipeline import Ctx, dispatch_due, run_one


def drain(ctx: Ctx, queues: list[str], webhooks: bool = False, max_idle: int = 0) -> int:
    """Process until no job is claimable (for tests/eval). Returns jobs run."""
    n = 0
    while run_one(ctx, queues):
        n += 1
    if webhooks:
        dispatch_due(ctx)
    return n


def serve(ctx: Ctx, queues: list[str], webhooks: bool) -> None:
    start_http_server(ctx.settings.metrics_port)
    log.info("worker_started", queues=queues, webhooks=webhooks)
    while True:
        did = run_one(ctx, queues) if queues else False
        did = (dispatch_due(ctx) > 0 if webhooks else False) or did
        if not did:
            time.sleep(ctx.settings.poll_interval)
