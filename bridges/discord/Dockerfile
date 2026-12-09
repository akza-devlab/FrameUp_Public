# Build from the repository root:  docker build -f bridges/discord/Dockerfile -t frame-discord .
FROM python:3.13-slim
WORKDIR /srv
COPY bridges/discord/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bridges/discord/bot.py .
ENV PYTHONUNBUFFERED=1
RUN useradd --system --uid 10001 --no-create-home frame
USER 10001
CMD ["python", "bot.py"]
