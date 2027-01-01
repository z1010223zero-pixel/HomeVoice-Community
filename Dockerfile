FROM python:3.15-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOMEVOICE_HOST=0.0.0.0 \
    HOMEVOICE_PORT=18780 \
    HOMEVOICE_CONFIG=/app/examples/jarvis.example.json

COPY pyproject.toml README.md LICENSE ./
COPY homevoice ./homevoice
COPY tools ./tools
COPY examples/demo.json examples/alternate.json examples/jarvis.example.json ./examples/

RUN useradd --create-home --shell /usr/sbin/nologin homevoice \
    && mkdir -p /data \
    && chown homevoice:homevoice /data

USER homevoice
EXPOSE 18780

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 CMD ["python", "-c", "import os,ssl,urllib.request; p=os.getenv('HOMEVOICE_PORT','18780'); tls=bool(os.getenv('HOMEVOICE_TLS_CERT') and os.getenv('HOMEVOICE_TLS_KEY')); s='https' if tls else 'http'; ctx=ssl._create_unverified_context() if tls else None; urllib.request.urlopen(f'{s}://127.0.0.1:{p}/health', timeout=3, context=ctx)"]

CMD ["python", "-X", "utf8", "-m", "homevoice.gateway_server"]
