{ home }:
{ lib, config, ... }:
let
  inherit (lib)
    mkDefault
    mkIf
    mkOption
    types
    ;
in
{
  options = {
    volumePrefix = mkOption {
      type = types.strMatching "[a-zA-Z0-9][a-zA-Z0-9_.-]*";
      default = "botille";
      description = "Namespace for project homes, stores and named logins.";
    };

    resourceProfile = mkOption {
      type = types.enum [
        "review"
        "standard"
        "heavy"
        "unlimited"
      ];
      # Preserve wrappers that already budget resources with Podman flags.
      default =
        if lib.any (
          flag: builtins.match "(--(memory|cpus|cpu-quota|cpu-period)([= ].*)?|-m.*)" flag != null
        ) config.extraOptions then
          "unlimited"
        else
          "standard";
      description = ''
        Session memory and CPU budget.  Set to unlimited to delegate resource
        limits to the backend or to extraOptions.  The standard profile is
        the default unless extraOptions already sets memory or CPU limits.
        The launcher accepts a per-session override with --profile.
      '';
    };

    devshell = mkOption {
      type = types.bool;
      default = false;
      description = "Enable direnv integration inside the container (sets BOTILLE_DEVSHELL=1).";
    };

    networkPolicy = mkOption {
      type = types.enum [
        "offline"
        "internet"
        "restricted"
        "unrestricted"
      ];
      default =
        if config.network == "none" then
          "offline"
        else if config.allowLan then
          "unrestricted"
        else
          "internet";
      description = "Session network policy.  The launcher can override it with --network.";
    };

    allowedEndpoints = mkOption {
      type = types.listOf types.str;
      default = [ ];
      description = "Public IPv4:TCP-port destinations for restricted sessions.";
      example = [ "1.1.1.1:443" ];
    };

    allowLan = mkOption {
      type = types.bool;
      default = false;
      description = "Legacy shorthand for networkPolicy = \"unrestricted\".";
    };

    hostPorts = mkOption {
      type = types.listOf types.port;
      default = [ ];
      description = "Host TCP ports the container is allowed to reach through the firewall.";
      example = [
        8080
        11434
      ];
    };

    volumes = mkOption {
      type = types.listOf types.str;
      default = [ ];
      description = "Podman -v flags.  Mounts at ${home} or /var/nix-store override project storage.";
      example = [ "/host/path:/container/path:Z" ];
    };

    ports = mkOption {
      type = types.listOf types.str;
      default = [ ];
      description = "Port mappings passed to podman run as -p flags.";
      example = [ "8080:8080" ];
    };

    environment = mkOption {
      type = types.attrsOf types.str;
      default = { };
      description = "Environment variables passed to podman run as -e flags.";
    };

    dns = mkOption {
      type = types.listOf types.str;
      default = [ ];
      description = "DNS servers for the container.";
    };

    network = mkOption {
      type = types.str;
      default = "";
      description = "Podman transport.  Use networkPolicy to select the access policy.";
    };

    capabilities = mkOption {
      type = types.lazyAttrsOf (types.nullOr types.bool);
      default = { };
      description = ''
        Capabilities to configure. true = --cap-add, false = --cap-drop, null = default.

        The container user is non-root, so an added capability reaches
        commands through the ambient set.  Bubblewrap refuses to start a
        non-setuid process with any inherited or ambient capability, so
        adding a capability beyond SYS_ADMIN (which the entrypoint clears
        after its startup bind mount) breaks bubblewrap-based sandboxes,
        including `codex sandbox`.
      '';
    };

    securityOpt = mkOption {
      type = types.listOf types.str;
      default = [ ];
      description = "Security options passed to podman run.";
    };

    userns = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "User namespace mode.";
    };

    logDriver = mkOption {
      type = types.str;
      default = "";
      description = "Logging driver for the container.";
    };

    annotations = mkOption {
      type = types.attrsOf types.str;
      default = { };
      description = "OCI annotations passed to podman run.";
    };

    extraOptions = mkOption {
      type = types.listOf types.str;
      default = [ ];
      description = "Extra flags passed verbatim to podman run.";
    };
  };

  # Base values. List/attr types use normal priority so extraContainerModules
  # merge (append) rather than replace. Scalar types use mkDefault so
  # extraContainerModules can override with a plain assignment.
  config = {
    # The launcher supplies the home and store after resolving the physical
    # project path.  An explicit mount at either destination takes precedence.

    dns = [
      "1.1.1.1"
      "1.0.0.1"
    ];

    capabilities = {
      # The entrypoint clears SYS_ADMIN before starting the command.
      SYS_ADMIN = mkDefault true;
      NET_ADMIN = mkDefault false;
      NET_RAW = mkDefault false;
    };

    securityOpt = [
      "no-new-privileges"
      # SELinux labeling gives each run its own MCS category pair, making
      # files one run writes to the shared volumes unreadable by the next
      # (podman machine's Fedora CoreOS VM enforces SELinux, as do
      # Fedora/RHEL hosts).  The container boundary is the sandbox here,
      # so disable labeling rather than relabel the multi-GB store with
      # :Z on every run.
      "label=disable"
    ];

    network = mkDefault "pasta:-4,--map-gw,-a,10.171.0.100,-n,24,-g,10.171.0.1";
    userns = mkDefault "keep-id:uid=1000,gid=1000";
    extraOptions = [ "--passwd=false" ];
    logDriver = mkDefault "none";

    environment = mkIf config.devshell { BOTILLE_DEVSHELL = "1"; };
  };
}
