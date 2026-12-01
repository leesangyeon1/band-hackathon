FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080 DOSSIER_STATE_FILE=/app/data/dossier.sqlite3
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir --requirement requirements.txt --constraint constraints.txt
COPY app.py state.py evidence.py lineage.py research.py runtime.py temporal.py ./
COPY static ./static
RUN install -d -m 0700 -o 65534 -g 65534 /app/data
USER 65534:65534
EXPOSE 8080
CMD ["sh", "-c", "exec uvicorn app:app --host 0.0.0.0 --port \"$PORT\" --no-access-log"]
