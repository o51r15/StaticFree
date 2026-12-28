FROM python:3.15-slim

# STATICFREE_DOCKER makes the app listen on every interface and keep its data in /config.
# The SF_* settings are deliberately not set here: a value baked into the image would
# override the same setting given under its older PL_/PM_ name.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    STATICFREE_DOCKER=1 \
    PUID=1000 \
    PGID=1000 \
    TZ=Etc/UTC

WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY staticfree ./staticfree
RUN pip install . \
 && groupadd -g 1000 app && useradd -u 1000 -g app -d /config -s /usr/sbin/nologin app \
 && mkdir -p /config /playlists

# Starts as root only to give /config to PUID:PGID, then drops to that user.
COPY docker-entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

VOLUME ["/config"]
EXPOSE 8711

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,os;urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"SF_PORT\") or os.environ.get(\"PL_PORT\") or os.environ.get(\"PM_PORT\") or \"8711\"}/health',timeout=4)" || exit 1

# One process (waitress, eight threads). The scheduler that runs the background jobs
# lives in that process, so a second one would run every job twice.
ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "staticfree"]
