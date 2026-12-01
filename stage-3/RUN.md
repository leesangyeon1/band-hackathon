# Run Dossier Stage 3

Run these commands from the `stage-3` directory. Export `NIMBLE_API_KEY` in your shell to enable research. When using a Nimble mock, also export its reachable URL as `NIMBLE_BASE_URL`.

```sh
docker build -t dossier-stage-3 .
docker run --name dossier-stage-3 -p 8080:8080 -e PORT=8080 \
  -e NIMBLE_API_KEY -e NIMBLE_BASE_URL dossier-stage-3
```

In another shell, verify startup with `curl -fsS http://localhost:8080/health`. Open `http://localhost:8080/` to create an account, research a domain and review its evidence. API clients sign up or log in for a bearer token. Supply the token and an `Idempotency-Key` when creating or refreshing a dossier, then poll the dossier until its state is `ready` or `failed`.

The service uses one application process and commits state to SQLite under `/app/data` before acknowledging writes. Stop and start the same container to retain accounts, clock, dossiers, build history and replay states. The published change feed is reproduced in its original order. A running build appears in the public API while the export keeps the last committed dossier and build history.

Use `GET /dossiers/{domain}?as_of=...` to inspect evidence at a research time. `GET /dossiers/{domain}/values?true_at=...&as_of=...` evaluates page versions at a calendar date. `GET /dossiers/{domain}/history` and `GET /changes` show selected value changes. These endpoints use the same bearer token as the dossier API.

The export and import controls move state between instances. Stage 1 and Stage 2 snapshots use the evidence, dates and build records they contain. Earlier Stage 2 snapshots supply their last ready evidence and cumulative spend. The destination clock continues at its current setting when a portable snapshot is imported. Treat snapshots as private. The spec requires unauthenticated test controls, so run the container on a trusted network.
