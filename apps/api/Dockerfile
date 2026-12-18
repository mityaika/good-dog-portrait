# Disposable Celery worker recovery tests only.
FROM python:3.12-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy
WORKDIR /srv/app
RUN pip install --no-cache-dir uv==0.11.8
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --extra dev --no-install-project
COPY app ./app
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --extra dev
ENV PATH="/srv/app/.venv/bin:$PATH"
RUN install -d -m 700 -o 10001 -g 10001 /srv/recovery-storage
USER 10001:10001
