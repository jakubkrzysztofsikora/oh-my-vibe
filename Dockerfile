# syntax=docker/dockerfile:1
FROM rust:1.97.1-bookworm AS build

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl pkg-config libssl-dev \
    && rm -rf /var/lib/apt/lists/* \
    && curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/root/.local/bin sh -s -- 0.11.17
ENV PATH="/root/.local/bin:/root/.cargo/bin:${PATH}" \
    VIBE_SKIP_RUST_TUI=1
WORKDIR /opt/skuba-vibe
COPY . .
RUN uv python install 3.12 \
    && uv export --frozen --no-dev --no-emit-project --output-file /tmp/requirements.txt \
    && uv build --wheel --python 3.12 --out-dir /tmp/dist

FROM python:3.12-slim-bookworm AS runtime

# uv comes from the builder stage: the slim runtime image has no curl, and a
# `curl | sh` pipeline would mask that failure behind the shell's exit status.
COPY --from=build /root/.local/bin/uv /usr/local/bin/uv
ENV PATH="/opt/skuba-vibe/.venv/bin:/usr/local/bin:${PATH}" \
    VIBE_SKIP_RUST_TUI=1
WORKDIR /opt/skuba-vibe
COPY --from=build /tmp/requirements.txt /tmp/requirements.txt
COPY --from=build /tmp/dist /tmp/dist
RUN uv venv --python 3.12 .venv \
    && uv pip install --python .venv/bin/python --no-cache -r /tmp/requirements.txt /tmp/dist/*.whl \
    && rm -rf /tmp/dist /tmp/requirements.txt
COPY .vibe/config.container.toml .vibe/config.container.toml
COPY LICENSE NOTICE ./
CMD ["vibe-app-server"]
