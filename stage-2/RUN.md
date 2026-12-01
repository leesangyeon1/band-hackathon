# Run Dossier Stage 2

Run these commands from the `stage-2` directory. Export `NIMBLE_API_KEY` in your shell to enable research. When using a Nimble mock, also export its reachable URL as `NIMBLE_BASE_URL`.

```sh
docker build -t dossier-stage-2 .
docker run --rm --name dossier-stage-2 -p 8080:8080 -e PORT=8080 \
  -e NIMBLE_API_KEY -e NIMBLE_BASE_URL dossier-stage-2
```

In another shell, verify startup with `curl -fsS http://localhost:8080/health`. Open `http://localhost:8080/` to create an account, research a domain and review its evidence. API clients sign up or log in for a bearer token. Supply the token and an `Idempotency-Key` when creating or refreshing a dossier, then poll the dossier until its state is `ready` or `failed`.

The service uses one application process and keeps state in memory. The test export and import endpoints move accounts, sessions, dossiers, completed request receipts and completed build history between instances. A running build appears in the public API while the export keeps the last committed dossier and build history.

The importer accepts Stage 1 and earlier Stage 2 snapshots. It ranks Stage 1 candidates using the pages and citations the snapshot contains. Earlier Stage 2 snapshots supply their last ready evidence and cumulative spend. Every subsequent native build is recorded with its own time, outcome and charged units. Treat snapshots as private. The spec requires unauthenticated test controls, so run the container on a trusted network.
