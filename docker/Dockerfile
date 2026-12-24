# syntax=docker/dockerfile:1
ARG PYTHON_VERSION=3.15

FROM ghcr.io/astral-sh/uv:0.14 AS uv

FROM python:${PYTHON_VERSION}-slim AS base
# GeoDjango needs GDAL/GEOS/PROJ at runtime; gdal-bin pulls in all three. The colour emoji
# font draws report-type icons into Slack maps and the GR placefile icon sheet.
RUN apt-get update \
 && apt-get install -y --no-install-recommends gdal-bin fonts-noto-color-emoji \
 && apt-get clean \
 && rm -rf /var/lib/apt/lists/* \
 # The base image's own pip is never used (the app runs from /opt/venv, which has none),
 # and its vendored packages show up in image scans; drop it.
 && rm -rf /usr/local/bin/pip* /usr/local/lib/python3*/site-packages/pip \
    /usr/local/lib/python3*/site-packages/pip-*.dist-info /usr/local/lib/python3*/ensurepip/_bundled
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH
WORKDIR /app

# Dependencies first, for layer caching.
COPY pyproject.toml uv.lock ./
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    uv sync --frozen --no-dev --no-install-project --no-cache

COPY src/ /app/src/
# Policy documents users agree to at signup (synced by `manage.py sync_policies`).
COPY docs/privacy-policy.md docs/disclaimer.md docs/trademarks.md docs/code-of-conduct.md /app/docs/
COPY docker/entrypoint.sh /usr/local/bin/entrypoint
WORKDIR /app/src

# Collect static files at build time (settings need a key, but nothing real).
RUN DJANGO_SECRET_KEY=collectstatic-only python manage.py collectstatic --noinput \
 && useradd --uid 10001 --no-create-home --home-dir /app app \
 && mkdir -p /app/media \
 && chown app:app /app/media

USER app
EXPOSE 8000
ENTRYPOINT ["entrypoint"]
CMD ["web"]
