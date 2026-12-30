# A Nix daemon per project

Keep the current store.  The prototype removed the need for
`CAP_SYS_ADMIN` at startup.  It still copied the image into each project
store, required a separate service and lost a development dependency
that the current store preserved.

## What failed

An offline build created `~/client-link` with `nix build --out-link`.
A second client read the file through the link.  With the current store,
the next `nix-store --gc` kept the target.  With the daemon, the same
command succeeded and left a dangling link.

The daemon could resolve indirect roots under
`/home/user/.local/state/nix/profiles`.  We deliberately gave it no
access to the rest of the home.  It could not follow `~/client-link`.
Both image roots and the package installed with `nix build --profile`
survived the same collection.

As a control, we rebuilt the lost output, stopped the daemon and ran
collection in a separate container with the entire disposable home
mounted read-only.  The link survived collection and restart.  This
alone cannot protect the live store.  Nix reported the client as
untrusted and still accepted its collection request.  Changing only
Botille's maintenance command would leave that route open.

Before reconsidering the design, show how all supported roots remain
visible during **every** collection without exposing login files to
the build service.  Also account for clients that are still using an
older image and for the launcher's private scratch mounts.

## What worked

The [test](../scripts/test-managed-store.py) uses the two halves of the
image entrypoint on either side of its usual bind mount.  A short-lived
container registers the image in a fresh volume.  A Linux Nix daemon
mounts the volume's `nix` subtree read-write and the profile directory
read-only.  Podman mounts only the store paths and the socket directory
read-only in each client.  Home Manager runs in the client.

- The daemon and clients ran as UID 1000 with empty capability bounding
  sets.  The clients could query the daemon and build offline.  They
  could neither write through the mounts nor see the Nix database.
- Two concurrent `nix develop` shells saw a new package, a profile link
  and the full image's registration appear without restarting.  The
  full image ran Claude Code.  After rollback the Codex image started
  offline and both registrations and the profile remained valid.
- A second project had its own daemon, store and home.  Neither project
  saw the other's test output.  This checks the volume layout with
  known builds.  Nix warned that its own build sandbox fell back when
  namespaces were unavailable.  The separate nested Codex workspace
  and read-only sandbox tests both passed.

## Measurements

Both clients used rootless Podman 6.2.1 and Nix 2.35.6 on the same
ARM64 Linux VM on Apple silicon.  One ran on macOS over the Podman
connection, the other inside the VM.  These runs do not cover a
separate x86 Linux host.

| Podman client | Store | Cold (s) | Warm (s) | Restart daemon (s) | Home and store (bytes) |
| --- | --- | ---: | ---: | ---: | ---: |
| macOS | Current | 4.139 | 0.157 | | 2,536,882,176 |
| macOS | Managed | 5.173 | 0.142 | 0.486 | 2,536,878,080 |
| Linux | Current | 4.826 | 0.108 | | 2,536,882,176 |
| Linux | Managed | 5.633 | 0.098 | 0.376 | 2,536,878,080 |

The timer covers a direct container launch through `codex --version`
with an installed image.  Cold starts use empty volumes and include
registration, Home Manager activation and, where applicable, daemon
startup.  Warm times are the median of three launches with the daemon
already running for the managed case.  Restart includes checking the
existing store, starting the daemon and running one client.  Cold and
restart times are single observations.  The test omits the host
launcher, its scratch mounts and image import.

`du -s -B1` measures allocated blocks in the home and store volumes
after the warm runs.  It excludes container layers and cannot distinguish
shared extents.  The difference was one 4 KiB block per project.

## Reproduce

From the checkout on Apple silicon with both local archive images
already loaded, run the following commands.

```sh
codex="botille:$(nix eval --offline --raw .#packages.aarch64-linux.container-codex.imageTag)"
full="botille:$(nix eval --offline --raw .#packages.aarch64-linux.container.imageTag)"
python3 -I scripts/test-managed-store.py "$codex" "$full"
podman machine ssh "cd /var/tmp && python3 -I '$PWD/scripts/test-managed-store.py' '$codex' '$full'"
```

On Linux, pass the two local image names directly to the Python script.
Use a disposable test environment with room for the full and Codex
stores together.  All containers run offline with pulls disabled.
The script creates and removes its own volumes.  It mounts no checkout
or existing Botille volume.  A successful run **reproduces** the lost
link in the temporary store.  It changes no launcher defaults.
