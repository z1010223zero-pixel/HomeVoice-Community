FROM python:3.12-slim
WORKDIR /bridge
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --only-binary=:all: --require-hashes -r requirements.txt
COPY bridge.py .
USER 10001:10001
ENTRYPOINT ["python", "-B", "bridge.py"]
