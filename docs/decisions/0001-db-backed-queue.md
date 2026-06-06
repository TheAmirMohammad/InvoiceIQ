# ADR-0001: DB-backed job queue instead of Redis

Status: accepted

## Context
Doc suggests Redis/queue. Jobs must change with document state atomically, and a killed worker must be recoverable.

## Decision
Jobs live in a `jobs` table (Postgres/SQLite). Claim = lease (`locked_until`) with compare-and-set on `attempts`; Postgres uses SKIP LOCKED. Expired leases are reclaimed; after `max_attempts` the doc goes to review with `processing_failed`.

## Consequences
One less service, enqueue is in the same transaction as the state change. Throughput is bounded by the DB; swap in a broker if that matters. Measured recovery: see benchmarks/kill_recovery.md.
