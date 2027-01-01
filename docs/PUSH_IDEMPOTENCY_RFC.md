# RFC: Optional Gateway-Side `push_id` Idempotency

> **Status**: Proposal / Design Only — NOT yet implemented in `homevoice/gateway_server.py`.

## Context

`POST /v1/devices/<id>/push` currently accepts an optional `push_id` field for caller correlation, as verified in `tests/test_webhook_push_example.py`, but the gateway **does not deduplicate** repeated submissions with the same `push_id`. External workflow callers (Coze, Dify, n8n, cron retries) must therefore deduplicate on the caller side today (see [examples/webhook_push/README.md](../examples/webhook_push/README.md)).

## Proposed Design (Opt-In, Bounded, Fail-Safe)

### 1. Cache Key & Normalization
- Key: `(device_id, push_id)` where `push_id` is an optional stripped non-empty string (`<= 128` ASCII/UTF-8 chars).
- Requests without `push_id` bypass deduplication unchanged (backward compatible).
- Reject over-long or control-character `push_id` values with `400 Bad Request`.

### 2. Bounded Storage & TTL
- Store entries in an in-memory bounded LRU map (e.g., `max_entries = 1024`, `ttl_seconds = 3600`), protected by a lock so concurrent retries cannot double-deliver.
- Optionally allow disabling or tuning via config without affecting default memory footprint.

### 3. Replay vs Conflict Semantics
- Store `(canonical_payload_sha256, status_code, response_body, expires_at)`.
- **Exact replay** (same `(device_id, push_id)` and matching payload SHA-256 within TTL): return the cached result with header `X-HomeVoice-Idempotent-Replay: true` and **do not** re-emit audio/card push.
- **Conflicting reuse** (same `(device_id, push_id)` but different payload SHA-256 within TTL): return `409 Conflict` with error code `PUSH_ID_CONFLICT` without mutating device state.

### 4. Privacy & Security Notes
- Never log raw push text, bearer tokens, or full `push_id` if treated as sensitive; audit only SHA-256 hash prefix and outcome (`delivered`, `replayed`, `conflict`).
- Keep `device_id` scoped strictly inside the key so one device's `push_id` never suppresses delivery to another device.

## Caller Guidance (Until Implemented)
- Generate deterministic per-event `push_id` keys (e.g., workflow run ID + step ID).
- Suppress automatic HTTP retries on ambiguous timeouts unless your caller verifies delivery state separately.
