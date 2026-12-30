#!/usr/bin/env bash
# Run before the image entrypoint drops SYS_ADMIN.  Use the container's
# writable layer for large builds, so scratch space does not consume VM RAM.
set -euo pipefail
# Check the effective quotas before mounting scratch directories or running
# project code.  Some rootless backends can ignore requested limits.
if [[ -n ${BOTILLE_MEMORY_MIB:-} ]]; then
  if ! read -r memory < /sys/fs/cgroup/memory.max ||
     ! read -r quota period < /sys/fs/cgroup/cpu.max ||
     [[ "$memory" != "$((BOTILLE_MEMORY_MIB * 1024 * 1024))" ||
        "$quota" != "$((BOTILLE_CPUS * period))" ]]; then
    echo "botille: Podman did not apply the requested memory and CPU limits" >&2
    exit 1
  fi
  # Avoid multiplying parallel derivations by parallel jobs within each one.
  # An explicit NIX_CONFIG from a wrapper takes precedence over these hints.
  export NIX_CONFIG="max-jobs = 1
cores = $BOTILLE_CPUS
${NIX_CONFIG:-}"
fi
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
