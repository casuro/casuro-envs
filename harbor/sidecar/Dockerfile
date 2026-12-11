# The Casuro sidecar: holds the API key, starts the run, waits for its score.
FROM python:3.12-alpine@sha256:f78d4aeebc7903c6a445e7480e2d765dc0f67e6d235564e66f1f556172e60612

RUN pip install --no-cache-dir httpx==0.29.0 \
    && adduser -S -u 10001 casuro \
    && mkdir -p /casuro/out \
    && chown casuro /casuro/out

WORKDIR /app
COPY casuro_api.py sidecar.py /app/

USER casuro
ENV PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python", "/app/sidecar.py", "serve"]
