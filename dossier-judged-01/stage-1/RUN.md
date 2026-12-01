# Run Dossier Stage 1

From this directory, build and start the service in one container:

```sh
docker build -t dossier-stage-1 . && \
docker run --rm --name dossier-stage-1 --cpus=2 --memory=3g \
  -e PORT=8080 -e NIMBLE_API_KEY -e NIMBLE_BASE_URL \
  -p 127.0.0.1:8080:8080 dossier-stage-1
```

Check the published port from another terminal:

```sh
curl --fail http://127.0.0.1:8080/health
```

The health response is `{"status":"ok"}`. To research companies, provide `NIMBLE_API_KEY` in the
launch environment. Set `NIMBLE_BASE_URL` there to select a local Nimble endpoint. With a key and
no override, WebRouter uses Nimble's default endpoint. Health and account operations work without
a key.

The service keeps state in one process. Use the test export endpoint before stopping the container
if you need to move state into another instance. Export files contain session tokens and password
hashes and should be kept private.
