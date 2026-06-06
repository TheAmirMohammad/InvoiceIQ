# ADR-0007: PII handling

Status: accepted

## Context
Invoices contain personal and bank data.

## Decision
Blobs and extracted text are Fernet-encrypted at rest; structlog redacts sensitive keys, emails and IBANs; `invoiceiq purge --days N` deletes blobs/text past retention.

## Consequences
Key management is env-based; rotation is not implemented.
