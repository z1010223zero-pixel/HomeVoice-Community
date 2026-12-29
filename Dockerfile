FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOMEVOICE_HOST=0.0.0.0 \
    HOMEVOICE_PORT=18780 \
    HOMEVOICE_CONFIG=/app/examples/jarvis.example.json

COPY pyproject.toml README.md ./
COPY homevoice ./homevoice
COPY examples/demo.json examples/alternate.json examples/jarvis.example.json ./examples/

RUN useradd --create-home --shell /usr/sbin/nologin homevoice \
    && mkdir -p /data \
    && chown homevoice:homevoice /data

USER homevoice
EXPOSE 18780

HEALTHCHECK --interval=15s --timeout=5s --start-period=5s --retries=3 CMD ["python", "-c", "import os,socket; socket.create_connection(('127.0.0.1',int(os.environ['HOMEVOICE_PORT'])),timeout=3).close()"]

CMD ["python", "-X", "utf8", "-m", "homevoice.gateway_server"]
