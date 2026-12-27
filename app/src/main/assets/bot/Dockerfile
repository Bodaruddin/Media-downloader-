FROM denoland/deno:bin AS deno

FROM python:3.12-slim

# Install ffmpeg for merging HD streams and converting audio to MP3
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    ca-certificates \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

# Bundle Deno JS runtime so yt-dlp can solve YouTube JS/n-challenges
COPY --from=deno /deno /usr/local/bin/deno

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir --upgrade --pre "yt-dlp[default]"

COPY bot.py .

ENV PYTHONUNBUFFERED=1
CMD ["python", "bot.py"]
