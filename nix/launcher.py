"""Host entrypoint.  The Nix wrapper supplies the configuration as data."""

from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys

import homes
import isolated
import network
import resources
import storage


HERE = Path(__file__).parent
TERMINAL = (
    "TERM_PROGRAM", "TERM_PROGRAM_VERSION", "KITTY_WINDOW_ID", "KITTY_PID",
    "ALACRITTY_LOG", "ALACRITTY_SOCKET", "WT_SESSION", "KONSOLE_VERSION",
    "GNOME_TERMINAL_SERVICE", "VTE_VERSION", "XTERM_VERSION", "TERMINATOR_UUID", "TILIX_ID",
)
NETWORK_OPTIONS = ("--network", "--allow-endpoint", "--host-port", "--port")
VALUE_OPTIONS = (*NETWORK_OPTIONS, "--profile", "--identity", "--volume", "--export-patch")
IDENTITY = re.compile(r"(codex|claude|gemini|pi):[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}")


@dataclass
class Options:
    profile: str
    workspace: str = "direct"
    patch: str = ""
    identity: str = ""
    migration: str = ""
    collect: bool = False
    devshell: bool = False
    share_claude: bool = False
    share_memory: bool = False
    share_instructions: bool = False
    volumes: list[str] = field(default_factory=list)
    network: list[str] = field(default_factory=list)
    command: list[str] = field(default_factory=list)


def parse(argv, profile):
    """Consume only the prefix of recognized launcher options."""
    opts = Options(profile)
    if argv[:1] == ["migrate"]:
        opts.migration = "preview"
        argv = argv[1:]
    i = 0
    identity_words = 0
    while i < len(argv):
        arg = argv[i]
        i += 1
        name, sep, value = arg.partition("=")
        if opts.migration:
            if arg == "--apply":
                opts.migration = "apply"
                continue
            if name != "--identity":
                raise ValueError("usage: migrate [--identity AGENT:NAME] [--apply]")
        if arg == "--":
            opts.command = argv[i:]
            break
        if arg in ("--read-only", "--isolated"):
            if opts.workspace != "direct":
                raise ValueError("choose only one workspace mode")
            opts.workspace = arg[2:]
        elif arg == "--gc":
            if i != len(argv) or i != 1 + identity_words:
                raise ValueError("use [--identity AGENT:NAME] --gc on its own")
            opts.collect = True
        elif arg == "--apply":
            raise ValueError("--apply is only valid with migrate")
        elif arg == "--allow-lan":
            opts.network.append(arg)
        elif arg in ("--devshell", "--share-claude", "--share-instructions", "--share-memory"):
            setattr(opts, arg[2:].replace("-", "_"), True)
        elif name in VALUE_OPTIONS or arg in ("-p", "-v"):
            if not sep:
                if i == len(argv):
                    if name == "--profile":
                        raise ValueError("--profile requires a name")
                    if name not in ("--identity", "--export-patch"):
                        hint = " (e.g. -v /host/path:/container/path)" if name in ("-v", "--volume") else ""
                        raise ValueError(f"{name} requires an argument{hint}")
                    value = ""
                else:
                    value = argv[i]
                    i += 1
            if name == "--identity":
                if opts.identity:
                    raise ValueError("select only one identity")
                if not IDENTITY.fullmatch(value):
                    raise ValueError("expected --identity AGENT:NAME (codex, claude, gemini or pi)")
                opts.identity = value
                identity_words = 1 if sep else 2
            elif name == "--profile":
                opts.profile = value
            elif name == "--export-patch":
                if opts.patch:
                    raise ValueError("choose only one patch destination")
                if not value:
                    raise ValueError("--export-patch requires a new file outside the project")
                opts.patch = value
            elif name in ("--volume", "-v"):
                opts.volumes.extend(["-v", value])
            else:
                opts.network.append(("--port" if name == "-p" else name) + "=" + value)
        else:
            opts.command = argv[i - 1:]
            break
    if opts.patch and opts.workspace != "isolated":
        raise ValueError("--export-patch requires --isolated")
    return opts


def check_machine(source):
    if not shutil.which("podman"):
        raise RuntimeError("podman not found — install it (e.g. brew install podman), then: "
                           "podman machine init && podman machine start")
    state = subprocess.run(["podman", "machine", "inspect", "--format", "{{.State}}"],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True).stdout.strip()
    if state != "running":
        raise RuntimeError(f"no running podman machine (state: {state or 'none'})\n"
                           "botille: run: podman machine start (or podman machine init first)")
    if not source.startswith(("/Users/", "/private/", "/tmp/", "/var/folders/", "/Volumes/")):
        print(f"botille: warning: {source} is outside the podman machine's default shared directories "
              "(/Users, /private, /tmp, /var/folders, /Volumes); the project mount may appear empty",
              file=sys.stderr)


def validate_workspace(config, opts, source):
    if opts.workspace == "direct":
        return
    if opts.devshell or opts.share_memory or opts.identity or opts.volumes:
        raise ValueError(f"--{opts.workspace} cannot use --devshell, --share-memory, --identity "
                         "or extra volumes")
    if ":" in source or ":" in os.environ["HOME"]:
        raise ValueError("a mount path contains a colon")
    if not config["allowProtected"]:
        raise ValueError(f"--{opts.workspace} requires a wrapper without additional mounts, raw "
                         "options, capabilities or an automatic devshell")


def shared_volumes(opts, source, workdir):
    home = Path(os.environ["HOME"])
    volumes = []
    if opts.share_instructions:
        for name in ("AGENTS.md", "skills"):
            path = home / ".codex" / name
            if path.exists():
                volumes.extend(["-v", f"{path}:/home/user/.codex/{name}:ro"])
    claude = home / ".claude"
    if opts.share_claude or opts.share_instructions:
        for path, test in ((claude / "CLAUDE.md", Path.is_file), (claude / "skills", Path.is_dir)):
            if test(path):
                volumes.extend(["-v", f"{path}:/home/user/.claude/{path.name}:ro"])
    if opts.share_memory:
        # Claude derives its project key from the physical path on each side.
        host = claude / "projects" / re.sub("[^a-zA-Z0-9]", "-", source)
        host.mkdir(parents=True, exist_ok=True)
        guest = re.sub("[^a-zA-Z0-9]", "-", workdir)
        volumes.extend(["-v", f"{host}:/home/user/.claude/projects/{guest}"])
    return volumes


def terminal_flags(opts, platform, volumes):
    flags = ["-i"]
    if os.isatty(0) and os.isatty(1):
        flags.append("-t")
    for name in TERMINAL:
        if value := os.environ.get(name):
            flags.extend(["-e", f"{name}={value}"])
    tz = os.getenv("TZ")
    if platform == "darwin":
        if not tz:
            try:
                tz = os.readlink("/etc/localtime").partition("zoneinfo/")[2]
            except OSError:
                pass
    elif Path("/etc/localtime").is_file():
        volumes.extend(["-v", "/etc/localtime:/etc/localtime:ro"])
    if tz:
        flags.extend(["-e", "TZ=" + tz])
    if opts.devshell:
        flags.extend(["-e", "BOTILLE_DEVSHELL=1"])
    return flags


def resource_flags(profile, memory, cpus, workdir):
    flags = []
    if memory:
        flags.extend([f"--memory={memory}m", f"--cpus={cpus}", "-e",
                      f"BOTILLE_MEMORY_MIB={memory}", "-e", f"BOTILLE_CPUS={cpus}"])
    flags.extend(["--label", "io.botille.session=true",
                  "--label", f"io.botille.project={Path(workdir).name}",
                  "--label", f"io.botille.memory-mib={memory}",
                  "--label", f"io.botille.profile={profile}",
                  "--label", f"io.botille.cpus={cpus or '-'}"])
    return flags


def launch(config, opts, source):
    digest = hashlib.sha256(os.fsencode(source)).hexdigest()[:16]
    name = re.sub("[^a-zA-Z0-9_-]", "-", os.path.basename(source))[:48] or "project"
    workdir = f"/work/{name}-{digest}"
    validate_workspace(config, opts, source)
    prefix = config["volumePrefix"]
    key = digest
    login = ""
    agent = opts.identity.partition(":")[0]
    if opts.identity:
        suffix = opts.identity.replace(":", "-")
        key += "-" + suffix
        login = f"{prefix}-identity-{suffix}"
    project_home = f"{prefix}-home-{key}"
    project_store = f"{prefix}-nix-{key}"
    static = config["podmanFlags"]
    volumes = opts.volumes.copy()
    mounts = storage.mounts([*static, *volumes])
    if (opts.identity or opts.migration) and ("/home/user" in mounts or "/var/nix-store" in mounts):
        raise ValueError("identity and migration require managed volumes.  Set volumePrefix "
                         "instead of overriding the home or store.")
    image, archive = config["image"], config["archive"]
    if opts.migration:
        return homes.migrate(opts.migration, HERE / "home-state.py", image, archive,
                             prefix + "-home", project_home, login, agent, workdir,
                             storage.ensure_registry, config["architecture"])
    if opts.workspace == "direct":
        if "/home/user" not in mounts:
            volumes.extend(["-v", project_home + ":/home/user"])
        if "/var/nix-store" not in mounts:
            volumes.extend(["-v", project_store + ":/var/nix-store"])

    # Validate policy and limits before any image load or collection.
    if not opts.collect:
        try:
            policy = network.plan(config["networkConfig"], opts.network)
        except ValueError as error:
            raise ValueError(f"network setup failed: {error}") from error
        memory, cpus = resources.limits(opts.profile)
    scratch = HERE / "session-tmp.sh"
    entrypoint = storage.prepare(image, Path(archive) if archive else None, HERE / "gc-store.sh",
                                 scratch, opts.collect, config["platform"], config["architecture"],
                                 config["variant"], [*static, *volumes])
    if opts.collect:
        return 0

    limits = resource_flags(opts.profile, memory, cpus, workdir)
    terminal = terminal_flags(opts, config["platform"], volumes)
    volumes += shared_volumes(opts, source, workdir)
    summary = f"{opts.profile}, {memory} MiB, {cpus} CPUs" if memory else "no Botille limits"
    print(f"botille: starting container ({opts.workspace}, {summary})", file=sys.stderr)
    command = opts.command
    if config["variant"] != "full":
        command = [config["variant"], *command]
    elif not command:
        command = ["/bin/bash"]

    startup = workdir
    if opts.workspace != "direct":
        startup = "/tmp"
        terminal.extend(["-e", "BOTILLE_DEVSHELL=0"])
        command = ["/bin/bash", "-euc", (HERE / "protected-session.sh").read_text().rstrip("\n"),
                   "botille-protected", workdir, opts.workspace, *command]
        if opts.workspace == "read-only":
            volumes.extend(["-v", f"{source}:{workdir}:ro"])
    else:
        volumes.extend(["-v", f"{source}:{workdir}"])

    with network.connection(policy, image, storage.selected_machine) as flags:
        args = ["run", *flags, "--rm", *static, *limits, *terminal, *volumes,
                "--pull=never", "--detach-keys=", "-e", f"BOTILLE_WORKDIR={startup}",
                "-w", startup, "--entrypoint", "/bin/bash", image, "-euc",
                scratch.read_text().rstrip("\n"), "botille-session", entrypoint, *command]
        if opts.workspace == "isolated":
            for sig in isolated.SIGNALS:
                signal.signal(sig, isolated.interrupt)
            return isolated.run(HERE / "snapshot.py", image, source, workdir, opts.patch,
                                memory, cpus, *args)
        if opts.identity:
            return homes.run(HERE / "home-state.py", image, project_home, login, agent, *args)
        # A filtered session has to keep its network owner alive.  Otherwise
        # hand the controlling terminal, signals and exit status to Podman.
        if policy["mode"] in ("internet", "restricted"):
            return network.foreground(["podman", *args])
        os.execvp("podman", ["podman", *args])


def main(config, argv):
    if config["platform"] == "linux":
        paths = [config["toolsPath"]] if config["toolsPath"] else []
        if os.getenv("BOTILLE_USE_HOST_PODMAN") != "1":
            paths.insert(0, config["podmanBin"])
        os.environ["PATH"] = os.pathsep.join([*paths, os.environ.get("PATH", os.defpath)])
    try:
        source = os.getcwd()
        if config["platform"] == "darwin":
            check_machine(source)
        if argv and argv[0] in ("status", "sessions"):
            if len(argv) != 1:
                raise ValueError(f"{argv[0]} must be used on its own")
            return resources.report(argv[0] == "status")
        return launch(config, parse(argv, config["resourceProfile"]), source)
    except (OSError, RuntimeError, KeyError, ValueError, IndexError, subprocess.CalledProcessError) as error:
        sys.exit(f"botille: {error}")
