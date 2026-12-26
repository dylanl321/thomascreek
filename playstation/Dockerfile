# The PlayStation helper (see worker.py and README.md). GPL-3.0, unlike the rest of the repository.
FROM python:3.12-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.12-slim
COPY --from=build /install /usr/local
WORKDIR /app
COPY worker.py LICENSE ./
ENV PYTHONUNBUFFERED=1 HOME=/tmp
USER nobody
HEALTHCHECK --interval=60s --timeout=5s --start-period=15s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:10311/health', timeout=4)"
CMD ["python", "-W", "ignore", "worker.py"]
