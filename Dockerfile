FROM python:3.13-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Voice input model (68 MB). It is not in git, so fetch it at build time.
RUN python -c "import os, urllib.request, zipfile; \
    urllib.request.urlretrieve('https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip', '/tmp/vosk.zip'); \
    zipfile.ZipFile('/tmp/vosk.zip').extractall('/app/models'); \
    os.remove('/tmp/vosk.zip')"

COPY app ./app
COPY scripts ./scripts
COPY tests ./tests
COPY public ./public
COPY data ./data

ENV PORT=8787
ENV HOST=0.0.0.0
ENV DATA_DIR=/app/data
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8787\")}/healthz', timeout=3)"

CMD ["python", "-m", "app.server"]
