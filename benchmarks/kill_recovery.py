"""Kill -9 a worker mid-document, then show a second worker finishes it. Prints a transcript."""

import os
import random
import signal
import subprocess
import sys
import tempfile
import time

import sqlalchemy as sa

from invoiceiq.config import Settings
from invoiceiq.context import build_ctx
from invoiceiq.db import documents, jobs
from invoiceiq.pipeline import create_document
from invoiceiq.synth import make


def run() -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "INVOICEIQ_DATABASE_URL": f"sqlite:///{tmp}/k.db",
               "INVOICEIQ_DATA_DIR": tmp, "INVOICEIQ_LEASE_SECONDS": "2",
               "INVOICEIQ_METRICS_PORT": "0", "INVOICEIQ_POLL_INTERVAL": "0.2"}
        ctx = build_ctx(Settings(database_url=env["INVOICEIQ_DATABASE_URL"], data_dir=tmp))
        did, _, _ = create_document(ctx, make(random.Random(1), "en", "classic").pdf, "a.pdf")

        def state() -> tuple[str, str, int]:
            with ctx.engine.connect() as c:
                d = c.execute(sa.select(documents.c.state)).scalar_one()
                j = c.execute(sa.select(jobs.c.status, jobs.c.attempts).where(
                    jobs.c.kind == "parse")).one()
            return d, j.status, j.attempts

        hang = subprocess.Popen([sys.executable, "-m", "invoiceiq.cli", "worker"],
                                env={**env, "INVOICEIQ_HANG_AT": "parse"})
        t0 = time.time()
        while state()[1] != "running" and time.time() - t0 < 30:
            time.sleep(0.1)
        before = state()
        hang.send_signal(signal.SIGKILL)
        hang.wait()
        after_kill = state()
        good = subprocess.Popen([sys.executable, "-m", "invoiceiq.cli", "worker"], env=env)
        t0 = time.time()
        while state()[0] not in ("approved", "review", "rejected") and time.time() - t0 < 60:
            time.sleep(0.2)
        final = state()
        good.send_signal(signal.SIGTERM)
        good.wait()
        return {"doc": did, "worker1_midflight": before, "after_sigkill": after_kill,
                "after_second_worker": final, "recovery_seconds": round(time.time() - t0, 1)}


if __name__ == "__main__":
    print(run())
