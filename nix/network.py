"""Prepare a private network on the selected Podman backend before starting a session."""

import argparse
from contextlib import contextmanager
import ipaddress
import json
import os
import re
import runpy
import shlex
import signal
import subprocess
import sys
import uuid


PASTA = "pasta:-4,--map-gw,-a,10.171.0.100,-n,24,-g,10.171.0.1"
GATEWAY = "10.171.0.1"
# Keep the endpoint parser and the kernel rules on the same conservative
# subset of IPv4.  In particular, CGNAT is neither private nor global.
SPECIAL = tuple(map(ipaddress.IPv4Network, """
    0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16
    172.16.0.0/12 192.0.0.0/24 192.0.2.0/24 192.31.196.0/24
    192.52.193.0/24 192.88.99.0/24 192.168.0.0/16 192.175.48.0/24
    198.18.0.0/15 198.51.100.0/24 203.0.113.0/24 224.0.0.0/4 240.0.0.0/4
""".split()))
MODES = ("offline", "internet", "restricted", "unrestricted")


def public(value):
    address = ipaddress.IPv4Address(value)
    if any(address in net for net in SPECIAL):
        raise ValueError(f"expected a public IPv4 address, got {address}")
    return str(address)


def port(value):
    if not re.fullmatch(r"[0-9]{1,5}", str(value)) or not 1 <= int(value) <= 65535:
        raise ValueError(f"invalid TCP port: {value}")
    return int(value)


def plan(config, args):
    parser = argparse.ArgumentParser(prog="botille", allow_abbrev=False, add_help=False)
    parser.add_argument("--network", action="append", choices=MODES, default=[])
    parser.add_argument("--allow-lan", action="append_const", dest="network", const="unrestricted")
    for opt in ("--host-port", "--allow-endpoint", "--port"):
        parser.add_argument(opt, action="append", default=[])
    options = parser.parse_args(args)
    if len(options.network) > 1:
        raise ValueError("choose only one network policy")
    mode = options.network[0] if options.network else config["networkPolicy"]
    transport = config["network"]
    if transport == "none" and mode != "offline":
        # A CLI override of a legacy offline wrapper needs a transport.
        transport = PASTA
    if mode != "unrestricted" and not config["compatible"]:
        raise ValueError("network policy requires NET_ADMIN and NET_RAW dropped and no unsafe raw options")
    if mode in ("internet", "restricted") and transport != PASTA:
        raise ValueError("filtered networking requires the default pasta transport")
    if options.allow_endpoint and mode != "restricted":
        raise ValueError("--allow-endpoint requires --network restricted")
    if options.host_port and mode not in ("internet", "restricted"):
        raise ValueError("--host-port requires internet or restricted networking")
    if options.port and mode in ("offline", "restricted"):
        raise ValueError(f"--port cannot be used with {mode} networking")

    publish, hosts, endpoints, dns = [], [], [], []
    if mode in ("internet", "unrestricted"):
        publish = config["ports"] + options.port
        dns = config["dns"]
    if mode in ("internet", "restricted"):
        hosts = sorted({port(p) for p in config["hostPorts"] + options.host_port})
    if mode == "internet":
        dns = list(dict.fromkeys(public(d) for d in dns))
        if not dns:
            raise ValueError("internet policy requires at least one public IPv4 resolver")
    if mode == "restricted":
        dns = ["127.0.0.1"]
        for value in config["allowedEndpoints"] + options.allow_endpoint:
            address, _, number = value.partition(":")
            endpoints.append([public(address), port(number)])
        if not hosts and not endpoints:
            raise ValueError("restricted networking needs --allow-endpoint IPv4:PORT or --host-port")
        if 53 in hosts or any(number == 53 for _, number in endpoints):
            raise ValueError("restricted networking does not allow DNS port 53")
    return dict(mode=mode, transport=transport, publish=publish, hosts=hosts,
                endpoints=endpoints, dns=dns)


def local_networks(backend):
    # Include directly attached public prefixes as well as the private
    # ranges.  On a Mac the VM and the client have different interfaces.
    # podman machine ssh will otherwise consume the agent's piped stdin.
    query = [*backend, "ip -j -4 address show"] if backend else ["ip", "-j", "-4", "address", "show"]
    entries = json.loads(subprocess.check_output(query, stdin=subprocess.DEVNULL))
    for interface in entries:
        for addr in interface["addr_info"]:
            yield ipaddress.IPv4Network((addr["local"], addr["prefixlen"]), strict=False)
    if backend:
        interfaces = subprocess.check_output(["/sbin/ifconfig", "-a", "inet"], text=True,
                                             stdin=subprocess.DEVNULL)
        for line in interfaces.splitlines():
            if line.strip().startswith("inet "):
                _, ip, rest = line.split(maxsplit=2)
                mask = int(rest.split("netmask ")[1].split()[0], 0)
                yield ipaddress.IPv4Network((ip, str(ipaddress.IPv4Address(mask))), strict=False)


def rules(policy, host, local):
    blocked = list(ipaddress.collapse_addresses([*SPECIAL, *local]))
    chain = ['oifname "lo" accept', "meta nfproto ipv6 reject"]
    if policy["publish"]:
        chain.append("ct direction reply ct state established accept")
    for number in policy["hosts"]:
        chain.append(f"ip daddr {host} tcp dport {number} accept")
    chain.append("ip daddr { " + ", ".join(map(str, blocked)) + " } reject")
    if policy["mode"] == "internet":
        resolvers = ", ".join(policy["dns"])
        for protocol in ("udp", "tcp"):
            chain.append(f"ip daddr {{ {resolvers} }} {protocol} dport 53 accept")
            chain.append(f"{protocol} dport 53 reject")
        chain.append("meta nfproto ipv4 accept")
    else:
        for address, number in policy["endpoints"]:
            if any(ipaddress.IPv4Address(address) in net for net in blocked):
                raise ValueError(f"endpoint is on a local network: {address}")
            chain.append(f"ip daddr {address} tcp dport {number} accept")
    chain.append("reject")
    return ("table inet botille {\n chain output {\n"
            "  type filter hook output priority filter; policy drop;\n  "
            + "\n  ".join(chain) + "\n }\n}\n")


# Run inside the selected Linux network namespace.  Verify the namespace
# again after setns and before the atomic nft transaction.  Never flush
# existing tables or use the host namespace.
INSTALL = """
set -o pipefail
test "$(readlink /proc/self/ns/net)" = "$1"
# On SELinux hosts nft can lose access to the SSH output descriptors.
# Give it pipes and retain the status of each nft invocation.
printf '%s' "$2" | nft -f - 2>&1 | cat >&2
nft -j list chain inet botille output 2>&1 | cat
"""


def install(backend, path, namespace, policy, host):
    if not re.fullmatch(r"/[^\n]+/netns/netns-[a-zA-Z0-9-]+", path):
        raise RuntimeError("Podman did not report a private network namespace")
    transaction = rules(policy, host, local_networks(backend))
    cmd = ["podman", "unshare", "nsenter", "--net=" + path, "bash", "--norc", "-euc",
           INSTALL, "botille-filter", namespace, transaction]
    output = subprocess.check_output([*backend, shlex.join(cmd)] if backend else cmd,
                                     stdin=subprocess.DEVNULL)
    if not output.strip():
        raise RuntimeError("empty firewall read-back.  Check nftables on the Podman host")
    entries = json.loads(output)["nftables"]
    if not any(item.get("chain", {}).get("hook") == "output" and
               item["chain"].get("policy") == "drop" for item in entries):
        raise RuntimeError("could not verify the output firewall")


def foreground(command):
    # Keep terminal I/O with the ordinary client (or the login/copy
    # coordinator).  Terminal Ctrl-C already reaches its process group.
    with subprocess.Popen(command) as child:
        for sig in (signal.SIGHUP, signal.SIGTERM):
            signal.signal(sig, lambda number, frame: child.send_signal(number))
        while True:
            try:
                status = child.wait()
                return status if status >= 0 else 128 - status
            except KeyboardInterrupt:
                continue


@contextmanager
def connection(policy, image, selected_machine):
    """Keep the network owner alive until the foreground session finishes."""
    mode = policy["mode"]
    print(f"botille: network {mode}", file=sys.stderr)
    options = [item for p in policy["publish"] for item in ("-p", p)]
    options += [item for d in policy["dns"] for item in ("--dns", d)]

    def flags_for(network, namespace=""):
        flags = ["--network", network, "-e", f"BOTILLE_NETWORK={mode}"]
        if mode != "unrestricted":
            flags += ["--http-proxy=false", "-e", f"BOTILLE_NETNS={namespace}"]
        else:
            flags += options
        return flags

    if mode in ("unrestricted", "offline"):
        yield flags_for("none" if mode == "offline" else policy["transport"])
        return

    backend = []
    if sys.platform == "darwin":
        machine = selected_machine()
        if not machine:
            raise RuntimeError("filtered networking requires a verified rootless Podman machine")
        backend = ["podman", "machine", "ssh", machine]
    elif os.getenv("CONTAINER_HOST") or os.getenv("CONTAINER_CONNECTION"):
        raise RuntimeError("filtered networking requires local rootless Podman on Linux")

    # Only this trusted helper runs before the filter is installed.  It
    # owns the pasta process and has no project, home or store mounts.
    name = "botille-net-" + uuid.uuid4().hex
    probe = """readlink /proc/self/ns/net
awk '/[[:space:]]host[.]containers[.]internal([[:space:]]|$)/ { print $1; found=1; exit }
     END { if (!found) print "-" }' /etc/hosts
read -r _ || true"""
    keeper = ["podman", "run", "--rm", "-i", "--name", name, "--pull=never",
              "--network", PASTA, *options, "--http-proxy=false", "--cap-drop=ALL",
              "--security-opt=no-new-privileges", "--log-driver=none",
              "--entrypoint", "/bin/bash", image, "-euc", probe]
    with subprocess.Popen(keeper, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          start_new_session=True, text=True) as owner:
        namespace = owner.stdout.readline().strip()
        internal = owner.stdout.readline().strip()
        if not re.fullmatch(r"net:\[[0-9]+\]", namespace):
            raise RuntimeError("private network startup failed")
        host = GATEWAY
        if backend and policy["hosts"]:
            address = ipaddress.IPv4Address(internal)
            if not address.is_private or address.is_loopback or address.is_link_local:
                raise RuntimeError("cannot determine the Mac host address")
            host = str(address)
        cid, path = subprocess.check_output(
            ["podman", "inspect", "--format", "{{.Id}} {{.NetworkSettings.SandboxKey}}", name],
            stdin=subprocess.DEVNULL, text=True).split()
        if not re.fullmatch("[0-9a-f]{64}", cid):
            raise RuntimeError("invalid network container ID")
        install(backend, path, namespace, policy, host)
        if owner.poll() is not None:
            raise RuntimeError("network container exited before launch")
        if policy["hosts"]:
            print(f"botille: host {host} TCP {policy['hosts']}", file=sys.stderr)
        yield flags_for("container:" + cid, namespace)


def run(policy, image, storage, count, *args):
    """Adapter for the reference shell launcher."""
    runner, command = args[:int(count)], args[int(count):]
    with connection(policy, image, lambda: runpy.run_path(storage)["selected_machine"]()) as flags:
        cmd = [*runner, command[0], *flags, *command[1:]]
        if policy["mode"] in ("unrestricted", "offline"):
            os.execvp(cmd[0], cmd)
        return foreground(cmd)


if __name__ == "__main__":
    try:
        if sys.argv[1] == "plan":
            print(json.dumps(plan(json.loads(sys.argv[2]), sys.argv[3:])))
        else:
            sys.exit(run(json.loads(sys.argv[2]), *sys.argv[3:]))
    except subprocess.CalledProcessError:
        sys.exit("botille: network setup failed.  Check rootless Podman, nsenter and nftables.  "
                 "Use --network offline or explicitly select --network unrestricted.")
    except (OSError, ValueError, RuntimeError, IndexError, KeyError) as error:
        sys.exit(f"botille: network setup failed: {error}")
