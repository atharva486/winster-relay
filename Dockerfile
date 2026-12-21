FROM node:22-bookworm-slim AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/index.html frontend/tsconfig.json ./
COPY frontend/src ./src
RUN npm run build

FROM python:3.12-slim-bookworm AS server
COPY --from=ghcr.io/astral-sh/uv:0.12.3 /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY dellivery ./dellivery
COPY migrations ./migrations
COPY --from=frontend /build/dist ./frontend/dist
RUN groupadd --system relay && useradd --system --gid relay relay
USER relay
EXPOSE 8765
CMD ["uvicorn", "dellivery.demo:build_demo", "--factory", "--host", "0.0.0.0", "--port", "8765", "--no-access-log"]
