#!/usr/bin/env bash
# The image has activated a fresh home in /tmp and released SYS_ADMIN.
set -euo pipefail
export BOTILLE_WORKDIR=$1
if [[ $2 == read-only ]]; then
  # Check the actual mount, including any nested mounts, before starting
  # the command.  The generated workspace path contains no whitespace.
  awk -v dir="$BOTILLE_WORKDIR" '
    $5 == dir { found = 1 }
    ($5 == dir || index($5, dir "/") == 1) && $6 !~ /^ro(,|$)/ { writable = 1 }
    END { exit (!found || writable) }
  ' /proc/self/mountinfo || {
    echo "botille: could not verify a read-only workspace" >&2
    exit 1
  }
fi
shift 2
settings="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/settings.json"
if [[ -f $settings ]]; then
  jq 'del(.projects, .permissions.allow)' "$settings" > "$settings.tmp"
  mv "$settings.tmp" "$settings"
fi
export GIT_CONFIG_COUNT=2 GIT_OPTIONAL_LOCKS=0
export GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/dev/null
export GIT_CONFIG_KEY_1=core.fsmonitor GIT_CONFIG_VALUE_1=false
cd -- "$BOTILLE_WORKDIR"
exec "$@"
