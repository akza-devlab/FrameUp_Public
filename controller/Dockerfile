# The home controller as a container. Build and run with docker-compose.yml in this folder.
FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY controller.py tv.py ./
# config.yaml is mounted at /config; the TV's pairing token and the schedule cache are kept in /data.
# Run as an ordinary user. On Linux, the data folder must be writable by user 10001.
RUN useradd --system --uid 10001 --no-create-home frame && mkdir -p /data && chown frame /data
USER 10001
VOLUME /data
WORKDIR /data
ENTRYPOINT ["python", "/app/controller.py", "-c", "/config/config.yaml"]
