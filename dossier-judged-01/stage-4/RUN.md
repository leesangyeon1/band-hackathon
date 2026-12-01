# Run Dossier Stage 4

Run the following commands from this directory to build and start the service in one container.

```sh
docker build -t dossier-stage-4 . && \
docker run --name dossier-stage-4 --cpus=2 --memory=3g \
  -e PORT=8080 -e NIMBLE_API_KEY -e NIMBLE_BASE_URL \
  -p 127.0.0.1:8080:8080 dossier-stage-4
```

Check the published port from another terminal.

```sh
curl --fail http://127.0.0.1:8080/health
```

The health response is `{"status":"ok"}`. To research companies, provide `NIMBLE_API_KEY` in the
launch environment. Set `NIMBLE_BASE_URL` there to select a local Nimble endpoint. With a key and
no override, WebRouter uses Nimble's default endpoint. Health and account operations work without
a key.

Open `http://127.0.0.1:8080/` in a browser to sign up and research a domain.
The browser uses assets served from the container. It uses the same dossier API as other clients.

The service keeps its state in SQLite on the container filesystem. To restart a stopped
container with its data intact, run `docker start dossier-stage-4`. Use the test export and
import endpoints to move state between containers. Exports contain session tokens and password hashes.
