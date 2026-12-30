"""Coordinate an offline snapshot helper and the ordinary foreground client."""

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid


SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


def interrupt(signum, frame):
    raise SystemExit(128 + signum)


def foreground(args, name):
    # An attached Podman client can forward TERM to a PID 1 that ignores
    # it.  Stop this session on the backend, and remember the interruption
    # even if the command catches the signal and returns success.
    cancelled = 0

    def cancel(signum, frame):
        nonlocal cancelled
        cancelled = signum

    for sig in SIGNALS:
        signal.signal(sig, cancel)
    try:
        with subprocess.Popen(["podman", *args]) as session:
            while session.poll() is None:
                if cancelled:
                    subprocess.run(["podman", "stop", "--time", "3", "--ignore", name],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
                try:
                    session.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    continue
    finally:
        for sig in SIGNALS:
            signal.signal(sig, interrupt)
    return 128 + cancelled if cancelled else session.returncode


def destination(path, project):
    # Resolve existing parent links, but never follow the final component.
    target = Path(path)
    parent = target.parent.resolve(strict=True)
    if not parent.is_dir() or any(p.samefile(project) for p in [parent, *parent.parents]):
        raise ValueError("patch destination must be outside the project")
    target = parent / target.name
    if target.exists() or target.is_symlink():
        raise ValueError(f"patch destination already exists: {target}")
    return target


def export(helper, target):
    # The helper's stdout is separate from the terminal.  Publish only a
    # complete patch, and never overwrite a concurrently created file.
    with tempfile.NamedTemporaryFile(dir=target.parent) as temp:
        helper.stdin.write(b"export\n")
        helper.stdin.close()
        shutil.copyfileobj(helper.stdout, temp)
        if helper.wait():
            raise RuntimeError("patch export failed")
        temp.flush()
        os.link(temp.name, target)
    print(f"botille: wrote {target}", file=sys.stderr)


def run(script, image, source, workdir, patch, memory, cpus, *command):
    target = destination(patch, source) if patch else None
    meta = Path(source, ".git")
    if meta.is_symlink() or not meta.is_dir():
        raise ValueError("--isolated requires a Git root with its own .git directory "
                         "(linked worktrees and submodule checkouts are unsupported)")
    limits = [f"--memory={memory}m", f"--cpus={cpus}"] if int(memory) else []
    name = "botille-copy-" + uuid.uuid4().hex
    # Podman owns the anonymous volume.  The helper outlives the session
    # and removes the volume on exit, including when its stdin closes.
    prepare = ["podman", "run", "--rm", "-i", "--name", name, "--pull=never", *limits,
               "--network=none", "--userns=keep-id:uid=1000,gid=1000", "--passwd=false",
               "--security-opt=label=disable", "--security-opt=no-new-privileges",
               "--cap-drop=ALL", "--log-driver=none", "-v", f"{source}:/source:ro",
               "-v", "/snapshot", "--entrypoint", "/bin/python3", image, "-I", "-c",
               Path(script).read_text()]
    with subprocess.Popen(prepare, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          start_new_session=True) as helper:
        if helper.stdout.readline() != b"ready\n":
            raise RuntimeError("could not prepare isolated workspace")
        mounts = json.loads(subprocess.check_output(
            ["podman", "inspect", "--format", "{{json .Mounts}}", name]))
        [volume] = [m["Name"] for m in mounts
                    if m["Destination"] == "/snapshot" and m["Type"] == "volume"]
        # Keep Linux's --hooks-dir before 'run'.  The session receives only
        # the workspace volume, never the source or the export destination.
        args = list(command)
        pos = args.index("run") + 1
        session_name = "botille-session-" + uuid.uuid4().hex
        args[pos:pos] = ["--name", session_name, "-v", f"{volume}:{workdir}"]
        status = foreground(args, session_name)
        if status == 0 and target:
            export(helper, target)
        return status if status >= 0 else 128 - status


if __name__ == "__main__":
    for sig in SIGNALS:
        signal.signal(sig, interrupt)
    try:
        sys.exit(run(*sys.argv[1:]))
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(f"botille: {error}")
