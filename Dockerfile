# Ubuntu 22.04, not 20.04: Playwright dropped 20.04 support in 1.49 and its
# Chromium builds now need a newer glibc than 20.04 ships.
FROM ubuntu:22.04

# UV_PYTHON_INSTALL_DIR: jammy ships Python 3.10 and pyproject wants >=3.11, so
# uv fetches its own interpreter. Keep it out of /root, which the app user
# cannot traverse — .venv/bin/python3 is only a symlink to it.
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    DISPLAY=:99 \
    UV_PYTHON_INSTALL_DIR=/opt/uv/python

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl \
        xvfb xauth x11vnc fluxbox \
        novnc websockify \
        supervisor \
        fonts-liberation fonts-noto-cjk fonts-noto-color-emoji \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY simple_rpc ./simple_rpc

# --with-deps pulls the OS libraries Chromium needs; it has a package list for
# jammy, which is the other half of why this image is not 20.04.
RUN uv sync --frozen --no-dev \
    && uv run --frozen --no-dev patchright install --with-deps chromium \
    && chmod -R a+rX /ms-playwright /opt/uv

# Chromium refuses to start as root without --no-sandbox, and the code passes
# no launch args. Running unprivileged keeps the sandbox on.
RUN useradd -m -u 1000 app && chown -R app:app /app

COPY deploy/supervisord.conf /etc/supervisord.conf

EXPOSE 8765
# -n as well as nodaemon=true: daemonising here would end the container.
CMD ["/usr/bin/supervisord", "-n", "-c", "/etc/supervisord.conf"]
