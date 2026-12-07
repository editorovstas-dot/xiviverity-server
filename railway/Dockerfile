FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1
ENV DATA_DIR=/data
WORKDIR /app
RUN mkdir -p /data
COPY . /app

# Copy the initial accounts/messages into the persistent volume on first boot.
# Later restarts keep existing data thanks to `cp -n`.
CMD ["sh", "-c", "cp -n /app/seed/*.json /data/ 2>/dev/null || true; exec python -u /app/server.py"]
