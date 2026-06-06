# ADR-0002: Money as integer minor units

Status: accepted

## Context
Floats corrupt money.

## Decision
Parse model JSON with `parse_float=Decimal`, convert with ISO-4217 exponent (JPY=0, EUR=2) using ROUND_HALF_UP, store ints. Float input is never used.

## Consequences
Rounding rule is explicit; unknown currencies fail validation.
