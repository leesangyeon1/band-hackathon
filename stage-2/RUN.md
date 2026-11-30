# Run Dossier Stage 2

Run these commands from the `stage-2` directory. Export `NIMBLE_API_KEY` in your shell to enable research. When using a Nimble mock, also export its reachable URL as `NIMBLE_BASE_URL`.

```sh
docker build -t dossier-stage-2 .
docker run --rm --name dossier-stage-2 -p 8080:8080 -e PORT=8080 \
  -e NIMBLE_API_KEY -e NIMBLE_BASE_URL dossier-stage-2
```

In another shell, verify startup with `curl -fsS http://localhost:8080/health`. Open `http://localhost:8080/` to create an account, research a domain and review its evidence. API clients sign up or log in for a bearer token. Supply the token and an `Idempotency-Key` when creating or refreshing a dossier, then poll the dossier until its state is `ready` or `failed`.

The service uses one application process and keeps state in memory. The test export and import endpoints move accounts, sessions, dossiers and completed request receipts between instances. The importer also accepts Stage 1 snapshots and ranks candidates from their retained evidence. Older snapshots without raw evidence can supply only their stored citations. Treat snapshots as private. The spec requires unauthenticated test controls, so run the container on a trusted network.
