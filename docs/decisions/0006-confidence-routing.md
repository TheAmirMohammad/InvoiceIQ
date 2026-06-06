# ADR-0006: Confidence and validation routing

Status: accepted

## Context
Auto-approving wrong data is worse than reviewing.

## Decision
score = min(model confidence, OCR quality) - 0.1 per warning. Validation errors, low score, or processing failure go to review; duplicates (supplier+number+total+currency) are rejected.

## Consequences
Eval reports approve precision. Threshold (0.85) is untuned.
