#!/bin/bash
# stoic-ephor — statusline badge script for Claude Code.
# Reads the active tier from the state flag file and prints an ANSI-colored
# badge matching OMP's format ("[EPHOR]" or "[EPHOR:<TIER>]") without a
# trailing newline.
#
# Usage in ~/.claude/settings.json:
#   "statusLine": { "type": "command", "command": "bash /path/to/ephor-statusline.sh" }
#
# Env vars:
#   CLAUDE_CONFIG_DIR  Directory containing .ephor-state (default: "$HOME/.claude").
#
# Exit behavior:
#   Always exits 0. Produces no output if .ephor-state is missing, a symlink,
#   unreadable, set to "off", or does not match an active tier.

FLAG="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/.ephor-state"

# Refuse symlinks
[ -L "$FLAG" ] && exit 0
[ ! -f "$FLAG" ] && exit 0

# Hard-cap read, strip non-alpha
TIER=$(head -c 64 "$FLAG" 2>/dev/null | tr -d '\n\r' | tr '[:upper:]' '[:lower:]')
TIER=$(printf '%s' "$TIER" | tr -cd 'a-z')

# Whitelist active tiers only (off/empty/unknown exit silently)
case "$TIER" in
  counsel|ephor|spartan|leonidas) ;;
  *) exit 0 ;;
esac

if [ "$TIER" = "ephor" ]; then
  LABEL="EPHOR"
else
  LABEL="EPHOR:$(printf '%s' "$TIER" | tr '[:lower:]' '[:upper:]')"
fi
printf '\033[38;5;245m[%s]\033[0m' "$LABEL"
