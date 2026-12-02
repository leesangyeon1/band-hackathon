FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY app.py candidates.py provider.py research.py state.py support.py ./
COPY assets ./assets
USER 65532:65532
EXPOSE 8080
CMD ["python", "app.py"]
