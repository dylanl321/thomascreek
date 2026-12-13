# TCTV provisioning server (see provision.py and README.md).
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY provision.py panel.py ./
RUN useradd --uid 10001 --create-home app && mkdir -p /data && chown app /data
USER app
ENV PYTHONUNBUFFERED=1 STATE_DIR=/data PORT=8080 TRUST_PROXY=1
EXPOSE 8080
VOLUME /data
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4); sys.exit(0)"
CMD ["python", "provision.py"]
