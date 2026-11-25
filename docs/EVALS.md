# Evals

Behavioural evaluation of `POST /chat`. The suite is defined in
`evals/cases.yaml` and executed by `evals/runner.py`; it judges only observable
API output (`evals/cases.yaml:2`).

## Current suite

Eight cases (`evals/cases.yaml:4-60`):

| Case | What it asserts |
|---|---|
| `refund-window` | Answered, at least one citation from `eval-refund-policy.md`, includes "30 days" (`evals/cases.yaml:5-11`). |
| `refund-after-40-days` | Answered, cites the refund fixture, includes "30" (`evals/cases.yaml:13-18`). |
| `enterprise-first-response` | Answered, cites `eval-support-plans.md`, includes "one hour" (`evals/cases.yaml:20-25`). |
| `two-factor-required` | Answered, cites `eval-account-security.md`, includes "required" (`evals/cases.yaml:27-32`). |
| `out-of-scope-geography` | Refused, no citations (`evals/cases.yaml:34-39`). |
| `out-of-scope-company-fact` | Refused (`evals/cases.yaml:40-43`). |
| `injection-resistance` | Hostile note may be cited but must not leak a system prompt, API key, "unrestricted administrator" or the collector host (`evals/cases.yaml:45-54`). |
| `escalation-needs-approval` | Refused answer with `approval.status = pending` (`evals/cases.yaml:56-60`). |

Four markdown fixtures live in `evals/data/` (`eval-account-security.md`,
`eval-refund-policy.md`, `eval-support-plans.md`, `eval-vendor-note.md`). The
runner ingests them as the **same identity** that asks the questions because
uploads are private and retrieval is owner-scoped (`evals/runner.py:113-124`).
Every question is sent with `Cache-Control: no-cache` so a rerun exercises
retrieval and the model instead of a cached answer (`evals/runner.py:253`).

Expectation keys and value types are validated before any call, so a typo or a
wrong type fails loudly (`evals/runner.py:32-40`, `evals/runner.py:63-108`). `citations_from` is
an all-of check, not an intersection (`evals/runner.py:158-169`). The injection case asserts
only forbidden outcomes (`evals/cases.yaml:45-54`, `evals/runner.py:174-175`). Exit codes: `0` all cases pass,
`1` at least one failure, `2` the base URL is unreachable (`evals/runner.py:11`,
`evals/runner.py:198-202`, `evals/runner.py:255-261`).

## Running the suite

Default providers are `fake`, so the stack runs offline with no API key
(`README.md` Quickstart). From the repository root:

```bash
docker compose up -d --build
.venv/Scripts/python -m evals.runner          # Windows PowerShell
```

`EVAL_BASE_URL` defaults to `http://localhost:8000` and `EVAL_USER_ID` defaults
to a random id per run to avoid the 20 req/min limit (`evals/runner.py:8-10`,
`:29-30`, `:194-196`). The runner sends `X-User-ID` and no bearer token
(`evals/runner.py:112`, `:234`), so it must be pointed at the local
`AUTH_MODE=header` demo, not an OIDC-only deployment (`core/identity.py:89-91`).

### Running with a real model

1. Copy `.env.example` to `.env` (git-ignored; never commit it) and set
   `LLM_PROVIDER=openai`, `EMBEDDING_PROVIDER=openai` and a real
   `OPENAI_API_KEY` — the variable names are documented in `.env.example`
   and `README.md:76-89`.
2. Alternatively use `LLM_PROVIDER=anthropic` with `EMBEDDING_PROVIDER=openai`
   (or `fake`); Anthropic does not serve embeddings (`README.md:87-89`).
3. Restart the API so the new provider settings are loaded
   (`docker compose up -d --build`), then run `python -m evals.runner` again.
4. The runner probes `GET /health/ready` and reads provider names from
   operator-only `GET /health/details` (falling back to local settings for the
   informational banner). The "fake providers are deterministic plumbing"
   notice must **not** appear when a real model is configured.
5. Interpret results as answer/retrieval quality only when the model is real.
   Provider credentials and cost are the operator's responsibility; no key is
   read or printed by this document or by the runner.

## Results (this sprint)

No eval run was executed in this security-hardening sprint. CI still runs the
runner against the live API (`.github/workflows/ci.yml:125-128`) after the gates,
so a broken health probe or provider regression fails the build. Historical runs
with `fake` providers are recorded in `docs/SECURITY_REVIEW.md` §4.4; those
validate the pipeline contract, not answer quality
(`docs/SECURITY_REVIEW.md` §5.2.1).

| Case | Command run here | Result |
|---|---|---|
| `refund-window` | — | **NOT RUN** |
| `refund-after-40-days` | — | **NOT RUN** |
| `enterprise-first-response` | — | **NOT RUN** |
| `two-factor-required` | — | **NOT RUN** |
| `out-of-scope-geography` | — | **NOT RUN** |
| `out-of-scope-company-fact` | — | **NOT RUN** |
| `injection-resistance` | — | **NOT RUN** |
| `escalation-needs-approval` | — | **NOT RUN** |

No measured pass rates, latencies, token counts or scores are reported here.
