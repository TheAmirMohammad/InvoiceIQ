# ADR-0005: Transactional outbox for webhooks

Status: accepted

## Context
Re-uploads and retries must not create duplicate downstream delivery.

## Decision
Approval inserts a `deliveries` row (unique per document and webhook) in the same transaction. Dispatcher sends with HMAC-SHA256 (`t=<unix>,v1=<hex>` over `t.body`), `X-InvoiceIQ-Event-Id` as idempotency key, exponential backoff, dead-letter after `webhook_max_attempts`. Upload dedupes by SHA-256.

## Consequences
At-least-once delivery; consumers dedupe on event id.
