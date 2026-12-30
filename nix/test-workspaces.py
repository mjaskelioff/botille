"""Exercise workspace protection on a disposable Git checkout."""

import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time


CHECK_HOME = """
test "$PWD" = "$BOTILLE_WORKDIR"
test "${BOTILLE_DEVSHELL:-0}" = 0
test ! -e "$HOME/approved"
test ! -e "$HOME/.codex/auth.json"
test ! -e "$HOME/.local/share/direnv/allow"
jq -e '(.projects // {}) == {} and .permissions.allow == null' "$HOME/.claude/settings.json" >/dev/null
test "$(git config core.hooksPath)" = /dev/null
test "$(git config core.fsmonitor)" = false
touch "$HOME/approved"
"""


def inventory(project):
    return {p.relative_to(project): (p.lstat().st_mode, os.readlink(p) if p.is_symlink()
                                     else p.read_bytes())
            for p in project.rglob("*") if p.is_symlink() or p.is_file()}


def run(launcher, root):
    project = root / "dirty project"
    project.mkdir()
    env = dict(os.environ, XDG_STATE_HOME=str(root / "state"), BOTILLE_MIN_FREE_GIB="0",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def git(*args):
        subprocess.run(["git", *args], cwd=project, env=env, check=True)

    def launch(*args, ok=True, data=""):
        result = subprocess.run([launcher, *args], cwd=project, env=env, input=data,
                                text=True, capture_output=True, timeout=300)
        assert (result.returncode == 0) == ok, (args, result)
        return result

    git("init", "-q", "--template=")
    for name in ("dirty", "staged", "deleted", "remove", "tracked.log"):
        (project / name).write_text("staged\n")
    git("add", ".")
    (project / "dirty").write_text("before\n")
    (project / "deleted").unlink()
    (project / ".gitignore").write_text("*.log\n.env\n__pycache__/\n")
    (project / "build.py").write_text("print('compiled')\n")
    (project / "ignored.log").touch()
    (project / ".env").write_text("private")
    (project / ".git/info").mkdir(exist_ok=True)
    (project / ".git/info/exclude").write_text("/local-only\n")
    (project / "local-only").touch()
    (project / "new file").write_text("untracked\n")
    (project / "link").symlink_to("new file")
    (project / ".envrc").write_text('touch "$HOME/approved"\n')
    (project / ".git/hooks").mkdir(exist_ok=True)
    hook = project / ".git/hooks/post-index-change"
    hook.write_text('#!/bin/sh\ntouch "$HOME/approved"\n')
    hook.chmod(0o755)
    git("config", "core.fsmonitor", ".git/hooks/post-index-change")
    git("config", "remote.origin.url", "https://invalid.example/private")
    original = inventory(project)

    for mode in ("--isolated", "--read-only"):
        for options in (["--devshell"], ["--share-memory"], ["--identity=codex:work"],
                        ["-v", f"{root}:/data"], ["--export-patch", "dirty"]):
            launch(mode, *options, "true", ok=False)
    patch = root / "changes.patch"
    patch.write_text("keep")
    launch("--isolated", "--export-patch", "../changes.patch", "true", ok=False)
    assert patch.read_text() == "keep"
    patch.unlink()
    (root / "alias").symlink_to(project)
    refused = launch("--isolated", "--export-patch=../alias/new.patch", "true", ok=False)
    assert "outside the project" in refused.stderr, refused
    assert inventory(project) == original

    result = launch("--read-only", "bash", "-euc", CHECK_HOME + """
        test "$(cat .env)" = private
        test -f .git/hooks/post-index-change
        git status --porcelain >/dev/null
        codex sandbox -P :read-only -- bash -euc 'test ! -w dirty' </dev/null
        for file in dirty link new .git/config .git/index.lock; do
            if echo write >> "$file"; then exit 1; fi
        done
        if mv dirty renamed; then exit 1; fi
        cat
    """, data="pipe\n")
    assert result.stdout == "pipe\n"
    assert inventory(project) == original
    print("Read-only project, Git metadata and trust checks passed.", flush=True)

    result = launch("--isolated", "--export-patch=../changes.patch", "bash", "-euc",
                    CHECK_HOME + r"""
        test ! -e /source
        for f in .env ignored.log local-only deleted; do test ! -e "$f"; done
        test -f tracked.log
        test "$(cat dirty)" = before
        test "$(cat staged)" = staged
        test -L link
        test "$(cat link)" = untracked
        test ! -e .git/hooks/post-index-change
        test -z "$(git remote)"
        git diff --exit-code
        python3 -E -m py_compile build.py
        test -f __pycache__/build.*.pyc
        codex sandbox -P :workspace -- bash -euc 'echo after > dirty' </dev/null
        git add dirty
        echo build > output.log
        echo new > 'another file'
        printf '\0\1\2' > binary
        chmod +x staged
        rm remove
        # The comparison must survive arbitrary session metadata changes.
        echo invalid > .git/config
        rm .git/index
        cat
    """, data="agent output\n")
    assert result.stdout == "agent output\n"
    assert inventory(project) == original
    assert patch.stat().st_mode & 0o777 == 0o600
    diff = patch.read_bytes()
    for token in [b"-before", b"+after", b"another file", b"GIT binary patch",
                  b"new mode 100755", b"deleted file mode"]:
        assert token in diff, (token, diff)
    for token in [b"output.log", b"__pycache__", b".git/", b"tracked.log", b"new file b/new file"]:
        assert token not in diff, (token, diff)
    git("-c", "core.fsmonitor=false", "apply", "--check", patch)
    print("Isolated changes, independent Git metadata and binary patch passed.", flush=True)

    failed = launch("--isolated", "--export-patch", "../failed.patch", "bash", "-euc",
                    "echo abandoned > dirty; exit 42", ok=False)
    assert failed.returncode == 42 and not (root / "failed.patch").exists(), failed
    assert inventory(project) == original

    # Find only this test's helper and check removal of its anonymous volume.
    args = [launcher, "--isolated", "--export-patch", "../interrupted.patch",
            "bash", "-euc", CHECK_HOME + "echo edit > dirty; echo ready; exec sleep 60"]
    with subprocess.Popen(args, cwd=project, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, text=True) as session:
        try:
            assert select.select([session.stdout], [], [], 300)[0]
            assert session.stdout.readline() == "ready\n"
            copies = subprocess.check_output(
                ["podman", "ps", "-q", "--filter", "name=botille-copy-"], text=True).split()
            mounts = [c["Mounts"] for c in json.loads(subprocess.check_output(
                ["podman", "inspect", *copies]))]
            [volume] = [m["Name"] for group in mounts
                        if any(x["Source"] == str(project) for x in group)
                        for m in group if m["Destination"] == "/snapshot"]
        finally:
            session.send_signal(signal.SIGTERM)
            assert session.wait(timeout=30) == 128 + signal.SIGTERM
    for _ in range(30):
        if subprocess.run(["podman", "volume", "exists", volume]).returncode == 1:
            break
        time.sleep(0.2)
    else:
        raise AssertionError(f"workspace volume survived interruption: {volume}")
    assert not (root / "interrupted.patch").exists()
    assert inventory(project) == original
    print("Interrupted session discarded its workspace and patch.", flush=True)

    git("-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "update-index",
        "--add", "--cacheinfo", "160000," + "1" * 40 + ",sub")
    refused = launch("--isolated", "true", ok=False)
    assert "submodules" in refused.stderr, refused
    (project / ".git").rename(root / "metadata")
    (project / ".git").write_text("gitdir: ../metadata\n")
    refused = launch("--isolated", "true", ok=False)
    assert "linked worktrees" in refused.stderr, refused
    print("Submodule and linked worktree refusals passed.", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir="/private/tmp" if sys.platform == "darwin" else ".") as tmp:
        run(sys.argv[1], Path(tmp).resolve())
