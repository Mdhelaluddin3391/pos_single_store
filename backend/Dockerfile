FROM python:3.11-slim

WORKDIR /app

# Install system dependencies required for psycopg2 and curl (healthcheck)
RUN apt-get update && apt-get install -y \
    libpq-dev \
    gcc \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Install pg_dump client for automatic nightly PostgreSQL backups
RUN apt-get update && apt-get install -y --no-install-recommends \
    postgresql-client \
    && rm -rf /var/lib/apt/lists/*

COPY . .

# Create a non-root user with a valid home directory for security & clean runtime
RUN addgroup --system appgroup && adduser --system --home /home/appuser --ingroup appgroup appuser
RUN mkdir -p /home/appuser /app/static /app/media /app/backups/db /app/backups/stores && chown -R appuser:appgroup /home/appuser /app
ENV HOME=/home/appuser
USER appuser

EXPOSE 8000

# Production-grade Master-Worker ASGI Server (Gunicorn + Uvicorn)
# Run DB migrations strictly before starting ASGI server (exec keeps gunicorn as PID 1 for clean SIGTERM)
CMD ["sh", "-c", "python manage.py migrate --noinput && (python manage.py collectstatic --noinput --clear 2>/dev/null || true) && exec gunicorn -w 3 -k uvicorn.workers.UvicornWorker -b 0.0.0.0:8000 --worker-tmp-dir /dev/shm --max-requests 1000 --max-requests-jitter 150 --timeout 120 exidash_backend.asgi:application"]
