#!/usr/bin/env bash
# One-click local deploy for Colab Canvas.
# Uses the existing Dockerfile and docker-compose.yml.
# Publishes only 127.0.0.1:8000 and never overwrites existing data.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
COMPOSE_FILE="${ROOT}/docker-compose.yml"
DOCKERFILE="${ROOT}/Dockerfile"
ENV_EXAMPLE="${ROOT}/.env.example"
ENV_FILE="${ROOT}/.env"
EXPECTED_BIND="127.0.0.1:8000:8000"
PLACEHOLDER_SECRET="replace-with-at-least-32-chars-random-secret-key"
DRY_RUN=0
DATA_PRESENT=0

usage() {
  cat <<'EOF'
Usage: scripts/deploy.sh [--dry-run] [--help]

One-click local deploy using the repository Dockerfile and docker-compose.yml.

  --dry-run   Print the planned actions. Do not write files or start containers.
  --help      Show this help.

The published bind stays 127.0.0.1:8000. Existing canvas.db files, data
directories, and Compose data volumes are kept. Destructive reset flags are
rejected.
EOF
}

die() {
  echo "error: $*" >&2
  exit 1
}

note() {
  echo "$*"
}

refuse_destructive_flag() {
  die "refusing destructive flag '$1'. Existing databases and data volumes are kept."
}

parse_args() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --dry-run)
        DRY_RUN=1
        ;;
      --help|-h)
        usage
        exit 0
        ;;
      --reset-data|--wipe|--wipe-data|--fresh|--fresh-data|--force-data|--overwrite-data|--recreate-volume|--volumes)
        refuse_destructive_flag "$1"
        ;;
      --)
        shift
        break
        ;;
      -*)
        die "unknown option '$1'. Use --help."
        ;;
      *)
        die "unexpected argument '$1'. Use --help."
        ;;
    esac
    shift
  done
  if [ "$#" -gt 0 ]; then
    die "unexpected argument '$1'. Use --help."
  fi
}

require_repo_files() {
  [ -f "${COMPOSE_FILE}" ] || die "missing ${COMPOSE_FILE}"
  [ -f "${DOCKERFILE}" ] || die "missing ${DOCKERFILE}"
}

compose_ports_block() {
  awk '
    $0 ~ /^[[:space:]]*ports:[[:space:]]*$/ { in_ports=1; next }
    in_ports && $0 ~ /^[[:space:]]*-[[:space:]]*/ { print; next }
    in_ports && $0 ~ /^[[:space:]]*[A-Za-z0-9_.-]+:/ { in_ports=0 }
    in_ports && $0 ~ /^[^[:space:]#]/ { in_ports=0 }
  ' "${COMPOSE_FILE}"
}

assert_loopback_bind() {
  local ports line mapping
  ports="$(compose_ports_block)"
  [ -n "${ports}" ] || die "docker-compose.yml has no published ports mapping"

  if ! printf '%s\n' "${ports}" | grep -Fq "${EXPECTED_BIND}"; then
    die "published bind must stay ${EXPECTED_BIND}"
  fi

  while IFS= read -r line; do
    mapping="$(printf '%s\n' "${line}" | sed -e 's/^[[:space:]]*-[[:space:]]*//' -e 's/^["'\'']//' -e 's/["'\'']$//')"
    [ -n "${mapping}" ] || continue
    case "${mapping}" in
      "${EXPECTED_BIND}")
        ;;
      *)
        die "refusing unexpected host port mapping '${mapping}'; published bind must stay ${EXPECTED_BIND}"
        ;;
    esac
  done <<EOF
${ports}
EOF

  note "Compose publish bind is ${EXPECTED_BIND}."
}

path_has_canvas_db() {
  local dir="$1"
  [ -f "${dir}/canvas.db" ]
}

mark_existing_data() {
  local reason="$1"
  DATA_PRESENT=1
  note "Existing data found (${reason}). Keeping it; nothing will be overwritten."
}

inspect_local_data() {
  local data_dir="${ROOT}/data"
  local configured_dir=""

  if [ -n "${CANVAS_DATA_DIR:-}" ]; then
    configured_dir="${CANVAS_DATA_DIR}"
  elif [ -f "${ENV_FILE}" ]; then
    configured_dir="$(awk '/^CANVAS_DATA_DIR=/{print substr($0, index($0, "=") + 1); exit}' "${ENV_FILE}")"
  fi

  if [ -d "${data_dir}" ]; then
    mark_existing_data "data directory ${data_dir}"
  fi
  if path_has_canvas_db "${data_dir}"; then
    mark_existing_data "database ${data_dir}/canvas.db"
  fi
  if [ -f "${ROOT}/canvas.db" ]; then
    mark_existing_data "database ${ROOT}/canvas.db"
  fi

  if [ -n "${configured_dir}" ]; then
    case "${configured_dir}" in
      /data|./data|data)
        ;;
      *)
        if [ -d "${configured_dir}" ]; then
          mark_existing_data "data directory ${configured_dir}"
        fi
        if path_has_canvas_db "${configured_dir}"; then
          mark_existing_data "database ${configured_dir}/canvas.db"
        fi
        ;;
    esac
  fi
}

compose_project_name() {
  if [ -n "${COMPOSE_PROJECT_NAME:-}" ]; then
    printf '%s\n' "${COMPOSE_PROJECT_NAME}"
    return
  fi
  basename "${ROOT}" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9_-]//g'
}

inspect_docker_volume() {
  local project volume
  if ! command -v docker >/dev/null 2>&1; then
    if [ "${DRY_RUN}" -eq 1 ]; then
      note "Docker is not available; skipping volume inspection in dry-run."
      return
    fi
    die "docker is required for deploy"
  fi

  project="$(compose_project_name)"
  volume="${project}_colab_canvas_data"

  if docker volume inspect "${volume}" >/dev/null 2>&1; then
    mark_existing_data "Compose volume ${volume}"
  fi
  if docker volume inspect "colab_canvas_data" >/dev/null 2>&1; then
    mark_existing_data "Compose volume colab_canvas_data"
  fi
}

require_docker_compose() {
  if [ "${DRY_RUN}" -eq 1 ]; then
    return
  fi
  command -v docker >/dev/null 2>&1 || die "docker is required for deploy"
  if docker compose version >/dev/null 2>&1; then
    return
  fi
  if command -v docker-compose >/dev/null 2>&1; then
    return
  fi
  die "docker compose is required for deploy"
}

compose_up() {
  if docker compose version >/dev/null 2>&1; then
    docker compose -f "${COMPOSE_FILE}" up -d --build
    return
  fi
  docker-compose -f "${COMPOSE_FILE}" up -d --build
}

generate_secret() {
  if command -v python3 >/dev/null 2>&1; then
    python3 -c "import secrets; print(secrets.token_urlsafe(32))"
    return
  fi
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -base64 32 | tr -d '\n'
    printf '\n'
    return
  fi
  die "python3 or openssl is required to generate CANVAS_SECRET_KEY"
}

current_secret() {
  if [ -n "${CANVAS_SECRET_KEY:-}" ]; then
    printf '%s\n' "${CANVAS_SECRET_KEY}"
    return
  fi
  if [ -f "${ENV_FILE}" ]; then
    awk '/^CANVAS_SECRET_KEY=/{print substr($0, index($0, "=") + 1); exit}' "${ENV_FILE}"
  fi
}

secret_needs_generation() {
  local secret
  secret="$(current_secret || true)"
  if [ -z "${secret}" ] || [ "${secret}" = "${PLACEHOLDER_SECRET}" ]; then
    return 0
  fi
  if [ "${#secret}" -lt 32 ]; then
    return 0
  fi
  return 1
}

ensure_env_file() {
  local secret tmp

  if [ "${DRY_RUN}" -eq 1 ]; then
    if [ -f "${ENV_FILE}" ]; then
      note "Dry-run: keeping existing ${ENV_FILE}."
    else
      note "Dry-run: would create ${ENV_FILE} from .env.example with a generated CANVAS_SECRET_KEY."
    fi
    if secret_needs_generation; then
      note "Dry-run: CANVAS_SECRET_KEY is missing or still the example placeholder."
    else
      note "Dry-run: CANVAS_SECRET_KEY is already set."
    fi
    return
  fi

  if [ ! -f "${ENV_FILE}" ]; then
    [ -f "${ENV_EXAMPLE}" ] || die "missing ${ENV_EXAMPLE}"
    cp "${ENV_EXAMPLE}" "${ENV_FILE}"
    note "Created ${ENV_FILE} from .env.example."
  else
    note "Keeping existing ${ENV_FILE}."
  fi

  if secret_needs_generation; then
    secret="$(generate_secret)"
    tmp="$(mktemp "${ENV_FILE}.XXXXXX")"
    awk -v secret="${secret}" '
      BEGIN { replaced=0 }
      /^CANVAS_SECRET_KEY=/ {
        print "CANVAS_SECRET_KEY=" secret
        replaced=1
        next
      }
      { print }
      END {
        if (!replaced) print "CANVAS_SECRET_KEY=" secret
      }
    ' "${ENV_FILE}" > "${tmp}"
    mv "${tmp}" "${ENV_FILE}"
    chmod 600 "${ENV_FILE}" || true
    note "Wrote a generated CANVAS_SECRET_KEY to ${ENV_FILE}."
  else
    note "Keeping the existing CANVAS_SECRET_KEY."
  fi
}

wait_for_health() {
  local i
  i=0
  while [ "${i}" -lt 30 ]; do
    if command -v curl >/dev/null 2>&1; then
      if curl -fsS "http://127.0.0.1:8000/api/health" >/dev/null 2>&1; then
        note "Health check succeeded at http://127.0.0.1:8000/api/health"
        return
      fi
    elif command -v python3 >/dev/null 2>&1; then
      if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)" >/dev/null 2>&1; then
        note "Health check succeeded at http://127.0.0.1:8000/api/health"
        return
      fi
    else
      note "App should be available at http://127.0.0.1:8000"
      return
    fi
    i=$((i + 1))
    sleep 2
  done
  die "container started, but http://127.0.0.1:8000/api/health did not become ready"
}

main() {
  parse_args "$@"
  require_repo_files
  assert_loopback_bind
  inspect_local_data
  inspect_docker_volume
  require_docker_compose
  ensure_env_file

  if [ "${DATA_PRESENT}" -eq 0 ]; then
    note "No existing canvas.db or data directory was found."
  fi

  if [ "${DRY_RUN}" -eq 1 ]; then
    note "Dry-run: would run docker compose up -d --build from ${ROOT}."
    note "Dry-run: published bind would stay 127.0.0.1:8000."
    note "Dry-run: existing data would be kept."
    note "Dry-run complete. No files were written and no containers were started."
    return
  fi

  note "Starting Colab Canvas with the existing Dockerfile and docker-compose.yml."
  compose_up
  wait_for_health
  note "Open http://127.0.0.1:8000"
}

main "$@"
