"""Host-side coordination of login exchange and opt-in legacy home migration."""

from pathlib import Path
import runpy
import subprocess
import sys


def exists(kind, name):
    status = subprocess.run(["podman", kind, "exists", name]).returncode
    if status not in (0, 1):
        raise RuntimeError(f"cannot inspect {kind} {name}")
    return status == 0


def helper(script, image, action, agent, workdir, volumes):
    # Never attach project files, environment overrides, network, Nix store
    # or the regular image entrypoint to a credential or migration helper.
    command = ["podman", "run", "--rm", "-i", "--pull=never", "--network=none",
               "--userns=keep-id:uid=1000,gid=1000", "--passwd=false",
               "--security-opt=label=disable", "--security-opt=no-new-privileges",
               "--cap-drop=ALL", "--log-driver=none"]
    for spec in volumes:
        command.extend(["-v", spec])
    return [*command, "--entrypoint", "/bin/python3", image, "-I", "-c",
            Path(script).read_text(), action, agent, workdir]


def migrate(action, script, image, archive, legacy, project, login, agent, workdir,
            ensure_registry, architecture):
    if not exists("volume", legacy):
        raise RuntimeError(f"legacy volume {legacy} does not exist")
    apply = action == "apply"
    volumes = [f"{legacy}:/legacy:ro"]
    targets = [(project, "/project-home")]
    if agent:
        targets.append((login, "/identity"))
    for volume, mount in targets:
        if apply:
            volumes.append(f"{volume}:{mount}")
        elif exists("volume", volume):
            volumes.append(f"{volume}:{mount}:ro")
    if not archive:
        ensure_registry(image, architecture, exists("image", image))
    elif not exists("image", image):
        with open(archive, "rb") as source:
            subprocess.run(["podman", "load"], stdin=source, stdout=sys.stderr, check=True)
    print(f"{'Migration' if apply else 'Preview'} for {workdir} from {legacy} to {project}", flush=True)
    if agent:
        print(f"Selected identity volume: {login}", flush=True)
    subprocess.run(helper(script, image, action, agent, workdir, volumes),
                   stdin=subprocess.DEVNULL, check=True)
    if not apply:
        print("Run the same migration with --apply to copy.  The original volume stays read-only.")


def run(script, image, home, login, agent, *command):
    volumes = [f"{home}:/project-home", f"{login}:/identity"]
    # Keep terminal signals with the foreground client.  In particular a
    # Ctrl-C should not kill the helper before the command saves its login.
    with subprocess.Popen(helper(script, image, "exchange", agent, "", volumes),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                          start_new_session=True) as exchange:
        if exchange.stdout.readline().strip() != "ready":
            raise RuntimeError("could not prepare the selected identity")
        # Leave stdin and the terminal with the usual Podman client.
        with subprocess.Popen(["podman", *command]) as session:
            while True:
                try:
                    status = session.wait()
                    break
                except KeyboardInterrupt:
                    # The foreground Podman client also received the signal.
                    continue
        exchange.stdin.write("finish\n")
        exchange.stdin.close()
        if exchange.wait():
            raise RuntimeError("could not save the selected login")
        return status if status >= 0 else 128 - status


if __name__ == "__main__":
    try:
        if sys.argv[1] == "run":
            sys.exit(run(*sys.argv[2:]))
        migrate(*sys.argv[1:-2], runpy.run_path(sys.argv[-2])["ensure_registry"], sys.argv[-1])
    except subprocess.CalledProcessError:
        sys.exit("botille: migration failed")
    except (OSError, RuntimeError) as error:
        sys.exit(f"botille: {error}")
