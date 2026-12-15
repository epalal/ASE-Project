FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATABASE_PATH=/data/players.db

RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py player_db.py auth.py rules.py ./

# The code stays owned by root: appuser (10001:10000) can read it but not change it.
# /data is owned by appuser so the named volume is writable without a root init container.
RUN groupadd --gid 10000 certs && \
    useradd --uid 10001 --gid certs -m -r appuser && \
    mkdir -p /data && \
    chown -R appuser:certs /data

USER appuser

EXPOSE 5006

CMD ["gunicorn", "--bind", "0.0.0.0:5006", "--certfile", "/certs/server.pem", "--keyfile", "/certs/server.key", "--access-logfile", "-", "--access-logformat", "%(h)s %(m)s %(U)s %(s)s", "app:app"]
