# Run Dossier Stage 4

From the `stage-4` directory, build and start the service with Docker.

```sh
docker build -t dossier-stage-4 . && docker run --name dossier-stage-4 \
  -p 8080:8080 -e PORT=8080 \
  -e NIMBLE_API_KEY -e NIMBLE_BASE_URL \
  dossier-stage-4
```

The service listens on `0.0.0.0` and uses `8080` when `PORT` is unset. Verify it is ready with `curl -fsS http://localhost:8080/health`.

Open `http://localhost:8080/` to sign up, research a company, and read its sources. The dossier route also serves JSON to authenticated API clients. The browser interface and all of its assets are included in the image.

For research, supply `NIMBLE_API_KEY` in the shell that runs Docker. For a mock provider, also supply `NIMBLE_BASE_URL` with a URL reachable from the container. Leave `NIMBLE_BASE_URL` unset for the live Nimble endpoint.

The state file is private and lives at `/var/lib/dossier/state.json` inside the container. `docker restart dossier-stage-4` restarts the same container and preserves completed state. After an abrupt stop, interrupted builds settle as failed. Their spending includes recorded charges and any outstanding reservations. The next refresh starts a new build.

The authenticated API provides `?as_of=` on dossier detail, `/dossiers/{domain}/values?true_at=`, `/dossiers/{domain}/history`, and `/changes`. The browser retains the Stage 2 screens.

Submit up to 50 companies through authenticated `POST /batches` with an `Idempotency-Key` and a JSON body containing `domains` and `budget_units`. The response gives the batch ID. The creating account can read its progress and spending with `GET /batches/{id}`.

The import endpoint accepts exports from Stages 1 through 4 and preserves accounts, bearer sessions, dossiers, and completed write responses. Stage 3 exports retain their timelines and change feed. Stage 1 exports retain selected excerpts. Frozen Stage 2 exports retain the last ready candidate set and its recorded publication dates. Stage 1 and Stage 2 therefore supply a recoverable baseline from the last ready build.
