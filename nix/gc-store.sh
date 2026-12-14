#!/usr/bin/env bash
set -euo pipefail

# Hold the same lock as init-store.sh across the host's inventory check and
# collection.  Nix takes its own GC lock when it collects the store.
exec 9>/var/nix-store/.botille-init.lock
flock 9
echo "botille: awaiting store check"
read -r -t 60 reply
[[ "$reply" == collect ]] || exit 75

current=${BOTILLE_IMAGE_CLOSURE:?}
roots=/nix/var/nix/gcroots
if [[ $(< /var/nix-store/.botille-image) != "$current" ||
      $(readlink "$roots/botille-images/${current##*/}") != "$current" ]]; then
  echo "botille: the current image root changed.  Retry --gc." >&2
  exit 1
fi
nix-store --check-validity "$current"

# Older releases used one symlink named botille-image.  Only retire
# Botille's own links, including those created by that layout.
for root in "$roots/botille-image" "$roots"/botille-images/*; do
  [[ -L "$root" ]] || continue
  target=$(readlink "$root")
  [[ "$target" =~ ^/nix/store/[a-z0-9]{32}-closure-info$ ]] || continue
  [[ "$root" == "$roots/botille-image" || ${root##*/} == "${target##*/}" ]] || continue
  if [[ "$target" != "$current" ]]; then
    echo "botille: retiring $target" >&2
    unlink "$root"
  fi
done

nix-store --gc --quiet
nix-store --check-validity "$current"
