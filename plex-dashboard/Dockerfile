FROM python:3.13-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY dashboard dashboard

ENV PYTHONUNBUFFERED=1
USER nobody
EXPOSE 8484
# Python running as a container's first process ignores Docker's usual stop signal, but not Ctrl-C.
STOPSIGNAL SIGINT
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8484/healthz', timeout=4)"]
CMD ["python", "-m", "dashboard"]
