#!/usr/bin/env bash
# Bring the server to the newest main: pull, build (the tests run inside), swap the container.
# Run by the Jenkins job as tamuc; safe to run by hand. If the build or the tests fail, the
# running portal is left alone.
#
# Roll back:  TAG=<commit> docker compose up -d --no-build     (docker images qa-portal lists the tags)

main() {
  set -euo pipefail
  cd "$(dirname "$0")/.."

  git fetch --quiet origin main
  git reset --hard --quiet origin/main  # this copy is never edited by hand
  export TAG
  TAG=$(git rev-parse --short HEAD)

  running=$(docker compose ps --format '{{.Image}}' portal 2>/dev/null || true)
  if [ "$running" = "qa-portal:$TAG" ]; then
    echo "Already running $TAG"
    return
  fi

  mkdir -p data
  echo "Building $TAG"
  docker compose build
  docker compose up -d
  echo "Running $TAG"

  # keep the newest 3 images for a rollback
  docker images qa-portal --format '{{.Tag}}' | grep -v '^latest$' | tail -n +4 | xargs -r -I{} docker rmi qa-portal:{}
}

# all in one function, so bash has read the whole file before git replaces it
main "$@"
