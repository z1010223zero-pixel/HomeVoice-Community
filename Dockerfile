FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOMEVOICE_HOST=0.0.0.0 \
    HOMEVOICE_PORT=18780 \
    HOMEVOICE_CONFIG=/app/examples/jarvis.example.json

COPY pyproject.toml README.md ./
COPY homevoice ./homevoice
COPY examples ./examples
COPY tools ./tools

RUN useradd --create-home --shell /usr/sbin/nologin homevoice \
    && mkdir -p /data \
    && chown -R homevoice:homevoice /app /data

USER homevoice
EXPOSE 18780
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18780/health', timeout=3)"]

CMD ["python", "-X", "utf8", "-m", "homevoice.gateway_server"]
