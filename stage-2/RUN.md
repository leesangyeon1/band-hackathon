# Run Dossier Stage 2

From the `stage-2` directory, build and start the service with Docker.

```sh
docker build -t dossier-stage-2 . && docker run --rm \
  -p 8080:8080 -e PORT=8080 \
  -e NIMBLE_API_KEY -e NIMBLE_BASE_URL \
  dossier-stage-2
```

The service listens on `0.0.0.0` and uses `8080` when `PORT` is unset. Verify it is ready with `curl -fsS http://localhost:8080/health`.

Open `http://localhost:8080/` to sign up, research a company, and read its sources. The dossier route also serves JSON to authenticated API clients. The browser interface and all of its assets are included in the image.

For research, supply `NIMBLE_API_KEY` in the shell that runs Docker. For a mock provider, also supply `NIMBLE_BASE_URL` with a URL reachable from the container. Leave `NIMBLE_BASE_URL` unset for the live Nimble endpoint. The service stores state in memory for the life of the container.

Stage 1 state exports can be imported through the existing control endpoint. The upgrade preserves accounts, bearer sessions, dossiers and prior write responses. It reconstructs candidates from the excerpts included in the export. Stage 1 exports contain selected values and their citations, so other previously served pages and conflicting values absent from the export cannot be recovered until a new build gathers them.
