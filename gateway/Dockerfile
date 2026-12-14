FROM python:3.12-slim

# The newest security fixes of the base image (Lab 9: no high or critical vulnerabilities).
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

WORKDIR /gateway

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# The code stays owned by root: appuser can read it but not change it.
RUN useradd -m -r appuser
USER appuser
ENV PYTHONDONTWRITEBYTECODE=1

EXPOSE 5005

# --keep-alive 75: a client can stay idle much longer than its 1-3 s wait (tasks that send nothing, waiting for a shared account), so idle connections must outlive those pauses.
# requests (the Locust players wait 1 to 3 s). With gunicorn's default of 2 s, the gateway
# sometimes closed a connection just as the client reused it ("Remote end closed connection").
CMD ["gunicorn", "--bind", "0.0.0.0:5005", "--workers", "2", "--threads", "4", "--keep-alive", "75", "--certfile", "/certs/server.pem", "--keyfile", "/certs/server.key", "--access-logfile", "-", "--access-logformat", "%(h)s %(m)s %(U)s %(s)s", "app:create_app()"]
