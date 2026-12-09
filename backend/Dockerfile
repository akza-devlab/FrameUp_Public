# Build from the repository root:  docker build -f backend/Dockerfile -t frame-ambient .
FROM python:3.13-slim
WORKDIR /srv
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt
COPY backend/app backend/app
COPY dashboard dashboard
COPY control control
ENV FRAME_DB=/data/frame.db FRAME_CONFIG=/data/config.yaml
# Run as an ordinary user. The data folder on the host must be writable by user 10001.
RUN useradd --system --uid 10001 --no-create-home frame && mkdir -p /data && chown frame /data
USER 10001
VOLUME /data
EXPOSE 8000
WORKDIR /srv/backend
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
