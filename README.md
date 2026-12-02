# Dossier factory

This repository contains four standalone Dossier stages built by a four-seat Band factory. Each `stage-N/` contains its own Dockerfile and RUN.md. The service researches company domains through Nimble via WebRouter and adds ranked evidence, a browser UI, temporal history, and origin-aware batch research across the stages.

| Stage | Accepted commit | Stage tree | Cumulative shipped checks |
| --- | --- | --- | --- |
| 1 | `e778cfe5e45114f33313f3772c9943e64c3aebc8` | `4731cf387bab5bc9f2d2280030701a794d022ec3` | 122/122 |
| 2 | `f13e819e4842c3b4b6121606d570a2bf9b81c608` | `db96c3a4decb725ed7ac568814a0910e3ab5c64e` | 134/134 |
| 3 | `4804d4a6ecc91dbb0371f76f92c6912739127575` | `a8ae4054d9a718df4d432799e4025f1e4c4cf5f9` | 143/143 |
| 4 | `1e5bf9d294398e6c28cc5081b94132f3a379e5fb` | `7740808ded07e0ede62b61034f4fd0e18b1b0175` | 153/153 |

The exact Stage 4 release passed independent review and an isolated cumulative run with no skips. These are shipped checks, not the organizer's held-back results. Run each stage using its own RUN.md. [FACTORY.md](FACTORY.md) describes the team, handoffs, validation, and measured costs.

The matching full-room export is included as `room.json`. A provenance-verified live `runway.com` capture is not yet included. The package is incomplete until they are supplied and the official packaging check passes.
