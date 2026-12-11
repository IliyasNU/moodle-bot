FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/app/data \
    LOG_DIR=/app/logs

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py ./
RUN useradd --create-home --uid 1000 bot && mkdir -p /app/data /app/logs && chown -R bot:bot /app
USER bot

VOLUME ["/app/data", "/app/logs"]
CMD ["python", "main.py"]
