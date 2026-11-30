# Dossier Stage 1 result

Dossier is an HTTP service that builds a six-field company profile and supports each known value with provider-served excerpts. [Build and run Stage 1](stage-1/RUN.md).

## Frozen delivery

- Source revision `72946cea54ed288fa98706af854e4afeb7a09af6`, tagged `stage-1-frozen`.
- Initial delivery `81114b3d3511da8feb49295542956800e8e2e6e3`. The follow-up revision retries an exact-domain search after an unanswered request.
- Independent container checks passed 122 of 122 shipped Stage 1 tests with zero failures, errors, or skips. The isolated run took 70.47 seconds and claimed Stage 1. The Stage 2 overshoot probe stopped at its first expected failure. The shipped Stage 1 checks cover 57% of the judging checks.
- A separate mock-backed container startup reached HTTP health in about two seconds. The Reviewer also checked repeated-`www.` state transfer and idempotent replay, and the snapshot produced during a first build.
- The stage took approximately 49 minutes to freeze. Held-back judging checks, live timing limits, and independent transport-failure reproduction were outside the frozen review.

## Provider use

Stage 1 uses Nimble through Python WebRouter with an 80-unit limit per dossier build. Focused mock checks measured 70 units for a healthy build, 71 during transport recovery, 40 after throttling, and zero on refusal. The Implementer recorded a 587-unit mock subtotal across repair probes and diagnostics. The original verification used zero live units.

The publication run built a live `runway.com` dossier from the frozen source under Gunicorn on loopback. It returned `ready` in 240.1 seconds with five known fields and 71 research units. The response body is preserved verbatim. [Live dossier](dossier-runway.com.json)

Cognee completed processing a separate delivery record in the `band-hackathon-stage-1-delivery` dataset. The dossier runtime uses Nimble for research.

Repository credentials are managed in GitHub Actions secrets. The service reads `NIMBLE_API_KEY` from its runtime environment. The private Cognee integration uses `COGNEE_API_KEY`, `COGNEE_API_BASE_URL`, and `COGNEE_TENANT_ID`.
