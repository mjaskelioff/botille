#!/usr/bin/env bash
# Build the botille container image for Linux inside the podman machine VM
# and export it to a local file cache, for macOS hosts that cannot build
# Linux derivations.  Needed when the image cannot be substituted from the
# binary cache: customised mkApp images, or a plain cache miss.
#
# Run from the repository (or wrapper flake) root, with a running podman
# machine.  The final import into /nix/store must be done by a trusted
# user because the locally built paths are unsigned; the script prints the
# sudo command to finish the job.
set -euo pipefail

flake=${1:-.}
variant=${2:-full}
package=container
root=botille-last-export
if [[ "$variant" != full ]]; then
  if ! [[ "$variant" =~ ^[a-z][a-z0-9-]*$ ]]; then
    echo "botille: invalid image variant" >&2
    exit 1
  fi
  package="container-$variant"
  root="$root-$variant"
fi
budget=${BOTILLE_BUILD_CACHE_GIB:-10}
if ! [[ "$budget" =~ ^[0-9]{1,6}$ ]]; then
  echo "botille: BOTILLE_BUILD_CACHE_GIB must be a nonnegative integer" >&2
  exit 1
fi
case "$(uname -m)" in
  arm64 | aarch64) linux_system=aarch64-linux ;;
  *)
    echo "unsupported architecture: $(uname -m) (only Apple silicon is supported)" >&2
    exit 1
    ;;
esac

cache_dir=$PWD/.botille-image-cache
mkdir -p "$cache_dir"

echo "botille: instantiating image derivation" >&2
drv=$(nix eval --raw "$flake#packages.$linux_system.$package.drvPath")
out=$(nix eval --raw "$flake#packages.$linux_system.$package.outPath")

if nix path-info "$out" >/dev/null 2>&1; then
  echo "botille: $out is already in the host store — nothing to do" >&2
  exit 0
fi

echo "botille: exporting derivation closure to $cache_dir" >&2
nix copy --derivation --to "file://$cache_dir" "$drv"

# Read the same cache list used by the flake and in-container nix.conf.
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
substituters=$(nix eval --raw --file "$script_dir/../nix/caches.nix" urls)
trusted_keys=$(nix eval --raw --file "$script_dir/../nix/caches.nix" keys)

echo "botille: building $drv in a podman container (first run downloads several GB)" >&2
podman volume create botille-build >/dev/null 2>&1 || true
# The name prevents two builders from collecting each other's inputs between
# the copy, realise and export commands.
podman run --rm --name botille-image-builder --security-opt=label=disable \
  -v "$cache_dir:/cache" \
  -v botille-build:/nix \
  docker.io/nixos/nix:latest \
  bash -euc '
    nix --extra-experimental-features nix-command copy --derivation --no-check-sigs --from file:///cache "$1"
    nix-store --realise "$1" \
      --option extra-substituters "$3" \
      --option extra-trusted-public-keys "$4"
    nix --extra-experimental-features nix-command copy --no-check-sigs --to file:///cache "$2"

    # Keep the exported archive available for local image tests.  Nix also
    # protects the builder profile and any other rooted paths.
    ln -sfn "$2" "/nix/var/nix/gcroots/$6"
    limit=$((10#$5 * 1024 * 1024 * 1024))
    read -r used _ < <(du -s -B1 /nix/store)
    if (( used > limit )); then
      echo "botille: trimming the image builder cache to $5 GiB" >&2
      nix-store --gc --quiet --max-freed "$((used - limit))"
    fi
  ' botille-builder "$drv" "$out" "$substituters" "$trusted_keys" "$budget" "$root"

echo
echo "botille: image built: $out"
echo "botille: import it into the host store with:"
echo
echo "  sudo nix copy --no-check-sigs --from 'file://$cache_dir' '$out'"
echo
echo "then 'nix run' works as usual, and $cache_dir can be deleted."
