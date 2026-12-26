#!/bin/bash
# Run the app from the working tree for hands-on iteration, without touching a real deployment.
#
# Defaults are deliberately paranoid: a throwaway config directory, safe mode on, and a port that is
# NOT the one a deployed container uses. Override with the env vars below when you mean to.
#
# Usage:  bash scripts/devrun.sh
# SHORTLIST_SKIP_DOCKER_CHECK=1 starts without asking docker which directories containers mount.
set -euo pipefail

readonly PORT="${PORT:-5960}"
readonly CONFIG="${SHORTLIST_CONFIG:-/tmp/shortlist-dev}"
readonly DRY_RUN="${SHORTLIST_DRY_RUN:-1}"
readonly PYTHON="${PYTHON:-.venv/bin/python}"

cd "$(dirname "${BASH_SOURCE[0]}")/.."

if [[ ! -x "${PYTHON}" ]]; then
  echo "error: no interpreter at ${PYTHON} — create one, or set PYTHON=..." >&2
  exit 1
fi

# The app starts APScheduler and runs Alembic to head on boot. Against a config directory that a
# deployed container is also using, that means two schedulers writing to one database (duplicated
# real writes to people's Plex accounts) and a silent migration of live data by whatever branch
# happens to be checked out. Refuse rather than warn.
refuse_unreadable_docker() {
  echo "error: docker could not be asked which directories its containers mount." >&2
  echo "       If no container here can be using ${CONFIG}, rerun with SHORTLIST_SKIP_DOCKER_CHECK=1." >&2
  exit 1
}

# .Mounts lists every kind of mount (-v, --mount, named volumes); both sides go through realpath, so a
# symlinked path matches the directory it points at.
refuse_config_in_use() {
  local names name sources source config
  config=$(realpath -m -- "${CONFIG}")
  names=$(docker ps --format '{{.Names}}') || refuse_unreadable_docker
  for name in ${names}; do
    sources=$(docker inspect "${name}" --format '{{range .Mounts}}{{println .Source}}{{end}}') ||
      refuse_unreadable_docker
    while read -r source; do
      if [[ -n "${source}" && "$(realpath -m -- "${source}")" == "${config}" ]]; then
        echo "error: container '${name}' is running and already mounts ${CONFIG} as its config." >&2
        echo "       Two processes on one database is not safe. Either point SHORTLIST_CONFIG" >&2
        echo "       somewhere else, or stop that container first: docker stop ${name}" >&2
        exit 1
      fi
    done <<<"${sources}"
  done
}

if [[ "${SHORTLIST_SKIP_DOCKER_CHECK:-0}" != "1" ]] && command -v docker >/dev/null 2>&1; then
  refuse_config_in_use
fi

mkdir -p "${CONFIG}"

# Fetched by scripts/fetch_model.py. Without it the app runs, with no search by meaning.
if [[ -d .model ]]; then
  export SHORTLIST_MODEL_DIR=.model
fi

echo "== config:  ${CONFIG}"
echo "== port:    ${PORT}"
echo "== dry-run: ${DRY_RUN}  (1 = nothing reaches Plex/plex.tv)"

SHORTLIST_CONFIG="${CONFIG}" SHORTLIST_DRY_RUN="${DRY_RUN}" \
  exec "${PYTHON}" -m uvicorn --factory shortlist.server.main:create_app --reload --port "${PORT}"
