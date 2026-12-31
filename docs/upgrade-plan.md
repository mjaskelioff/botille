# Botille upgrade plan

The project owns durable work.  A session owns its processes and scratch
files.  Sharing anything else should be a choice the user can see and
change.  Keep the single-command launcher, rootless Podman, Nix-built
Linux images, stable workspace paths and nested agent sandboxes.

Each stage should be independently usable.  Test changes to the launcher
with disposable volumes and a separate state directory.  Keep existing
volumes, user-created GC roots and the previous working image available
for rollback.  Check a real Apple silicon launch as well as the Linux
checks before declaring a stage verified on both platforms.

## 1. Resource limits and session monitoring

Add review, standard and heavy profiles.  Set memory and CPU limits on
the selected Podman backend, coordinate Nix build parallelism and leave
headroom on small machines.  Allow a wrapper or a single invocation to
opt out.  Label sessions so the launcher can report live usage without
maintaining a second inventory or recording prompts.

Check the effective cgroup limits inside the container.  Run two projects
with the same name and different profiles.  Confirm that the monitor
identifies them, omits unrelated containers and drops finished sessions.
Exercise piped commands, garbage collection and nested sandboxes.  Treat
per-session limits and a shared VM budget as distinct guarantees.

## 2. Project homes and explicit identities

Use the existing workspace identity to select a project home.  Separate
agent logins from transcripts, mutable settings and history.  Share only
selected identities and read-only instructions.  Replace the default Git
credential store.  Document what each supported agent needs to retain,
including credential refresh.

Provide a preview and opt-in migration from the shared home.  Keep the
original volume intact.  Verify that two projects can share a login
without reading each other's history, that an untrusted checkout gets
neither, and that the old launcher still works.

## 3. Read-only and isolated workspaces

Keep direct editing available.  Add a read-only mount for inspection and
a disposable copy for builds and edits.  Define what happens to local
changes, ignored files, submodules and linked worktrees before copying.
Make patch export explicit and keep host write access out of both modes.

Test attempted writes to project files and Git metadata, interrupted
sessions, patch export and project-specific trust decisions.  Do not
automatically run project hooks or approve a devshell in an untrusted copy.

## 4. Network policy across platforms

Enforce policy on the Linux side of the connection, including the Podman
machine on macOS.  Start with offline and internet access without LAN
access.  Add explicit host-port exceptions, unrestricted access and a
restricted mode for approved endpoints.  Define the proxy and DNS policy
before offering the restricted mode.

Test permitted and denied connections on both backends, including IPv6,
DNS and host services.  Refuse a requested restriction when enforcement
is unavailable.  Preserve an explicit way to run on older backends.

## 5. Smaller images and distribution

Factor out common tools, generate agent-specific images and keep the full
image.  Publish both Linux architectures, pin registry digests in the
launcher and retain the Nix build and archive route for local variants.

Compare download size, peak disk use, cold import and warm startup with
the existing image.  Test an offline restart, a missing digest, rollback
and each agent's normal entrypoint before changing the default.

## 6. Consolidate the launcher

Move host-side argument parsing, resource selection, storage and Podman
invocation into one Python program configured by Nix.  Keep the flake
interface and the separation between launcher options and agent arguments.

Compare old and new invocations with the recording backend.  Require
equivalent terminal behaviour, piped output, signals, exit codes, mounts
and maintenance decisions.  Retain the old launcher during comparison.

## 7. Prototype a managed development store

Test a Linux Nix daemon with a read-only store view for clients and
separate stores for projects that do not trust each other.  Investigate
how image paths, new build outputs, profiles and GC roots become visible
to running clients.  Keep the prototype separate from user data.

Adopt it only if rootless builds, concurrent devshells, offline starts,
updates, rollback, collection and nested sandboxes work on both platforms.
Compare disk usage and startup time.  Keep the existing store if the
prototype cannot simplify startup and reduce privileges without losing
those behaviours.

**Decision**.  Keep the existing store.  In the [offline experiment](managed-store.md),
collection through the daemon broke a link that the current store preserved.
