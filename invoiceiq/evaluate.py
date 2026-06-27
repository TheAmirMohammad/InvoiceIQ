"""End-to-end evaluation on synthetic invoices: runs the real pipeline, compares to ground truth."""

import json
import tempfile
import time
from collections import defaultdict
from pathlib import Path

import sqlalchemy as sa

from .config import Settings
from .context import build_ctx
from .db import documents
from .pipeline import create_document
from .synth import generate
from .worker import drain

FIELDS = ("supplier_name", "invoice_number", "issue_date", "due_date", "currency",
          "subtotal", "tax_total", "total", "n_lines")


def _got(fields: dict | None, f: str) -> object:
    if not fields:
        return None
    return len(fields.get("line_items", [])) if f == "n_lines" else fields.get(f)


def run_eval(n: int, seed: int, ocr=None) -> dict:  # type: ignore[no-untyped-def]
    samples = generate(n, seed)
    with tempfile.TemporaryDirectory() as tmp:
        s = Settings(database_url=f"sqlite:///{tmp}/e.db", data_dir=tmp)
        ctx = build_ctx(s, ocr=ocr)
        ids = []
        t0 = time.perf_counter()
        for i, smp in enumerate(samples):
            ids.append(create_document(ctx, smp.pdf, f"{i}.pdf")[0])
        drain(ctx, ["ocr", "extract"])
        elapsed = time.perf_counter() - t0
        with ctx.engine.connect() as c:
            rows = {r.id: r for r in c.execute(sa.select(documents)).all()}
    acc: dict = defaultdict(lambda: defaultdict(lambda: [0, 0]))  # (axis,key) -> field -> [ok,n]
    halluc = missing = nulls_total = 0
    route: dict[str, list[int]] = defaultdict(lambda: [0, 0])  # state -> [all-correct, n]
    fails: dict[str, int] = defaultdict(int)
    examples: dict[str, str] = {}
    for smp, did in zip(samples, ids, strict=True):
        r = rows[did]
        all_ok = True
        for f in FIELDS:
            want, got = smp.truth.get(f), _got(r.fields, f)
            ok = want == got
            all_ok &= ok
            for axis, key in (("lang", smp.lang), ("template", smp.template), ("all", "all")):
                a = acc[(axis, key)][f]
                a[0] += ok
                a[1] += 1
            if want is None:
                nulls_total += 1
                halluc += got is not None
            elif got is None:
                missing += 1
            if not ok:
                k = f"{smp.template}/{f}: {'missed' if got is None else 'wrong' if want is not None else 'invented'}"
                fails[k] += 1
                examples.setdefault(k, f"{smp.lang}: want {want!r}, got {got!r}")
        route[r.state][0] += int(all_ok)
        route[r.state][1] += 1
    return {"n": n, "seed": seed, "elapsed_s": round(elapsed, 2), "docs_per_s": round(n / elapsed, 2),
            "accuracy": {f"{a}:{k}": {f: round(v[0] / v[1], 3) for f, v in fs.items()}
                         for (a, k), fs in sorted(acc.items())},
            "null_truth_fields": nulls_total, "hallucinated_nulls": halluc, "missed_present": missing,
            "routing": {st: {"docs": v[1], "fully_correct": v[0]} for st, v in route.items()},
            "failure_modes": [{"mode": k, "count": c, "example": examples[k]}
                              for k, c in sorted(fails.items(), key=lambda x: -x[1])]}


def to_markdown(r: dict) -> str:
    out = [f"# Evaluation (synthetic, stub model, n={r['n']}, seed={r['seed']})", "",
           (f"Wall time {r['elapsed_s']}s ({r['docs_per_s']} docs/s) on one process, SQLite, "
           "local disk, stub model; not a production throughput number."), "",
           "Per-field exact-match accuracy.", ""]
    cols = list(FIELDS)
    out += ["| group | " + " | ".join(cols) + " |", "|---|" + "---|" * len(cols)]
    for g, v in r["accuracy"].items():
        out.append(f"| {g} | " + " | ".join(f"{v[c]:.3f}" for c in cols) + " |")
    out += ["", (f"Fields whose truth is null (e.g. no due date): {r['null_truth_fields']}; "
            f"model invented a value for {r['hallucinated_nulls']}. Present but missed: {r['missed_present']}."),
            "", "Routing: documents by final state and how many of them had every field correct.", "",
            "| state | docs | fully correct |", "|---|---|---|"]
    out += [f"| {s} | {v['docs']} | {v['fully_correct']} |" for s, v in r["routing"].items()]
    out += ["", "Observed failure modes (every mismatch, grouped by template/field):", "",
            "| mode | count | example |", "|---|---|---|"]
    out += [f"| {m['mode']} | {m['count']} | {m['example']} |" for m in r["failure_modes"]]
    return "\n".join(out) + "\n"


def write(r: dict, outdir: Path) -> None:
    outdir.mkdir(exist_ok=True)
    (outdir / "eval_results.json").write_text(json.dumps(r, indent=2))
    (outdir / "eval_results.md").write_text(to_markdown(r))
