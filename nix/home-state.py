"""Run inside an offline helper.  Only the helper mounts the identity volume."""

import fcntl
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile


CREDENTIALS = {
    "codex": ".codex/auth.json",
    "claude": ".claude/.credentials.json",
    "gemini": ".local/state/gemini/.gemini/oauth_creds.json",
    "pi": ".config/pi/auth.json",
}
HOME = Path("/project-home")
LOGIN = Path("/identity/credential.json")
LEGACY = Path("/legacy")


def checked(path):
    # All paths start at a dedicated mount.  Never dereference a link from
    # one volume into another, even for a preview or a broken destination.
    if any(p.is_symlink() for p in [path, *path.parents]):
        raise ValueError("refusing a symlink in the home or identity volume")
    return path


def read(path):
    try:
        fd = os.open(checked(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as source:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("expected a regular credential file")
        data = source.read(4 * 1024 * 1024 + 1)
    if len(data) > 4 * 1024 * 1024 or not isinstance(json.loads(data), dict):
        raise ValueError("invalid credential file")
    return data


def replace(path, data, *, overwrite=True):
    checked(path)
    if data is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            if isinstance(data, Path):
                with data.open("rb") as source:
                    shutil.copyfileobj(source, out)
            else:
                out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if overwrite:
            os.replace(tmp, path)
        else:
            os.link(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def lock(directory, *, wait=False):
    # Lock the mount itself.  A rename of the credential must not drop the lock.
    fd = os.open(directory, os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise RuntimeError("home or identity is busy.  Retry after the other operation finishes.")
    return fd


def exchange(agent):
    # Hold the project lock through the command.  Different projects may
    # use the same login concurrently.  Only serialize checkout and refresh.
    lock(HOME)
    local = HOME / CREDENTIALS[agent]
    shared = lock(LOGIN.parent, wait=True)
    original = read(LOGIN)
    os.close(shared)
    replace(local, original)
    print("ready", flush=True)
    if sys.stdin.readline().strip() != "finish":
        raise RuntimeError("session interrupted.  No login changes were published.")
    updated = read(local)
    if updated != original:
        lock(LOGIN.parent, wait=True)
        current = read(LOGIN)
        if current != original and current != updated:
            raise RuntimeError("another project changed the login.  Kept its version.  "
                               "Retry authentication if necessary.")
        replace(LOGIN, updated)
    local.unlink(missing_ok=True)


def project_files(workdir):
    # Claude keys each project by its munged working directory.
    project = workdir.replace("/", "-").replace("_", "-")
    base = checked(LEGACY / ".claude/projects" / project)
    for path in sorted(base.rglob("*")):
        if checked(path).is_file():
            yield path
    # Codex shares a sessions tree and index.  Only import individual
    # rollouts whose own session metadata names this exact workspace.
    sessions = checked(LEGACY / ".codex/sessions")
    for path in sorted(sessions.rglob("rollout-*.jsonl")):
        if not checked(path).is_file():
            continue
        with path.open("rb") as source:
            try:
                first = json.loads(source.readline(4 * 1024 * 1024))
            except (ValueError, UnicodeError):
                continue
        if (isinstance(first, dict) and first.get("type") == "session_meta"
                and isinstance(first.get("payload"), dict)
                and first["payload"].get("cwd") == workdir):
            yield path


def migrate(workdir, agent, apply):
    if apply:
        lock(HOME)
        if agent:
            lock(LOGIN.parent)
    copied = skipped = 0
    for source in project_files(workdir):
        target = checked(HOME / source.relative_to(LEGACY))
        if target.exists():
            skipped += 1
            continue
        if apply:
            replace(target, source, overwrite=False)
        copied += 1
    print(f"Project files {'copied' if apply else 'to copy'}: {copied}.  Existing files skipped: {skipped}.")
    if agent:
        source = read(LEGACY / CREDENTIALS[agent])
        if agent == "claude" and source is None:
            source = read(LEGACY / ".config/claude/.credentials.json")
        if checked(LOGIN).exists():
            result = "already exists, skipped"
        elif source is None:
            result = "absent in the old home"
        elif apply:
            replace(LOGIN, source, overwrite=False)
            result = "copied"
        else:
            result = "available to copy"
        print(f"{agent} login: {result}.")


if __name__ == "__main__":
    os.umask(0o077)
    action, agent, workdir = sys.argv[1:]
    try:
        if action == "exchange":
            exchange(agent)
        else:
            migrate(workdir, agent, action == "apply")
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(f"botille: {error}")
