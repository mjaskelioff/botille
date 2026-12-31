"""Exercise a real launcher with isolated volumes supplied by the test harness."""

from contextlib import ExitStack
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def check(launcher, root):
    def run(*args):
        return subprocess.check_output([launcher, *args], cwd=root, text=True, timeout=90)

    def start(work, profile):
        work.mkdir(parents=True)
        # The startup script has already checked the kernel's cgroup files.
        # Verify Nix sees the intended defaults after home activation too.
        job = subprocess.Popen([launcher, "--profile", profile, "bash", "-euc", """
            test "$(nix config show max-jobs)" = 1
            test "$(nix config show cores)" = "$BOTILLE_CPUS"
            basename "$PWD" > project
            touch ready
            for i in {1..120}; do test ! -e finish || exit 0; sleep 1; done
            exit 1
        """], cwd=work, stdin=subprocess.DEVNULL)

        def finish():
            (work / "finish").touch()
            assert job.wait(timeout=30) == 0

        jobs.callback(finish)
        for _ in range(360):
            if (work / "ready").exists():
                return (work / "project").read_text().strip()
            if job.poll() is not None:
                raise RuntimeError(f"{profile} session failed to start")
            time.sleep(0.25)
        raise TimeoutError(profile)

    with ExitStack() as jobs:
        first = start(root / "one" / "project", "review")
        second = start(root / "two" / "project", "heavy")
        assert first != second
        report = run("status")
        assert "GiB storage free" in report
        for project, profile in [(first, "review"), (second, "heavy")]:
            row, = [line for line in report.splitlines() if project in line]
            assert profile in row and "%" in row and " / " in row, row
            print(row)
    after = run("sessions")
    assert first not in after and second not in after, after


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
        check(sys.argv[1], Path(folder))
