{ pkgs, launcher }:
let
  testUser = "tester";

  tools = [
    {
      name = "claude-code";
      bin = "claude";
    }
    {
      name = "codex";
      bin = "codex";
    }
    {
      name = "gemini-cli";
      bin = "gemini";
    }
    {
      name = "copilot-cli";
      bin = "copilot";
    }
    {
      name = "opencode";
      bin = "opencode";
    }
    {
      name = "pi-coding-agent";
      bin = "pi";
    }
  ];

  mockPodman = pkgs.writeShellScriptBin "podman" ''
    exec ${pkgs.python3}/bin/python3 ${./test-launcher.py} --podman "$@"
  '';
  testLauncher =
    {
      isDarwin,
      digest ? null,
      reference ? false,
      managed ? false,
    }:
    import (if reference then ./launcher-shell.nix else ./launcher.nix) {
      pkgs = pkgs // {
        stdenv = pkgs.stdenv // {
          hostPlatform = pkgs.stdenv.hostPlatform // {
            inherit isDarwin;
          };
        };
        podman = mockPodman;
      };
      container =
        if digest == null then
          pkgs.writeText "mock-botille-image" "archive"
        else
          throw "registry app requested an archive";
      variant = if digest == null then "full" else "codex";
      registryImage = if digest == null then null else "example.org/botille@sha256:${digest}";
      image = "botille:mock-image";
      linuxTools = [ ];
      networkConfig = {
        # Recording tests have no network namespace.  Exercise the
        # filtered policies with the real backend in the VM below.
        networkPolicy = "unrestricted";
        network = "pasta:-4,--map-gw";
        dns = [ "1.1.1.1" ];
        hostPorts = [ ];
        ports = [ ];
        allowedEndpoints = [ ];
        compatible = true;
      };
      allowProtected = managed;
      podmanFlags = (import ./render-podman-flags.nix { inherit (pkgs) lib; }) {
        logDriver = "none";
        volumes = pkgs.lib.optional (!managed) "test-store:/var/nix-store";
        environment.EXAMPLE = "spaces 'quotes' \"double\" $HOME $(false)\nline";
        capabilities = {
          SYS_ADMIN = true;
          NET_ADMIN = false;
          NET_RAW = false;
        };
        securityOpt = [
          "no-new-privileges"
          "label=disable"
        ];
        userns = "keep-id:uid=1000,gid=1000";
        annotations.test = "literal *";
        extraOptions = [ "--passwd=false" ];
      };
    };

  archiveLauncher =
    isDarwin:
    pkgs.lib.getExe (testLauncher {
      inherit isDarwin;
    });
  registryLauncher =
    digit:
    pkgs.lib.getExe (testLauncher {
      inherit (pkgs.stdenv.hostPlatform) isDarwin;
      digest = pkgs.lib.concatStrings (builtins.genList (_: digit) 64);
    });

  compareLaunchers =
    isDarwin:
    let
      pair =
        managed:
        pkgs.lib.concatMapStringsSep " "
          (
            reference:
            pkgs.lib.getExe (testLauncher {
              inherit isDarwin managed reference;
            })
          )
          [
            true
            false
          ];
    in
    ''
      ${pkgs.python3}/bin/python3 ${./test-launcher.py} --compare ${mockPodman}/bin \
        ${pair false} ${pair true}
    '';

  subtestScript = builtins.concatStringsSep "\n" (
    map (t: ''
      with subtest("${t.name}"):
          output = launch("${t.bin} --version")
          print(f"${t.name}: {output.strip()}")
    '') tools
  );
in
{
  launcher-args = pkgs.runCommand "botille-launcher-tests" { } ''
    ${pkgs.python3}/bin/python3 ${./test-network.py} --unit ${./network.py}
    ${pkgs.python3}/bin/python3 ${./test-homes.py} --helper ${./home-state.py}
    ${pkgs.python3}/bin/python3 ${./test-launcher.py} --storage ${./storage.py}
    ${pkgs.python3}/bin/python3 ${./test-launcher.py} ${archiveLauncher false} ${mockPodman}/bin linux
    ${pkgs.python3}/bin/python3 ${./test-launcher.py} ${archiveLauncher true} ${mockPodman}/bin darwin
    ${pkgs.python3}/bin/python3 ${./test-launcher.py} --registry ${mockPodman}/bin \
      ${registryLauncher "1"} ${registryLauncher "2"}
    ${compareLaunchers false}
    ${compareLaunchers true}
    touch $out
  '';

  store-lifecycle =
    pkgs.runCommand "botille-store-lifecycle-tests"
      {
        nativeBuildInputs = [
          pkgs.bash
          pkgs.coreutils
          pkgs.util-linux
          pkgs.nix
        ];
      }
      ''
        ${pkgs.python3}/bin/python3 ${./test-store.py} ${./init-store.sh}
        touch $out
      '';

  ai-tools = pkgs.testers.runNixOSTest {
    name = "botille-ai-tools";
    nodes.machine = {
      environment.systemPackages = [ pkgs.git ];
      boot.kernelModules = [
        "nf_tables"
        "nft_reject_inet"
      ];
      virtualisation = {
        podman.enable = true;
        diskSize = 65536;
        memorySize = 2048;
      };
      users.users.${testUser} = {
        isNormalUser = true;
        linger = true;
        extraGroups = [ "podman" ];
        subUidRanges = [
          {
            startUid = 100000;
            count = 65536;
          }
        ];
        subGidRanges = [
          {
            startGid = 100000;
            count = 65536;
          }
        ];
      };
    };
    testScript = ''
      import json
      import shlex

      machine.wait_for_unit("default.target")
      uid = machine.succeed("id -u ${testUser}").strip()
      runtime = f"/run/user/{uid}"
      machine.wait_for_unit(f"user@{uid}.service")
      machine.wait_for_file(f"{runtime}/bus")
      machine.succeed("mkdir -p /home/${testUser}/project /home/${testUser}/other/project")
      machine.succeed("chown -R ${testUser}:users /home/${testUser}/project /home/${testUser}/other")

      launcher = "${pkgs.lib.getExe launcher}"

      # A plain su from the test driver stays in system.slice.  Run each
      # command under the user's manager so Podman can create limited scopes.
      def run_as_user(command: str, project: str = "/home/${testUser}/project") -> str:
          service = shlex.join([
              "env", f"XDG_RUNTIME_DIR={runtime}", f"DBUS_SESSION_BUS_ADDRESS=unix:path={runtime}/bus",
              "systemd-run", "--user", "--quiet", "--wait", "--pipe", "--collect",
              "--expand-environment=no", "--working-directory=" + project,
              "/run/current-system/sw/bin/bash", "-lc", command,
          ])
          return machine.succeed("su -l ${testUser} -c " + shlex.quote(service))

      def launch(command: str, project: str = "/home/${testUser}/project") -> str:
          return run_as_user(launcher + " " + command, project)

      with subtest("rootless Podman with delegated CPU and memory controllers"):
          host = json.loads(run_as_user("podman info --format=json"))["host"]
          assert host["security"]["rootless"], host["security"]
          assert host["cgroupManager"] == "systemd", host["cgroupManager"]
          assert {"cpu", "memory"}.issubset(host["cgroupControllers"]), host["cgroupControllers"]

      ${subtestScript}

      with subtest("persistent project identity"):
          first = launch("pwd").strip()
          second = launch("pwd", "/home/${testUser}/other/project").strip()
          assert first.startswith("/work/project-") and second.startswith("/work/project-")
          assert first != second
          assert launch("pwd").strip() == first
          launch("bash -c 'echo project-a > marker'")
          launch("bash -c 'test ! -e marker'", "/home/${testUser}/other/project")
          launch("bash -c 'test $(cat marker) = project-a'")
          launch("bash -c 'mkdir -p ~/.codex; echo persisted > ~/.codex/botille-test-state'")
          launch("bash -c 'test ! -e ~/.codex/botille-test-state'", "/home/${testUser}/other/project")
          launch("bash -c 'test $(cat ~/.codex/botille-test-state) = persisted'")

      with subtest("piped stdin"):
          output = run_as_user(f"printf piped-input | {launcher} cat")
          assert output == "piped-input"

      with subtest("concurrent resource profiles and live statistics"):
          run_as_user(f"${pkgs.python3}/bin/python3 ${./test-sessions.py} {launcher}")

      with subtest("project homes, login sharing and migration"):
          run_as_user(f"${pkgs.python3}/bin/python3 ${./test-homes.py} {launcher} {launcher} botille")

      with subtest("read-only and isolated workspaces"):
          run_as_user(f"${pkgs.python3}/bin/python3 ${./test-workspaces.py} {launcher}")

      with subtest("network policies, host services and IPv6"):
          # The build sandbox has no upstream DNS or internet connection.
          run_as_user(f"${pkgs.python3}/bin/python3 ${./test-network.py} {launcher} \"\"")

      with subtest("temporary files belong to one session"):
          dirs = '/tmp /var/tmp "$HOME/tmp" "$HOME/.codex/tmp" "$XDG_CACHE_HOME" "$PYTHONPYCACHEPREFIX" "$NPM_CONFIG_CACHE"'
          launch(shlex.join(["bash", "-euc", f'for d in {dirs}; do touch "$d/scratch-marker"; done']))
          launch(shlex.join(["bash", "-euc", f'for d in {dirs}; do test ! -e "$d/scratch-marker"; done']),
                 "/home/${testUser}/other/project")

      with subtest("collect retired images and keep user packages"):
        launch(shlex.join(["bash", "-euc", """
          roots=/nix/var/nix/gcroots
          echo retired > /tmp/closure-info
          old=$(nix-store --add /tmp/closure-info)
          ln -s "$old" "$roots/botille-images/$(basename "$old")"
          ln -s "$old" "$roots/botille-image"
          echo "$old" > old-path
          echo installed > /tmp/user-package
          user=$(nix-store --add /tmp/user-package)
          ln -s "$user" "$roots/user-package"
        """]))
        launch("--gc")
        launch("--gc")
        launch(shlex.join(["bash", "-euc", """
          roots=/nix/var/nix/gcroots
          test ! -L "$roots/botille-image"
          test ! -L "$roots/botille-images/$(basename "$(cat old-path)")"
          test ! -e "$(cat old-path)"
          test "$(cat "$roots/user-package")" = installed
          nix-store --check-validity "$BOTILLE_IMAGE_CLOSURE"
        """]))

      with subtest("devshell at the project path"):
          run_as_user("echo 'export BOTILLE_TEST_DEVSHELL=loaded' > .envrc")
          launch("--devshell bash -c 'test $BOTILLE_TEST_DEVSHELL = loaded'")

      with subtest("Claude onboarding follows the project path"):
          launch(shlex.join(["bash", "-c",
              'jq -e --arg project "$PWD" \' .projects[$project].hasTrustDialogAccepted \' "$CLAUDE_CONFIG_DIR/settings.json"'
          ]))

      with subtest("Codex sandbox inside rootless Podman"):
          launch("bash -euc 'touch /home/user/outside-workspace; rm /home/user/outside-workspace'")
          launch("codex sandbox -P :workspace -- bash -euc 'touch sandbox-probe; ! touch /home/user/outside-workspace'")
          launch("codex sandbox -P :read-only -- bash -euc 'test -f sandbox-probe; ! touch sandbox-probe'")
    '';
  };
}
