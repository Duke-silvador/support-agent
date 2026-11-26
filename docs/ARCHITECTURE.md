# Architecture

Scope: this document describes the code in this repository only. Every claim
names a file and line, or a test. Anything not present in the tree is marked
**not covered** ("not covered"). Deployment requirements are listed in
`docs/SECURITY_REVIEW.md` §3 and are not implemented here.

## System shape

`create_app()` (`src/support_agent/api/app.py:38-86`) builds one FastAPI app:

* ASGI body guard: `BodySizeLimitMiddleware` (`api/app.py:63-67`, implementation
  `api/middleware.py:25-94`).
* Four routers: `health`, `documents`, `chat`, `approvals` (`api/app.py:74-81`).
* Startup verifies the embedding dimension and shutdown closes verifiers, Redis,
  the DB engine and telemetry (`api/app.py:24-35`).
* OpenTelemetry is wired once, before ASGI middleware is frozen
  (`api/app.py:82-84`; `core/telemetry.py:46-101`).
* `/docs` and `/openapi.json` are disabled when `ENVIRONMENT=prod`
  (`api/app.py:55-56`).
* Health is split: static `/health/live` (`api/routes/health.py:30`), opaque public
  `/health/ready` (`:39`), and operator-only `/health/details` (`:53`); the legacy
  `/health` router is excluded in prod (`api/app.py:75-78`).
* Security denials on audited paths are appended to `audit_events`
  (`db/audit.py:69-130`); the app role cannot UPDATE or DELETE that table
  (`migrations/versions/0004_audit_events.py:52`).

| Component | Location | Responsibility |
|---|---|---|
| Identity | `core/identity.py:85-147`; `core/auth.py` | `header` (local, spoofable) or verified OIDC bearer; the user id is the verified `sub` (`core/identity.py:118-125`). |
| Rate limit | `core/ratelimit.py:44-68`; `api/deps.py:32-71` | Redis fixed window, fails closed with `503` (`core/ratelimit.py:55-57`, `api/deps.py:45-49`). |
| Agent loop | `agents/loop.py:69-218` | Forced first search, bounded iterations, strict tool progression (`agents/loop.py:112-131`, `:221-231`). |
| Tools | `agents/tools.py:161-188` | Exactly two tools: `search_docs` and `escalate_to_human`. |
| Citation guard | `agents/verifier.py:27-58` | Drops ids not returned by retrieval; refuses an answer with no valid citation. |
| RAG | `rag/ingest.py:72-210`; `rag/retriever.py:34-83` | Validate → scan → chunk → embed → store; owner/public-scoped cosine search. |
| Models | `db/models.py:35-221` | `documents`, `chunks` (HNSW index `:98-103`), `approvals`, `escalation_outbox`, `audit_events` (`:147-171`). |
| Cache | `core/cache.py:41-70` | Viewer-scoped answer key with corpus version, models and pipeline knobs. |
| Providers | `providers/factory.py:17-40` | `fake`, `openai`, `anthropic` (LLM); `fake`, `openai` (embeddings). |
| Escalation outbox | `agents/outbox.py:33-204`; `workers/outbox.py` | Atomic decision → outbox, `SKIP LOCKED` claims, backoff, stored `ticket_ref`. |

## Request flow: `POST /chat`

```mermaid
flowchart TD
    A[Client: POST /chat] --> B[BodySizeLimitMiddleware\napi/middleware.py:31-89]
    B --> C{Identity: header or OIDC Bearer\ncore/identity.py:85-125}
    C -->|header mode| C1[X-User-ID — local demo only\ncore/identity.py:128-142]
    C -->|oidc mode| C2[Verify JWT via JWKS, iss/aud/exp/sub\ncore/identity.py:94-125]
    C1 --> D[Rate limit in Redis\napi/deps.py:32-71, core/ratelimit.py:44-68]
    C2 --> D
    D -->|429 / 503| Z[Reject with Retry-After or 503]
    D --> E[Build viewer-scoped cache key\napi/routes/chat.py:78-95]
    E --> F{Cache hit?\napi/routes/chat.py:96-117}
    F -->|yes, no-cache absent| G[Return cached answer\nX-Cache: HIT]
    F -->|miss| H[run_agent\nagents/loop.py:69-218]
    H --> I[Iteration 0: force search_docs\nagents/loop.py:117, 221-231]
    I --> J[search_documents: cosine, owner OR public\nrag/retriever.py:57-66]
    J --> K[Render nonce-fenced UNTRUSTED_DOC blocks\nagents/prompts.py:99-115]
    K --> L[LLM completion, tool spec, temperature 0\nagents/loop.py:118-131]
    L --> M{Optional escalate_to_human\nagents/tools.py:118-151}
    M --> N[(approvals: status=pending\ndb/models.py:113-144)]
    L --> O[Parse JSON envelope\nagents/loop.py:234-261]
    O --> P[verify_citations: drop unknown ids,\nrefuse if none survive\nagents/verifier.py:27-58]
    P --> Q[ChatResponse + trace_id\napi/routes/chat.py:157-182]
    Q --> R[(Redis cache write, unless approval\napi/routes/chat.py:135-138)]
    P --> S[OTel spans: chat.request, llm.completion,\ntool.*, retrieval.search, guardrail.citations\ncore/telemetry.py:3-14]
```

Notes on the diagram:

* A cached answer never reuses the caller's conversation or trace id
  (`api/routes/chat.py:101-107`). `Cache-Control: no-cache` bypasses only the
  read (`api/routes/chat.py:74-76`, `:96-100`).
* The read transaction is released before the LLM call
  (`api/routes/chat.py:93-95`; `agents/tools.py:102-104`).
* Tool calls are re-permitted individually, so a model emitting parallel calls
  cannot perform a second search (`agents/loop.py:146-166`, `:221-231`).
* Only OpenAI/Anthropic/httpx/timeout errors become `502`; other errors surface
  as `500` (`api/routes/chat.py:44-51`, `:127-132`).

## Where the data goes

| Data | Destination | Evidence |
|---|---|---|
| Uploaded text (verbatim), SHA-256, `injection_flags`, owner, visibility | Postgres `documents`; chunks + vectors in `chunks` | `rag/ingest.py:111-161`; `db/models.py:35-104` |
| Rate-limit counters and answer cache | Redis (`rl:v1:*`, `cache:answer:v2:*`) | `core/ratelimit.py:47`; `core/cache.py:27`, `:69-70` |
| Escalation request, operator decision, outbox row and `ticket_ref` | Postgres `approvals` and `escalation_outbox` | `db/models.py:113-194`; `agents/outbox.py:33-46`, `:193-200` |
| Ticket side effect | Currently a log line only (`SUP-…`), no ITSM call | `agents/escalation.py:16-29` |
| Trace/metric signals | OTLP/gRPC exporter → collector (`insecure=True`) | `core/telemetry.py:68-94` |
| Access/audit logs | `user_id` kept in logs; spans carry only a truncated SHA-256 hash | `api/routes/chat.py:141-153`; `agents/loop.py:80-86` |

## Escalation flow (after `/chat`)

```mermaid
flowchart LR
    T[escalate_to_human tool\nagents/tools.py:118-151] --> P[(approval pending\ndb/models.py:113-144)]
    P --> O[Operator decides via POST /approvals/id\napi/routes/approvals.py:77-136]
    O -->|approve| Q[(approval + outbox row,\none transaction\nagents/outbox.py:33-46)]
    Q --> W[Inline dispatch or outbox worker\napi/routes/approvals.py:119-124; workers/outbox.py]
    W --> S[dispatch_escalation: STUB\nagents/escalation.py:16-29]
    O -->|reject| R[No outbox row, no ticket\napi/routes/approvals.py:114-117]
```

Separation of duties is enforced in `api/routes/approvals.py:89-104`:
the deciding identity comes from the authenticated caller, not the body, and the
requester cannot approve their own escalation. Unknown ids return `404` to avoid
existence leaks (`api/routes/approvals.py:58-62`).

## Not covered by this repository

* TLS/ingress/WAF, KMS/secret manager, MFA at the IdP, embedding-model/version
  metadata and re-index runbook, and a real ITSM adapter: **not covered** (see
  `docs/SECURITY_REVIEW.md` §3 and README "Known production gaps"). Per-day budgets
  and per-IP pre-auth limits are implemented (`core/budget.py`, `core/ratelimit.py`).
* CI execution on GitHub: **not covered** locally; `.github/workflows/ci.yml`
  defines lint, audit, tests, evals, image scan and SBOM (verified previously in
  `docs/SECURITY_REVIEW.md` §4 with local commands, not on GitHub).
* Answer/retrieval quality with a real provider: **not covered** in this tree
  (`docs/SECURITY_REVIEW.md` §5.2 item 1; see `docs/EVALS.md`).
