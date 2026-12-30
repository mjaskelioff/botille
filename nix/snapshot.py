"""Build and compare an isolated working tree in an offline Podman helper."""

import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile


def copy_entry(source, target):
    """Copy a regular file or the link itself, never a link's referent."""
    mode = source.lstat().st_mode
    target.parent.mkdir(parents=True, exist_ok=True)
    if stat.S_ISLNK(mode):
        target.symlink_to(os.readlink(source))
    elif stat.S_ISREG(mode):
        with source.open("rb") as inp, target.open("xb") as out:
            shutil.copyfileobj(inp, out)
        target.chmod(0o755 if mode & stat.S_IXUSR else 0o644)
    else:
        raise ValueError(f"unsupported file type: {source}")


def snapshot(source, work, private):
    # Read the index and ignore rules in a clean Git directory.  Never use
    # the checkout's configuration, object store, remotes or hooks.
    meta = source / ".git"
    if meta.is_symlink() or not meta.is_dir():
        raise ValueError("missing .git directory on the Podman backend")
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    subprocess.run(["git", "init", "-q", "--template=", private],
                   env=env, check=True)
    private = private / ".git"
    git = ["git", "--git-dir", private, "-c", "core.hooksPath=/dev/null",
           "-c", "core.fsmonitor=false"]
    for name in ("index", "info/exclude"):
        path = meta / name
        if path.parent.is_symlink() or path.is_symlink():
            raise ValueError(f"refusing symlink in .git/{name}")
        if path.exists():
            copy_entry(path, private / name)

    def files(*args):
        output = subprocess.check_output([*git, "--work-tree", source, "ls-files",
                                          "-z", *args], cwd=source, env=env)
        return os.fsdecode(output).split("\0")[:-1]

    paths = set(files("--others", "--exclude-standard"))
    for record in files("--stage"):
        details, name = record.split("\t", 1)
        if details.startswith("160000 "):
            raise ValueError(f"submodules are unsupported in --isolated: {name}")
        paths.add(name)
    for name in sorted(paths):
        rel = Path(name)
        if rel.is_absolute() or ".." in rel.parts or ".git" in rel.parts or name.endswith("/"):
            raise ValueError(f"unsafe path or nested repository: {name!r}")
        original = source / rel
        if any((source / parent).is_symlink() for parent in rel.parents):
            raise ValueError(f"refusing to traverse a symlink: {name!r}")
        try:
            original.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue  # Deleted in the working tree.
        if not original.is_symlink() and original.is_dir():
            continue  # A tracked file was replaced by a directory.
        copy_entry(original, work / rel)

    # Start a new index with the exact bytes copied, including tracked
    # files matching ignore rules.  Keep the comparison index and objects
    # private even if the agent replaces the entire .git directory.
    (private / "index").unlink(missing_ok=True)
    (private / "info").mkdir(exist_ok=True)
    (private / "info/attributes").write_text("* -text -filter -ident -working-tree-encoding\n")
    git.extend(["--work-tree", work])
    subprocess.run([*git, "add", "-f", "-A", "--", "."], cwd=work, env=env, check=True)
    tree = subprocess.check_output([*git, "write-tree"], cwd=work, env=env).strip()
    shutil.copytree(private, work / ".git")
    print("ready", flush=True)
    if sys.stdin.readline() == "export\n":
        # Force a full comparison even if a tool restored sizes and mtimes.
        (private / "index").unlink()
        subprocess.run([*git, "read-tree", tree], cwd=work, env=env, check=True)
        subprocess.run([*git, "add", "-A", "--", "."], cwd=work, env=env, check=True)
        subprocess.run([*git, "diff", "--cached", "--binary", "--no-ext-diff",
                        "--no-textconv", tree, "--"], cwd=work, env=env, check=True)


if __name__ == "__main__":
    try:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot(Path("/source"), Path("/snapshot"), Path(tmp))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"botille: cannot prepare or compare workspace: {error}")
