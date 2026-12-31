"""Offline experiment with two local Botille images and only disposable volumes."""

import argparse
from contextlib import ExitStack, contextmanager
import json
import platform
import signal
import statistics
import subprocess
import sys
import time
import uuid


BASE = ["run", "--pull=never", "--network=none", "--security-opt=label=disable",
        "--security-opt=no-new-privileges", "--userns=keep-id:uid=1000,gid=1000",
        "--passwd=false", "--cpus=2", "--memory=4g"]
CLIENT = ["--cap-drop=all", "--entrypoint=/bin/bash"]
PROFILES = ".local/state/nix/profiles"
SOCKET = "/nix/var/nix/daemon-socket"
OFFLINE = "substituters =\nmax-jobs = 1\ncores = 2\nflake-registry = "


def podman(*args, timeout=180):
    result = subprocess.run(["podman", *args], text=True, capture_output=True,
                            stdin=subprocess.DEVNULL, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"podman {args[0]} exited {result.returncode}\n"
                           f"{result.stdout[-1500:]}{result.stderr[-3000:]}")
    return result.stdout.strip()


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def volume(stack):
    name = "botille-experiment-" + uuid.uuid4().hex
    podman("volume", "create", name)
    stack.callback(podman, "volume", "rm", name)
    return name


def mount(volume, subpath, destination, readonly=True):
    options = f"type=volume,src={volume},dst={destination},volume-subpath={subpath}"
    return ["--mount", options + (",ro" if readonly else "")]


class Image:
    def __init__(self, tag):
        info, = json.loads(podman("image", "inspect", "--", tag))
        self.id = info["Id"]
        config = info["Config"]
        self.closure = next(e.split("=", 1)[1] for e in config["Env"]
                            if e.startswith("BOTILLE_IMAGE_CLOSURE="))
        # Exercise the shipped setup on each side of its single bind mount.
        # Fail on a layout change instead of skipping Home Manager activation.
        entry, = config["Entrypoint"]
        script = podman(*BASE, "--rm", *CLIENT, self.id, "-ec", 'cat "$1"', "_", entry)
        self.seed, body = script.split('\nmount --bind "$nix_vol/nix" /nix\n')
        self.start = "set -euo pipefail\nnix_vol=/var/nix-store\n" + body


class Project:
    def __init__(self, stack):
        self.home = volume(stack)
        self.store = volume(stack)
        self.volumes = ["-v", self.home + ":/home/user", "-v", self.store + ":/var/nix-store"]

    def baseline(self, image, *args):
        return podman(*BASE, "--rm", "--cap-add=SYS_ADMIN", "--cap-drop=NET_RAW",
                      *self.volumes, "-e", "NIX_CONFIG=" + OFFLINE, image.id, *args)

    def size(self, image):
        counts = podman(*BASE, "--rm", *CLIENT, *self.volumes, image.id,
                        "-ec", "du -s -B1 /var/nix-store /home/user")
        return sum(int(line.split()[0]) for line in counts.splitlines())

    def seed(self, image):
        podman(*BASE, "--rm", *CLIENT, *self.volumes, image.id, "-ec",
               image.seed + f'\nmkdir -p "$HOME/{PROFILES}" "$nix_vol{SOCKET}"')

    @contextmanager
    def daemon(self, image):
        options = [*mount(self.store, "nix", "/nix", readonly=False),
                   *mount(self.home, PROFILES, "/home/user/" + PROFILES)]
        cid = podman(*BASE, "-d", *CLIENT, *options, "-e", "NIX_CONFIG=" + OFFLINE,
                     image.id, "-ec", "exec nix-daemon")
        try:
            podman("exec", cid, "bash", "-euc", """
                test "$(id -u)" = 1000
                grep -Eq '^CapBnd:[[:space:]]*0+$' /proc/1/status
                for i in {1..100}; do
                    if nix store info --store daemon >/dev/null 2>&1; then exit 0; fi
                    sleep 0.1
                done
                exit 1
            """)
            yield cid
        except Exception:
            print(podman("logs", "--tail=15", cid), file=sys.stderr)
            raise
        finally:
            podman("rm", "--force", "--time=2", cid)

    def client(self, image, *args, detach=False):
        return podman(*BASE, "-d" if detach else "--rm", *CLIENT, "-v", self.home + ":/home/user",
                      *mount(self.store, "nix/store", "/nix/store"),
                      *mount(self.store, SOCKET[1:], SOCKET),
                      "-e", "NIX_REMOTE=daemon", "-e", "NIX_CONFIG=" + OFFLINE,
                      image.id, "-ec", image.start, "botille-client", *args)


# Use tools already in the registered image, with explicit store dependencies.
# Neither derivation needs a flake registry, a checkout or a nixpkgs download.
TOOLS = r"""
    export bashRoot=$(dirname "$(dirname "$(type -P bash)")")
    export coreRoot=$(dirname "$(dirname "$(type -P mkdir)")")
"""

BUILD = TOOLS + r"""
    export projectName=$1
    shift
    nix build --offline --impure --print-out-paths --expr '
        derivation {
            name = builtins.getEnv "projectName";
            system = builtins.currentSystem;
            builder = builtins.storePath (builtins.getEnv "bashRoot") + "/bin/bash";
            args = [ "-ec" "mkdir -p $out/bin; echo $name > $out/bin/name" ];
            PATH = builtins.storePath (builtins.getEnv "coreRoot") + "/bin";
        }
    ' "$@"
"""

SHELL = TOOLS + r"""
    nix develop --offline --impure --expr '
        derivation {
            name = "botille-devshell";
            system = builtins.currentSystem;
            builder = builtins.storePath (builtins.getEnv "bashRoot") + "/bin/bash";
            args = [];
            outputs = [ "out" ];
            sessionTest = "active";
            PATH = builtins.storePath (builtins.getEnv "coreRoot") + "/bin";
        }
    ' --command bash -euc '
        test "$sessionTest" = active
        test ! -e "$1"
        test ! -e ~/.local/state/nix/profiles/example
        touch /tmp/ready
        for i in {1..1800}; do
            test ! -e /tmp/resume || break
            sleep 0.1
        done
        test -e /tmp/resume
        test -s "$1/registration"
        path=$(readlink -f ~/.local/state/nix/profiles/example)
        test "$(cat "$path/bin/name")" = sample
        nix-store --check-validity "$path" "$1" "$BOTILLE_IMAGE_CLOSURE"
    ' _ "$1"
"""

VERSION = ["codex", "--version"]
HIDDEN = ["bash", "-euc", BUILD, "_", "client-only", "--out-link", "/home/user/client-link"]


def timed(label, start, version):
    require(version.startswith("codex-cli "), version)
    print(f"{label}: {time.monotonic() - start:.3f} s, {version}", flush=True)


def warm(label, launch, image):
    samples = []
    for _ in range(3):
        start = time.monotonic()
        version = launch(image, *VERSION)
        require(version.startswith("codex-cli "), version)
        samples.append(time.monotonic() - start)
    print(f"{label} warm: {statistics.median(samples):.3f} s median of three", flush=True)


def baseline(image):
    with ExitStack() as stack:
        project = Project(stack)
        timed("Current cold", time.monotonic(), project.baseline(image, *VERSION))
        warm("Current", project.baseline, image)
        print("Current bytes:", project.size(image), flush=True)
        path = project.baseline(image, *HIDDEN)
        project.baseline(image, "bash", "-euc", """
            nix-store --gc
            test "$(readlink -f ~/client-link)" = "$1"
            test -e ~/client-link/bin/name
        """, "_", path)
        print("Current store retained the home link.", flush=True)


def environment(project, image):
    details = json.loads(project.client(image, "bash", "-euc", """
        test "$(id -u)" = 1000
        grep -Eq '^CapBnd:[[:space:]]*0+$' /proc/self/status
        test ! -e /nix/var/nix/db
        test ! -e /nix/var/nix/gcroots
        for dir in /nix/store /nix/var/nix/daemon-socket; do
            if touch "$dir/probe"; then exit 1; fi
            findmnt -n -o OPTIONS "$dir" | grep -qw ro
        done
        nix-store --check-validity "$BOTILLE_IMAGE_CLOSURE"
        nix store info --json
    """))
    require(details["url"] == "daemon" and details["trusted"] is False, details)
    print("Untrusted Nix client with read-only mounts:", details["version"], flush=True)
    project.client(image, "bash", "-euc", """
        codex sandbox -P :workspace -- bash -euc 'touch good; ! touch ~/bad'
        codex sandbox -P :read-only -- bash -euc 'test -f good; ! touch good'
    """)
    print("Nested workspace and read-only sandboxes passed.", flush=True)


def live_update(project, first, second):
    with ExitStack() as jobs:
        shells = []
        for _ in range(2):
            cid = project.client(first, "bash", "-euc", SHELL, "_", second.closure, detach=True)
            jobs.callback(podman, "rm", "--force", "--time=2", cid)
            shells.append(cid)
        try:
            for cid in shells:
                podman("exec", cid, "bash", "-euc", """
                    for i in {1..300}; do test ! -e /tmp/ready || exit 0; sleep 0.1; done
                    exit 1
                """)
            output = project.client(first, "bash", "-euc", BUILD, "_", "sample", "--no-link",
                                    "--profile", "/home/user/" + PROFILES + "/example")
            project.seed(second)
            for cid in shells:
                podman("exec", cid, "touch", "/tmp/resume")
                require(podman("wait", cid, timeout=30) == "0", "devshell failed")
        except Exception:
            for cid in shells:
                print(podman("logs", "--tail=10", cid), file=sys.stderr)
            raise
    print("Both live devshells saw the new build, profile and image registration.", flush=True)
    return output


def isolation(image, output):
    with ExitStack() as stack:
        other = Project(stack)
        other.seed(image)
        with other.daemon(image):
            other.client(image, "bash", "-euc", """
                test ! -e "$1"
                test ! -e ~/.local/state/nix/profiles/example
                nix-store --check-validity "$BOTILLE_IMAGE_CLOSURE"
                if nix-store --check-validity "$1"; then exit 1; fi
            """, "_", output)
            path = other.client(image, "bash", "-euc", BUILD, "_", "independent", "--no-link")
    print("A second project built independently without the first project's output.", flush=True)
    return path


def collect(project, daemon, image, upgrade, output):
    hidden = project.client(image, *HIDDEN)
    project.client(image, "bash", "-euc", """
        test "$(readlink -f ~/client-link)" = "$1"
        test -e ~/client-link/bin/name
    """, "_", hidden)
    # Test ordinary client GC before doing anything to roots in the daemon.
    # A successful reproduction includes the loss of a still-linked output.
    project.client(image, "bash", "-euc", """
        nix-store --gc
        test -L ~/client-link
        if test -e "$1"; then
            echo "GC retained the home link.  Revisit the adoption decision." >&2
            exit 1
        fi
        test "$(readlink -f ~/.local/state/nix/profiles/example)" = "$2"
        test -e "$2/bin/name"
        nix-store --check-validity "$2" "$3" "$BOTILLE_IMAGE_CLOSURE"
    """, "_", hidden, output, upgrade.closure)
    roots = podman("exec", daemon, "nix-store", "--store", "local", "--gc", "--print-roots")
    for path in (image.closure, upgrade.closure, output):
        require(path in roots, f"no GC root for {path}")
    require(hidden not in roots, "unexpected visibility of client-only root")
    print("Client GC kept both image roots and the profile but broke the client-only home link.",
          flush=True)


def offline_control(project, image):
    # With clients and the daemon stopped, let only the offline collector
    # see the disposable home.  Ignore home configuration during collection.
    podman(*BASE, "--rm", *CLIENT, *mount(project.store, "nix", "/nix", readonly=False),
           "-v", project.home + ":/home/user:ro", "-e", "HOME=/tmp",
           "-e", "XDG_CONFIG_HOME=/tmp", "-e", "NIX_USER_CONF_FILES=/dev/null",
           image.id, "-euc", """
               nix-store --store local --gc
               test -e /home/user/client-link/bin/name
           """)
    print("A stopped-daemon collector with the home mounted read-only kept the link.", flush=True)


def check(first, second):
    require(first.closure != second.closure, "choose images with distinct closures")
    print(f"{platform.system()} Podman client, {first.id[:12]} -> {second.id[:12]}", flush=True)
    baseline(first)
    with ExitStack() as stack:
        project = Project(stack)
        start = time.monotonic()
        project.seed(first)
        with project.daemon(first):
            timed("Managed cold", start, project.client(first, *VERSION))
            warm("Managed", project.client, first)
            print("Managed bytes:", project.size(first), flush=True)
            environment(project, first)
        start = time.monotonic()
        project.seed(first)
        with project.daemon(first) as daemon:
            timed("Managed restart", start, project.client(first, *VERSION))
            output = live_update(project, first, second)
            print("Upgrade:", project.client(second, "claude", "--version"), flush=True)
            other = isolation(first, output)
            project.client(first, "bash", "-euc", 'test ! -e "$1"', "_", other)
            collect(project, daemon, first, second, output)
            project.client(first, *HIDDEN)
        offline_control(project, first)
        start = time.monotonic()
        project.seed(first)
        with project.daemon(first):
            timed("Managed rollback and daemon restart", start, project.client(first, *VERSION))
            project.client(first, "bash", "-euc", """
                test -e ~/client-link/bin/name
                test -e ~/.local/state/nix/profiles/example/bin/name
                nix-store --check-validity "$BOTILLE_IMAGE_CLOSURE" "$1" "$2"
            """, "_", second.closure, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("initial", help="local Codex image")
    parser.add_argument("upgrade", help="local full image")
    args = parser.parse_args()
    require(podman("info", "--format", "{{.Host.Security.Rootless}}") == "true",
            "This experiment requires rootless Podman.")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    check(Image(args.initial), Image(args.upgrade))
