# Run Dossier Stage 1

From the `stage-1` directory, build and start the service with Docker.

```sh
docker build -t dossier-stage-1 . && docker run --rm \
  -p 8080:8080 -e PORT=8080 \
  -e NIMBLE_API_KEY -e NIMBLE_BASE_URL \
  dossier-stage-1
```

The service listens on `0.0.0.0` and uses `8080` when `PORT` is unset. Verify it is ready with `curl -fsS http://localhost:8080/health`.

For research, supply `NIMBLE_API_KEY` in the shell that runs Docker. For a mock provider, also supply `NIMBLE_BASE_URL` with a URL reachable from the container. Leave `NIMBLE_BASE_URL` unset for the live Nimble endpoint. The service stores state in memory for the life of the container.
