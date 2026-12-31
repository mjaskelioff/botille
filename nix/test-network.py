"""Check policy validation and exercise real connections in disposable sessions."""

from contextlib import ExitStack
import importlib.util
import io
import ipaddress
import json
import os
from pathlib import Path
import socketserver
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch


def unit(path):
    spec = importlib.util.spec_from_file_location("network", path)
    net = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(net)
    defaults = dict(network=net.PASTA, networkPolicy="internet", dns=["1.1.1.1"],
                    ports=[], hostPorts=[], allowedEndpoints=[], compatible=True)

    def plan(*args, **config):
        return net.plan(dict(defaults, **config), list(args))

    def rejected(call):
        try:
            call()
        except (ValueError, RuntimeError):
            return
        raise AssertionError("invalid policy accepted")

    assert plan()["mode"] == "internet"
    assert plan("--allow-lan")["mode"] == "unrestricted"
    assert plan("--network=unrestricted", network="none")["transport"] == net.PASTA
    assert not plan("--network=offline", ports=["80"], hostPorts=[99])["publish"]
    assert not plan("--network=offline")["dns"]
    assert plan("--port=80", ports=["81"])["publish"] == ["81", "80"]
    assert plan("--host-port=42", hostPorts=[99])["hosts"] == [42, 99]
    assert plan("--network=restricted", allowedEndpoints=["1.1.1.1:443"])["endpoints"] == [
        ["1.1.1.1", 443]]
    rejected(lambda: plan(compatible=False))
    rejected(lambda: plan(network="host"))
    rejected(lambda: plan(dns=["192.168.1.1"]))
    for bad in ("0", "65536", "-1", "443;accept"):
        rejected(lambda: plan("--host-port=" + bad))
    for bad in ("localhost:443", "10.0.0.1:80", "100.64.0.1:42", "127.0.0.1:443",
                "[::1]:443", "1.1.1.1:53", "169.254.169.254:80", "1.1.1.1:0",
                "224.0.0.1:80", "1.1.1.1:80;accept", "1.1.1.1"):
        rejected(lambda: plan("--network=restricted", "--allow-endpoint=" + bad))
    restricted = plan("--network=restricted", "--allow-endpoint=1.1.1.1:443", "--host-port=80")
    assert restricted["dns"] == ["127.0.0.1"]
    rejected(lambda: net.rules(restricted, net.GATEWAY, [ipaddress.ip_network("1.1.1.0/24")]))
    rules = net.rules(restricted, net.GATEWAY, [])
    assert "1.1.1.1 tcp dport 443 accept" in rules
    assert "10.171.0.1 tcp dport 80 accept" in rules
    assert "meta nfproto ipv4 accept" not in rules and "meta nfproto ipv6 reject" in rules
    assert "policy drop" in rules
    # A successful helper process with no effective filter must fail closed.
    with patch.object(net, "local_networks", return_value=[]), \
            patch.object(subprocess, "check_output", return_value=b'{"nftables":[]}'):
        rejected(lambda: net.install([], "/run/user/1/netns/netns-test", "net:[1]",
                                     restricted, net.GATEWAY))
    # Neither a dead helper nor a missing firewall may start the workload
    # on a fallback network.  Use no real namespace in this test.
    with patch.object(sys, "platform", "linux"), patch.dict(os.environ, {}, clear=True), \
            patch.object(subprocess, "Popen") as keeper, patch.object(net, "foreground") as start, \
            patch.object(subprocess, "check_output", return_value="a" * 64 + " /run/netns/netns-test"), \
            patch.object(net, "install", side_effect=RuntimeError("no nftables")) as install:
        owner = keeper.return_value.__enter__.return_value
        for response in ("", "net:[1]\n-\n"):
            owner.stdout = io.StringIO(response)
            rejected(lambda: net.run(plan(), "image", "storage", 1, "podman", "run", "command"))
        install.assert_called_once()
        start.assert_not_called()
    print("Network policy validation and missing firewall checks passed.")


class Echo(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.sendall(b"botille")


PROBE = r"""
import os, socket, sys
mode, host, port, other, public = sys.argv[1:]
assert os.environ["BOTILLE_NETWORK"] == mode
assert sys.stdin.read() == "piped input"
if mode != "unrestricted":
    assert not any(k.lower() in ("http_proxy", "https_proxy", "all_proxy") for k in os.environ)
def connect(address, number, allowed, echo=False):
    try:
        sock = socket.create_connection((address, int(number)), timeout=5)
    except OSError as error:
        assert not allowed, (address, number, error)
        return
    with sock:
        assert allowed, (address, number, "unexpected connection")
        if echo:
            assert sock.recv(7) == b"botille"

if mode != "offline":
    with socket.socket(socket.AF_INET6) as local:
        local.bind(("::1", 0))
        local.listen()
        connect("::1", local.getsockname()[1], True)
connect(host, port, mode in ("unrestricted", "restricted"), True)
connect(host, other, mode == "unrestricted", True)
connect("::ffff:" + host, other, mode == "unrestricted", True)
if mode != "unrestricted":
    connect("2606:4700:4700::1111", 443, False)
    if public:
        connect(public, 443, mode in ("internet", "restricted"))
        if mode == "restricted":
            connect(public, 80, False)
            connect("1.0.0.1", 443, False)
    if mode in ("offline", "restricted"):
        connect("1.1.1.1", 53, False)
        try:
            socket.getaddrinfo("example.org", 443, socket.AF_INET)
        except socket.gaierror:
            pass
        else:
            raise AssertionError("external DNS worked")
    if mode == "internet":
        with open("/etc/resolv.conf") as f:
            assert [s.split()[1] for s in f if s.startswith("nameserver ")] == ["1.1.1.1", "1.0.0.1"]
        connect("8.8.8.8", 53, False)
        if public == "1.1.1.1":
            assert socket.getaddrinfo("example.org", 443, socket.AF_INET)
print("ok", flush=True)
"""


def native(image, flags):
    # Exercise the Linux backend directly on a Podman machine without
    # installing a second copy of Nix in the VM.
    scripts = Path(__file__).resolve().parent
    driver = [sys.executable, "-I", str(scripts / "network.py")]
    config = dict(network="pasta:-4,--map-gw,-a,10.171.0.100,-n,24,-g,10.171.0.1",
                  networkPolicy="internet", dns=["1.1.1.1", "1.0.0.1"],
                  hostPorts=[], ports=[], allowedEndpoints=[], compatible=True)
    policy = subprocess.check_output([*driver, "plan", json.dumps(config), *flags], text=True)
    return [*driver, "run", policy, image, str(scripts / "storage.py"), "1", "podman",
            "run", "--rm", "-i", "--pull=never", "--userns=keep-id:uid=1000,gid=1000",
            "--passwd=false", "--cap-drop=ALL", "--entrypoint", "/bin/bash", image,
            "-euc", 'exec "$@"', "network-test"]


def exercise(launcher, public, image=None):
    with ExitStack() as stack:
        ports = []
        for _ in range(2):
            server = stack.enter_context(socketserver.TCPServer(("127.0.0.1", 0), Echo))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
            ports.append(str(server.server_address[1]))
        folder = stack.enter_context(tempfile.TemporaryDirectory(
            dir="/private/tmp" if sys.platform == "darwin" else "."))
        root = Path(folder).resolve()
        project = root / "project"
        project.mkdir()
        env = dict(os.environ, XDG_STATE_HOME=str(root / "state"), BOTILLE_MIN_FREE_GIB="0",
                   HTTPS_PROXY="http://127.0.0.1:9", ALL_PROXY="http://127.0.0.1:9")
        host = "10.171.0.1"
        if sys.platform == "darwin":
            out = subprocess.check_output(["podman", "machine", "ssh",
                                           "getent ahostsv4 host.containers.internal"])
            host = out.decode().split()[0]
        for mode, flags in [
            ("offline", ["--network", "offline"]),
            ("unrestricted", ["--allow-lan"]),
            ("internet", []),
            ("restricted", ["--network=restricted", "--host-port", ports[0],
                            "--allow-endpoint=" + (public or "1.1.1.1") + ":443"]),
        ]:
            prefix = native(image, flags) if image else [launcher, "--read-only", *flags]
            result = subprocess.run([*prefix, "python3", "-I", "-c",
                                     PROBE, mode, host, *ports, public], cwd=project, env=env,
                                    input="piped input", capture_output=True, text=True, timeout=240)
            assert result.returncode == 0 and result.stdout == "ok\n", (
                mode, result.stdout, result.stderr[-1400:])
            print(f"{mode} network checks passed.", flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "--unit":
        unit(sys.argv[2])
    elif sys.argv[1] == "--native":
        exercise(None, "1.1.1.1", sys.argv[2])
    else:
        exercise(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "1.1.1.1")
