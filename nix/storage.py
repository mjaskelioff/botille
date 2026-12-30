"""Prepare the selected Podman backend before starting a Botille session."""

import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlparse


GIB = 1024**3
NIX_HASH = r"[0-9a-df-np-sv-z]{32}"


def query(*args):
    return subprocess.check_output(["podman", *args], stdin=subprocess.DEVNULL, text=True).strip()


def exists(image):
    status = subprocess.run(["podman", "image", "exists", image],
                            stdin=subprocess.DEVNULL).returncode
    if status not in (0, 1):
        raise RuntimeError(f"cannot check image {image}")
    return status == 0


def ensure_registry(image, architecture, present):
    if not re.fullmatch(r"[a-z0-9.-]+(:[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}", image):
        raise RuntimeError("expected a registry image pinned by SHA-256 digest")
    if not present:
        print(f"botille: pulling {image}", file=sys.stderr)
        subprocess.run(["podman", "pull", "--platform", f"linux/{architecture}", image],
                       stdin=subprocess.DEVNULL, stdout=sys.stderr, check=True)
    # Check the selected backend even on a warm start.  Never resolve a tag
    # or consult the registry to decide whether a cached image is current.
    platform, digests = query("image", "inspect", "--format",
                              "{{.Os}}/{{.Architecture}} {{json .RepoDigests}}", image).split(" ", 1)
    if platform != f"linux/{architecture}" or image not in (json.loads(digests) or []):
        raise RuntimeError(f"expected {image} for linux/{architecture} on the selected backend")


def inspect(image):
    """Identify the image and its original entrypoint before overriding it."""
    output = query("image", "inspect", "--format", "{{.Id}} {{json .Config.Entrypoint}}", image)
    identity, command = output.split(" ", 1)
    args = json.loads(command)
    if not isinstance(args, list) or len(args) != 1 or not re.fullmatch(
            rf"/nix/store/{NIX_HASH}-entrypoint\.sh", args[0]):
        raise RuntimeError(f"unexpected Botille entrypoint for {image}")
    return {"tag": image, "id": identity, "entrypoint": args[0]}


def legacy_history(image, volume):
    # dockerTools timestamps do not identify the most recently used image.
    # Only adopt a single unambiguous predecessor on the default store.
    if volume != "botille-nix" or not re.fullmatch(rf"botille:{NIX_HASH}", image):
        return []
    tags = query("images", "--format", "{{.Repository}}:{{.Tag}}", "localhost/botille")
    others = [tag.removeprefix("localhost/") for tag in tags.splitlines()
              if re.fullmatch(rf"localhost/botille:{NIX_HASH}", tag)
              and tag != f"localhost/{image}"]
    if len(others) == 1:
        try:
            return [inspect(others[0])]
        except (ValueError, RuntimeError, subprocess.CalledProcessError):
            pass
    return []


def storage():
    info = query("info", "--format",
                 "{{.Store.GraphRootAllocated}} {{.Store.GraphRootUsed}} {{.Store.GraphRoot}}")
    total, used, path = info.split(" ", 2)
    return int(total) - int(used), path


def selected_machine():
    # Never import into a different VM from the one the remote client uses.
    if os.environ.get("CONTAINER_HOST"):
        return None
    name = os.environ.get("CONTAINER_CONNECTION")
    for conn in json.loads(query("system", "connection", "list", "--format", "json")):
        selected = conn["Name"] == name if name else conn["Default"]
        if not selected:
            continue
        uri = urlparse(conn["URI"])
        if not conn.get("IsMachine") or uri.hostname != "127.0.0.1" or uri.username == "root":
            return None
        machine = conn["Name"]
        config = json.loads(query("machine", "inspect", machine))[0]
        ssh = config["SSHConfig"]
        if (uri.port == ssh["Port"] and uri.username == ssh["RemoteUsername"]
                and not config["Rootful"]):
            return machine
    return None


def expand(archive, free, output=None):
    # gzip's stored size wraps at 4 GiB.  Count the actual bytes and stop
    # before filling either filesystem when staging an unusually large image.
    available = shutil.disk_usage("/private/tmp").free if output else None
    size = 0
    with gzip.open(archive, "rb") as source:
        while chunk := source.read(4 * 1024**2):
            size += len(chunk)
            if size > free:
                raise RuntimeError(f"insufficient Podman storage for the unpacked image "
                                   f"({free / GIB:.1f} GiB free).  Check podman system df -v.")
            if output:
                # The guest loader writes a second set of temporary layers.
                if 2 * size > available:
                    raise RuntimeError("insufficient space in /private/tmp on the Mac "
                                       "for the archive and temporary layers")
                output.write(chunk)


def stage_on_mac(archive, free):
    machine = selected_machine()
    if not machine:
        return False
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="botille-load-") as folder:
        # Verify that the VM sees this particular private directory, including
        # write access, before spending time expanding a multi-GB archive.
        ssh = ["podman", "machine", "ssh", machine]
        probe = Path(folder, "shared")
        check = subprocess.run([*ssh, f"touch {probe}"], stdin=subprocess.DEVNULL)
        if check.returncode or not probe.is_file():
            return False
        print("botille: staging the image on the Mac", file=sys.stderr)
        tar = Path(folder, "image.tar")
        with tar.open("wb") as output:
            expand(archive, free, output)
        subprocess.run([*ssh, f"cd {folder} && TMPDIR={folder} podman load --input {tar}"],
                       check=True, stdin=subprocess.DEVNULL, stdout=sys.stderr)
        return True


def load(image, archive, platform, free, low):
    print(f"botille: loading image from {archive}", file=sys.stderr)
    if free < archive.stat().st_size:
        raise RuntimeError(f"insufficient Podman storage for the image ({free / GIB:.1f} GiB "
                           "free).  Check podman system df -v.")
    try:
        staged = platform == "darwin" and low and stage_on_mac(archive, free)
        if not staged:
            if low:
                expand(archive, free)
            with archive.open("rb") as source:
                subprocess.run(["podman", "load"], stdin=source, stdout=sys.stderr, check=True)
    except subprocess.CalledProcessError:
        # A second launcher can win the import race.
        if not exists(image):
            raise
    if not exists(image):
        raise RuntimeError(f"Podman did not load {image} into the selected backend")


def mounts(flags):
    result = {}
    for index, flag in enumerate(flags):
        if flag == "-v":
            spec = flags[index + 1]
            fields = spec.split(":")
            if len(fields) >= 2:
                result[fields[1]] = spec
    return result


def collect(image, flags, script, scratch, volume, *, explicit):
    """Check Podman references only after the collector holds the startup lock."""
    with tempfile.TemporaryDirectory() as folder:
        cidfile = Path(folder, "cid")
        # Maintenance needs the home for profile roots.  It never needs a
        # project, forwarded ports, a devshell, or network access.
        command = ["podman", "run", "--rm", "-i", "--network=none", "--pull=never",
                   "--security-opt=label=disable", "--security-opt=no-new-privileges",
                   "--cap-add=SYS_ADMIN", "--passwd=false", "--cidfile", str(cidfile)]
        command.extend(flag for flag in flags if flag.startswith("--userns="))
        for destination, spec in mounts(flags).items():
            if destination in ("/home/user", "/var/nix-store"):
                command.extend(["-v", spec])
        command.extend(["--entrypoint", "/bin/bash", image["id"], "-euc", scratch.read_text(),
                        "botille-gc", image["entrypoint"], "bash", "-euc", script.read_text()])
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True) as process:
            allowed = False
            try:
                for line in process.stdout:
                    if line.strip() != "botille: awaiting store check":
                        print(line, end="", file=sys.stderr)
                        continue
                    cid = cidfile.read_text().strip()
                    actual = query("inspect", "--format",
                                   '{{range .Mounts}}{{if eq .Destination "/var/nix-store"}}'
                                   '{{.Name}}{{end}}{{end}}', cid)
                    if not cid or actual != volume:
                        raise RuntimeError("could not verify the Nix store volume")
                    users = query("ps", "-aq", "--no-trunc", "--filter", f"volume={volume}")
                    allowed = users == cid
                    process.stdin.write("collect\n" if allowed else "cancel\n")
                    process.stdin.flush()
            finally:
                process.stdin.close()
            status = process.wait()
            if not allowed and status == 75 and not explicit:
                print("botille: deferring collection while the store is in use", file=sys.stderr)
                return False
            if not allowed or status:
                raise RuntimeError(f"collection failed.  Check podman ps -a --filter volume={volume}")
    return True


def prune(current, history):
    # Never retire an unrelated tag, or one that was reassigned since launch.
    # Podman checks references again during non-forced removal.
    keep = [current]
    for old in history:
        tag = old["tag"]
        if tag == current["tag"]:
            continue
        try:
            if not exists(tag) or query("image", "inspect", "--format", "{{.Id}}", tag) != old["id"]:
                continue
            if len(keep) >= 2 and not query("ps", "-aq", "--filter", f"ancestor={old['id']}"):
                subprocess.run(["podman", "image", "rm", "--no-prune", tag],
                               stdin=subprocess.DEVNULL, stdout=sys.stderr, check=True)
                continue
        except (RuntimeError, subprocess.CalledProcessError) as error:
            print(f"botille: keeping {tag} after a failed cleanup check: {error}", file=sys.stderr)
        keep.append(old)
    return keep


def prepare(image, archive, script, scratch, explicit, platform, architecture, variant, flags):
    value = os.environ.get("BOTILLE_MIN_FREE_GIB", "30")
    if not value.isdecimal():
        raise ValueError("BOTILLE_MIN_FREE_GIB must be a nonnegative integer")
    threshold = int(value)
    volume = mounts(flags).get("/var/nix-store", "").split(":")[0]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", volume):
        volume = None
    if explicit and not volume:
        raise RuntimeError("--gc requires a named Nix store volume")
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "botille"
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Serialize upgrades, never interactive sessions.  The volume lock and
    # live Podman checks inside collect also cover other clients of the VM.
    with (state / "storage.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        free, graph = storage()
        connection = os.environ.get("CONTAINER_HOST") or os.environ.get("CONTAINER_CONNECTION")
        if not connection and platform == "darwin":
            connection = query("system", "connection", "list", "--format",
                               "{{if .Default}}{{.Name}}{{end}}")
        repository = image.rsplit(":", 1)[0]
        # Preserve the original full archive history.  Switching agents
        # must never retire another agent's rollback image.
        key_parts = [graph, connection, volume, repository]
        if variant != "full":
            key_parts.append(variant)
        backend = json.dumps(key_parts)
        key = hashlib.sha256(backend.encode()).hexdigest()
        path = state / f"{key}.json"
        record = {}
        try:
            record = json.loads(path.read_text())
            history = [item for item in record["images"]
                       if item["tag"].startswith(repository + ":") and item["id"]]
        except FileNotFoundError:
            history = legacy_history(image, volume) if variant == "full" else []
        except (ValueError, KeyError, TypeError, AttributeError):
            print("botille: ignoring invalid image history", file=sys.stderr)
            record, history = {}, []
        previous = history[0] if history else None
        present = exists(image)
        low = free < threshold * GIB

        def try_collect(target):
            try:
                return collect(target, flags, script, scratch, volume, explicit=explicit)
            except (RuntimeError, subprocess.CalledProcessError, OSError) as error:
                if explicit:
                    raise
                print(f"botille: automatic collection deferred: {error}", file=sys.stderr)
                return None

        if not present and (low or explicit) and volume and previous:
            # A full VM can prevent the new image from loading.  Collect
            # with the last working version while it is still available.
            tag = previous["tag"]
            if tag != image and exists(tag) and inspect(tag) == previous:
                if try_collect(previous) and explicit:
                    return
                free, _ = storage()
                low = free < threshold * GIB
        if archive is None:
            ensure_registry(image, architecture, present)
        elif not present:
            load(image, archive, platform, free, low)
        else:
            print("botille: image up to date", file=sys.stderr)
        current = inspect(image)
        if not volume:
            return current["entrypoint"]
        changed = not present or previous != current
        pending = record.get("pending", False)
        if explicit or changed or low or pending:
            result = try_collect(current)
            if result is None:
                # The new image failed to initialize.  Keep the rollback
                # history intact and let the interactive startup report why.
                return current["entrypoint"]
            pending = not result
        if archive is None:
            # A digest can have other tags or be shared with another app.
            # Keep a rollback record without deleting any registry images.
            history = [current] + [old for old in history if old["tag"] != image][:1]
        elif changed or len(history) > 2:
            history = prune(current, history)
        updated = {"images": history, "pending": pending}
        if updated != record:
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(updated))
            temp.replace(path)
        return current["entrypoint"]


if __name__ == "__main__":
    image, archive, script, scratch, explicit, platform, architecture, variant, *flags = sys.argv[1:]
    try:
        entrypoint = prepare(image, Path(archive) if archive else None, Path(script), Path(scratch),
                             explicit == "true", platform, architecture, variant, flags)
        if entrypoint:
            print(entrypoint)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(f"botille: {error}")
