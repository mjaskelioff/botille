"""Exercise migration and project isolation with disposable launcher namespaces."""

from pathlib import Path
import subprocess
import sys
import tempfile


def check_helper(script, root):
    # Exercise the real helper in short-lived processes with temporary
    # directories in place of its three mount points.
    home, other, login, legacy = [root / name for name in ("a", "b", "identity", "legacy")]
    for path in (home, other, login, legacy):
        path.mkdir()
    credential = login / "credential.json"
    credential.write_text('{"token":"old"}')
    entry = """
import importlib.util, sys
from pathlib import Path
script, home, login, legacy, agent = sys.argv[1:]
spec = importlib.util.spec_from_file_location("home_state", script)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.HOME, module.LOGIN, module.LEGACY = map(Path, (home, login, legacy))
if agent == "migrate":
    module.migrate("/work/example", "", True)
else:
    module.exchange(agent)
"""

    def helper(folder, agent):
        return subprocess.Popen([sys.executable, "-IB", "-c", entry, script, folder, credential,
                                 legacy, agent], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)

    with helper(home, "codex") as first, helper(other, "codex") as second:
        for proc in (first, second):
            assert proc.stdout.readline().strip() == "ready"
        with helper(home, "codex") as busy:
            assert "busy" in busy.communicate(timeout=10)[1] and busy.returncode
        (home / ".codex/auth.json").write_text('{"token":"first"}')
        (other / ".codex/auth.json").write_text('{"token":"second"}')
        first.communicate("finish\n", timeout=10)
        assert first.returncode == 0
        assert "another project" in second.communicate("finish\n", timeout=10)[1] and second.returncode
        assert credential.read_text() == '{"token":"first"}'
    for agent, relative in [("claude", ".claude/.credentials.json"),
                            ("gemini", ".local/state/gemini/.gemini/oauth_creds.json"),
                            ("pi", ".config/pi/auth.json")]:
        with helper(home, agent) as proc:
            assert proc.stdout.readline().strip() == "ready"
            assert (home / relative).read_bytes() == credential.read_bytes()
            proc.communicate("finish\n", timeout=10)
            assert proc.returncode == 0 and not (home / relative).exists()
    (legacy / ".codex").symlink_to(login, target_is_directory=True)
    with helper(home, "migrate") as proc:
        assert "symlink" in proc.communicate(timeout=10)[1] and proc.returncode
    (home / ".codex/auth.json").symlink_to(credential)
    with helper(home, "codex") as proc:
        assert "symlink" in proc.communicate(timeout=10)[1] and proc.returncode
    assert credential.read_text() == '{"token":"first"}'
    print("Login conflict, file selection and symlink checks passed.")


def check(root, previous, launcher, prefix):
    first, second = [root / k / "same_name" for k in ("one", "two")]
    for project in (first, second):
        project.mkdir(parents=True)
    identity = "--identity=codex:test"
    legacy = [previous]
    if previous == launcher:
        # In the Linux VM use the current image with the original mounts.
        legacy += ["-v", f"{prefix}-home:/home/user", "-v", f"{prefix}-nix:/var/nix-store"]

    def run(*command, cwd=first, app=(launcher,), expected=0, stdin=""):
        result = subprocess.run([*app, *command], cwd=cwd, text=True, input=stdin,
                                capture_output=True, timeout=360)
        if result.returncode != expected:
            raise RuntimeError((command, result.returncode, result.stderr, result.stdout))
        return result.stdout

    def volumes():
        return subprocess.check_output(["podman", "volume", "ls", "--filter", f"name={prefix}-",
                                        "--format", "{{.Name}}"],
                                       text=True).splitlines()

    assert prefix + "-home" not in volumes(), "need a fresh namespace"
    run("bash", "-euc", """
        mkdir -p ~/.codex/sessions ~/.claude/projects/other
        echo '{"token":"sample-secret"}' > ~/.codex/auth.json
        echo private > ~/.codex/history.jsonl
        echo personal > ~/.git-credentials
        echo other > ~/.claude/projects/other/entry
        key=${PWD//[^a-zA-Z0-9]/-}
        mkdir -p ~/.claude/projects/"$key"/memory
        echo mine > ~/.claude/projects/"$key"/memory/note
        jq -nc --arg w "$PWD" '{type:"session_meta",payload:{cwd:$w}}' > ~/.codex/sessions/rollout-a.jsonl
        jq -nc '{type:"session_meta",payload:{cwd:"/work/unrelated"}}' > ~/.codex/sessions/rollout-b.jsonl
    """, app=legacy)
    before = volumes()
    plain = run("migrate")
    assert "to copy: 2" in plain and "login" not in plain and volumes() == before, plain
    preview = run("migrate", identity)
    assert "to copy: 2" in preview and "available to copy" in preview, preview
    assert "sample-secret" not in preview and volumes() == before
    applied = run("migrate", identity, "--apply")
    assert "copied: 2" in applied and "sample-secret" not in applied, applied
    print("Preview and opt-in migration passed.", flush=True)

    run(identity, "bash", "-euc", """
        test "$(git config --get credential.helper)" = cache
        test "$(jq -r .token ~/.codex/auth.json)" = sample-secret
        test "$(stat -c %a ~/.codex/auth.json)" = 600
        test -f ~/.codex/sessions/rollout-a.jsonl
        test ! -e ~/.codex/sessions/rollout-b.jsonl
        test ! -e ~/.codex/history.jsonl
        test ! -e ~/.git-credentials
        test ! -e ~/.claude/projects/other
        key=${PWD//[^a-zA-Z0-9]/-}
        test "$(cat ~/.claude/projects/"$key"/memory/note)" = mine
        echo mine > ~/.codex/history.jsonl
        echo '{"token":"refreshed"}' > ~/.codex/new
        mv ~/.codex/new ~/.codex/auth.json
    """)
    again = run("migrate", identity, "--apply")
    assert "Existing files skipped: 2" in again and "already exists" in again, again
    result = run("--identity", "codex:test", "bash", "-euc", """
        test "$(jq -r .token ~/.codex/auth.json)" = refreshed
        test ! -e ~/.codex/history.jsonl
        test ! -e ~/.codex/sessions/rollout-a.jsonl
        test ! -e /identity/credential.json
        cat
        exit 23
    """, cwd=second, stdin="piped", expected=23)
    assert result == "piped", result
    print("Login refresh, separate transcripts, stdin and exit code passed.", flush=True)
    run("bash", "-euc", """
        test ! -e ~/.codex/auth.json
        test ! -e ~/.codex/history.jsonl
        test ! -e ~/.codex/sessions/rollout-a.jsonl
        touch ~/.codex/local
    """, cwd=second)
    run("test", "-f", "/home/user/.codex/local", cwd=second)
    run(identity, "bash", "-euc", """
        test ! -e ~/.codex/local
        test "$(cat ~/.codex/history.jsonl)" = mine
        rm ~/.codex/auth.json
    """)
    run(identity, "test", "!", "-e", "/home/user/.codex/auth.json", cwd=second)
    # Use the packaged CLI with a synthetic API key.  These commands check
    # local file storage, not acceptance of the key by any remote service.
    codex = [identity, "codex", "-c", 'cli_auth_credentials_store="file"']
    run(*codex, "login", "--with-api-key", stdin="sk-test-only-00000000000000000000000000000000\n")
    run(*codex, "login", "status", cwd=second)
    run(*codex, "logout", cwd=second)
    run(*codex, "login", "status", expected=1)
    run(identity, "--gc")
    run("bash", "-euc", """
        test "$(jq -r .token ~/.codex/auth.json)" = sample-secret
        test "$(cat ~/.codex/history.jsonl)" = private
        test "$(cat ~/.git-credentials)" = personal
        test -f ~/.codex/sessions/rollout-b.jsonl
    """, app=legacy)
    print("Project persistence, Codex login and logout, Git cache and rollback passed.", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
        if sys.argv[1] == "--helper":
            check_helper(sys.argv[2], Path(directory))
        else:
            check(Path(directory), *sys.argv[1:4])
