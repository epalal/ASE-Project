FROM python:3.12-slim

# The newest security fixes of the base image (Lab 9: no high or critical vulnerabilities).
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

WORKDIR /frontend

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Only the server and the game: no certificate or key can end up in the image.
COPY app.py make_cert.py ./
COPY files ./files

RUN useradd -m -r appuser
USER appuser

EXPOSE 8080

# HTTPS with a self-signed certificate that make_cert.py creates inside the running
# container the first time it starts (kept for later restarts of the same container).
CMD ["sh", "-c", "python make_cert.py /home/appuser/tls && exec gunicorn --bind 0.0.0.0:8080 --workers 2 --threads 4 --certfile /home/appuser/tls/server.pem --keyfile /home/appuser/tls/server.key --access-logfile - 'app:create_app()'"]
