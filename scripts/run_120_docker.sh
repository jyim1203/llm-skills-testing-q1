#!/usr/bin/env bash
# Run the unified 120-attempt replication inside the pinned runner image.
#
#   PRO_DIR=~/src/SWE-bench_Pro-os scripts/run_120_docker.sh --dry-run
#   PRO_DIR=~/src/SWE-bench_Pro-os scripts/run_120_docker.sh --limit 1
#   PRO_DIR=~/src/SWE-bench_Pro-os scripts/run_120_docker.sh --workers 2
#
# Every argument is forwarded to scripts/replicate_120.py. Run from WSL or Linux
# where /var/run/docker.sock reaches your Docker daemon.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
raw_pro="${PRO_DIR:?set PRO_DIR to your SWE-bench_Pro-os checkout}"
image="${REPLICATION_IMAGE:-ghcr.io/jyim1203/llm-skills-testing-q1/replication:0.25.0}"
sock="${DOCKER_SOCK:-/var/run/docker.sock}"

if [[ ! -d "$raw_pro" ]]; then
  echo "run_120_docker: PRO_DIR=$raw_pro is not a directory" >&2
  exit 2
fi
pro="$(cd "$raw_pro" && pwd)"

if [[ ! -S "$sock" ]]; then
  echo "run_120_docker: $sock is not a socket; start Docker or set DOCKER_SOCK" >&2
  exit 2
fi

args=(
  run --rm -i
  --user root
  --entrypoint python3
  -v "${sock}:/var/run/docker.sock"
  -v "${repo}:${repo}"
  -v "${pro}:${pro}"
  -w "${repo}"
  -e "REPLICATION_REPO=${repo}"
  -e "PRO_DIR=${pro}"
)
if [[ -f "${repo}/.env" ]]; then
  args+=(--env-file "${repo}/.env")
fi

exec docker "${args[@]}" "$image" scripts/replicate_120.py "$@"
