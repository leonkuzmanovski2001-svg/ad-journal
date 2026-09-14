# syntax=docker/dockerfile:1

# ══════════════════════════════════════════════════════════════════════
#  One image. One origin.
#
#  The frontend is built here and served by the API, so the browser
#  talks to exactly one origin. A second container serving the bundle
#  would make every API call cross-site, and a SameSite cookie is
#  dropped on a cross-site request -- which shows up as "randomly
#  signed out" rather than as the architectural decision it is.
#
#  Base images are pinned by digest. The tag beside each is a human
#  hint; Docker resolves the digest. See docker/images.lock.
# ══════════════════════════════════════════════════════════════════════

# ── stage 1: the frontend bundle ──────────────────────────────────────
FROM node:22-alpine@sha256:c610fcdfb1d5b4740dd70c284ed3cb16bb857e0f7166196e36a5501df7a3aa32 AS web

WORKDIR /build

# Dependencies first, so a source edit does not re-resolve the tree.
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY frontend/ ./
RUN npm run build


# ── stage 2: python dependencies ──────────────────────────────────────
FROM python:3.12-slim-bookworm@sha256:782412e85d0f0984994c290652577d4018aff08145c85b262bb63dc0c7522254 AS deps

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build
COPY pyproject.toml requirements.lock ./
COPY backend/ ./backend/

# Dependencies from the lock, with hashes; then the application itself
# with its resolution already satisfied.
#
# `--require-hashes` makes this a check on the files that arrive, not
# only on the versions asked for. The direct dependencies were pinned in
# pyproject and the transitive ones were not, so a build resolved
# whatever was newest on the day it ran -- including starlette, which
# carried an authentication-bypass advisory this year.
#
# `--no-build-isolation` because the alternative is pip creating a
# throwaway environment and fetching a build backend into it live --
# unpinned, unhashed, whatever is newest on the day -- inside a build
# that requires a hash for everything else. The backend is in the lock.
#
# Regenerate with `python tools/lock.py`.
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir --require-hashes -r requirements.lock \
 && /opt/venv/bin/pip install --no-cache-dir --no-deps --no-build-isolation .


# ── stage 3: the runtime ──────────────────────────────────────────────
FROM python:3.12-slim-bookworm@sha256:782412e85d0f0984994c290652577d4018aff08145c85b262bb63dc0c7522254 AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH" \
    STATIC_ROOT=/app/frontend/dist

# Unprivileged. The application writes nothing outside its database,
# and on SQLite that is a single directory it is given explicitly.
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin appuser

WORKDIR /app

COPY --from=deps /opt/venv /opt/venv
COPY --chown=appuser:appuser backend/ /app/backend/
COPY --chown=appuser:appuser alembic.ini /app/alembic.ini
COPY --from=web --chown=appuser:appuser /build/dist /app/frontend/dist

# The data directory exists and is writable so a SQLite deployment does
# not need the container to run as root to create it.
RUN mkdir -p /app/data && chown appuser:appuser /app/data

USER appuser

EXPOSE 8000

# No shell form: the process must be PID 1 so a stop signal reaches
# uvicorn rather than a shell that ignores it.
CMD ["uvicorn", "ad_journal.main:create_app", "--factory", \
     "--app-dir", "backend", "--host", "0.0.0.0", "--port", "8000"]
