# ADR-0004: State machine with append-only audit

Status: accepted

## Context
Documents need traceable lifecycle.

## Decision
Transitions are `UPDATE ... WHERE state IN (allowed)` plus an audit insert in one transaction. DB triggers (Postgres and SQLite) reject UPDATE/DELETE on `audit_log`.

## Consequences
Illegal or concurrent transitions fail loudly; history cannot be rewritten through the app.
