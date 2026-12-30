#!/usr/bin/env bash
# Run before the image entrypoint drops SYS_ADMIN.  Use the container's
# writable layer for large builds, so scratch space does not consume VM RAM.
set -euo pipefail
# Verify the backend attached this command to the exact network we
# filtered.  Do this before touching the persistent home or store.
case ${BOTILLE_NETWORK:-} in
  offline|internet|restricted)
    if [[ $BOTILLE_NETWORK == offline ]]; then
      interfaces=(/sys/class/net/*)
      [[ ${interfaces[*]} == /sys/class/net/lo ]] || {
        echo "botille: offline session has an external interface" >&2
        exit 1
      }
    elif [[ $(readlink /proc/self/ns/net) != "${BOTILLE_NETNS:?}" ]]; then
      echo "botille: Podman did not join the filtered network" >&2
      exit 1
    fi
    # Neither NET_ADMIN nor NET_RAW may be available to the workload.
    mask=$(awk '$1 == "CapBnd:" {print $2}' /proc/self/status)
    if ! [[ $mask =~ ^[[:xdigit:]]+$ ]] || (( (16#$mask & 0x3000) != 0 )); then
      echo "botille: cannot verify that network capabilities were dropped" >&2
      exit 1
    fi
    unset HTTP_PROXY HTTPS_PROXY FTP_PROXY ALL_PROXY NO_PROXY
    unset http_proxy https_proxy ftp_proxy all_proxy no_proxy
    ;;
esac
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
