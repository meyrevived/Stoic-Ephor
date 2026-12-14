#!/bin/bash
# stoic-ephor baseline suite
#
# Thin wrapper over run.sh. Runs every enabled model in benchmarks/models.json.
# Kept for parity with the previous entry point; all logic lives in run.sh.
#
# Requirements: same as run.sh (ENMAAS_API_KEY, curl, jq, node)
#
# Usage: bash benchmarks/run-all.sh [--cycles N] [--date YYYYMMDD]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
exec bash "$SCRIPT_DIR/run.sh" "$@"
