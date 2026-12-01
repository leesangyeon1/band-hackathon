# Run Dossier Stage 4

Run these commands from the `stage-4` directory. Export `NIMBLE_API_KEY` in your shell to enable research. When using a Nimble mock, also export its reachable URL as `NIMBLE_BASE_URL`.

```sh
docker build -t dossier-stage-4 .
docker run --name dossier-stage-4 -p 8080:8080 -e PORT=8080 \
  -e NIMBLE_API_KEY -e NIMBLE_BASE_URL dossier-stage-4
```

In another shell, verify startup with `curl -fsS http://localhost:8080/health`. Open `http://localhost:8080/` to create an account, research a domain and review its evidence. API clients sign up or log in for a bearer token. Supply the token and an `Idempotency-Key` when creating or refreshing a dossier, then poll the dossier until its state is `ready` or `failed`.

The service uses one application process and commits state to SQLite under `/app/data`. Stop and start the same container to retain accounts, clock, dossiers, batches, build history and replay state. The published change feed retains its original order. A running build appears in the public API while the export keeps the last committed dossier and build history.

Submit a batch with `POST /batches`, a bearer token, and an `Idempotency-Key`. The JSON body has `domains` and `budget_units`. Poll `GET /batches/{batch_id}` with the owner's bearer token. Existing dossiers cost the batch nothing. Before every paid provider attempt the service reserves capacity in both the build and its batch. After an interrupted restart, each active build ends failed and keeps its last ready evidence. Recovery counts recorded charges and any reservation still outstanding when the container stopped.

Use `GET /dossiers/{domain}?as_of=...` to inspect evidence at a research time. `GET /dossiers/{domain}/values?true_at=...&as_of=...` evaluates page versions at a calendar date. `GET /dossiers/{domain}/history` and `GET /changes` show selected value changes. These endpoints use the same bearer token as the dossier API.

The export and import controls move state between instances. Stage 1 through Stage 3 snapshots use the evidence, dates and build records they contain. Frozen Stage 2 snapshots supply their last ready evidence and cumulative spend. The destination clock continues at its current setting when a portable snapshot is imported. Treat snapshots as private. The spec requires unauthenticated test controls, so run the container on a trusted network.
