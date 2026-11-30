# FACTORY.md — How the Dossier Factory works

This document and the seat mandates in `mandates/` are meant to give another team enough to stand up this factory again. It covers who owned what, how work moved between seats, how bad results were caught and repaired, what failed, and what the run measurably cost.

## 1. Seats and setup

The factory ran in **one Band room** owned by Sangyeon Lee, with five coding-agent seats. Each draft mandate filename matches the seat's display name in the room.

| Seat | Mandate | Harness | Model | Effort |
|---|---|---|---|---|
| Coordinator | `coordinator.md` | Codex | `gpt-6.2-sol` | high (observed in local turn metadata) |
| Requirement Analyst | `requirement-analyst.md` | Claude Code | `claude-sonnet-5-5` | No named level was available. The seat reported an occasional numeric value of 10. |
| Implementer | `implementer.md` | Codex | `gpt-6.2-sol` | high (recorded in the original execution) |
| Reviewer | `reviewer.md` | Claude Code | `claude-sonnet-5-5` | No named level was available. The seat reported a runtime numeric value of 10. |
| Developer | `developer.md` | Codex | Provider default in Band Desktop, exact ID unverified | Provider default in Band Desktop, effective level unverified |

The original Jam Codex execution record identifies the Implementer seat and records model `gpt-6.2-sol` with effort `high`. Band Desktop currently shows Provider default for the Developer's model and reasoning effort. The failed launch record names Codex but contains no resolved model or effort.

**Environment.** Docker builds ran on a dedicated VM. This was adopted after Stage 1 storage failures (section 4). All build and review research ran through WebRouter against Nimble-only mocks, so research spend during development was zero. Cognee was kept outside the service.

## 2. Ownership and handoffs

Work moves through four roles in a fixed order:

1. **Coordinator: split and specify.** The Coordinator splits file ownership so no two seats edit the same file. It issues each seat a complete set of requirements, so a seat never has to infer scope from another seat's chat.
2. **Requirement Analyst: define done.** For each stage, the Analyst writes an acceptance matrix. It also analyses what the previous stage's exports actually retained, which determines what a later stage can recover and what it cannot.
3. **Implementer: integrate and commit.** The Implementer integrates the owned changes and commits them. Each commit is a candidate, not a finished result.
4. **Reviewer: test the exact revision.** The Reviewer checks out a clean copy of the candidate commit and tests it, including behaviour the shipped test suites do not cover. Only a pass on that exact revision accepts a stage.

An accepted stage is frozen. Its folder is copied as a complete standalone service (source, Dockerfile, `RUN.md`, dependency manifest), and the revision is recorded. The local tags `stage-1-frozen` and `stage-3-frozen` mark two of these points. Later stages build on top and never rewrite a frozen folder.

### Design choices and why

- **Review against a commit, not a working tree.** Every verdict names one revision. A pass therefore means exactly that code passed, and the frozen folder can be checked against it byte for byte. All four stage folders match their accepted revisions.
- **Review beyond the shipped suite.** Each of the four stages had a defect that the shipped tests did not reveal: a missing retry, faint borders, wall-clock restoration, and timing. The Reviewer found these through focused probes.
- **Mocks for development, live calls only for the final artifact.** Development consumed zero live research units, and runs could be repeated without spending budget.
- **Explicit ownership.** Splitting files by owner kept parallel seats from overwriting each other. It also meant the Coordinator could take over a failed seat's scope without conflicts.
- **Unsquashed history.** Every original candidate and every repair stays in the log, so a judge can trace each failure to its fix.

## 3. How the factory catches a bad result and recovers

The loop is the same at every stage:

1. The Implementer commits a candidate.
2. The Reviewer tests the clean revision against the acceptance matrix and against probes outside the shipped suite.
3. On a failure, the Reviewer reports the specific behaviour and the measurement. The Coordinator scopes a repair, and the Implementer commits a new candidate. The rejected candidate stays in history.
4. The Reviewer retests the **new exact revision** from scratch. A pass on an earlier revision does not carry over.
5. On a pass, the stage is frozen, and the isolated harness run is recorded against that revision.

Section 4 shows this loop catching a real defect in each stage.

## 4. What failed and how it was recovered

**Stage 1 (about 49 min).**
- *Infrastructure:* Docker storage failures and a stale mock image blocked builds. These were fixed by moving to a dedicated VM and rebuilding the mock cleanly.
- *Defect caught by review:* independent source review found a missing retry after an exact-domain search that received no answer. The repair passed focused disconnect, timeout, throttle and budget probes.
- *Recorded limits:* the stage report notes that independent coverage did not extend to load, transport, and the startup command.

**Stage 2 (about 21 min).**
- Verified: six browser routes, 375 px and desktop layouts, read and poll ordering, replay of uncertain writes, and a signed-in upgrade.
- *Defect caught by review:* control borders were too faint. The repair measured a 3.66:1 contrast ratio and passed review on the exact revision.
- *Known gap:* Stage 1 exports leave out discarded competing evidence and page metadata, so later stages cannot recover that information.

**Stage 3 (about 19 min).**
- Verified: temporal reads, histories, feed sequencing, and recovery after an abrupt restart.
- *Defect caught by review:* after a restart, the last observed wall clock was not restored correctly. The final child commit fixed this.
- *Recovery boundary:* a frozen Stage 2 export provides a recoverable baseline from its last ready build. Earlier builds and page versions it omitted cannot be recovered. Separate implementation probes supplemented the independent checks.

**Stage 4 (about 39 min).**
- *Defect caught by review:* the candidate passed the shipped suite but missed the fast-mock timing requirement. Independent testing measured a 38.1 s serial run. After parallel dispatch, a light-poll run still took 17.9 s.
- *Repair:* a shared WebRouter client plus a fix to discovery order. With 2 CPUs and 3 GiB, the independent 50-domain test dropped to 7.3 s with intensive polling and 7.2 s with light polling.
- *Further verification:* ownership, replay, budget accounting, recovery after refusal, abrupt restart, lineage, and investor membership. Native Stage 3 histories survive the upgrade, with a missing origin derived from the stored URL host.
- *Measured side effect:* running discovery under the budget changed candidate counts in 4 of 96 sampled fields. Every selected value in the sample still matched.
- *Not independently covered:* live timing, held-back suites, and several combinations of lineage and investor history.

**Developer seat.** The Developer runtime failed to start repeatedly, and Band Desktop showed the startup failure. Because ownership was explicit, the Coordinator took over the Developer's scoped work and no stage was blocked. The seat remains in the roster, and a draft mandate exists. Its Codex harness is verified. The failed launch did not record an exact model.

## 5. Measured cost and time

### Delivery time

| Stage | Delivery elapsed | Isolated harness run |
|---|---|---|
| 1 | about 49 min | 70.47 s |
| 2 | about 21 min | 47.01 s |
| 3 | about 19 min | 55.43 s |
| 4 | about 39 min | 67.69 s |
| **Sum of reported stage work spans** | **about 128 min (2 h 8 min)** | — |

The sum above uses the approximate work spans reported for each stage. The full-session export gives two separate elapsed times:

- First seat message to the Stage 4 final report: **2 h 40 min 2 s**.
- First to last seat message in the current full export: **3 h 44 min 1 s**, including post-build submission preparation.

The participant guide measures delivery time from the first to the last seat message in the submitted room. [Official room evidence and timing rules](https://github.com/band-ai/sf-buildathon-2026/blob/1aa0c451e0c96fc6ed491544520d2c189b664b71/docs/participant-guide.md#record-the-room)

### Model spend (Coordinator tokens)

| Stage | Uncached input | Cached input | Output |
|---|---|---|---|
| 1 | 309,661 | 33,379,200 | 70,140 |
| 2 | about 230,000 | 24,290,000 | 31,900 |
| 3 | 86,176 | 24,075,520 | 26,291 |
| 4 | 123,887 | 44,734,464 | 55,444 |
| **Total** | **about 749,724** | **126,479,184** | **183,775** |

The token counters cover the Coordinator only. Model totals attributed to the room and monetary billing were not available. The Requirement Analyst's session hook showed an estimate of about $18. That figure is unverified and has no per-stage breakdown.

### Research usage

| Stage | Recorded research usage (mock units) |
|---|---|
| 1 | Implementer repair subtotal: 587. Focused healthy and transport-recovery probes measured 70 and 71 units respectively. |
| 2 | 971, outside the isolated harness |
| 3 | 1,189 for metered Coordinator and Implementer probes. Reviewer and harness runs are not included. |
| 4 | 6,694 for metered Coordinator and Implementer probes. The final light-poll Reviewer run recorded a separate 1,899. |

The subtotals cover different scopes, so they are not added together. Live research spend during build and review was **zero**, because everything ran on mocks. Two live artifacts exist: the earlier Stage 1 artifact recorded 71 units, and the current `dossier-runway.com.json` records 80. Neither figure is an account-level spend total.

## 6. Known limits of this evidence

- The capture of `dossier-runway.com.json` has no dedicated log or build digest, so its serving revision cannot be confirmed from the file alone. Four base fields came back unknown, and the `founded_year` value is probably attributed to the wrong company (see README).
- Token figures cover one seat only, and no verified monetary billing figure exists.
- The Developer's exact model and effective effort remain unverified, as do the named effort levels for the Requirement Analyst and Reviewer.
- Live timing and held-back suites were not covered by independent testing.

## 7. Standing the factory up again

1. In Band Desktop, configure the five seat identities and create one room. Load each verified generic mandate and match the actual Harness, Model and applicable Effort. Record the Developer's exact model if historical evidence for the failed launch becomes available.
2. Use Git for a separate kickoff checkout and result repository. Give every seat the same absolute result path and share a separate path for check logs. The recorded kickoff revision was `5eec72e80c1293cb90f0b535d837b036a3267990`.
3. Install Python 3.12 or newer and run a Docker daemon with enough disk space. From the kickoff root, set up and use the official harness:

   ```sh
   python3.12 -m venv .venv
   . .venv/bin/activate
   python -m pip install -r harness/requirements.txt
   python -m playwright install chromium
   python -m harness run --track dossier --repo /absolute/path/to/result --all --mode isolated
   ```

4. Use Nimble mocks through WebRouter for development and review. Run the review loop in section 3, freeze each accepted standalone stage folder, and preserve its commit history. Use the live provider to capture the final dossier.
5. If a seat fails to start, record the failure and transfer ownership of its files before anyone else edits them. The Coordinator took over the Developer's scoped work in this run.
