FROM python:3.12-slim

RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

WORKDIR /player_service

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# The code stays owned by root: appuser can read it but not change it.
RUN useradd -m -r appuser
ENV PYTHONDONTWRITEBYTECODE=1

USER appuser

EXPOSE 5001

CMD ["gunicorn", "--bind", "0.0.0.0:5001", "--workers", "2", "--threads", "4", "--preload", "--certfile", "/certs/server.pem", "--keyfile", "/certs/server.key", "--access-logfile", "-", "--access-logformat", "%(h)s %(m)s %(U)s %(s)s", "app:create_app()"]
