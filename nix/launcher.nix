{
  pkgs,
  container,
  variant ? "full",
  registryImage ? null,
  podmanFlags,
  networkConfig,
  linuxTools ? [
    pkgs.util-linux
    pkgs.nftables
    pkgs.iproute2
    pkgs.coreutils
    pkgs.bash
  ],
  allowProtected ? false,
  resourceProfile ? "standard",
  volumePrefix ? "botille",
  image ? "botille:${container.imageTag}",
}:
let
  inherit (pkgs.stdenv.hostPlatform) isDarwin isAarch64;
  # Only these modules are importable from the application directory.
  # Python's isolated mode excludes the checkout and the user's site packages.
  modules = pkgs.linkFarm "botille-launcher" (
    map
      (name: {
        inherit name;
        path = ./${name};
      })
      [
        "launcher.py"
        "homes.py"
        "isolated.py"
        "network.py"
        "resources.py"
        "storage.py"
        "gc-store.sh"
        "home-state.py"
        "protected-session.sh"
        "session-tmp.sh"
        "snapshot.py"
      ]
  );
  config = {
    inherit
      podmanFlags
      networkConfig
      resourceProfile
      volumePrefix
      allowProtected
      variant
      ;
    platform = if isDarwin then "darwin" else "linux";
    architecture = if isAarch64 then "arm64" else "amd64";
    # A host Podman can be required by the machine's rootless configuration.
    # Keep the other Linux tools on PATH in either case.
    podmanBin = if isDarwin then null else "${pkgs.podman}/bin";
    toolsPath = if isDarwin then null else pkgs.lib.makeBinPath linuxTools;
    image = if registryImage == null then image else registryImage;
    archive = if registryImage == null then toString container else null;
  };
in
pkgs.writeTextFile {
  name = "botille-run";
  destination = "/bin/botille-run";
  executable = true;
  meta.mainProgram = "botille-run";
  text = ''
    #!${pkgs.python3}/bin/python3 -I
    import json
    import sys

    sys.path.insert(0, "${modules}")
    import launcher

    config = json.loads(${builtins.toJSON (builtins.toJSON config)})
    sys.exit(launcher.main(config, sys.argv[1:]))
  '';
}
