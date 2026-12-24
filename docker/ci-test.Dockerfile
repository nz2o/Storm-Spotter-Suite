# Image the CI `test` job runs in: the uv/Python image plus GDAL, which GeoDjango needs.
# Built and pushed by the `ci-image` job (.gitlab-ci.yml) only when this file changes, so
# test jobs don't spend minutes apt-installing GDAL on every run.
FROM ghcr.io/astral-sh/uv:0.14-python3.15-trixie-slim
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends gdal-bin \
 && apt-get clean \
 && rm -rf /var/lib/apt/lists/*
