import argparse
import json
from pathlib import Path

import uvicorn

from .logs import configure_logging


def main() -> None:
    p = argparse.ArgumentParser(prog="invoiceiq")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    w = sub.add_parser("worker")
    w.add_argument("--queues", default="ocr,extract", help="comma list of ocr,extract ('' for none)")
    w.add_argument("--webhooks", action="store_true")
    e = sub.add_parser("eval")
    e.add_argument("--n", type=int, default=120)
    e.add_argument("--seed", type=int, default=7)
    g = sub.add_parser("gen")
    g.add_argument("--n", type=int, default=20)
    g.add_argument("--seed", type=int, default=7)
    g.add_argument("--out", default="sample_data")
    pu = sub.add_parser("purge")
    pu.add_argument("--days", type=int, default=None)
    sub.add_parser("openapi")
    a = p.parse_args()
    configure_logging()
    if a.cmd == "serve":
        uvicorn.run("invoiceiq.api:app", host="0.0.0.0", port=8000)
    elif a.cmd == "worker":
        from .context import build_ctx
        from .worker import serve

        serve(build_ctx(), [q for q in a.queues.split(",") if q], a.webhooks)
    elif a.cmd == "eval":
        from .evaluate import run_eval, to_markdown, write

        r = run_eval(a.n, a.seed)
        write(r, Path("benchmarks"))
        print(to_markdown(r))
    elif a.cmd == "gen":
        from .synth import generate

        generate(a.n, a.seed, Path(a.out))
    elif a.cmd == "purge":
        from .context import build_ctx
        from .pipeline import purge

        c = build_ctx()
        print(purge(c, a.days if a.days is not None else c.settings.retention_days))
    elif a.cmd == "openapi":
        from .api import app

        print(json.dumps(app.openapi(), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
