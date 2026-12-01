FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DOSSIER_DATA_DIR=/var/lib/dossier
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY app.py candidates.py provider.py research.py state.py support.py storage.py timeline.py ledger.py lineage.py ./
COPY assets ./assets
RUN install -d -m 0700 -o 65532 -g 65532 /var/lib/dossier
USER 65532:65532
EXPOSE 8080
CMD ["python", "app.py"]
