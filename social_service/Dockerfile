FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATABASE_PATH=/data/players.db

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

COPY app.py player_db.py auth.py rules.py ./
RUN mkdir -p /data

# The code stays owned by root: appuser can read it but not change it.
RUN useradd -m -r appuser
ENV PYTHONDONTWRITEBYTECODE=1

USER appuser

EXPOSE 5006

CMD ["gunicorn", "--bind", "0.0.0.0:5006", "--certfile", "/certs/server.pem", "--keyfile", "/certs/server.key", "--access-logfile", "-", "--access-logformat", "%(h)s %(m)s %(U)s %(s)s", "app:app"]
