"""Exercise the generated launcher with a recording Podman substitute."""

import json
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import tempfile


ENTRYPOINT = "/nix/store/" + "0" * 32 + "-entrypoint.sh"


def check_storage(source):
    import gzip
    import importlib.util
    from unittest.mock import patch

    spec = importlib.util.spec_from_file_location("storage", source)
    storage = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(storage)

    for ref in ["example.org/botille:latest", "botille", "example.org/botille@sha256:1234"]:
        try:
            storage.ensure_registry(ref, "amd64", False)
        except RuntimeError as error:
            assert "digest" in str(error)
        else:
            raise AssertionError(ref)

    current = "botille:" + "1" * 32
    old = "botille:" + "2" * 32
    with patch.object(storage, "query") as query:
        # An ambiguous list of old releases must not guess a rollback order.
        query.return_value = f"localhost/{old}\nlocalhost/botille:" + "3" * 32
        assert not storage.legacy_history(current, "botille-nix")
        query.side_effect = [f"localhost/{old}\nlocalhost/botille:my-test",
                             "id " + json.dumps([ENTRYPOINT])]
        assert storage.legacy_history(current, "botille-nix")[0]["tag"] == old

    conn = {"Name": "vm", "Default": True, "IsMachine": True,
            "URI": "ssh://core@127.0.0.1:1234/run/user/1000/podman/podman.sock"}
    machine = {"Rootful": False, "SSHConfig": {"Port": 1234, "RemoteUsername": "core"}}
    with patch.dict(os.environ, {}, clear=True), patch.object(storage, "query") as query:
        query.side_effect = [json.dumps([conn]), json.dumps([machine])]
        assert storage.selected_machine() == "vm"
        machine["SSHConfig"]["Port"] = 4321
        query.side_effect = [json.dumps([conn]), json.dumps([machine])]
        assert storage.selected_machine() is None
        os.environ["CONTAINER_HOST"] = "ssh://remote"
        assert storage.selected_machine() is None

    with tempfile.TemporaryDirectory() as folder:
        # The compressed file fits, but its contents would fill the store.
        archive = Path(folder, "test.tar.gz")
        archive.write_bytes(gzip.compress(bytes(4096)))
        with patch.object(storage, "selected_machine", return_value=None), \
                patch.object(subprocess, "run") as run:
            try:
                storage.load(current, archive, "darwin", 2048, True)
            except RuntimeError as error:
                assert "unpacked image" in str(error)
            else:
                raise AssertionError("an oversized image passed the preflight")
            run.assert_not_called()
    print("Image history, connection and archive checks passed.")


def podman():
    args = sys.argv[2:]
    record = {"args": args}
    image = Path(os.environ["TEST_PODMAN_IMAGE"])
    status = 0
    if args == ["info", "--format=json"]:
        print(json.dumps({
            "host": {"memTotal": int(os.environ.get("TEST_RAM_GIB", 32)) * 1024**3,
                     "cpus": int(os.environ.get("TEST_CPUS", 8)), "cgroupVersion": "v2",
                     "cgroupControllers": os.environ.get("TEST_CONTROLLERS", "cpu memory").split()},
            "store": {"graphRootAllocated": 100 * 1024**3, "graphRootUsed": 10 * 1024**3},
        }))
    elif args[0] == "info":
        print(100 * 1024**3, int(os.environ.get("TEST_USED_GIB", 1)) * 1024**3, "/store")
    elif args[:3] == ["system", "connection", "list"]:
        print("test-machine")
    elif args[0] == "run":
        assert "--rm" in args[:args.index("--entrypoint")]
        assert ENTRYPOINT in args
        if "botille:mock-image" in args or "id-mock-image" in args:
            assert image.exists(), "attempted to run an absent image"
        if "--cidfile" in args:
            cidfile = Path(args[args.index("--cidfile") + 1])
            cidfile.write_text("collector")
            print("botille: awaiting store check", flush=True)
            record["reply"] = sys.stdin.readline().strip()
            status = 0 if record["reply"] == "collect" else 75
        else:
            record["tty"] = [os.isatty(0), os.isatty(1)]
            record["stdin"] = sys.stdin.read() if "-i" in args and not os.isatty(0) else ""
            if os.getenv("TEST_WAIT_FOR_SIGNAL"):
                signal.signal(signal.SIGINT, signal.SIG_DFL)
                print("ready", flush=True)
                signal.pause()
            status = int(os.getenv("TEST_EXIT_STATUS", 0))
            print('{"ok":true}')
    elif args[0] == "inspect":
        assert args[-1] == "collector"
        print("test-store")
    elif args[0] == "stats":
        assert args[1:3] == ["--no-stream", "--format"]
        assert args[4:] == ["a" * 64, "b" * 64]
        print("a" * 12, "12.34 40MiB / 2GiB")
        # Simulate a session that exited between the two queries.
        status = 1
    elif args[0] == "ps" and "--format=json" in args:
        assert args[1:] == ["--no-trunc", "--filter", "label=io.botille.session=true", "--format=json"]
        print(os.environ.get("TEST_SESSIONS", "[]"))
    elif args[0] == "ps":
        if args[-1].startswith("ancestor="):
            assert args[1:-1] == ["-aq", "--filter"]
            if args[-1] == "ancestor=id-occupied":
                print("stopped-container")
        else:
            assert args[1:] == ["-aq", "--no-trunc", "--filter", "volume=test-store"]
            print(os.environ.get("TEST_STORE_USERS", "collector"))
    elif args[:2] == ["machine", "inspect"]:
        print(os.environ.get("TEST_MACHINE_STATE", "running"))
    elif args[0] == "pull":
        assert args[1] == "--platform" and args[2] in ("linux/amd64", "linux/arm64")
        assert re.fullmatch(r"example\.org/botille@sha256:[12]{64}", args[3])
        status = int(os.environ.get("TEST_PULL_STATUS", 0))
        if not status:
            (image.parent / args[3].split(":")[-1]).write_text(args[2])
            print("Podman pull diagnostic")
    elif args[:2] == ["image", "exists"] and "@" in args[-1]:
        status = 0 if (image.parent / args[-1].split(":")[-1]).exists() else 1
    elif args[:2] == ["image", "exists"]:
        status = 0 if args[-1] != "botille:mock-image" or image.exists() else 1
    elif args[:2] == ["image", "inspect"]:
        identity = "id-" + args[-1].split(":")[-1]
        if "RepoDigests" in args[-2]:
            platform = (image.parent / args[-1].split(":")[-1]).read_text()
            print(os.environ.get("TEST_PLATFORM", platform),
                  json.dumps([os.environ.get("TEST_DIGEST", args[-1])]))
        elif args[-2] == "{{.Id}}":
            print(identity)
        else:
            print(identity, json.dumps([ENTRYPOINT]))
    elif args[:2] == ["image", "rm"]:
        assert args[2:] == ["--no-prune", "botille:obsolete"]
    elif args[0] == "load":
        image.touch()
        print("Podman image diagnostic")
        # Simulate losing a concurrent load race after the image appeared.
        status = int(os.environ.get("TEST_LOAD_STATUS", "0"))
    else:
        raise AssertionError(args)
    with open(os.environ["TEST_PODMAN_LOG"], "a") as log:
        log.write(json.dumps(record) + "\n")
    sys.exit(status)


def compare(mock_bin, shell, python, shell_managed, python_managed):
    """Run both launchers against fresh backends with the same physical project."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        project = root / "spaces and 'quotes' $HOME"
        project.mkdir()
        home = root / "home"
        (home / ".claude/skills").mkdir(parents=True)
        (home / ".codex").mkdir()
        (home / ".codex/AGENTS.md").touch()
        # Neither the checkout nor PYTHONPATH may supply application modules.
        (project / "resources.py").write_text("raise RuntimeError('imported project code')")

        def exercise(app, managed):
            with tempfile.TemporaryDirectory(dir=root) as state:
                log = Path(state, "log")
                env = dict(os.environ, HOME=str(home), XDG_STATE_HOME=state, PYTHONPATH=str(project),
                           PATH=f"{mock_bin}:{os.environ['PATH']}", TEST_PODMAN_LOG=str(log),
                           TEST_PODMAN_IMAGE=str(Path(state, "image")),
                           TERM_PROGRAM="terminal -v example", TZ="UTC")
                trace = []

                def invoke(*args, status=0, tty=(False, False), **overrides):
                    log.write_text("")
                    master, slave = os.openpty() if any(tty) else (None, None)
                    try:
                        result = subprocess.run(
                            [app, *args], cwd=project, env=dict(env, **overrides),
                            stdin=slave if tty[0] else None, input=None if tty[0] else "a prompt\n",
                            stdout=slave if tty[1] else subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, timeout=30)
                    finally:
                        if master is not None:
                            os.close(master)
                            os.close(slave)
                    assert result.returncode == status, (args, result)
                    records = [json.loads(line) for line in log.read_text().splitlines()]
                    for record in records:
                        argv = record["args"]
                        if "--cidfile" in argv:
                            # The collector creates its own private temporary directory.
                            argv[argv.index("--cidfile") + 1] = "<cidfile>"
                        if "tty" in record:
                            assert tuple(record["tty"]) == tty
                            assert ("-t" in argv) == all(tty)
                            assert "EXAMPLE=spaces 'quotes' \"double\" $HOME $(false)\nline" in argv
                            assert record["stdin"] == ("" if tty[0] else "a prompt\n")
                    trace.append((args, records, result.stdout, result.stderr, result.returncode))

                if managed:
                    invoke("--read-only", "--network=offline", "--share-instructions", "cat", "-")
                    invoke("--isolated", "--identity=pi:work", status=1)
                    return trace

                invoke("status")
                invoke("--profile", "review", "--share-instructions", "--share-memory",
                       "-v", "/tmp/a b:/data:ro", "-p", "8000:80", "codex", "-p", "mine", "")
                invoke("--devshell", "--", "--gc", "$HOME", "a\nb", status=37, TEST_EXIT_STATUS="37")
                invoke("--network=offline", "cat", TEST_USED_GIB="71", TEST_STORE_USERS="other")
                invoke("true")  # retry deferred collection
                invoke("--gc")
                for tty in ((True, False), (False, True), (True, True)):
                    invoke("bash", tty=tty)
                for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
                    with subprocess.Popen([app, "--network", "offline", "sleep"], cwd=project,
                                          env=dict(env, TEST_WAIT_FOR_SIGNAL="1"),
                                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE) as job:
                        try:
                            assert select.select([job.stdout], [], [], 15)[0]
                            assert job.stdout.readline() == b"ready\n"
                            job.send_signal(sig)
                            assert job.wait(timeout=10) == -sig, (sig, job.returncode)
                            trace.append((sig, job.returncode))
                        finally:
                            if job.poll() is None:
                                job.kill()
                return trace

        for old, new, managed in [(shell, python, False), (shell_managed, python_managed, True)]:
            before, after = exercise(old, managed), exercise(new, managed)
            for a, b in zip(before, after, strict=True):
                assert a == b, (a, b)
        print("Shell and Python Podman calls, mounts, maintenance, terminals and signals agree.")


def check_registry(mock_bin, previous, current):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        log = root / "log"
        env = dict(os.environ, HOME=tmp, XDG_STATE_HOME=str(root / "state"),
                   PATH=f"{mock_bin}:{os.environ['PATH']}", TEST_PODMAN_LOG=str(log),
                   TEST_PODMAN_IMAGE=str(root / "archive"))

        def launch(app, *, fail=False, cold=False, **extra):
            log.write_text("")
            result = subprocess.run([app, "--network", "offline", "--", "-p", "review"],
                                    cwd=tmp, env=dict(env, **extra), input="", text=True,
                                    capture_output=True)
            calls = [json.loads(line)["args"] for line in log.read_text().splitlines()]
            ref = "example.org/botille@sha256:" + ("1" if app == previous else "2") * 64
            assert not any(c[0] == "load" or c[:2] == ["image", "rm"] for c in calls)
            assert [c[-1] for c in calls if c[0] == "pull"] == ([ref] if cold else [])
            if fail:
                assert result.returncode and all(c[0] != "run" for c in calls), result
                return
            assert result.returncode == 0 and result.stdout == '{"ok":true}\n', result
            args = calls[-1]
            assert ref in args and "--pull=never" in args
            assert args[args.index(ENTRYPOINT) + 1:] == ["codex", "-p", "review"]

        launch(previous, cold=True)
        # A missing digest must never select the last working image silently.
        launch(current, cold=True, fail=True, TEST_PULL_STATUS="125")
        launch(previous, TEST_PULL_STATUS="125")
        launch(current, cold=True)
        launch(current, fail=True, TEST_PLATFORM="linux/other")
        launch(current, fail=True, TEST_DIGEST="example.org/botille@sha256:" + "1" * 64)
        launch(current, TEST_PULL_STATUS="125")
        launch(previous, TEST_PULL_STATUS="125")
        print("Pinned launch, missing digest, offline restart and rollback passed.")


def check(launcher, mock_bin, platform):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        home = root / "home"
        home.mkdir()
        first = root / "one" / "same name"
        second = root / "two" / "same name"
        first.mkdir(parents=True)
        second.mkdir(parents=True)
        alias = root / "alias"
        alias.symlink_to(first, target_is_directory=True)
        log = root / "podman.jsonl"
        image = root / "loaded-image"
        env = dict(os.environ, HOME=str(home), XDG_STATE_HOME=str(root / "state"),
                   PATH=f"{mock_bin}:{os.environ['PATH']}", TEST_PODMAN_LOG=str(log),
                   TEST_PODMAN_IMAGE=str(image))

        def run(cwd, *args, stdin="", env_extra=None):
            log.write_text("")
            result = subprocess.run([launcher, *args], cwd=cwd,
                                    env=dict(env, **(env_extra or {})),
                                    input=stdin, text=True, capture_output=True)
            assert result.returncode == 0, result.stderr
            # Image loading must not contaminate Codex's JSON output.
            assert result.stdout == '{"ok":true}\n', result.stdout
            records = [json.loads(line) for line in log.read_text().splitlines()]
            inspections = [r for r in records if r["args"][:2] == ["machine", "inspect"]]
            assert bool(inspections) == (platform == "darwin"), records
            records = [r for r in records if r not in inspections
                       and r["args"][0] not in ("system", "info")]
            call = records[-1]
            assert call["args"][0] == "run", records
            assert "--hooks-dir" not in call["args"]
            return call, records

        def value(args, flag):
            return args[args.index(flag) + 1]

        def command(args):
            return args[args.index(ENTRYPOINT) + 1:]

        if platform == "linux":
            # Distinguish the Podman on the user's PATH from the packaged one.
            host = root / "podman"
            host.write_text(f"#!{sys.executable}\nimport os, sys\n"
                            "os.environ['TEST_RAM_GIB'] = '16'\n"
                            f"os.execv({str(Path(mock_bin) / 'podman')!r}, sys.argv)\n")
            host.chmod(0o755)
            for choice, ram in [("0", 32), ("1", 16)]:
                selected = dict(env, PATH=f"{root}:{env['PATH']}", BOTILLE_USE_HOST_PODMAN=choice)
                report = subprocess.check_output([launcher, "status"], cwd=first,
                                                 env=selected, text=True)
                assert f"{ram}.0 GiB RAM" in report, report

        # These commands must work on an empty backend without touching the
        # project, loading an image or running maintenance.
        for action in ("status", "sessions"):
            log.write_text("")
            result = subprocess.run([launcher, action], cwd=first, env=env, text=True,
                                    capture_output=True, check=True)
            assert "No running Botille sessions." in result.stdout
            assert ("90.0 GiB storage free" in result.stdout) == (action == "status")
            calls = [json.loads(line)["args"][0] for line in log.read_text().splitlines()]
            assert all(c in ("machine", "info", "ps") for c in calls), calls
            assert not (root / "state").exists()
        sessions = [{"Id": key * 64, "Image": "botille:first",
                     "Labels": {"io.botille.project": "project-" + key,
                                "io.botille.memory-mib": "2048",
                                "io.botille.profile": "review", "io.botille.cpus": "2"}}
                    for key in "ab"]
        result = subprocess.run([launcher, "status"], cwd=first, text=True, capture_output=True,
                                env=dict(env, TEST_SESSIONS=json.dumps(sessions)), check=True)
        for field in ("32.0 GiB RAM", "project-a", "project-b", "review", "12.3%",
                      "40MiB / 2GiB", "botille:first"):
            assert field in result.stdout, result
        assert "unavailable" in result.stderr
        crowded = subprocess.check_output([launcher, "status"], cwd=first, text=True,
            env=dict(env, TEST_RAM_GIB="4", TEST_SESSIONS=json.dumps(sessions)))
        assert "combined session limits (4.0 GiB)" in crowded and "3.5 GiB budget" in crowded

        call, records = run(first, "codex", "-p", "review", stdin="a piped prompt\n")
        assert [r["args"][0] for r in records] == [
            "image", "load", "image", "image", "inspect", "ps", "run", "run"]
        assert records[-2]["reply"] == "collect"
        assert "--label" not in records[-2]["args"]
        args = call["args"]
        assert value(args, "--entrypoint") == "/bin/bash"
        assert value(args, "--network") == "pasta:-4,--map-gw"
        assert "BOTILLE_NETWORK=unrestricted" in args
        workdir = value(args, "-w")
        assert re.fullmatch(r"/work/same-name-[0-9a-f]{16}", workdir), workdir
        assert f"{first.resolve()}:{workdir}" in args
        assert f"BOTILLE_WORKDIR={workdir}" in args
        home_spec = "botille-home-" + workdir[-16:] + ":/home/user"
        assert home_spec in args and "botille-home:/home/user" not in args
        assert home_spec in records[-2]["args"]
        assert f"io.botille.project={Path(workdir).name}" in args
        assert "io.botille.session=true" in args and "io.botille.profile=standard" in args
        assert "--memory=6144m" in args and "--cpus=4" in args
        assert command(args) == ["codex", "-p", "review"]
        assert call["stdin"] == "a piped prompt\n"
        assert "-i" in args and "-t" not in args

        call, records = run(first, "codex")
        assert [r["args"][0] for r in records] == ["image", "image", "run"], records
        assert value(call["args"], "-w") == workdir
        assert "--pull=never" in call["args"]
        assert "--cidfile" not in call["args"]
        call, _ = run(first, "--", "--gc")
        assert command(call["args"]) == ["--gc"]
        for action in ("status", "sessions", "--profile", "migrate", "--identity"):
            call, _ = run(first, "--", action)
            assert command(call["args"]) == [action]
        for flags, overrides, memory, cpus in [
                (["--profile", "review"], {}, 2048, 2),
                (["--profile=heavy"], {}, 12288, 8),
                (["--profile", "heavy"], {"TEST_RAM_GIB": "4", "TEST_CPUS": "3"}, 3584, 3)]:
            call, _ = run(first, *flags, "codex", "--profile", "own", env_extra=overrides)
            args = call["args"]
            assert command(args) == ["codex", "--profile", "own"]
            assert f"--memory={memory}m" in args and f"BOTILLE_MEMORY_MIB={memory}" in args
            assert f"--cpus={cpus}" in args and f"BOTILLE_CPUS={cpus}" in args
            assert f"io.botille.cpus={cpus}" in args
            assert f"io.botille.memory-mib={memory}" in args
        call, _ = run(first, "--profile=unlimited", "true", env_extra={"TEST_CONTROLLERS": ""})
        assert "io.botille.profile=unlimited" in call["args"]
        assert not any(a.startswith(("--cpus=", "--memory=", "BOTILLE_CPUS=", "BOTILLE_MEMORY_MIB="))
                       for a in call["args"])
        log.write_text("")
        result = subprocess.run([launcher, "true"], cwd=first, input="", text=True,
                                capture_output=True, env=dict(env, TEST_CONTROLLERS="memory"))
        assert result.returncode and "cgroup v2" in result.stderr
        assert all(json.loads(line)["args"][0] in ("machine", "info")
                   for line in log.read_text().splitlines())
        for users, reply in [("collector", "collect"), ("collector\nother", "cancel"),
                             ("", "cancel"), ("other", "cancel")]:
            log.write_text("")
            result = subprocess.run([launcher, "--gc"], cwd=first,
                                    env=dict(env, TEST_STORE_USERS=users),
                                    input="", text=True, capture_output=True, timeout=10)
            assert (result.returncode == 0) == (reply == "collect"), result.stderr
            records = [json.loads(line) for line in log.read_text().splitlines()]
            gc = next(r for r in records if r["args"][0] == "run")
            assert gc["reply"] == reply, gc
            assert "--network=none" in gc["args"]
            assert not Path(value(gc["args"], "--cidfile")).exists()
        _, records = run(first, "true", env_extra={"TEST_USED_GIB": "71",
                                                   "TEST_STORE_USERS": "collector\nother"})
        assert records[-2]["reply"] == "cancel"
        _, records = run(first, "true")
        assert records[-2]["reply"] == "collect"
        _, records = run(first, "true", env_extra={"TEST_USED_GIB": "71",
                                                   "BOTILLE_MIN_FREE_GIB": "20"})
        assert [r["args"][0] for r in records] == ["image", "image", "run"]
        # Preserve the rollback image, referenced images, unrelated tags and
        # any tag that now belongs to a different image.
        state = next((root / "state/botille").glob("*.json"))
        saved = json.loads(state.read_text())

        def version(tag):
            return {"tag": "botille:" + tag, "id": "id-" + tag, "entrypoint": ENTRYPOINT}

        saved["images"].extend([version("rollback"), version("occupied"), version("obsolete"),
                                dict(version("retagged"), id="original-id"),
                                dict(version("unrelated"), tag="elsewhere:unrelated")])
        state.write_text(json.dumps(saved))
        _, records = run(first, "true")
        assert [r["args"] for r in records if r["args"][:2] == ["image", "rm"]] == [
            ["image", "rm", "--no-prune", "botille:obsolete"]]
        assert json.loads(state.read_text())["images"] == [
            version("mock-image"), version("rollback"), version("occupied")]

        # A full backend must still permit manual GC with the last working
        # image.  An ordinary launch should diagnose insufficient space.
        image.unlink()
        state.write_text(json.dumps({"images": [version("rollback")]}))
        for command_args, expected in [(["--gc"], 0), (["true"], 1)]:
            log.write_text("")
            result = subprocess.run([launcher, *command_args], cwd=first,
                                    env=dict(env, TEST_USED_GIB="100"),
                                    input="", text=True, capture_output=True)
            assert result.returncode == expected, result.stderr
            records = [json.loads(line) for line in log.read_text().splitlines()]
            assert not any(r["args"][0] == "load" for r in records)
            gc = next(r for r in records if r["args"][0] == "run")
            assert gc["reply"] == "collect" and "id-rollback" in gc["args"]
            if expected:
                assert "insufficient Podman storage" in result.stderr
        state.write_text(json.dumps({"images": [version("mock-image")]}))
        image.touch()
        # A prune or a switch to a backend with no image must reload it,
        # even if the old launcher's marker remains on the host.
        marker = root / "state/botille/loaded-image"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("stale-image-path")
        image.unlink()
        _, records = run(first, "codex")
        assert [r["args"][0] for r in records][:3] == ["image", "load", "image"]
        image.unlink()
        _, records = run(first, "codex", env_extra={"TEST_LOAD_STATUS": "125"})
        assert [r["args"][0] for r in records][:3] == ["image", "load", "image"]
        call, _ = run(alias, "codex")
        assert value(call["args"], "-w") == workdir
        assert home_spec in call["args"]
        call, _ = run(second, "codex")
        assert value(call["args"], "-w") != workdir
        assert home_spec not in call["args"]
        call, _ = run(first, "-v", "custom:/home/user", "codex", "--identity", "mine")
        assert home_spec not in call["args"] and "custom:/home/user" in call["args"]
        assert command(call["args"]) == ["codex", "--identity", "mine"]

        forwarded = ["codex", "-p", "review", "--port", "literal", "--allow-lan", "-v", "data",
                     "--isolated", "--read-only", "--export-patch", "pass-through",
                     "--network", "restricted", "--allow-endpoint", "example.com:80"]
        call, _ = run(first, "-p", "127.0.0.1:8000:8000", "--devshell",
                      "--volume", "/tmp/a b:/data:ro", "--allow-lan", *forwarded)
        assert command(call["args"]) == forwarded
        assert value(call["args"], "-p") == "127.0.0.1:8000:8000"
        assert "/tmp/a b:/data:ro" in call["args"]
        assert "BOTILLE_DEVSHELL=1" in call["args"]
        call, _ = run(first, "--network", "offline", *forwarded)
        assert value(call["args"], "--network") == "none"
        assert "--http-proxy=false" in call["args"] and "--dns" not in call["args"]
        assert "BOTILLE_NETWORK=offline" in call["args"]
        assert command(call["args"]) == forwarded
        call, _ = run(first, "--", *forwarded,
                      env_extra={"TERM_PROGRAM": "terminal -v /host:/data", "TZ": "UTC -v /a:/b"})
        assert command(call["args"]) == forwarded
        assert "TERM_PROGRAM=terminal -v /host:/data" in call["args"]
        assert "TZ=UTC -v /a:/b" in call["args"]
        call, _ = run(first)
        assert command(call["args"]) == ["/bin/bash"]

        claude = home / ".claude"
        claude.mkdir()
        (claude / "CLAUDE.md").write_text("Instructions\n")
        (claude / "skills").mkdir()
        call, _ = run(first, "--share-claude", "claude")
        state_source = claude / "projects" / re.sub(r"[^a-zA-Z0-9]", "-", str(first.resolve()))
        state_dest = re.sub(r"[^a-zA-Z0-9]", "-", workdir)
        assert not state_source.exists()
        assert f"{claude}/skills:/home/user/.claude/skills:ro" in call["args"]
        codex = home / ".codex"
        codex.mkdir()
        (codex / "AGENTS.md").write_text("Instructions\n")
        (codex / "skills").mkdir()
        call, _ = run(first, "--share-instructions", "codex")
        assert f"{codex}/AGENTS.md:/home/user/.codex/AGENTS.md:ro" in call["args"]
        assert f"{codex}/skills:/home/user/.codex/skills:ro" in call["args"]
        assert f"{claude}/skills:/home/user/.claude/skills:ro" in call["args"]
        assert not state_source.exists()
        # --share-memory performs only the project-state mount.
        call, _ = run(first, "--share-memory", "claude")
        assert f"{state_source}:/home/user/.claude/projects/{state_dest}" in call["args"]
        assert f"{claude}/skills:/home/user/.claude/skills:ro" not in call["args"]
        assert f"{claude}/CLAUDE.md:/home/user/.claude/CLAUDE.md:ro" not in call["args"]
        assert command(call["args"]) == ["claude"]
        # bash keeps an inherited logical $PWD that names the cwd; the host
        # state directory must still be keyed by the physical path, matching
        # both host Claude Code (process.cwd()) and the workspace identity.
        call, _ = run(alias, "--share-claude", "--share-memory", "claude", env_extra={"PWD": str(alias)})
        assert f"{state_source}:/home/user/.claude/projects/{state_dest}" in call["args"]

        # A cold image marker makes sure a bad flag fails before any podman
        # call: the image must not be removed and reloaded over a typo.
        cold = dict(env, XDG_STATE_HOME=str(root / "cold-state"))
        for args in [["--port"], ["--volume"], ["--host-port", "invalid"], ["--profile"],
                     ["--network"], ["--network=public"], ["--network=restricted"],
                     ["--network=offline", "--allow-lan"], ["--network=offline", "-p", "80"],
                     ["--network=offline", "--host-port=80"], ["--allow-endpoint=1.1.1.1:443"],
                     ["--profile="], ["--profile", "invalid"], ["status", "codex"],
                     ["--profile", "review", "--gc"], ["--identity"], ["--identity=codex:../bad"],
                     ["--identity", "unknown:work"], ["--identity", "codex:one", "--identity=pi:two"],
                     ["--identity=codex:work", "true"],  # explicit store override in this fixture
                     ["--read-only"], ["--isolated"],  # wrapper has a custom store
                     ["--isolated", "--read-only"], ["--read-only", "--devshell"],
                     ["--export-patch"], ["--export-patch="], ["--export-patch", "file"],
                     ["--isolated", "--export-patch=p", "--export-patch=q"],
                     ["--apply"], ["migrate", "true"], ["migrate", "--allow-lan"],
                     ["--gc", "true"], ["-v", "data:/tmp", "--gc"]]:
            log.write_text("")
            result = subprocess.run([launcher, *args], cwd=first, env=cold,
                                    input="", text=True, capture_output=True)
            assert result.returncode != 0, args
            records = [json.loads(line) for line in log.read_text().splitlines()]
            assert all(r["args"][:2] == ["machine", "inspect"] for r in records), args
        if platform == "darwin":
            result = subprocess.run([launcher, "true"], cwd=first,
                                    env=dict(env, TEST_MACHINE_STATE="stopped"),
                                    input="", text=True, capture_output=True)
            assert result.returncode != 0 and "no running podman machine" in result.stderr
    print(f"Launcher checks passed: {launcher}")


if __name__ == "__main__":
    if sys.argv[1] == "--podman":
        podman()
    elif sys.argv[1] == "--storage":
        check_storage(sys.argv[2])
    elif sys.argv[1] == "--compare":
        compare(*sys.argv[2:])
    elif sys.argv[1] == "--registry":
        check_registry(*sys.argv[2:])
    else:
        check(*sys.argv[1:])
