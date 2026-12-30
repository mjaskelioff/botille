"""Publish and verify one native image per runner, then assemble the release."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid


ROOT = Path(__file__).resolve().parents[1]
VARIANTS = json.loads((ROOT / "nix/variants.json").read_text())
ARCH = {"aarch64-linux": "arm64", "x86_64-linux": "amd64"}


def output(*cmd):
    return subprocess.check_output(cmd, text=True).strip()


def run(*cmd):
    subprocess.run(cmd, check=True)


def measure(graph, *cmd):
    # Sample the actual storage filesystem while Podman imports its layers.
    def free():
        info = os.statvfs(graph)
        return info.f_bavail * info.f_frsize

    start, initial = time.monotonic(), free()
    minimum = initial
    with subprocess.Popen(cmd) as process:
        while process.poll() is None:
            minimum = min(minimum, free())
            time.sleep(0.1)
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, cmd)
    return {"seconds": round(time.monotonic() - start, 2),
            "peak_bytes": initial - min(minimum, free())}


def smoke(image, variant):
    # Use the normal image entrypoint, including home activation, with
    # private volumes.  The second start has no network or pull path.
    tools = VARIANTS[1:] if variant == "full" else [variant]
    volumes = []
    flags = ["podman", "run", "--rm", "--pull=never", "--network=none",
             "--security-opt=label=disable", "--security-opt=no-new-privileges",
             "--cap-add=SYS_ADMIN", "--cap-drop=NET_ADMIN", "--cap-drop=NET_RAW",
             "--userns=keep-id:uid=1000,gid=1000", "--passwd=false"]
    try:
        for target in ("/home/user", "/var/nix-store"):
            name = output("podman", "volume", "create", "botille-release-" + uuid.uuid4().hex)
            volumes.append(name)
            flags.extend(["-v", f"{name}:{target}"])
        run(*flags, image, "bash", "-euc", """
            for agent do
              command -v "$agent" >/dev/null
              "$agent" --version
            done
            touch "$HOME/restart-probe"
        """, "botille-test", *tools)
        start = time.monotonic()
        run(*flags, image, "bash", "-euc", 'test -f "$HOME/restart-probe"; exec "$1" --version',
            "botille-restart", "codex" if variant == "full" else variant)
        return round(time.monotonic() - start, 2)
    finally:
        if volumes:
            run("podman", "volume", "rm", *volumes)


def manifest(ref):
    raw = subprocess.check_output(["skopeo", "inspect", "--raw", "docker://" + ref])
    return "sha256:" + hashlib.sha256(raw).hexdigest(), json.loads(raw)


def publish(repo, revision, system, variant, folder):
    if variant not in VARIANTS:
        raise ValueError(variant)
    package = f".#packages.{system}.container-{variant}"
    archive = output("nix", "build", "--no-link", "--print-out-paths", package)
    tag = "botille:" + output("nix", "eval", "--raw", package + ".imageTag")
    graph = output("podman", "info", "--format", "{{.Store.GraphRoot}}")
    if subprocess.run(["podman", "image", "exists", tag]).returncode != 1:
        raise RuntimeError("cold tests require a fresh runner")
    stats = {"archive_bytes": Path(archive).stat().st_size,
             "import": measure(graph, "podman", "load", "--input", archive)}
    info = json.loads(output("podman", "image", "inspect", tag))[0]
    if (info["Os"], info["Architecture"]) != ("linux", ARCH[system]):
        raise RuntimeError(f"unexpected image platform for {system}")
    stats["installed_bytes"] = info["Size"]
    stats["warm_seconds"] = smoke(tag, variant)
    target = f"{repo}:{variant}-{revision}-{ARCH[system]}"
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "digest"
        run("podman", "push", "--format", "oci", "--digestfile", path, tag, "docker://" + target)
        digest = path.read_text().strip()
    remote, data = manifest(target)
    if digest != remote:
        raise RuntimeError(f"registry digest mismatch for {target}")
    ref = f"{repo}@{digest}"
    stats["download_bytes"] = data["config"]["size"] + sum(l["size"] for l in data["layers"])
    # Remove only the image just loaded on this fresh hosted runner.
    run("podman", "image", "rm", "--no-prune", tag)
    stats["pull"] = measure(graph, "podman", "pull", ref)
    stats["registry_warm_seconds"] = smoke(ref, variant)
    result = dict(system=system, variant=variant, source=revision, image=ref, tag=tag, stats=stats)
    folder.mkdir(exist_ok=True)
    (folder / f"{variant}-{system}.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


def assemble(repo, revision, folder):
    pins = {}
    stats = {}
    for variant in VARIANTS:
        refs = {}
        stats[variant] = {}
        for system in ARCH:
            row = json.loads((folder / f"{variant}-{system}.json").read_text())
            if (row["system"], row["variant"], row["source"]) != (system, variant, revision):
                raise ValueError("unexpected release input")
            if not re.fullmatch(re.escape(repo) + r"@sha256:[a-f0-9]{64}", row["image"]):
                raise ValueError("expected a registry digest")
            refs[system] = row["image"]
            stats[variant][system] = row["stats"]
        target = f"{repo}:{variant}-{revision}"
        run("docker", "buildx", "imagetools", "create", "--tag", target, *refs.values())
        digest, data = manifest(target)
        actual = {(m["platform"]["os"], m["platform"]["architecture"]): m["digest"]
                  for m in data["manifests"]}
        expected = {("linux", ARCH[s]): ref.split("@")[1] for s, ref in refs.items()}
        if actual != expected or len(data["manifests"]) != len(expected):
            raise RuntimeError(f"unexpected manifest index for {target}")
        pins[variant] = dict(index=f"{repo}@{digest}", **refs)
    Path("images.json").write_text(json.dumps(dict(source=revision, images=pins), indent=2) + "\n")
    Path("measurements.json").write_text(json.dumps(stats, indent=2) + "\n")


if __name__ == "__main__":
    repository = "ghcr.io/" + os.environ["GITHUB_REPOSITORY"].lower()
    source = os.environ["GITHUB_SHA"]
    if sys.argv[1] == "publish":
        publish(repository, source, sys.argv[2], sys.argv[3], Path("results"))
    elif sys.argv[1] == "assemble":
        assemble(repository, source, Path("results"))
    else:
        sys.exit("expected publish or assemble")
