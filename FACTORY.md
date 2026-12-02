# Factory

## Team and setup

The run used Band room `306f8c9e-8794-432e-ae6f-0eda95786c06`, with four seats and generic mandates in `mandates/`:

| Seat | Harness | Model | Responsibility |
| --- | --- | --- | --- |
| Coordinator | Codex | gpt-6.2-sol, high | Assign scope, track acceptance, freeze releases |
| Implementer | Codex | gpt-6.2-sol, high | Implement and commit scoped changes |
| Requirement Analyst | Claude Code | claude-sonnet-5-5, high | Derive requirements, cases and independent evidence |
| Reviewer | Claude Code | claude-sonnet-5-5, high | Test exact revisions and sign verdicts |

The kickoff revision was `5eec72e80c1293cb90f0b535d837b036a3267990`. Each stage is a standalone container and later stages preserve earlier accepted trees. To reproduce the factory, configure the seats and mandates in Band, provide the kickoff and result repositories and evidence directory, assign each seat its scope, and use the kickoff harness with Docker. Follow each stage's RUN.md for service startup.

## Handoff and recovery

The Coordinator gives complete stage requirements and ownership to each seat. The Analyst derives independent cases, the Implementer commits a candidate, and the Reviewer tests a clean checkout of that exact revision. On failure, the team preserves the evidence, scopes a repair and tests the new commit before freezing. This preserves attribution and keeps a pass tied to the code actually reviewed.

Stage 1 review caught an export fidelity defect involving repeated prefixes. The team repaired it and reran transfer and replay checks. Stage 4 review exposed an ambiguity in the timing of corroboration after importing Stage 2 state; the repair set the standing-origin epoch from the imported snapshot. The exact repaired revision passed 55/55 targeted migration checks and the cumulative 153/153 shipped checks. A separate ordered-build oracle checked equal-time Stage 3 history on the final candidate. These tests used mock providers.

## Research economy

On one fixed local synthetic corpus, the Stage 4 candidate used 381 mock provider units versus 624 for the broad baseline, a 38.9% reduction. Both produced 43/43 correct scored fields, zero wrong or missed; three disputed excerpt slots were excluded consistently. This is a local benchmark; the organizer uses a separate workload.

## Time, usage and limits

The recorded session ran 2h 40m 50s from Coordinator session start to final freeze. This is not a substitute for the organizer's room-log timing. Final recorded seat counters were: Coordinator 71,764,511 input tokens (71,425,664 cached) and 80,342 output; Implementer 53,103,244 input (52,454,528 cached) and 205,538 output; Reviewer 458 uncached input, 686,473 cache creation, 78,228,872 cache read and 323,682 output; Analyst 256 uncached input, 408,489 cache creation, 29,653,091 cache read and 242,075 output. Codex cached counts are included in input; Claude cache counts are separate. Dollar billing was unavailable.

The independent checks did not cover live providers, host power loss or large-state persistence cost. Held-back judging outcomes are unknown. A verified live capture is still needed for the submission package.
