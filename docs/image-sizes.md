# Botille image measurements

The full image is the baseline.  The default archive retained its Nix
store path on both architectures when the single-agent variants were
added.  These measurements use the images defined at
[4808843](https://github.com/mjaskelioff/botille/commit/4808843ade7c72ed32ef12f9509934bb2a81b681).

## ARM64 on Apple silicon

| Image | Archive (MB) | Saving | Image (GB) | Peak (GB) | Cold (s) | Warm (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| full | 1,567 | baseline | 4.73 | 15.26 | 64.33 | 0.14 |
| claude | 888 | 43% | 2.70 | 9.65 | 35.28 | 0.12 |
| codex | 782 | 50% | 2.51 | 8.47 | 29.06 | 0.12 |
| gemini | 699 | 55% | 2.61 | 10.04 | 35.49 | 1.27 |
| copilot | 761 | 51% | 2.30 | 8.31 | 35.17 | 0.17 |
| opencode | 722 | 54% | 2.21 | 8.80 | 40.30 | 0.20 |
| pi | 646 | 59% | 2.06 | 4.58 | 31.58 | 0.30 |

## AMD64 under QEMU

The same VM loaded the AMD64 archives and ran the guest executables
under QEMU.  The archive and image sizes apply to the AMD64 artifacts.
The restart timings include emulation overhead.

QEMU failed to install Nix's build-time seccomp filter during Home
Manager activation.  The offline test containers used
`NIX_CONFIG=filter-syscalls = false`.  Pi's Bun runtime also failed
to allocate memory until the emulator used
`QEMU_GUEST_BASE=0x800000000000`.  The later tests used this guest
address setting too.  Both overrides were confined to the test
containers.  Native AMD64 testing remains a separate check.

| Image | Archive (MB) | Saving | Image (GB) | Peak (GB) | Cold (s) | Warm (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| full | 1,600 | baseline | 4.64 | 14.60 | 61.96 | 0.89 |
| claude | 905 | 43% | 2.60 | 8.94 | 33.96 | 1.06 |
| codex | 804 | 50% | 2.43 | 2.95 | 38.69 | 0.98 |
| gemini | 718 | 55% | 2.54 | 8.96 | 41.68 | 20.64 |
| copilot | 784 | 51% | 2.24 | 8.67 | 28.66 | 1.99 |
| opencode | 741 | 54% | 2.14 | 9.77 | 47.83 | 2.11 |
| pi | 663 | 59% | 1.99 | 6.46 | 39.01 | 4.18 |

## How to read the results

These are single observations from rootless Podman 6.2.1 in a Linux VM
on Apple silicon.  An independent graph root, run directory and temporary
directory kept the tests separate from the installed images.  Each row
used a fresh import and two new volumes.  The tests removed the imported
image and those volumes after measuring the restart.

- **Archive** is the byte count of the compressed Nix image divided by
  one million.  The saving is relative to the full archive of the same
  architecture.  Nix cache compression and GHCR layer sizes can differ.
- **Image** is the size reported by the Linux Podman engine after loading.
  It excludes project volumes.  GB means one billion bytes.
- **Peak** is the largest observed drop in free space on the VM storage
  filesystem during import, sampled every 100 ms.  The archive was staged
  on the Mac beforehand.  Other builds shared the VM filesystem and could
  affect this figure.  Allow extra space for background activity and
  project volumes.
- **Cold** times `podman load` of the compressed archive from the shared
  directory.  It excludes the Nix build, network transfer and activation.
- **Warm** times the second offline `podman run` through the normal
  entrypoint, with an initialized home and store.  It checks a file from
  the first start and runs the agent's `--version` command.  The full
  image runs all six commands on the first start and Codex on the second.
  The measurement excludes Nix evaluation and the host launcher.

The test uses `measure` and `smoke` from
[`scripts/publish-images.py`](../scripts/publish-images.py).  The
publication workflow also records the compressed layer and config bytes,
cold pull time, peak space during pull and warm startup after a digest
pull on native runners in `measurements.json`.

## GHCR pulls on native Linux runners

The [publication run](https://github.com/mjaskelioff/botille/actions/runs/52836796920)
tested the [pinned images](../nix/images.json) on both architectures.
Each entry gives **ARM64 / AMD64**.  The Codex image saved about 49%
of the full download on both platforms.

| Image | Download (MB) | Peak (GB) | Pull (s) | Warm (s) |
| --- | ---: | ---: | ---: | ---: |
| full | 1,650 / 1,678 | 6.70 / 6.64 | 49.97 / 51.56 | 0.21 / 0.52 |
| claude | 948 / 962 | 3.81 / 3.71 | 29.14 / 27.84 | 1.03 / 0.78 |
| codex | 838 / 857 | 3.48 / 3.42 | 28.05 / 42.35 | 0.79 / 0.17 |
| gemini | 751 / 769 | 3.66 / 3.61 | 26.64 / 33.45 | 3.39 / 3.93 |
| copilot | 810 / 833 | 3.25 / 3.21 | 22.43 / 25.23 | 0.88 / 0.26 |
| opencode | 773 / 791 | 3.11 / 3.07 | 23.33 / 26.64 | 1.06 / 0.67 |
| pi | 695 / 711 | 2.89 / 2.84 | 21.43 / 28.64 | 1.12 / 0.91 |

Download sums the compressed layer sizes and the image configuration
from the platform manifest.  Peak measures the drop in free space during
`podman pull` after removing the locally imported image.  Warm times
the second offline start after that pull.  Each cell reports one
observation per runner.  Network and disk performance vary between runs.

## Restart and rollback

A separate test pushed the ARM64 Codex image to a registry bound to
loopback in the VM.  Pulling a missing digest failed.  Pulling the
published digest succeeded and two offline starts worked after the
registry stopped.  Another test changed a disposable project from the
full image to Codex and back by local digest.  Its home file survived
both changes, and the full image restored Claude after the switch back.
