{
  pkgs,
  variant,
  llmAgentsPkgs,
  homeManagerPkg,
  serenaPkg,
}:
let
  claude-yolo = pkgs.writeShellScriptBin "claude-yolo" ''
    exec claude --dangerously-skip-permissions "$@"
  '';

  # Codex's /proc fallback still matches Bubblewrap's pre-0.12 path.
  # Keep newer Bubblewrap fixes and restore only the diagnostic it expects.
  # Remove once https://github.com/openai/codex/issues/52260 is fixed.
  bubblewrap =
    if pkgs.lib.versionAtLeast pkgs.bubblewrap.version "0.12" then
      pkgs.bubblewrap.overrideAttrs (old: {
        postPatch = (old.postPatch or "") + ''
          substituteInPlace bubblewrap.c \
            --replace-fail \
              "\"Can't mount proc on %s\"" \
              "\"Can't mount proc on /newroot%s\""
        '';
      })
    else
      pkgs.bubblewrap;

  # Preserve the full image's package order, including PATH precedence.
  common = [
    pkgs.bash
    bubblewrap
    pkgs.coreutils
    pkgs.git
    pkgs.gnugrep
    pkgs.gnused
    pkgs.gawk
    pkgs.findutils
    pkgs.which
    pkgs.less
    pkgs.neovim
    pkgs.iproute2
    pkgs.iputils
    pkgs.curl
    pkgs.wget
    pkgs.direnv
    pkgs.nix-direnv
    pkgs.cachix
    pkgs.nix
    pkgs.cacert
  ];
  agents = {
    claude = [
      llmAgentsPkgs.claude-code
      claude-yolo
    ];
    codex = [ llmAgentsPkgs.codex ];
    gemini = [ llmAgentsPkgs.gemini-cli ];
    copilot = [ llmAgentsPkgs.copilot-cli ];
    opencode = [ llmAgentsPkgs.opencode ];
    pi = [ llmAgentsPkgs.pi ];
  };
  selected =
    if variant == "full" then
      agents.claude ++ agents.codex ++ agents.gemini ++ agents.copilot ++ agents.opencode ++ agents.pi
    else
      agents.${variant};
  tools = [
    pkgs.python3
    pkgs.uv
  ]
  ++ pkgs.lib.optional (variant == "full" || variant == "claude") serenaPkg
  ++ [
    # Search & navigation
    pkgs.ripgrep
    pkgs.fd
    pkgs.tree
    pkgs.file
    # JSON & diffs
    pkgs.jq
    pkgs.diffutils
    pkgs.delta
    # Archives & hex
    pkgs.unixtools.xxd
    pkgs.unzip
    pkgs.gnutar
    # Git & GitHub
    pkgs.gh
    pkgs.openssh
    pkgs.gnupg
    # General
    pkgs.elan
    pkgs.nodejs
    pkgs.rsync
    pkgs.tmux
    pkgs.man
    pkgs.ncurses
    # Network analysis
    pkgs.nmap
    pkgs.tcpdump
    # pkgs.wireshark-cli # broken: upstream source hash mismatch in nixpkgs
    pkgs.netcat-gnu
    pkgs.traceroute
    pkgs.dnsutils
    pkgs.whois
    pkgs.mtr
    # Process & debug tools
    pkgs.procps
    pkgs.psmisc
    pkgs.lsof
    pkgs.htop
    pkgs.strace
    # Needed for mount --bind in the entrypoint
    pkgs.util-linux
    pkgs.starship
    pkgs.getent
    # Home environment
    homeManagerPkg
  ];
in
common ++ selected ++ tools
