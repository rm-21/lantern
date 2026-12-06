# The Lantern service (DESIGN.md §8, §10.5, §15). dotfiles builds it from this repo at a pinned commit
# and runs it read-only, as container-root under rootless Docker, with /data and the secrets folder mounted.

# Both images are pinned by digest (DESIGN.md §10.6); the tags say which release each is.
FROM ghcr.io/astral-sh/uv:0.13.8@sha256:5cc1805e2426484abca4ad46ea783bab281fdb225fd82d8ce6d66a81254bac85 AS uv

FROM python:3.14-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604

RUN apt-get update \
    && apt-get install --yes --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/app/.venv/bin:$PATH

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    uv sync --locked --no-dev --extra serve --no-editable

EXPOSE 8080
# 0.0.0.0 inside the container's own network, which only Caddy shares; no host port is published.
CMD ["lantern", "serve", "--host", "0.0.0.0"]
