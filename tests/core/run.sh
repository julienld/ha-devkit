# Run from the repository root in a Git checkout with the 0.1.0 commit.
set -eu
export LAB_USER="$(id -u):$(id -g)"
export COMPOSE_PROJECT_NAME="devkit-$$"
export COMPOSE_FILE=tests/core/compose.yaml
# Reuse the exact private package from v0.1.0, without importing a second CLI.
git archive --format=zip --prefix=ha_devkit/ -o dist/previous.zip \
  74050597e75f6455fe967eb8f9a75c0e8b943ad0:src/ha_reloadkit
trap 'docker compose down --volumes' EXIT
docker compose run --rm -T core
