#!/usr/bin/env bash
# Run before the image entrypoint drops SYS_ADMIN.  Use the container's
# writable layer for large builds, so scratch space does not consume VM RAM.
set -euo pipefail
scratch=$(mktemp -d /tmp/botille.XXXXXXXX)
for name in .cache tmp .codex/tmp; do
  target="$HOME/$name"
  # Respect explicit mounts without following a symlink into another tree.
  if [[ $(realpath -m "$target") != "$target" ]]; then
    echo "botille: cannot isolate a symlinked temporary directory: $target" >&2
    exit 1
  fi
  mkdir -p "$target"
  if ! mountpoint -q "$target"; then
    mkdir -p "$scratch/$name"
    mount --bind "$scratch/$name" "$target"
  fi
done
export TMPDIR=${TMPDIR:-/tmp}
export TMP=${TMP:-$TMPDIR} TEMP=${TEMP:-$TMPDIR}
exec "$@"
