# Dossier Factory — Band SF Buildathon 2026

This repository is the submission for the **Dossier** track. It contains four standalone, buildable services, one per stage. They were produced by a five-seat AI coding factory working in a single Band room.

## Team

- **Owner:** Sangyeon Lee (Band room owner)
- **Git author label:** Dossier Factory
- **Factory seats:** Coordinator, Requirement Analyst, Implementer, Reviewer, Developer. [FACTORY.md](FACTORY.md) covers what each seat owned and how it was configured.

## Track

Dossier. The service researches a company domain and returns a structured dossier, built through WebRouter on Nimble. All four stages were completed.

## How to read this repository

```
README.md                  this file
FACTORY.md                 how the factory works, what failed, measured cost and time
mandates/                  one mandate per seat (Harness / Model / Effort header)
room.json                  unedited full-session Band export (credentials replaced with [REDACTED])
dossier-runway.com.json    GET /dossiers/runway.com response from the highest stage
stage-1/ … stage-4/        one complete service per stage: source, Dockerfile, RUN.md, dependency manifest
```

Each `stage-N/` folder stands on its own. To build and run a stage, follow that folder's `RUN.md`. Every stage folder exactly matches the accepted revision for that stage:

| Stage | Accepted revision | Cumulative isolated result | Isolated run |
|---|---|---|---|
| 1 | `72946cea54ed288fa98706af854e4afeb7a09af6` | Claimed 1, 122/122 | 70.47 s |
| 2 | `df1b43dd38e85a7c80c94665ccdb57677d0e6704` | Claimed 2, 122/122 + 12/12 | 47.01 s |
| 3 | `37cbf8daaf3209cd1cbd8758bfb37acdc07826ef` | Claimed 3, 122/122 + 12/12 + 9/9 | 55.43 s |
| 4 | `a41b058de4cb3be1554cd449189669758513df6d` | Claimed 4, 122/122 + 12/12 + 9/9 + 10/10 | 67.69 s |

These figures come from isolated harness runs on the accepted implementation commits. Each verdict is an independent pass on the exact revision. Stages 1–3 also reached the expected next-stage boundary failures. Stage 4 is the final stage. The local tags `stage-1-frozen` and `stage-3-frozen` point to their accepted revisions.

The history is unsquashed, so each stage's original candidates and later repairs remain visible in the commit log. [FACTORY.md](FACTORY.md) explains the repairs.

## The Runway dossier

`dossier-runway.com.json` (2,850 bytes, SHA-256 `3411d2bf83621abca15a6a84d9a5b6f954874211e35609edf3524d6957f2cde0`) is kept verbatim and has not been edited by hand. Its `state` is `ready`. It records `researched_at` as `2026-11-30T07:12:09.260851+00:00` and uses 80 research units, the full cap. Its shape is the Stage 4 shape, with origin and corroboration keys and Nimble citations.

| Status | Fields |
|---|---|
| Known | `ceo`: Cristóbal Valenzuela, cited from a page under summit.runway.com that calls him co-CEO. `founded_year`: 1989, from a single runway.net excerpt that names *Runway Magazine*. This value is probably attributed to the wrong company. We report it as the service returned it and do not correct it. |
| Unknown | `legal_name`, `hq_city`, `headcount_range`, `funding_total`, `executives`, `investors`. Each has a null value with no citations or candidates. |

The service returned no candidates for the unknown fields within the 80-unit budget, and the response has no provider call trace to explain why. The official check accepts the ready state and field shapes and warns about four unknown base fields. That warning is advisory.

No dedicated capture log or build digest was kept for this response. The serving revision and live endpoint therefore cannot be proven from the file alone. The Stage 4 source tree that produced the shape was reverified separately.

## Verification status

- Before these documents were added, the offline `python -m harness check` reported exactly four missing items: `README.md`, `FACTORY.md`, `mandates/` and `room.json`. Its only other output is the advisory Runway coverage warning.
- A history scan found zero credential-shaped matches across 11 reachable commits, and an offline scan of the current tree found none either. `room.json` gets its own inspection and scan after export.
- Before submission, the published repository gets a fresh-clone check: `harness check`, `harness run --track dossier --all --mode isolated`, and a manual run through each `RUN.md` in a clean environment.
