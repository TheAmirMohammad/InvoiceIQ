# Evaluation (synthetic, stub model, n=120, seed=7)

Wall time 0.9s (133.61 docs/s) on one process, SQLite, local disk, stub model; not a production throughput number.

Per-field exact-match accuracy.

| group | supplier_name | invoice_number | issue_date | due_date | currency | subtotal | tax_total | total | n_lines |
|---|---|---|---|---|---|---|---|---|---|
| all:all | 1.000 | 0.750 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| lang:de | 1.000 | 0.750 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| lang:en | 1.000 | 0.750 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| lang:fr | 1.000 | 0.750 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| lang:nl | 1.000 | 0.750 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| template:classic | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| template:compact | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| template:footer | 1.000 | 0.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| template:us | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |

Fields whose truth is null (e.g. no due date): 46; model invented a value for 0. Present but missed: 30.

Routing: documents by final state and how many of them had every field correct.

| state | docs | fully correct |
|---|---|---|
| approved | 72 | 72 |
| review | 48 | 18 |

Observed failure modes (every mismatch, grouped by template/field):

| mode | count | example |
|---|---|---|
| footer/invoice_number: missed | 30 | en: want 'FA-2026-45021', got None |
