FROM python:3.12-slim

RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

WORKDIR /player_stub

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy only what the stub needs; the code stays owned by root.
COPY player_stub.py .

RUN useradd -m -r stub
USER stub

EXPOSE 5010

# One worker: users and the throwaway key live in the memory of one process.
CMD ["gunicorn", "--bind", "0.0.0.0:5010", "--workers", "1", "--certfile", "/certs/server.pem", "--keyfile", "/certs/server.key", "--threads", "4", "player_stub:create_app()"]
