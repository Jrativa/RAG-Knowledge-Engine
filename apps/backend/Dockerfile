FROM ghcr.io/astral-sh/uv:0.11.16 AS uv

FROM python:3.12.13-slim-bookworm
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
COPY alembic.ini ./
COPY migrations ./migrations
RUN uv sync --locked --no-dev --no-editable

RUN useradd --system --user-group --no-create-home knowledge-engine
USER knowledge-engine
EXPOSE 8000
CMD ["uvicorn", "knowledge_engine.main:create_app", "--factory", "--host", "0.0.0.0", "--no-access-log"]
