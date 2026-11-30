# Run Dossier Stage 1

Run these commands from the `stage-1` directory. Export `NIMBLE_API_KEY` in your shell to enable research. When using a Nimble mock, also export its reachable URL as `NIMBLE_BASE_URL`.

```sh
docker build -t dossier-stage-1 .
docker run --rm --name dossier-stage-1 -p 8080:8080 -e PORT=8080 \
  -e NIMBLE_API_KEY -e NIMBLE_BASE_URL dossier-stage-1
```

In another shell, verify startup with `curl -fsS http://localhost:8080/health`. The response is `{"status":"ok"}`. Clients sign up or log in for a bearer token. Supply that token and an `Idempotency-Key` when creating or refreshing a dossier, then poll the dossier until its state is `ready` or `failed`.

The service uses one application process and keeps state in memory. Use the test export and import endpoints to move a snapshot between instances. They preserve accounts, sessions, dossiers and completed request receipts. Treat snapshots as private. The spec requires unauthenticated test controls, so run the container on a trusted network.
