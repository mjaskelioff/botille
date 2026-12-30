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
  affect this figure.  It is an estimate, not a minimum disk requirement.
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

## Restart and rollback

A separate test pushed the ARM64 Codex image to a registry bound to
loopback in the VM.  Pulling a missing digest failed.  Pulling the
published digest succeeded and two offline starts worked after the
registry stopped.  Another test changed a disposable project from the
full image to Codex and back by local digest.  Its home file survived
both changes, and the full image restored Claude after the switch back.
