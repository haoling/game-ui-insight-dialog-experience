# 神経(nerve)のコンテナ。k8s や docker compose で動かす構成向け。
# Windows のゲームPCに同居させる場合は、Docker を使わず `uv run guide-nerve` でも動く。
FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.14 /uv /uvx /bin/

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_DEV=1

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-install-project

COPY src ./src
RUN uv sync --locked

RUN useradd --create-home --uid 10001 guide && mkdir -p /data && chown guide /data
USER guide

ENV GUIDE_HOST=0.0.0.0 \
    GUIDE_PORT=8765 \
    GUIDE_RECORD_DIR=/data/recordings \
    GUIDE_DB=/data/guide.db \
    PATH="/app/.venv/bin:$PATH"
VOLUME ["/data"]
EXPOSE 8765 8766

CMD ["guide-nerve"]
