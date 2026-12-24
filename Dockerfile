FROM python:3.13-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Voice input model (about 41 MB download, 68 MB unpacked). It is not in git, so
# fetch it at build time. The script has a timeout and retries a slow download.
COPY scripts/fetch_model.py ./fetch_model.py
RUN python fetch_model.py /app/models && rm fetch_model.py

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
