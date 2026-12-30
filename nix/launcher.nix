{
  pkgs,
  container,
  hooksDir,
  podmanFlags,
  hostPorts ? [ ],
  allowLan ? false,
  allowProtected ? false,
  resourceProfile ? "standard",
  volumePrefix ? "botille",
  image ? "botille:${container.imageTag}",
}:
let
  inherit (pkgs.lib) optionals optionalString;
  isDarwin = pkgs.stdenv.hostPlatform.isDarwin;
  staticFlags = builtins.concatStringsSep " \\\n      " podmanFlags;
  hostPortsInit = builtins.concatStringsSep " " (map toString hostPorts);
  allowLanInit = if allowLan then "true" else "false";
  # On Darwin the hooks are skipped entirely: podman-remote has no
  # --hooks-dir, and the hook scripts live in the Mac's Nix store, which
  # the podman machine VM cannot see.
  hooksFlag = optionalString (hooksDir != null) ''--hooks-dir "${hooksDir}"'';
in
pkgs.writeShellApplication {
  name = "botille-run";
  # On Darwin, podman must come from the host: the client has to match the
  # podman machine's server version, and the machine is managed outside Nix.
  runtimeInputs = optionals (!isDarwin) [ pkgs.podman ];
  text = ''
    # Use the physical host path so symlink aliases share a workspace.
    # The digest distinguishes checkouts with the same directory name.
    host_workdir=$(pwd -P)
    if command -v sha256sum >/dev/null 2>&1; then
      work_hash=$(printf '%s' "$host_workdir" | sha256sum)
    else
      work_hash=$(printf '%s' "$host_workdir" | shasum -a 256)
    fi
    work_name="''${host_workdir##*/}"
    work_name="''${work_name//[^a-zA-Z0-9_-]/-}"
    work_name="''${work_name:0:48}"
    container_workdir="/work/''${work_name:-project}-''${work_hash:0:16}"

    ${optionalString isDarwin ''
      if ! command -v podman >/dev/null 2>&1; then
        echo "botille: podman not found — install it (e.g. brew install podman), then: podman machine init && podman machine start" >&2
        exit 1
      fi
      machine_state=$(podman machine inspect --format '{{.State}}' 2>/dev/null || true)
      if [ "$machine_state" != "running" ]; then
        echo "botille: no running podman machine (state: ''${machine_state:-none})" >&2
        echo "botille: run: podman machine start (or podman machine init first)" >&2
        exit 1
      fi
      # Test the physical path: it is what gets bind-mounted below, and a
      # symlink under /Users may resolve to an unshared location.
      case "$host_workdir" in
        /Users/* | /private/* | /tmp/* | /var/folders/* | /Volumes/*) ;;
        *)
          echo "botille: warning: $host_workdir is outside the podman machine's default shared directories (/Users, /private, /tmp, /var/folders, /Volumes); the project mount may appear empty" >&2
          ;;
      esac
    ''}
    # Monitoring never prepares an image, takes a storage lock or runs GC.
    resources=(${pkgs.python3}/bin/python3 -I ${./resources.py})
    homes=(${pkgs.python3}/bin/python3 -I ${./homes.py})
    migration=""
    case "''${1:-}" in
      status|sessions)
        if [ "$#" -ne 1 ]; then
          echo "botille: $1 must be used on its own" >&2
          exit 1
        fi
        exec "''${resources[@]}" "$1"
        ;;
      migrate)
        migration=preview
        shift
        ;;
    esac

    # Runtime flags — these layer on top of the declarative config.
    # Parse before loading the image so a bad flag fails fast, without
    # first removing and reloading the image.
    allow_lan=${allowLanInit}
    devshell=false
    workspace=direct
    patch=""
    share_claude=false
    share_memory=false
    share_instructions=false
    identity=""
    identity_words=0
    port_flags=()
    host_ports=(${hostPortsInit})
    volume_flags=()
    container_args=()
    collect=false
    profile=${pkgs.lib.escapeShellArg resourceProfile}
    original_count=$#
    while [ $# -gt 0 ]; do
      if [ -n "$migration" ]; then
        case "$1" in
          --apply) migration=apply; shift; continue ;;
          --identity|--identity=*) ;;
          *) echo "botille: usage: migrate [--identity AGENT:NAME] [--apply]" >&2; exit 1 ;;
        esac
      fi
      case "$1" in
        --read-only|--isolated)
          if [ "$workspace" != direct ]; then
            echo "botille: choose only one workspace mode" >&2
            exit 1
          fi
          workspace="''${1#--}"
          shift
          ;;
        --export-patch|--export-patch=*)
          if [ -n "$patch" ]; then
            echo "botille: choose only one patch destination" >&2
            exit 1
          fi
          if [ "$1" = --export-patch ]; then
            shift
            patch="''${1:-}"
          else
            patch="''${1#--export-patch=}"
          fi
          if [ -z "$patch" ]; then
            echo "botille: --export-patch requires a new file outside the project" >&2
            exit 1
          fi
          shift
          ;;
        --identity|--identity=*)
          if [ -n "$identity" ]; then
            echo "botille: select only one identity" >&2
            exit 1
          fi
          if [ "$1" = --identity ]; then
            identity_words=2
            shift
            identity="''${1:-}"
          else
            identity_words=1
            identity="''${1#--identity=}"
          fi
          if ! [[ "$identity" =~ ^(codex|claude|gemini|pi):[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$ ]]; then
            echo "botille: expected --identity AGENT:NAME (codex, claude, gemini or pi)" >&2
            exit 1
          fi
          shift
          ;;
        --apply)
          echo "botille: --apply is only valid with migrate" >&2
          exit 1
          ;;
        --profile)
          if [ $# -lt 2 ]; then
            echo "botille: --profile requires a name" >&2
            exit 1
          fi
          profile=$2
          shift 2
          ;;
        --profile=*)
          profile="''${1#--profile=}"
          shift
          ;;
        --gc)
          if [ "$#" -ne 1 ] || [ "$original_count" -ne $((1 + identity_words)) ]; then
            echo "botille: use [--identity AGENT:NAME] --gc on its own" >&2
            exit 1
          fi
          collect=true
          shift
          ;;
        --allow-lan)
          allow_lan=true
          shift
          ;;
        --devshell)
          devshell=true
          shift
          ;;
        --share-claude)
          share_claude=true
          shift
          ;;
        --share-instructions)
          share_instructions=true
          shift
          ;;
        --share-memory)
          share_memory=true
          shift
          ;;
        -p|--port)
          if [ $# -lt 2 ]; then
            echo "botille: $1 requires an argument (e.g. --port 3000)" >&2
            exit 1
          fi
          port_flags+=("-p" "$2")
          shift 2
          ;;
        --port=*)
          port_flags+=("-p" "''${1#--port=}")
          shift
          ;;
        -v|--volume)
          if [ $# -lt 2 ]; then
            echo "botille: $1 requires an argument (e.g. -v /host/path:/container/path)" >&2
            exit 1
          fi
          volume_flags+=("-v" "$2")
          shift 2
          ;;
        --volume=*)
          volume_flags+=("-v" "''${1#--volume=}")
          shift
          ;;
        --host-port)
          if [ $# -lt 2 ]; then
            echo "botille: $1 requires a port number (e.g. --host-port 8080)" >&2
            exit 1
          fi
          if ! [[ "$2" =~ ^[0-9]+$ ]] || [ "$2" -lt 1 ] || [ "$2" -gt 65535 ]; then
            echo "botille: invalid port: $2 (must be 1-65535)" >&2
            exit 1
          fi
          host_ports+=("$2")
          shift 2
          ;;
        --host-port=*)
          _hp="''${1#--host-port=}"
          if ! [[ "$_hp" =~ ^[0-9]+$ ]] || [ "$_hp" -lt 1 ] || [ "$_hp" -gt 65535 ]; then
            echo "botille: invalid port: $_hp (must be 1-65535)" >&2
            exit 1
          fi
          host_ports+=("$_hp")
          shift
          ;;
        --)
          shift
          container_args=("$@")
          break
          ;;
        *)
          container_args=("$@")
          break
          ;;
      esac
    done

    if [ -n "$patch" ] && [ "$workspace" != isolated ]; then
      echo "botille: --export-patch requires --isolated" >&2
      exit 1
    fi
    if [ "$workspace" != direct ]; then
      if "$devshell" || "$share_memory" || [ -n "$identity" ] || [ "''${#volume_flags[@]}" -gt 0 ]; then
        echo "botille: --$workspace cannot use --devshell, --share-memory, --identity or extra volumes" >&2
        exit 1
      fi
      if [[ "$host_workdir" == *:* || "$HOME" == *:* ]]; then
        echo "botille: a mount path contains a colon" >&2
        exit 1
      fi
      ${optionalString (!allowProtected) ''
        echo "botille: --$workspace requires a wrapper without additional mounts, raw options, capabilities or an automatic devshell" >&2
        exit 1
      ''}
    fi

    image=${pkgs.lib.escapeShellArg image}
    nix_store_path="${container}"
    prefix=${pkgs.lib.escapeShellArg volumePrefix}
    key="''${work_hash:0:16}"
    agent="''${identity%%:*}"
    login=""
    if [ -n "$identity" ]; then
      key="$key-''${identity/:/-}"
      login="$prefix-identity-''${identity/:/-}"
    fi
    project_home="$prefix-home-$key"
    project_store="$prefix-nix-$key"
    custom_home=false
    custom_store=false
    # Commas separate pasta options within one --network argument.
    # shellcheck disable=SC2054
    static_flags=(${staticFlags})
    mount_specs=("''${static_flags[@]}" "''${volume_flags[@]}")
    for ((i=0; i+1<''${#mount_specs[@]}; i++)); do
      if [ "''${mount_specs[i]}" != -v ]; then continue; fi
      case "''${mount_specs[i+1]}" in
        *:/home/user|*:/home/user:*) custom_home=true ;;
        *:/var/nix-store|*:/var/nix-store:*) custom_store=true ;;
      esac
    done
    if [ -n "$identity$migration" ] && { "$custom_home" || "$custom_store"; }; then
      echo "botille: identity and migration require managed volumes.  Set volumePrefix instead of overriding the home or store." >&2
      exit 1
    fi
    if [ -n "$migration" ]; then
      exec "''${homes[@]}" "$migration" ${./home-state.py} "$image" "$nix_store_path" \
        "$prefix-home" "$project_home" "$login" "$agent" "$container_workdir"
    fi
    # Protected sessions keep both directories in the writable layer.
    if [ "$workspace" = direct ]; then
      if ! "$custom_home"; then
        volume_flags+=(-v "$project_home:/home/user")
      fi
      if ! "$custom_store"; then
        volume_flags+=(-v "$project_store:/var/nix-store")
      fi
    fi
    resource_flags=()
    if [ "$collect" != true ]; then
      limits=$("''${resources[@]}" limits "$profile")
      read -r memory cpus <<< "$limits"
      if [ "$memory" -gt 0 ]; then
        profile_summary="$profile, $memory MiB, $cpus CPUs"
        resource_flags+=("--memory=''${memory}m" "--cpus=$cpus"
          -e "BOTILLE_MEMORY_MIB=$memory" -e "BOTILLE_CPUS=$cpus")
      else
        profile_summary="no Botille limits"
        cpus=-
      fi
      resource_flags+=(--label io.botille.session=true
        --label "io.botille.project=''${container_workdir##*/}"
        --label "io.botille.memory-mib=$memory"
        --label "io.botille.profile=$profile" --label "io.botille.cpus=$cpus")
    fi

    # Run maintenance before taking over the terminal.  Pass mount overrides
    # so collection always checks the volume this launch will actually use.
    image_entrypoint=$(${pkgs.python3}/bin/python3 -I ${./storage.py} \
      "$image" "$nix_store_path" "${./gc-store.sh}" "${./session-tmp.sh}" "$collect" \
      ${if isDarwin then "darwin" else "linux"} \
      "''${static_flags[@]}" \
      "''${volume_flags[@]}" </dev/null)
    if [ "$collect" = true ]; then
      exit 0
    fi

    tty_flags=(-i)
    if [ -t 0 ] && [ -t 1 ]; then
      tty_flags+=(-t)
    fi
    # Forward host terminal identity so CLI tools (claude, delta, etc.)
    # can detect the real emulator and enable full colour/highlighting.
    terminal_flags=()
    for _var in \
      TERM_PROGRAM TERM_PROGRAM_VERSION \
      KITTY_WINDOW_ID KITTY_PID \
      ALACRITTY_LOG ALACRITTY_SOCKET \
      WT_SESSION \
      KONSOLE_VERSION \
      GNOME_TERMINAL_SERVICE \
      VTE_VERSION \
      XTERM_VERSION \
      TERMINATOR_UUID \
      TILIX_ID \
    ; do
      _val="''${!_var:-}"
      if [ -n "$_val" ]; then
        terminal_flags+=(-e "$_var=$_val")
      fi
    done

    # Forward host timezone
    tz_env="''${TZ:-}"
    ${
      if isDarwin then
        # Bind sources resolve inside the podman machine VM, so mounting
        # /etc/localtime would pick up the VM's clock; derive TZ from the
        # Mac's /etc/localtime symlink instead.
        ''
          if [ -z "$tz_env" ]; then
            _lt=$(readlink /etc/localtime 2>/dev/null || true)
            case "$_lt" in
              *zoneinfo/*) tz_env="''${_lt#*zoneinfo/}" ;;
            esac
          fi
        ''
      else
        ''
          if [ -f /etc/localtime ]; then
            volume_flags+=(-v /etc/localtime:/etc/localtime:ro)
          fi
        ''
    }

    ${
      if isDarwin then
        ''
          lan_annotation=""
          host_port_annotation=""
          if [ "$allow_lan" != true ]; then
            echo "botille: warning: LAN blocking is unavailable on macOS (the firewall hooks are Linux-only); the container can reach your LAN" >&2
          fi
          if [ ''${#host_ports[@]} -gt 0 ]; then
            echo "botille: note: --host-port has no effect on macOS; services on the Mac are reachable at host.containers.internal" >&2
          fi
        ''
      else
        ''
          lan_annotation="--annotation io.botille.block-lan=true"
          if [ "$allow_lan" = true ]; then
            lan_annotation=""
          fi
          host_port_annotation=""
          if [ ''${#host_ports[@]} -gt 0 ]; then
            host_port_list=$(IFS=,; echo "''${host_ports[*]}")
            host_port_annotation="--annotation io.botille.allow-host-tcp=$host_port_list"
          fi
        ''
    }
    if [ -n "$tz_env" ]; then
      terminal_flags+=(-e "TZ=$tz_env")
    fi
    if [ "$devshell" = true ]; then
      terminal_flags+=(-e BOTILLE_DEVSHELL=1)
    fi

    # --share-memory: mount only the current
    # project's state directory (memory, transcripts) read-write so container
    # sessions persist to the host; safe alongside an agent-config clone.
    # Claude Code keys project state by the working directory with every
    # non-alphanumeric character replaced by "-"; map the host state to this
    # run's distinct container working directory.  Use the physical path on
    # both sides: host Claude Code keys by process.cwd(), which resolves
    # symlinks, and the container workspace identity above is physical too.
    _host_claude="$HOME/.claude"
    _cfg=/home/user/.claude
    if "$share_instructions"; then
      for name in AGENTS.md skills; do
        if [ -e "$HOME/.codex/$name" ]; then
          volume_flags+=(-v "$HOME/.codex/$name:/home/user/.codex/$name:ro")
        fi
      done
    fi
    if "$share_claude" || "$share_instructions"; then
      if [ -f "$_host_claude/CLAUDE.md" ]; then
        volume_flags+=("-v" "$_host_claude/CLAUDE.md:$_cfg/CLAUDE.md:ro")
      fi
      if [ -d "$_host_claude/skills" ]; then
        volume_flags+=("-v" "$_host_claude/skills:$_cfg/skills:ro")
      fi
    fi
    if [ "$share_memory" = true ]; then
      _proj="$_host_claude/projects/''${host_workdir//[^a-zA-Z0-9]/-}"
      mkdir -p "$_proj"
      _container_proj="''${container_workdir//[^a-zA-Z0-9]/-}"
      volume_flags+=("-v" "$_proj:$_cfg/projects/$_container_proj")
    fi

    echo "botille: starting container ($workspace, $profile_summary)" >&2
    if [ "''${#container_args[@]}" -eq 0 ]; then
      container_args=(/bin/bash)
    fi
    runner=(podman)
    startup_dir=$container_workdir
    if [ "$workspace" != direct ]; then
      # Keep activation outside the checkout.  Enter it only after the
      # image has dropped its mount capability and trust has been reset.
      startup_dir=/tmp
      terminal_flags+=(-e BOTILLE_DEVSHELL=0)
      container_args=(/bin/bash -euc "$(<${./protected-session.sh})" botille-protected
        "$container_workdir" "$workspace" "''${container_args[@]}")
      if [ "$workspace" = read-only ]; then
        volume_flags+=(-v "$host_workdir:$container_workdir:ro")
      else
        runner=(${pkgs.python3}/bin/python3 -I ${./isolated.py} ${./snapshot.py}
          "$image" "$host_workdir" "$container_workdir" "$patch" "$memory" "$cpus")
      fi
    elif [ -n "$identity" ]; then
      runner=("''${homes[@]}" run ${./home-state.py} "$image" "$project_home" "$login" "$agent")
    fi
    if [ "$workspace" = direct ]; then
      volume_flags+=(-v "$host_workdir:$container_workdir")
    fi
    # Podman owns cleanup even when the client loses its connection.
    # shellcheck disable=SC2086
    exec "''${runner[@]}" ${hooksFlag} run --rm \
      "''${static_flags[@]}" \
      "''${resource_flags[@]}" \
      "''${tty_flags[@]}" \
      $lan_annotation \
      $host_port_annotation \
      "''${terminal_flags[@]}" \
      "''${port_flags[@]}" \
      "''${volume_flags[@]}" \
      --pull=never \
      --detach-keys="" \
      -e "BOTILLE_WORKDIR=$startup_dir" \
      -w "$startup_dir" \
      --entrypoint /bin/bash "$image" -euc "$(<${./session-tmp.sh})" \
      botille-session "$image_entrypoint" "''${container_args[@]}"
  '';
}
