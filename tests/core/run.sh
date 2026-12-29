# Run from the repository root on a Linux worker.
set -eu
export LAB_USER="$(id -u):$(id -g)"
export COMPOSE_PROJECT_NAME="reloadkit-$$"
export COMPOSE_FILE=tests/core/compose.yaml
trap 'docker compose down --volumes' EXIT
docker compose run --rm -T core
