# ADR-0003: Model adapter with deterministic stub

Status: accepted

## Context
No LLM or OCR engine was available in the build environment.

## Decision
`ModelAdapter.complete(text, schema, feedback)`. Default `StubModel` is a regex parser (en/de/fr/nl), NOT an LLM. `OpenAICompatAdapter` exists but was only tested against a mocked transport. Schema is all-nullable (`extra=forbid`); a repair loop feeds validation errors back up to `max_repairs`.

## Consequences
Eval accuracy measures the stub against the generator, not a real model. Missing fields are null, never guessed.
