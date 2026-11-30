FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DOSSIER_STATE_PATH=/var/lib/dossier/state.json
WORKDIR /app

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10001 dossier \
    && install -d -m 0700 -o dossier /var/lib/dossier

COPY *.py ./
COPY assets/ ./assets/
COPY templates/ ./templates/
USER dossier
EXPOSE 8080

CMD ["sh", "-c", "exec gunicorn --bind \"0.0.0.0:${PORT:-8080}\" --workers 1 --threads 50 app:app"]
