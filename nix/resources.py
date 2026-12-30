"""Size a session and report running Botille containers on the selected backend."""

import json
import subprocess
import sys


MIB = 1024**2
GIB = 1024**3
PROFILES = {"review": (2, 2), "standard": (6, 4), "heavy": (12, 8)}


def podman(*args):
    return subprocess.check_output(["podman", *args], text=True)


def budget_mib(host):
    # Leave at least one eighth of the backend's RAM outside a session's cap.
    return host["memTotal"] * 7 // (8 * MIB)


def limits(profile):
    if profile == "unlimited":
        print("0 0")
        return
    if profile not in PROFILES:
        raise ValueError("expected --profile review, standard, heavy or unlimited")
    gib, cpus = PROFILES[profile]
    host = json.loads(podman("info", "--format=json"))["host"]
    if host["cgroupVersion"] != "v2" or not {"cpu", "memory"}.issubset(
            host.get("cgroupControllers") or []):
        raise RuntimeError("profiles require cgroup v2 CPU and memory controllers.  "
                           "Use --profile unlimited to run without Botille limits.")
    memory = min(gib * 1024, budget_mib(host))
    cpus = min(cpus, host["cpus"])
    if memory <= 0 or cpus <= 0:
        raise RuntimeError("invalid Podman host capacity")
    print(memory, cpus)


def usage(ids):
    if not ids:
        return {}
    # Stats uses short IDs.  Request only the IDs from our filtered inventory.
    result = subprocess.run(
        ["podman", "stats", "--no-stream", "--format",
         "{{.ID}} {{.CPU}} {{.MemUsageBytes}}", *ids],
        text=True, capture_output=True)
    if result.returncode:
        # A short-lived command may have exited between ps and stats.
        print("botille: some session statistics are unavailable", file=sys.stderr)
    stats = {}
    for line in result.stdout.splitlines():
        cid, cpu, memory = line.split(maxsplit=2)
        stats[cid[:12]] = (f"{float(cpu):.1f}%", memory)
    return stats


def report(summary):
    if summary:
        info = json.loads(podman("info", "--format=json"))
        host, store = info["host"], info["store"]
        free = store["graphRootAllocated"] - store["graphRootUsed"]
        print(f"Podman   {host['cpus']} CPUs   {host['memTotal'] / GIB:.1f} GiB RAM   "
              f"{free / GIB:.1f} GiB storage free")
    sessions = json.loads(podman("ps", "--no-trunc", "--filter",
                                 "label=io.botille.session=true", "--format=json")) or []
    if not sessions:
        print("No running Botille sessions.")
        return
    if summary:
        total = sum(int(s["Labels"].get("io.botille.memory-mib", 0)) for s in sessions)
        if total > budget_mib(host):
            print(f"Warning: combined session limits ({total / 1024:.1f} GiB) exceed "
                  f"the {budget_mib(host) / 1024:.1f} GiB budget.  Concurrent builds may exhaust RAM.")
    stats = usage([s["Id"] for s in sessions])
    rows = [("ID", "PROJECT", "PROFILE", "CPUS", "CPU", "MEMORY / LIMIT", "IMAGE")]
    for session in sessions:
        cid = session["Id"][:12]
        labels = session["Labels"]
        cpu, memory = stats.get(cid, ("-", "-"))
        rows.append((cid, labels.get("io.botille.project", "-"), labels.get("io.botille.profile", "-"),
                     labels.get("io.botille.cpus", "-"), cpu, memory, session["Image"]))
    widths = [max(map(len, col)) for col in zip(*rows)]
    for row in rows:
        print("  ".join(value.ljust(width) for value, width in zip(row, widths)).rstrip())


if __name__ == "__main__":
    try:
        if sys.argv[1] == "limits":
            limits(sys.argv[2])
        else:
            report(sys.argv[1] == "status")
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"botille: {error}")
