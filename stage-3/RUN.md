# Run Dossier Stage 3

From the `stage-3` directory, build and start the service with Docker.

```sh
docker build -t dossier-stage-3 . && docker run --name dossier-stage-3 \
  -p 8080:8080 -e PORT=8080 \
  -e NIMBLE_API_KEY -e NIMBLE_BASE_URL \
  dossier-stage-3
```

The service listens on `0.0.0.0` and uses `8080` when `PORT` is unset. Verify it is ready with `curl -fsS http://localhost:8080/health`.

Open `http://localhost:8080/` to sign up, research a company, and read its sources. The dossier route also serves JSON to authenticated API clients. The browser interface and all of its assets are included in the image.

For research, supply `NIMBLE_API_KEY` in the shell that runs Docker. For a mock provider, also supply `NIMBLE_BASE_URL` with a URL reachable from the container. Leave `NIMBLE_BASE_URL` unset for the live Nimble endpoint.

The state file is private and lives at `/var/lib/dossier/state.json` inside the container. `docker restart dossier-stage-3` restarts the same container and preserves completed state. After an abrupt stop, an interrupted build settles as failed with the charges recorded before the stop. The next refresh can gather new evidence.

The authenticated API provides `?as_of=` on dossier detail, `/dossiers/{domain}/values?true_at=`, `/dossiers/{domain}/history`, and `/changes`. The browser retains the Stage 2 screens.

The import endpoint accepts Stage 1, Stage 2, and Stage 3 exports. The upgrade preserves accounts, bearer sessions, dossiers and prior write responses. Earlier exports supply one recoverable baseline when a prior build completed ready. Stage 1 exports retain selected excerpts. Frozen Stage 2 exports retain the last ready candidate set and its recorded publication dates. Earlier build outcomes and times, discarded excerpts, and page versions absent from the export cannot be recovered during import.
