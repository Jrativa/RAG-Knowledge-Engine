# One image serves the API, migrations, and Celery workers; the command
# chooses the role. Build with UV_SYNC_GROUP=--group=embeddings for the
# "-models" variant, which adds CPU PyTorch for the pinned local models.
# Without it, the image is several times smaller and relies on remote
# embedding, generation, and rewrite providers.

FROM ghcr.io/astral-sh/uv:0.11.16@sha256:440fd6477af86a2f1b38080c539f1672cd22acb1b1a47e321dba5158ab08864d AS uv

FROM python:3.12.13-slim-bookworm@sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2 AS python

FROM python AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
# Mirrors the monorepo layout so the dev-only path source in pyproject.toml
# (../../clients/python) still resolves; that group is never installed.
WORKDIR /opt/knowledge-engine/apps/backend
ARG UV_SYNC_GROUP=
COPY pyproject.toml uv.lock ./
# --frozen installs exactly the lockfile. CI checks that it is current with
# --locked, which needs the client sources outside this build context.
RUN uv sync --frozen --no-dev --no-install-project $UV_SYNC_GROUP
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable $UV_SYNC_GROUP

FROM python AS backend
# Bytecode was compiled at build time, so containers can run with a
# read-only root filesystem.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/knowledge-engine/apps/backend/.venv/bin:$PATH"
WORKDIR /opt/knowledge-engine/apps/backend
RUN groupadd --system --gid 10001 knowledge-engine \
    && useradd --system --uid 10001 --gid 10001 --create-home knowledge-engine \
    && install -d -o knowledge-engine -g knowledge-engine /home/knowledge-engine/.cache/huggingface
ENV HF_HOME=/home/knowledge-engine/.cache/huggingface
COPY --from=build /opt/knowledge-engine/apps/backend/.venv ./.venv
COPY alembic.ini ./
COPY migrations ./migrations
USER 10001

ARG VERSION=0.0.0-dev
ARG REVISION=unknown
LABEL org.opencontainers.image.title="Knowledge Engine backend" \
      org.opencontainers.image.description="API, migrations, and workers for Knowledge Engine" \
      org.opencontainers.image.version="$VERSION" \
      org.opencontainers.image.revision="$REVISION" \
      org.opencontainers.image.licenses="MIT"

EXPOSE 8000
CMD ["uvicorn", "knowledge_engine.main:create_app", "--factory", "--host", "0.0.0.0", "--no-access-log"]
