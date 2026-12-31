# 🤖⛓️ Botille

**Bot** + Bas**tille** — a prison for your AI agent.

Run coding agents inside a rootless Podman container.  Linux and macOS block LAN access by default.  The image and launcher are defined in a Nix flake.  See [DESIGN.md](DESIGN.md) for architecture details.

## 📋 Prerequisites

- [Nix](https://nixos.org/) (with flakes enabled)
- Resource profiles require cgroup v2 with CPU and memory controllers available to rootless Podman.  Use `--profile unlimited` to run without Botille limits.
- Rootless Podman host support — on Linux the Podman binary itself is provided by Nix, but your host must support rootless containers (user namespaces enabled, `/etc/subuid` + `/etc/subgid` configured). On NixOS, `virtualisation.podman.enable = true` handles this.
- Supported platforms: `x86_64-linux`, `aarch64-linux`; `aarch64-darwin` with limitations (see [macOS](#-macos))

On Linux, if the distribution's rootless `podman info` works but the
Nix-provided Podman fails during startup, set `BOTILLE_USE_HOST_PODMAN=1`
to use the Podman on your `PATH`.  The launcher still uses the other
Linux tools supplied by Nix.  macOS always uses the host Podman.

## 🔒 What it does

- 📦 Builds a reproducible OCI container image with Claude Code, Codex CLI, Gemini CLI, GitHub Copilot CLI, OpenCode, Pi, Nix, git, and common dev tools
- Includes Lean’s `lean` and `lake` commands via Elan, which installs the version specified by a project’s `lean-toolchain` file on first use
- 🌐 Filters outbound traffic in a private Linux network namespace, including on macOS
- 🔑 Persists credentials and Nix store across runs via named Podman volumes
- 🧑 Runs rootless — no daemon, no root, your UID mapped into the container

## 🚀 Usage

```sh
# Drop into a containerized shell with claude on $PATH
nix run 'github:mjaskelioff/botille'

# Pass a command to run inside the container (replaces default /bin/bash)
nix run 'github:mjaskelioff/botille' -- claude

# Run Codex
nix run 'github:mjaskelioff/botille' -- codex

# Allow access to a service on the host (e.g. llama.cpp, ollama)
# The host service must bind to 127.0.0.1, not 0.0.0.0
# Use 10.171.0.1 on Linux or host.containers.internal on macOS
nix run 'github:mjaskelioff/botille' -- --host-port 8080
nix run 'github:mjaskelioff/botille' -- --host-port 8080 --host-port 11434 claude

# Disable LAN restrictions (allow access to private/LAN IP ranges)
nix run 'github:mjaskelioff/botille' -- --allow-lan
nix run 'github:mjaskelioff/botille' -- --allow-lan claude

# Enter the project's direnv dev shell before running the command
nix run 'github:mjaskelioff/botille' -- --devshell claude
nix run 'github:mjaskelioff/botille' -- --devshell

# Expose ports to access web UIs from the host (e.g. opencode)
nix run 'github:mjaskelioff/botille' -- --port 3000 opencode
nix run 'github:mjaskelioff/botille' -- -p 8080:3000 -p 9090:9090

# Share read-only Claude instructions and skills
nix run 'github:mjaskelioff/botille' -- --share-claude claude

# Share only the current project's Claude memory and transcripts
nix run 'github:mjaskelioff/botille' -- --share-memory claude
```

Your project appears at `/work/<name>-<hash>` inside the container.  The name comes from the directory basename, and the hash comes from its physical absolute host path.  Repeated launches and symlink aliases use the same container path.  Different host paths get different container paths.  By default, file changes persist on the host and credentials and installed packages persist in Podman volumes.

Put Botille options before the container command.  Once the command starts, its arguments pass through unchanged: `botille --port 3000:3000 codex -p review` publishes a port and selects the Codex profile named `review`.  An explicit `--` also ends Botille option parsing.

Moving or renaming a host directory gives it a new container path.  Saved sessions from the previous `/work` layout remain in the home volume, but do not automatically become sessions for the new path.  No existing transcripts are rewritten or reassigned to a project.

The flake reads the `mjaskelioff-botille` cache and upstream binary caches when `accept-flake-config = true` is set in your Nix config.  A fork-specific image must also be built and cached, or built inside the Podman VM on macOS.  Selecting a GitHub fork does not select a different binary cache.  This fork is based on [delirium-systems/botille](https://github.com/delirium-systems/botille).

### Image selection

The default launcher uses the full Nix archive and starts a shell.  Each
of `claude`, `codex`, `gemini`, `copilot`, `opencode` and `pi` also has a
smaller image with the common development tools and just that agent.
Claude and the full image include Serena and `claude-yolo`.  The project
home, store, workspace and network options work the same way across images.

From a checkout of this flake, choose an app as follows.  The registry
apps use the [verified image digests](nix/images.json) from the
[publication workflow](#ci-image-publication).  Check `nix flake show`
for the apps available at a given revision.

| App | Image source | Default command |
| --- | --- | --- |
| `nix run .` or `nix run .#full` | Nix archive | Bash |
| `nix run .#codex` | Nix archive | Codex |
| `nix run .#registry-full` | Pinned registry digest | Bash |
| `nix run .#registry-codex` | Pinned registry digest | Codex |

Substitute any of the other five agent names for `codex`.  Agent apps
supply the executable.  Use a second `--` to pass options that Botille
would otherwise consume.  For example, the following commands inspect the
version with no container network and select the Codex profile `review`.

```sh
nix run .#codex -- --network offline -- --version
nix run .#registry-codex -- --read-only -- -p review
```

Registry apps read the Linux architecture's digest from `nix/images.json`.
An uncached image needs host network access to GHCR.  For a private package
use `podman login ghcr.io` on the host with an account that can read it.
The launcher checks the local digest and platform on every start.  After
Nix and Podman have cached their inputs, retry with
`nix run --offline .#registry-codex -- --network offline -- --version`.
An unavailable or mismatched digest stops the launch.  To roll back, use the
previous flake revision with its original pins or select the archive app.
The [image measurements](docs/image-sizes.md) give sizes and startup times.

To build an archive, use `nix build .#container-codex` on Linux.  On Apple
silicon run `bash scripts/mac-build-image.sh . codex` and import the path
it prints.  Omitting the variant builds the full image.  Wrapper flakes
can pass `variant = "codex";` to `lib.mkBotille` or `lib.mkApp`.  For a
registry app also pass `registryImage` with the platform-specific reference
including `@sha256:` and its 64 hex digits.  A custom Home Manager module
changes the image and requires the archive route.

### Shell alias

```sh
alias botille="nix run 'github:mjaskelioff/botille' --"
```

### Network policy

Choose a policy before the command.  The same flags work on Linux and macOS.

| `--network` | Outbound access | DNS |
|---|---|---|
| `internet` (default) | Public IPv4 and explicit host TCP ports | TCP and UDP port 53 to the configured public resolvers |
| `offline` | Container loopback only | No external resolver |
| `restricted` | Only approved IPv4 and TCP port pairs and explicit host TCP ports | No external resolver, port 53 refused |
| `unrestricted` | The underlying Podman network, including the LAN | Podman and wrapper settings |

```sh
botille --network offline --isolated make test
botille --network restricted --allow-endpoint 1.1.1.1:443
botille --network restricted --host-port 11434
botille --host-port 8080 --host-port 11434 claude
botille --network unrestricted
```

Repeat `--allow-endpoint IPv4:PORT` to approve several public destinations.
Use numeric addresses.  An approval covers **every service at that
address and port**, including shared hosting, proxies and encrypted DNS.
Check the service you approve.  For HTTPS, keep certificate verification
and supply the site name and address to the client, for example with
`curl --resolve`.  Address changes require a new session.

`--host-port PORT` allows outbound TCP to a service on the host.  Bind the
service to `127.0.0.1`.  Connect to `10.171.0.1` on Linux or
`host.containers.internal` on macOS.  Botille prints the allowed address
and ports.  In the other direction, `--port 127.0.0.1:8080:80` publishes a
container service.  Publishing works in internet and unrestricted modes.

Filtered sessions block non-loopback IPv6, private and special IPv4
ranges, and directly attached networks identified at startup.  The
default resolvers are `1.1.1.1` and `1.0.0.1`.  Botille disables Podman's
automatic proxy forwarding and clears common proxy variables in every
mode except unrestricted.  Tools can still use a proxy they can reach.
Mounted sockets and services that relay traffic can provide other paths.
A network policy applies to the session, including its devshell.  Host
Nix evaluation and image downloads happen separately.

If the launcher cannot install and verify the filter, it stops before
running the command.  Check the selected rootless Podman connection and
the Linux backend's pasta, `nsenter` and `nft` support.  On older systems
use `--network offline` or explicitly accept LAN access with
`--network unrestricted` (also spelled `--allow-lan`).

### Workspace modes

Run Botille from the project directory.  Choose how the command can
access your checkout independently of its resource profile.

| Mode | Files visible to the command | Where changes go |
|---|---|---|
| Default | Live directory, including Git metadata and ignored files | Directly to the host |
| `--read-only` | Same live directory, mounted read-only | Writes to the checkout fail |
| `--isolated` | A writable snapshot with a fresh Git index | Discarded on exit unless you request a patch |

```sh
botille --read-only --profile review git status --short
botille --isolated make test
botille --isolated --export-patch ../changes.patch codex
git apply --stat ../changes.patch
git apply --check ../changes.patch
```

Both protected modes start with a fresh home and Nix store.  They discard
logins, history, trust decisions and installed packages on exit.  To sign
in and use an agent in the same session, start a shell with
`botille --isolated` and run both commands there.  Startup can take
longer because the store is initialized each time.

For Codex sandbox commands, pair `--read-only` with `codex sandbox -P :read-only`.
The `:workspace` profile can try to create `.agents` during startup.
Use `--isolated` when the inner sandbox needs a writable project.

Botille skips automatic devshell approval, disables Git hooks and the Git
file system monitor, and clears Claude's default project approvals and
permission grants.  These modes reject `--devshell`, `--identity`,
`--share-memory`, extra volumes and wrappers with raw Podman options or
additional capabilities.  Read-only instruction sharing remains opt-in.
Workspace and network choices are independent.  A command can still read
secrets in visible files and send them to any destination it can reach.

#### What the snapshot includes

Start at a Git root with its own `.git` directory.  Linked worktrees and
repositories with submodules are refused.  You can inspect their files
with `--read-only`.  External Git directories are never mounted automatically.

The snapshot takes the current on-disk contents of tracked files and
non-ignored untracked files.  Local edits and deletions are reflected in
the copy.  The working file wins over staged contents.  Botille uses
`.gitignore` and `.git/info/exclude`, without the host's global ignore
file.  Tracked files matching ignore rules are included.  Symlinks stay
links, executable bits are preserved and empty directories are omitted.
Avoid editing the checkout while Botille copies it.

The copy has no Git history, remotes or project Git configuration.  Its
initial files are staged in a new repository.  Use `git diff` to see
unstaged edits.  The original checkout is never mounted in the agent's
container.

#### Exporting edits

Use `--export-patch FILE` with `--isolated` and choose a **new file outside
the checkout**.  After a successful command, Botille writes a binary-capable
Git patch against the starting snapshot.  It includes edits, deletions,
mode changes and new non-ignored files, regardless of staging in the
session.  Git metadata and newly ignored build products stay out.  An
unchanged snapshot produces an empty file.  Failure or interruption
discards the session without publishing a patch.

Review the patch before applying it.  Botille never applies it for you.
Check again if the host files have changed since launch.

### Resource profiles and monitoring

Choose a profile before the command.  A profile after the command belongs
to the agent.

| Profile | Maximum RAM | Maximum CPUs | Typical use |
|---|---:|---:|---|
| `review` | 2 GiB | 2 | Reading code and small edits |
| `standard` (default) | 6 GiB | 4 | Everyday development |
| `heavy` | 12 GiB | 8 | Large builds and proof checking |
| `unlimited` | Backend default | Backend default | Supply your own limits or use an older backend |

```sh
botille --profile review codex
botille --profile heavy --devshell claude
botille --profile=standard codex --profile my-codex-profile
botille status
botille sessions
```

The launcher caps each session at seven eighths of the Podman host's
total RAM and at the host's CPU count if either is lower than the profile
limit.  On macOS these are the Linux VM's resources.  It prints the limits
on stderr and checks them inside the container before starting the command.
Limited profiles configure Nix to build one derivation at a time with the
session's CPU count per build.  Explicit `NIX_CONFIG` settings take
precedence.  The `review` profile by itself still mounts the project read-write.

`botille status` shows backend capacity, free storage and running sessions.
`botille sessions` shows just the table.  The CPU columns show the quota
and usage.  The memory column shows usage and the limit reported by Podman.
Both commands use the selected Podman connection and list sessions started
by launchers with monitoring support.  Use `botille -- status` to run a
program named `status` in the container.

Limits are per session.  They do not reserve memory.  `status` warns if
the combined Botille ceilings exceed seven eighths of RAM.  Unrestricted
sessions, older launchers and unrelated processes can also consume RAM.
If concurrent builds approach capacity, reduce their parallelism or use
a smaller profile for the next session.

### Project homes and named logins

A plain `botille codex` starts with the home and Nix store belonging to
the current checkout.  Sign in once for that checkout.  Another checkout
gets its own files, even when the two directories have the same name.
The identity comes from the physical **path**.  Reusing a path for
untrusted code reuses its state.  Use `--read-only` or `--isolated` for an
unfamiliar checkout and leave sharing options off.

To use the same Codex account across trusted projects, pick a name and
supply it on **each** invocation.

```sh
botille --identity codex:work codex -c 'cli_auth_credentials_store="file"' login --device-auth
botille --identity codex:work codex
# In another trusted checkout
botille --identity codex:work codex
```

Only one named login can be selected at a time.  Use up to 48 letters,
digits, hyphens or underscores, starting with a letter or digit.  Each
combination of checkout and named login has its own home and store.
Omitting the flag takes you back to the original project home.  The
launcher never reads identity choices from the checkout.

An offline helper copies one credential file into that home, saves a
replacement or logout when the command exits, then removes the working
copy.  The helper alone mounts the identity volume.  All processes in
the selected session can read and change the credential.  Only share a
login with projects you trust.  Git uses the in-memory `cache` helper.
Botille never imports Git credentials.

| Agent | File exchanged by `--identity` | Other state |
|---|---|---|
| [Codex](https://learn.chatgpt.com/docs/auth) | `codex:NAME` shares `~/.codex/auth.json` | Use file storage.  Settings, indexes and transcripts stay local. |
| [Claude Code](https://code.claude.com/docs/en/authentication) | `claude:NAME` shares `~/.claude/.credentials.json` | Onboarding, account preferences and project history stay local. |
| [Gemini CLI](https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/config/storage.ts) | `gemini:NAME` shares `~/.local/state/gemini/.gemini/oauth_creds.json` | Select the authentication method in each home.  Account metadata and settings stay local. |
| [Pi](https://github.com/earendil-works/pi/tree/main/packages/coding-agent) | `pi:NAME` shares `~/.config/pi/auth.json` | This file can include multiple providers.  Sessions and settings stay local. |
| [Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/set-up-copilot-cli/authenticate-copilot-cli) | Project only | Sign in separately.  The fallback credential can reside in the same file as configuration. |
| [OpenCode](https://opencode.ai/docs/cli/providers) | Project only | Sign in separately.  The v2 database stays in the project home. |

Both projects can run concurrently.  Each receives the login as it
existed at startup.  If both refresh it differently, the first completed
update wins and the other launcher reports a conflict.  A second use of
the same identity in the same checkout must wait for the first to exit.
An interrupted helper can leave a working copy in that identity's project
home.  The next checkout of the login replaces it.  You may need to sign
in again after an interruption, conflicting refresh or provider revocation.

### Migrating an existing shared home

Migration is optional.  Stop sessions using the old home first.  From
each checkout, preview the files that match its current container path.
Use the same identity for migration and subsequent launches.

```sh
botille migrate --identity codex:work
botille migrate --identity codex:work --apply
botille --identity codex:work codex
```

Omit `--identity codex:work` from both migration commands to copy only
project history into the ordinary project home.  Preview reports counts
and credential availability without printing file contents or creating
destination volumes.  It may load the pinned image.  Only `--apply`
copies files.  Existing destinations are skipped.  Interrupted copies
can be retried.  Symlinks are refused.

Botille copies the matching Claude project directory and Codex rollouts
whose first session record names this exact workspace.  It skips global
logs, databases, settings, unscoped sessions from the old `/work` layout
and other agents' history.  Imported Codex files may need reindexing by
the CLI.  With an identity selected, it also seeds that one login if the
identity has no credential.  The old home stays read-only during migration.
The previous launcher can still use `botille-home` and `botille-nix`.
Its credentials may expire independently after a token refresh.

### Sharing instructions

`--share-instructions` mounts the host's `~/.codex/AGENTS.md`,
`~/.codex/skills`, `~/.claude/CLAUDE.md` and `~/.claude/skills` read-only
when present.  `--share-claude` selects just the two Claude paths.
These mounts hide any corresponding files in the project home for that
session.  Neither option shares the host's login.

To share the host's Claude memory and transcripts for this project
read-write, add `--share-memory` explicitly.  Earlier launchers implied
this when using `--share-claude`.  Use both flags to retain that behaviour.

Inside the container, `claude-yolo` is a shell alias for `claude --dangerously-skip-permissions` — it runs Claude Code with no permission prompts.

### Codex

Authenticate once from a project directory:

```sh
botille codex -c 'cli_auth_credentials_store="file"' login --device-auth
botille codex
```

Enable device-code login in your ChatGPT account or workspace if required.  Open the displayed link in your host browser and enter the code.  This flow does not need an inbound callback port.  Codex stores its file-based credentials and local state under `/home/user/.codex`, inside the selected project home.  Keep the credential store set to `file` if you customize Codex configuration.  See the [Codex authentication documentation](https://learn.chatgpt.com/docs/auth).

Each project has a distinct working directory, so Codex can distinguish saved sessions and project trust.  Codex retains its normal sandbox and approval behavior.  Its packaged `bubblewrap` provides the inner Linux sandbox, including on macOS through the Podman VM.  The entrypoint releases its startup mount capability before running commands so it does not conflict with Bubblewrap.

For scripted use, stdin passes through and Botille startup messages go to stderr:

```sh
cat prompt.txt | botille codex exec -
botille codex exec --json "Summarize this repository" > result.jsonl
```

To update the packaged agents, run `nix flake update llm-agents` in the Botille checkout, then rebuild or substitute the image on the next launch.  Keep `llm-agents` on its own `nixpkgs` pin: its packaging helpers can be newer than Botille's base packages, and matching upstream's pin allows its binary cache to be used.  On macOS, build uncached images with `bash scripts/mac-build-image.sh .`, run the import command it prints, then launch Botille again from your project directory.

### API keys

Authenticate inside the container on first run.  Credentials persist in the selected project home.  For Codex API-key login, pass the host key through stdin:

```sh
printf '%s' "$OPENAI_API_KEY" | botille codex -c 'cli_auth_credentials_store="file"' login --with-api-key
```

Keep keys out of declarative Nix configuration, which becomes readable Nix store content.

### Customisation

Create a wrapper `flake.nix` to customise the container.  `lib.mkBotille` returns an `app` and its `container`; `lib.mkApp` remains available when only the app is needed.  Both accept the following module lists:

- **`extraHomeManagerModules`**: home-manager configuration, such as git identity, packages, and shell aliases.
- **`extraContainerModules`**: Podman settings, such as volumes, ports, environment, DNS, and capabilities.  See `nix/container-options.nix` for the options.

The following wrapper exposes apps and images for each supported platform, including the Linux image needed by the macOS builder:

```nix
{
  inputs.botille.url = "github:mjaskelioff/botille";

  outputs = { botille, ... }:
    let
      built = builtins.mapAttrs (system: _: botille.lib.mkBotille {
        inherit system;
        extraHomeManagerModules = [
          {
            programs.git.settings.user = {
              email = "you@example.com";
              name = "Your Name";
            };
          }
        ];
        extraContainerModules = [
          ({ lib, ... }: {
            resourceProfile = "standard";
            networkPolicy = "internet";
            ports = [ "127.0.0.1:3000:3000" ];
            environment.MY_VAR = "hello";
            dns = lib.mkForce [ "8.8.8.8" ];
          })
        ];
      }) {
        x86_64-linux = null;
        aarch64-linux = null;
        aarch64-darwin = null;
      };
    in {
      apps = builtins.mapAttrs (_: value: { default = value.app; }) built;
      packages = builtins.mapAttrs (_: value: { container = value.container; }) built;
    };
}
```

Then run `nix run .`.  On macOS, first run `/path/to/botille/scripts/mac-build-image.sh .` from the wrapper directory and import the built image as directed by the script.

Modules merge with standard NixOS semantics: lists concatenate, and attribute sets merge by key.  Use `lib.mkForce` to replace defaults.  Modules that use `lib` must receive it as an argument, as the example does.  Runtime CLI flags (`-v`, `-p`) append after declarative settings.

Each `extraOptions` element is one literal Podman argument.  Write
`[ "--label" "team=one two" ]` for a flag and a value containing a space.
The launcher preserves dollar signs and quotes in the value.  Nix supplies
the Python interpreter along with the launcher.

Set `resourceProfile` to choose a wrapper default.  Wrappers that already
set Podman memory or CPU quotas in `extraOptions` default to `unlimited`
so their limits remain in effect.  Avoid combining manual limits with a
limited profile.  A launcher `--profile` overrides the wrapper's choice.

Set `networkPolicy` to choose a wrapper default.  `hostPorts`, `ports` and
`allowedEndpoints` supply per-policy defaults.  Runtime options append to
these lists.  Offline ignores all three lists.  Restricted ignores published
ports and internet ignores approved endpoints.  A legacy `network = "none"`
selects offline and `allowLan = true` selects unrestricted.  Filtered
policies require the standard pasta transport.  Protected network modes
reject extra raw Podman options apart from the standard passwd flag and
single-argument memory or CPU limits.

Custom images usually need a build.  Linux can build them directly; macOS uses the Podman VM or a Linux builder.

## 🍎 macOS

On macOS, Podman runs Linux containers inside a lightweight VM (`podman machine`).  The container image, and everything in it, is exactly the same Linux image; only the launcher runs natively on the Mac.  Setup is as follows:

1. Install Podman and start a machine.  The launcher uses the host's `podman` (the client must match the machine's server version), so Nix does not provide it on macOS:

   ```sh
   brew install podman
   podman machine init
   podman machine start
   ```

2. For registry apps, Podman pulls the pinned Linux image.  For archive apps, let Nix substitute the Linux image or build it in the VM.  Either add yourself to `trusted-users` in `/etc/nix/nix.conf` (then restart the nix daemon) and run with `--accept-flake-config`, or add the substituters and keys from `nix/caches.nix` to `/etc/nix/nix.conf` directly.

3. Run botille from a project directory under `/Users` — the podman machine only shares `/Users`, `/private`, `/tmp`, `/var/folders`, and `/Volumes` with the VM.

   ```sh
   nix run --accept-flake-config 'github:mjaskelioff/botille'
   ```

### macOS limitations

- Filtered networking requires a running rootless Podman machine and SSH access through `podman machine ssh`.  Botille checks the selected connection against the machine before installing rules.  An arbitrary remote Podman socket cannot provide this check.
- **Archives missing from the cache need a Linux build**.  A Mac cannot build Linux derivations natively.  Custom images need cache publication or a build in the Podman VM.  `scripts/mac-build-image.sh` builds the image inside the podman machine and prints the (sudo) command that imports it into the host store.

## ⚙️ How it works

1. **Launcher** checks the selected Podman backend and loads the archive or pulls the pinned digest if absent.  Pruning images or resetting the machine is handled on the next launch.
2. **Network setup** creates the requested network and verifies any filter on the Linux backend before starting the command.  See [network policy](#network-policy).
3. **Entrypoint** serializes image updates, copies missing store paths, adds their registrations to the existing database, retains a GC root for each image version, and runs home-manager activation
4. **Container starts** with your project at `/work/<name>-<hash>`, tools on `$PATH` and DNS set by the selected policy.

### Volumes

Direct editing uses the mounts below.  See [workspace modes](#workspace-modes)
for disposable storage.

| Mount | Podman volume | Purpose |
|---|---|---|
| `/work/<name>-<hash>` | bind: physical host `$PWD` | Project files (read-write) |
| `/home/user` | `botille-home-<key>` | Local credentials, settings and history |
| `/var/nix-store` | `botille-nix-<key>` | Nix store and installed packages |
| Helper only | `botille-identity-<agent>-<name>` | One explicitly selected login |

Each launch gets private `/tmp`, `/var/tmp`, `~/tmp`, `~/.codex/tmp` and `~/.cache` directories, including the Python and npm caches.  Podman removes these files when the session ends.  Existing files under those paths in the home volume stay on disk, hidden by the session mounts.  An explicit mount at one of those paths takes precedence.

The key is the 16-digit workspace hash with an optional agent and identity
suffix.  Set `volumePrefix` in a wrapper to replace the default `botille`
prefix.  Explicit mounts at `/home/user` or `/var/nix-store` override
the matching default and can reintroduce sharing.  Named identities and
migration require managed volumes.  Use `podman volume ls` to list them.

### Disk usage

Each home has its own Nix store so a collection sees the right profile
roots.  The first launch of a project or identity copies the image store
and may use several GiB.  Development dependencies can also be duplicated.
Removing a checkout does not remove its volumes.

Botille tracks each variant separately.  It leaves registry images in Podman and keeps the current and previous archive tags for rollback.  It removes older tracked tags only after checking that their image IDs still match and no running or stopped container uses them.  On the first launch with this feature, Botille can recognize one previous version in the default store.  If several older versions are present, it leaves them alone.

The launcher tries to collect the Nix store on an image change and whenever Podman has less than **30 GiB** free.  Set `BOTILLE_MIN_FREE_GIB` on the host to change the threshold.  Zero disables the low-space trigger.  If another container uses the named store volume, Botille retries on a later launch.  Collection releases older image roots and removes unrooted paths, including some development dependencies.  Later builds may need to download them again.  Nix keeps packages referenced by installed profiles.

To collect the current project's store, close its other sessions and run
`botille --gc` from that project.  For a named identity use, for example,
`botille --identity codex:work --gc`.  Other projects are unaffected.

On macOS, if space is low and the selected rootless VM can write to the Mac's `/private/tmp`, Botille expands the archive there and uses that directory for Podman's temporary files.  The VM still needs room for the installed image and new Nix store paths.

After a successful export, `scripts/mac-build-image.sh` trims the separate `botille-build` store towards **10 GiB**.  Set `BOTILLE_BUILD_CACHE_GIB` to change this target.  The last exported archive of each variant and other rooted paths stay available even if they exceed the target.  The host's `.botille-image-cache` is separate and can be deleted after import.

## 🛡️ Security

The primary security boundary is the **rootless Podman container**.  Direct editing gives the command write access to your checkout.  Choose a [workspace mode](#workspace-modes) before running unfamiliar code.  Explicit sharing options expose additional paths.  The default [network policy](#network-policy) allows public IPv4 on Linux and macOS.  Use `--network offline` when a command needs no external access.

Claude Code's permission rules (`~/.claude/settings.json`) provide a secondary, **advisory** layer. `Read` denies for credential paths (`.ssh`, `.aws`, `.gnupg`, etc.) are enforced by the Read tool. `Bash` deny rules match on literal argument strings only — they do not survive shell expansion or variable indirection, so they prevent accidental access but are not a hard boundary.

**Do not rely on the permission rules to protect secrets.** Keep sensitive files out of the bind-mounted working directory, and treat anything inside the container as potentially visible to the agent.

See [DESIGN.md](DESIGN.md) for the full threat model.

## 🔧 Troubleshooting

- **First run is slow** — Nix store is copied to the persistent volume. Subsequent runs reuse it.
- **`podman load` fails with `copy_file_range: is a directory`**: that image already exists.  The launcher checks its immutable tag before loading.  For manual loading, remove only the tag you intend to reload first.
- **macOS reports `Required system: aarch64-linux`**: the exact image is missing from the readable caches.  Run `bash ~/git/botille/scripts/mac-build-image.sh ~/git/botille`, then run the import command it prints.  Retry Botille from your project directory.
- **Old image versions consume space**.  See [Disk usage](#disk-usage) for automatic cleanup, `--gc` and storage settings.
- **Old volumes**.  Keep `botille-home` and `botille-nix` for rollback.  Check the exact project and identity before removing any named volume.

## CI image publication

The **Publish images** workflow runs on manual dispatch or a branch
push whose head commit message contains `[publish-images]`.  It builds
each variant on native AMD64 and ARM64 runners.  It tests the archive
offline, pushes to `ghcr.io/<owner>/<repository>`, verifies each returned
digest, pulls by digest and repeats the offline test.  Each
`<variant>-<commit>` tag names an index checked against the two platform
manifests.  The workflow also tests the candidate pins through the
Codex and full launchers on both platforms.

Select a successful run of the intended revision in this repository.
Run `python3 scripts/pin-images.py RUN_ID` with GitHub CLI authenticated.
It downloads the `image-release` artifact, checks the workflow, source
revision, repository, variants and digest format and writes
`nix/images.json`.  Review the diff and commit the pins separately.
For the size and timing data, download the same artifact with
`gh run download RUN_ID -n image-release -D RELEASE_DIR` and open
`measurements.json`.  Registry updates are independent of weekly lockfile
updates.  A pin can refer to an earlier lockfile.

### Nix archives

The check workflow builds both Linux architectures.  The automatic lockfile update publishes its commit only after checks and explicit Cachix uploads succeed for both images; it does not depend on a subsequent push workflow.

Configure `CACHIX_AUTH_TOKEN` with write access to the target cache.  This fork uses `mjaskelioff-botille`.  Set the repository variable `CACHIX_CACHE` to the personal cache name.  CI does not upload to the upstream cache.  Add the personal cache URL and public key to `nix/caches.nix` and the literal `nixConfig` in `flake.nix` so launchers and VM builds can read it.  Without both settings, ordinary checks still run, while automatic lockfile publication fails with a clear error.  Workflows in a new fork must also be enabled in GitHub Actions.
