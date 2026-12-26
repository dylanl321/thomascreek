# Thomas Creek Hub
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends wireguard-tools iproute2 iptables tini ffmpeg adb \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# The libraries in a layer of their own: they are kept from build to build, so an update that only changes the hub's
# code is a short stop. On the NAS the old hub is down while the new one builds (2.5 minutes on Dec 24 2026).
COPY pyproject.toml hub/startbundle.py ./
RUN python -c "import tomllib;print(*tomllib.load(open('pyproject.toml','rb'))['project']['dependencies'],sep='\n')" > /tmp/deps.txt \
 && pip install --no-cache-dir -r /tmp/deps.txt "setuptools>=69" wheel \
 && (python startbundle.py libs /app/start || echo "no start bundle of the libraries: the hub starts slower")
# The libraries' code also goes into one file, in this kept layer: opening thousands of small files on the NAS's hard
# disks took the hub 4.5 minutes at each start (hub/startbundle.py).
COPY hub ./hub
# yt-dlp goes on being the newest at every update: YouTube breaks old ones.
RUN pip install --no-cache-dir --no-deps --no-build-isolation . \
 && pip install --no-cache-dir --upgrade "yt-dlp[default,deno]" \
 && (python startbundle.py hub /app/start || echo "no start bundle of the hub: the hub starts slower")

ENV HUB_DATA_DIR=/data \
    HUB_START_BUNDLES=/app/start \
    HUB_MASTER_KEY_FILE=/run/secrets/hub_master_key \
    PYTHONUNBUFFERED=1

VOLUME ["/data"]
EXPOSE 8443/tcp 51820/udp

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import ssl,urllib.request;c=ssl._create_unverified_context();urllib.request.urlopen('https://127.0.0.1:8443/v1/ping',context=c,timeout=4)" || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "/app/hub/entrypoint.sh"]
