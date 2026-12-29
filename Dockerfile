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

RUN useradd --create-home --shell /usr/sbin/nologin homevoice \
    && mkdir -p /data \
    && chown -R homevoice:homevoice /app /data

USER homevoice
EXPOSE 18780

CMD ["python", "-X", "utf8", "-m", "homevoice.gateway_server"]
