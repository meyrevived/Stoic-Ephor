#!/usr/bin/env bash
# stoic-ephor — installer shim
#
# Validates Node.js >= 18 and delegates all arguments to bin/install.js
# for cross-platform consistency.
#
# Usage:
#   bash install.sh [--dry-run] [--uninstall | -u] [--help | -h]
#
# Prerequisites:
#   - Node.js >= 18
#   - Must be run from a local clone containing bin/install.js
#
# Environment variables:
#   - CLAUDE_CONFIG_DIR  Forwarded to bin/install.js (default: ~/.claude)
#
# Exit codes:
#   - 1 if node is missing, older than v18, or bin/install.js is not found
#   - Otherwise exits with the status code of bin/install.js (via exec)

set -euo pipefail

if ! command -v node >/dev/null 2>&1; then
  echo "stoic-ephor: Node.js (>=18) required." >&2
  echo "  Install: https://nodejs.org" >&2
  exit 1
fi

NODE_MAJOR=$(node -p "process.versions.node.split('.')[0]")
if [ "$NODE_MAJOR" -lt 18 ]; then
  echo "stoic-ephor: Node $NODE_MAJOR too old. Need Node >=18." >&2
  exit 1
fi

here="$(cd "$(dirname "${BASH_SOURCE[0]:-}")" 2>/dev/null && pwd)" || here=""
if [ -n "$here" ] && [ -f "$here/bin/install.js" ]; then
  exec node "$here/bin/install.js" "$@"
fi

echo "stoic-ephor: bin/install.js not found. Clone the repo first." >&2
exit 1
