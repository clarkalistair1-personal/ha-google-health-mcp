FROM docker.io/tailscale/tailscale:v1.106.3 AS tailscale

FROM python:3.15-slim
ENV PYTHONUNBUFFERED=1 GOOGLE_HEALTH_MCP_DIR=/data
COPY --from=tailscale /usr/local/bin/tailscaled /usr/local/bin/tailscale /usr/local/bin/
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY app/ /app/
COPY config.yaml /app/config.yaml
CMD ["python", "main.py"]
