# Multi-stage build: builder resolves Python deps and downloads patchright's Chromium,
# keeping those heavy layers separate from the lean runtime image.
FROM python:3.11-slim AS builder

WORKDIR /build

# Build-time tools: gcc for compiled extensions (lxml), git for VCS pip sources.
# Chromium runtime libs are NOT needed here — they belong in the final stage.
# Debian-Pakete bewusst ohne Versions-Pin: das Basis-Image wird über Dependabot aktualisiert.
# hadolint ignore=DL3008
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    git \
    && rm -rf /var/lib/apt/lists/*

# Install patchright's Chromium to a fixed path so it can be COPY'd to the final stage.
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
# pip --user installiert nach /opt/python statt /root/.local – so kann der
# Container auch ohne root laufen (PUID/PGID) und aniworld selbst aktualisieren.
ENV PYTHONUSERBASE=/opt/python

COPY requirements.txt .
# Cache-Buster: layer is rebuilt automatically when requirements.txt changes.
ARG REQUIREMENTS_HASH

# Install Python packages and patchright's patched Chromium (the only browser needed).
RUN pip install --no-cache-dir --user -r requirements.txt \
    && python -m patchright install chromium

RUN chmod -R 755 /ms-playwright

# AniLoader-Version automatisch aus den Git-Tags bestimmen (git describe), z. B.
# "v1.0.2" oder "v1.0.2-3-g057ec49" (3 Commits nach v1.0.2). Steht hier NACH dem
# pip-Layer, damit ein neuer Commit nicht den Abhängigkeits-Cache ungültig macht.
# `.gi[t]` ist ein Wildcard-Trick: fehlt .git im Build-Kontext (z. B. ZIP-Download),
# schlägt COPY nicht fehl – dann gilt der Build-Arg oder "unbekannt".
# Manuell überschreibbar: docker build --build-arg ANILOADER_VERSION=v1.2.3 .
ARG ANILOADER_VERSION=""
COPY requirements.txt .gi[t] /tmp/gitdir/
RUN if [ -n "$ANILOADER_VERSION" ]; then \
        echo "$ANILOADER_VERSION" > /build/VERSION; \
    else \
        git --git-dir=/tmp/gitdir describe --tags --always > /build/VERSION 2>/dev/null \
        || echo "unbekannt" > /build/VERSION; \
    fi \
    && echo "AniLoader-Version: $(cat /build/VERSION)" \
    && rm -rf /tmp/gitdir

# ---------------------------------------------------------------------------
# Final image
# ---------------------------------------------------------------------------
FROM python:3.11-slim

LABEL maintainer="WimWamWom"
LABEL description="AniLoader – Anime & Serien Download-Manager"
LABEL org.opencontainers.image.title="AniLoader"
LABEL org.opencontainers.image.description="Anime & Serien Download-Manager mit Web-Interface"
LABEL org.opencontainers.image.url="https://github.com/WimWamWom/AniLoader"
LABEL org.opencontainers.image.source="https://github.com/WimWamWom/AniLoader"
LABEL org.opencontainers.image.vendor="WimWamWom"
LABEL net.unraid.docker.icon="https://raw.githubusercontent.com/WimWamWom/AniLoader/main/web/static/AniLoader.png"

WORKDIR /app

# ffmpeg:  required by aniworld CLI for media muxing.
# curl:    used by the Docker health check.
# xvfb:   virtual framebuffer so patchright/Chromium can run with headless=False
#          (needed for CAPTCHA solving — Chromium requires a display even in Docker).
# x11-utils: provides xdpyinfo, used in entrypoint.sh to wait until Xvfb is ready.
# hadolint ignore=DL3008
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    xvfb \
    x11-utils \
    && rm -rf /var/lib/apt/lists/*

# Python packages installed in the builder stage.
COPY --from=builder /opt/python /opt/python
ENV PYTHONUSERBASE=/opt/python
ENV PATH=/opt/python/bin:$PATH

# patchright's patched Chromium binary from the builder stage.
COPY --from=builder /ms-playwright /ms-playwright
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# Install Chromium's OS-level runtime dependencies (libnss3, libgbm1, etc.).
# Using patchright's own installer ensures the correct package names are used
# for whatever Debian/Ubuntu version this image is based on.
RUN patchright install-deps chromium

# Application code.
COPY main.py .
COPY app/ ./app/
COPY web/ ./web/
# Wartungs-Skripte (z. B. Skripte/find_duplicate_episodes.py) – Aufruf per docker exec
COPY Skripte/ ./Skripte/
COPY entrypoint.sh .
# Beim Build erkannte AniLoader-Version (siehe Builder-Stage)
COPY --from=builder /build/VERSION ./VERSION
# Directories for persistent data.
RUN chmod +x entrypoint.sh \
    && mkdir -p /app/data /app/Downloads /app/Anime /app/Serien /app/Anime-Filme /app/Serien-Filme

EXPOSE 5050

VOLUME ["/app/data", "/app/Downloads", "/app/Anime", "/app/Serien", "/app/Anime-Filme", "/app/Serien-Filme"]

ENV PYTHONUNBUFFERED=1

# Benutzer, unter dem AniLoader läuft (siehe entrypoint.sh).
# Leer = root wie bisher. Empfohlen: PUID/PGID des Besitzers der Mediathek,
# z.B. 1000/1000 (Linux) oder 99/100 (Unraid). UMASK steuert die Rechte neuer Dateien.
ENV ANILOADER_IN_DOCKER=1
ENV PUID="" \
    PGID="" \
    UMASK=022

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:5050/health || exit 1

# Kein USER-Wechsel hier: entrypoint.sh startet als root (chown/Xvfb) und wechselt
# bei gesetzter PUID/PGID auf diesen Benutzer. Ohne PUID bleibt es bewusst root.
# checkov:skip=CKV_DOCKER_3: Benutzerwechsel erfolgt in entrypoint.sh (PUID/PGID)
# nosemgrep
ENTRYPOINT ["./entrypoint.sh"]
# nosemgrep
CMD ["python", "main.py"]
