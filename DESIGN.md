# Botille — AI Containment Tool

## Goal

Run AI coding agents (Claude Code, Codex CLI, Gemini CLI, GitHub Copilot CLI, OpenCode, Pi) inside a Nix-built container using rootless Podman, with the current working directory mounted at a stable `/work/<name>-<hash>` path.  Invoked purely through `nix run` — no separate binary to install.

## Architecture for direct editing

```
+--------------------------------------------------------+
| Host (unprivileged user)                               |
|                                                        |
| $ nix run 'github:mjaskelioff/botille' -- codex        |
| |                                                      |
| rootless podman run ...                                |
| +--------------------------------------------------+   |
| | Container (Nix-built OCI image)                  |   |
| |                                                  |   |
| | /work/<name>-<hash>  <- project bind mount       |   |
| | /home/user          <- persistent home volume    |   |
| | /nix                <- bind from Nix volume      |   |
| |                                                  |   |
| | claude, codex, gemini, copilot, opencode, pi     |   |
| | nix, git, development tools                      |   |
| +--------------------------------------------------+   |
+--------------------------------------------------------+
```

## Core Components

The [upgrade plan](docs/upgrade-plan.md) describes the changes and the
checks for each stage.

### 1. Nix Flake App (default)
- A shell script wrapped as a Nix app (`writeShellApplication`)
- Container image path is baked in at Nix evaluation time (no runtime `nix build`)
- Uses dockerTools’ immutable image tag and queries the selected Podman backend before loading.  No host marker is trusted after image pruning, connection changes, or VM resets.
- Runs the container with mounts and drops user into an interactive shell

#### Workspace selection

The [workspace modes](README.md#workspace-modes) keep the same container
path.  Only direct sessions attach the project's writable home and store.
Both protected modes activate the image in `/tmp`, with a disposable home
and store in the container layer.  After the entrypoint releases
`SYS_ADMIN`, `protected-session.sh` removes the image's default Claude
approvals, disables Git hooks and fsmonitor, sets `BOTILLE_WORKDIR` and
enters the project.  A read-only session verifies the mount and its
submounts in `/proc/self/mountinfo` before running the command.

For an isolated session, `isolated.py` starts an offline helper without
capabilities.  It mounts the checkout read-only and requests an anonymous
Podman volume.  Inside the helper, `snapshot.py` reads the index and
ignore rules through a clean Git directory, copies selected files and
records the initial tree.  The foreground container mounts only the copy
at the project path.  Its Git index is independent of the helper's.

The helper waits on a private pipe while the foreground command owns
the terminal.  On success, an explicit export request makes the helper
compare the final files against its original tree.  The launcher receives
the diff on the pipe and links a completed temporary file into place
without replacing an existing path.  Neither container receives the
destination.  On interruption the launcher stops the foreground container
and skips export.  Closing the pipe releases the helper and Podman removes
its anonymous volume.

#### Session resources

The launcher resolves `--profile` against the wrapper's `resourceProfile`.
For limited sessions, `resources.py` reads the selected backend's CPU
count, RAM and cgroup controllers.  Podman sets the limits at creation.
The session script checks `memory.max` and `cpu.max` before the image
entrypoint runs.  It also supplies Nix build defaults through `NIX_CONFIG`.
Changing the profile does not change the image or an existing session.

Only interactive and scripted sessions carry `io.botille.session=true`.
Labels record the workspace basename with its path hash, profile and
effective CPU and memory budgets.  The monitor joins a filtered list of
running containers with one Podman statistics sample.  It does not read
project files, use a separate session registry or start maintenance.
The aggregate warning compares configured limits with host capacity.
It does not schedule builds or prevent simultaneous allocations.

### 2. Container Image (Nix-built)
- Built with `pkgs.dockerTools.buildLayeredImage`
- Contains: Nix, Claude Code, Codex CLI, Gemini CLI, Copilot CLI, OpenCode, Pi, bash, git, coreutils, findutils, gnugrep, gnused, gawk, which, less, neovim, iproute2, curl, wget, direnv, nix-direnv, cachix, python3, ripgrep, fd, tree, file, jq, diffutils, unzip, gnutar, gh, openssh, gnupg, nodejs, rsync, tmux, man
- Agents sourced from [numtide/llm-agents.nix](https://github.com/numtide/llm-agents.nix) (auto-updated daily)
- Reproducible — fully defined in the Nix flake (`flake.nix` + `nix/` modules)

### 3. Nix Store Persistence (Copy + Bind Mount)
- A named Podman volume (`botille-nix-<key>`) is mounted at `/var/nix-store`
- On first run, the entrypoint copies the image's `/nix` to the volume (`cp --reflink=auto` for instant clones on CoW filesystems), then bind-mounts the volume copy over `/nix`
- A volume lock serializes initialization and image updates.  A shared Nix GC lock excludes garbage collection until registrations and roots are complete.  Missing paths are copied through temporary directories and renamed into place only after copying finishes.  Image registrations are added to the existing database; user registrations are preserved.
- The entrypoint registers the customized user database, packages, home-manager activation and startup scripts.  Each version gets a GC root so older containers can keep running during an update.
- On image changes, below the free-space threshold or with `--gc`, the launcher starts a maintenance container with the home and named store volumes, without a project mount or network.  While holding the startup lock, the collector asks the launcher to verify its actual volume and check every container that references it.  Only a sole user may release stale image roots and run Nix GC.  Automatic collection retries after a busy launch.  When space is low, the last working image can collect before the next import.
- The host keeps image IDs, tags and deferred collection state under `$XDG_STATE_HOME/botille` (default `~/.local/state/botille`), keyed by Podman storage, connection, repository and store volume.  A host lock serializes maintenance.  Once the image starts, the launcher keeps it and the preceding version, checks older tags against the recorded IDs and skips images referenced by any container.  Reverting to an older image restores its missing Nix paths from that image.
- Before starting the command or devshell, the entrypoint clears inherited and ambient `CAP_SYS_ADMIN`.  This capability is needed for the startup bind mount, but conflicts with Codex's Bubblewrap sandbox.  Other explicitly configured capabilities are preserved.
- Installed profiles persist.  Nix may collect unrooted development dependencies.

### 4. Home Directory Persistence
- A named Podman volume (`botille-home-<key>`) mounted at `/home/user`
- Codex state and file-based credentials at `/home/user/.codex`
- The launcher uses the first 16 hex digits of the physical host path's SHA-256 digest and a sanitized basename (at most 48 characters) for the working directory.  It sets both Podman's working directory and `BOTILLE_WORKDIR` to that path.  The hash selects the home and store.  If an identity is selected, the launcher appends the agent and name to this key.  A wrapper can set `volumePrefix` to keep a separate namespace.
- The entrypoint uses `BOTILLE_WORKDIR` for direnv and Claude onboarding defaults.  Direct image runs fall back to `/work`.
- Claude config dir at `/home/user/.claude` (set via `CLAUDE_CONFIG_DIR` env var)
- XDG directories (`XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`, `XDG_CACHE_HOME`) all under `/home/user`
- Before the image entrypoint drops mount privileges, the launcher bind-mounts private directories from the container's writable layer at `~/.cache`, `~/tmp` and `~/.codex/tmp`.  This keeps large temporary builds on disk and covers Python and npm caches.  `/tmp` and `/var/tmp` already belong to one container.  Explicit mounts take precedence.  The rest of the home persists for this checkout and identity.
- First run: user authenticates inside the container
- Subsequent runs: credentials, shell history, and tool configs already present in the volume
- Volume lives in user's rootless Podman storage (`~/.local/share/containers/`)

#### Named logins

The launcher runs an offline helper with just the selected home and
identity volumes.  It holds a lock on the home for the duration of the
session.  It copies one credential into the home, signals readiness and
waits for the foreground Podman command to exit.  The command keeps its
original terminal and stdin.  It has no mount of the identity volume.
The helper reads the credential again, including changes made by atomic
replacement or logout.  Under a short identity lock it compares the
stored version with the original before publishing a change.  It then
removes the working copy.  A different project may use the login at
the same time.  Concurrent changes can require another login.

Each home has a corresponding Nix volume.  The entrypoint and Nix both
use absolute paths under `/home/user` for profiles.  Using separate stores
keeps garbage collection tied to the home that owns those profiles and
avoids sharing a writable store between projects.  This costs disk space.
The [managed store proposal](docs/upgrade-plan.md#7-prototype-a-managed-development-store)
would revisit that tradeoff.

#### Migration

The migration helper mounts the legacy home read-only.  It does not run
the old shell, Home Manager, a devshell or store maintenance.  The preview
mounts only existing destinations, also read-only.  Apply creates missing
volumes and publishes complete files without replacing existing ones.
See [the migration procedure](README.md#migrating-an-existing-shared-home)
for selection rules, limits and rollback.

### 5. Network Isolation (Linux OCI Hooks)
- Rootless Podman with pasta networking on a custom subnet (10.171.0.0/24) to avoid collisions with common LAN ranges
- Container IP: 10.171.0.100, gateway: 10.171.0.1
- Pasta's `--map-gw` maps the gateway address to the host's loopback — services bound to `127.0.0.1` on the host are reachable via the gateway IP from inside the container
- Three OCI hooks enforce the firewall in stages:
  1. **`createContainer`** — REJECT rules block all private ranges **before** the container process starts, using host-side Nix store binaries
  2. **`poststart` (allow-self)** — an ACCEPT rule is inserted for the container's own IP (e.g. `10.171.0.100`).
Pasta forwards exposed ports by connecting to the container's IP from within the network namespace; without this exception those SYNs hit the REJECT rules.
Self-addressed traffic never leaves the container (equivalent to localhost), so this has no security impact.
  3. **`poststart` (allow-host-ports)** — when `--host-port` is used, ACCEPT rules are inserted for the gateway IP on the specified TCP ports.
The gateway is detected dynamically via `ip route show default`.
This allows the container to reach host services without opening the LAN.
- Blocked ranges:
  - `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16` (RFC1918)
  - `169.254.0.0/16` (link-local)
  - `100.64.0.0/10` (CGNAT)
  - `fc00::/7`, `fe80::/10` (IPv6 ULA/link-local)
- `CAP_NET_ADMIN` and `CAP_NET_RAW` are dropped — the container process cannot modify the rules
- Public DNS forced (`--dns=1.1.1.1 --dns=1.0.0.1`) so DNS traffic bypasses private-range blocks regardless of Podman network backend
- Hooks are annotation-gated so they only fire for botille containers
- If the `createContainer` hook fails, container creation aborts (fail-safe)
- Result: container can reach the public internet (Claude API) but not the LAN; rules are immutable from inside
- Pass `--allow-lan` to the launcher to omit the annotation and skip both hooks entirely, granting full LAN access for that run
- Pass `--host-port PORT` to allow TCP to a specific port on the host (repeatable, e.g. `--host-port 8080 --host-port 11434`).
The host service **must** bind to `127.0.0.1`, not `0.0.0.0` — the container firewall only controls outbound traffic from the container; binding `0.0.0.0` exposes the service to the entire LAN regardless.
- Pass `--devshell` to evaluate the project's `.envrc` (via `direnv exec`) before running the command — the agent/shell inherits the dev shell environment (e.g. `use flake` outputs)
- Pass `--port`/`-p` to expose container ports to the host (e.g. `--port 4096:4096` for web UIs)

### 6. Guardrails
- Rootless Podman — no daemon, no root privileges, runs entirely as the calling user
- The selected `/work/<name>-<hash>` directory is read-write by default
- The project mount exposes only the selected host directory; explicit extra mounts can expose more
- On Linux, LAN blocked and internet allowed by default.  On macOS, LAN access is allowed.

## Interface

```sh
# Drop into a containerized shell with claude available
nix run 'github:mjaskelioff/botille'

# Botille options precede the command; remaining args go to that command
nix run 'github:mjaskelioff/botille' -- claude

# Allow TCP to specific ports on the host (e.g. llama.cpp, ollama)
# Host service must bind 127.0.0.1 — binding 0.0.0.0 exposes it to the LAN
nix run 'github:mjaskelioff/botille' -- --host-port 8080
nix run 'github:mjaskelioff/botille' -- --host-port 8080 --host-port 11434 claude

# Disable LAN restrictions for this run (--allow-lan is consumed by the launcher, not forwarded to the container)
nix run 'github:mjaskelioff/botille' -- --allow-lan
nix run 'github:mjaskelioff/botille' -- --allow-lan claude

# Enter the project's direnv dev shell before running the command
nix run 'github:mjaskelioff/botille' -- --devshell claude
nix run 'github:mjaskelioff/botille' -- --devshell

# Expose ports to the host (e.g. for web UIs)
nix run 'github:mjaskelioff/botille' -- --port 4096:4096 opencode web --hostname 0.0.0.0
nix run 'github:mjaskelioff/botille' -- -p 8080:3000 -p 9090:9090
```

### 7. Binary Caching (Cachix)
- Flake `nixConfig` declares `mjaskelioff-botille`, `delirium-systems`, `nix-community`, and `numtide` binary caches as `extra-substituters` — users with `accept-flake-config = true` get pre-built binaries automatically
- CI builds both Linux images and uploads them when `CACHIX_AUTH_TOKEN` is configured.  `CACHIX_CACHE` selects the upload cache.  Automatic lockfile updates require successful builds and cache uploads for both architectures before committing.
- The in-container `nix.conf` also includes the configured caches, so `nix build`/`nix shell` inside the container benefit from the same binary cache

## macOS Support

On Darwin the flake builds the same Linux image for the matching architecture (`aarch64-darwin` → `aarch64-linux`); only the launcher is a native Darwin derivation.  Containers run inside the `podman machine` VM, driven by the host's own Podman client (the client must match the machine's server version, so Nix does not provide it on macOS).

Differences from Linux, all confined to `flake.nix` (host/container package set split) and `nix/launcher.nix`:

- The firewall OCI hooks are skipped: they run on the container host with Nix-store binaries, and the VM cannot see the Mac's Nix store; the remote Podman client has no `--hooks-dir` either.  The launcher warns that the LAN is reachable.  `--host-port` is accepted but has no effect; the Mac is reachable from the container at `host.containers.internal`.
- The launcher checks for a running podman machine and warns when `$PWD` is outside the VM's shared directories (`/Users`, `/private`, `/tmp`, `/var/folders`, `/Volumes`).
- `/etc/localtime` is not bind-mounted (bind sources resolve inside the VM); the launcher derives `TZ` from the Mac's `/etc/localtime` symlink instead.

A Mac cannot build Linux derivations, so the image must be substituted from the binary cache (CI builds `aarch64-linux` on an arm runner) or built inside the podman machine with `scripts/mac-build-image.sh`.

Below `BOTILLE_MIN_FREE_GIB` (default 30), the launcher checks the expanded archive size while decompressing.  For a matching rootless Podman machine with a verified writable share, a private directory under the Mac's `/private/tmp` holds both the tar and the guest loader's temporary files.  Otherwise the launcher uses the selected Podman connection directly.  This check cannot predict space needed for every new store path.

The local builder uses a single container name to serialize builds against `botille-build`.  After export it roots the last archive and asks Nix to collect the excess over `BOTILLE_BUILD_CACHE_GIB` (default 10).  The budget is a target because Nix preserves rooted paths.

## Tech Choices

- **Everything is Nix** — flake app, container image, no separate build tool
- **Container runtime:** Rootless Podman (no Docker daemon, no root required)
- **Agents:** Claude Code, Codex CLI, Gemini CLI, GitHub Copilot CLI, OpenCode, Pi — all from [numtide/llm-agents.nix](https://github.com/numtide/llm-agents.nix)
- **Nix inside container:** allows user/agent to install additional tools on the fly

## Nix Flake Structure

```
flake.nix                 → thin orchestrator wiring modules together
├── nix/
│   ├── caches.nix        → binary cache URLs/keys (checked against nixConfig)
│   ├── packages.nix      → container package list
│   ├── home.nix          → home-manager configuration
│   ├── init-store.sh     → serialized store copying and registration
│   ├── entrypoint.sh     → container entrypoint (standalone shell script)
│   ├── entrypoint.nix    → builds entrypoint via replaceVarsWith
│   ├── firewall.nix      → OCI hook: iptables LAN-blocking script
│   ├── container.nix     → OCI image (dockerTools.buildLayeredImage)
│   ├── launcher.nix      → launcher options and session startup
│   ├── isolated.py       → workspace lifetime and patch publication
│   ├── snapshot.py       → offline Git snapshot and comparison
│   ├── protected-session.sh → read-only mount check and trust reset
│   ├── homes.py         → host coordination for logins and migration
│   ├── home-state.py    → offline credential exchange and scoped imports
│   ├── resources.py      → session budgets and live Podman statistics
│   ├── storage.py        → image loading, retention and collection checks
│   ├── gc-store.sh       → locked Nix root retirement and collection
│   ├── session-tmp.sh    → disposable home directory mounts
│   └── tests.nix         → NixOS VM tests for AI tool smoke checks
├── packages.container    → OCI image
├── apps.default          → launcher shell script
├── checks                → statix, deadnix, launcher-args, store-lifecycle (Linux), ai-tools (NixOS VM test)
└── formatter             → nixfmt
```

## Execution flow for direct editing

1. User runs `nix run 'github:mjaskelioff/botille'`
2. Nix builds the launcher script (which depends on the container image, so both are built/cached)
3. The launcher checks storage, loads a missing image and runs any due maintenance
4. Script runs container with:
   - Physical host `$PWD` → `/work/<name>-<hash>` bind mount
   - `botille-home-<key>` volume → `/home/user`
   - `botille-nix-<key>` volume → `/var/nix-store` (bind-mounted over `/nix` by entrypoint)
   - `--userns=keep-id` to map host UID into container
   - `--network pasta:--map-gw,...` with custom subnet (10.171.0.0/24)
   - Standard input attached (`-i`); a TTY is added (`-t`) when both stdin and stdout are terminals
5. OCI `createContainer` hook fires, applying iptables REJECT rules for all private ranges using host-side binaries
6. Podman drops `CAP_NET_ADMIN`/`NET_RAW` and starts the container process
6b. OCI `poststart` hooks fire: ACCEPT rule for the container's own IP (enables pasta port forwarding), and if `--host-port` was used, ACCEPT rules for the gateway on those TCP ports
7. Entrypoint serializes store updates, adds registrations without deleting the database, and pins the image version
8. User lands in a shell with `claude`, `codex`, `gemini`, `copilot`, `opencode`, `pi`, `nix`, `git` on `$PATH`, working dir `/work/<name>-<hash>`
9. On exit, file changes persist in host `cwd`; home directory and nix store persist in volumes

## Volume layout for direct editing

| Mount             | Source                          | Purpose                              |
|-------------------|---------------------------------|--------------------------------------|
| `/work/<name>-<hash>` | bind: physical host `$PWD`              | Project files                        |
| `/home/user`      | volume: `botille-home-<key>`         | Credentials, configs, XDG dirs       |
| `/nix`            | bind mount from `botille-nix-<key>` volume | Nix store (copied from image, persists installs) |
