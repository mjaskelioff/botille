{
  description = "Botille — AI containment tool running agents in a rootless Podman container";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    flake-parts.url = "github:hercules-ci/flake-parts";
    home-manager = {
      url = "github:nix-community/home-manager";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    llm-agents = {
      url = "github:numtide/llm-agents.nix";
      # Keep upstream's nixpkgs pin for its required packaging helpers and
      # binary cache.  Agent updates can outpace Botille's base packages.
    };
    serena = {
      url = "github:oraios/serena";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  # The flake loader requires a literal set here.  cache-config checks
  # these entries against nix/caches.nix, also used by the VM builder.
  nixConfig = {
    extra-substituters = [
      "https://mjaskelioff-botille.cachix.org"
      "https://delirium-systems.cachix.org"
      "https://cache.numtide.com"
      "https://nix-community.cachix.org"
    ];
    extra-trusted-public-keys = [
      "mjaskelioff-botille.cachix.org-1:7ubt1wsOEkHVa6B85OnxKidmU3dc6YRXa1MrqjVm3Yo="
      "delirium-systems.cachix.org-1:66ovNl3TR96B++WAvUK0U6nmrejRLR3DYoFzQbKnPHs="
      "niks3.numtide.com-1:DTx8wZduET09hRmMtKdQDxNNthLQETkc/yaX7M4qK0g="
      "nix-community.cachix.org-1:mB9FSh9qf2dCimDSUo8Zy7bkq5CX+/rkCWyvRCYg3Fs="
    ];
  };

  outputs =
    inputs:
    let
      cacheData = import ./nix/caches.nix;
      variants = builtins.fromJSON (builtins.readFile ./nix/variants.json);
      pinned =
        ref:
        builtins.isString ref
        && builtins.match "[a-z0-9.-]+(:[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}" ref != null;
      # The first publication supplies the pins for the launchers in a
      # separate, reviewable change.  Archive builds are independent of it.
      registry =
        if builtins.pathExists ./nix/images.json then
          let
            release = builtins.fromJSON (builtins.readFile ./nix/images.json);
          in
          assert builtins.match "[0-9a-f]{40}" release.source != null;
          assert builtins.attrNames release.images == builtins.sort builtins.lessThan variants;
          assert builtins.all (
            refs:
            builtins.attrNames refs == [
              "aarch64-linux"
              "index"
              "x86_64-linux"
            ]
            && builtins.all pinned (builtins.attrValues refs)
          ) (builtins.attrValues release.images);
          release.images
        else
          { };
      linuxSystem = system: { "aarch64-darwin" = "aarch64-linux"; }.${system} or system;

      # Core builder - wraps all per-system derivations so that both
      # apps.default and lib.mkApp share the same logic.
      mkBotille =
        {
          system,
          variant ? "full",
          registryImage ? null,
          extraHomeManagerModules ? [ ],
          extraContainerModules ? [ ],
        }:
        assert builtins.elem variant variants;
        assert registryImage == null || (extraHomeManagerModules == [ ] && pinned registryImage);
        let
          # The container image and everything inside it are Linux
          # derivations.  On Darwin they are built for the matching Linux
          # architecture and run inside the podman machine VM.
          containerSystem = linuxSystem system;

          pkgs = import inputs.nixpkgs {
            system = containerSystem;
            config.allowUnfree = true;
          };

          # Host-side packages, used only for the launcher script.
          hostPkgs =
            if containerSystem == system then
              pkgs
            else
              import inputs.nixpkgs {
                inherit system;
                config.allowUnfree = true;
              };

          home = "/home/user";

          containerConfig =
            (pkgs.lib.evalModules {
              modules = [
                (import ./nix/container-options.nix { inherit home; })
              ]
              ++ extraContainerModules;
            }).config;

          renderPodmanFlags = import ./nix/render-podman-flags.nix { inherit (pkgs) lib; };
          podmanFlags = renderPodmanFlags containerConfig;

          containerPackages = import ./nix/packages.nix {
            inherit pkgs variant;
            llmAgentsPkgs = inputs.llm-agents.packages.${containerSystem};
            homeManagerPkg = inputs.home-manager.packages.${containerSystem}.home-manager;
            serenaPkg = inputs.serena.packages.${containerSystem}.default;
          };

          # Home-manager activation package (built at Nix time, activated at container start).
          # extraHomeManagerModules are appended last so they can override base settings.
          hmActivation =
            (inputs.home-manager.lib.homeManagerConfiguration {
              inherit pkgs;
              modules = [
                ./nix/home.nix
              ]
              ++ extraHomeManagerModules;
            }).activationPackage;

          # Generate nix.conf from shared cache data
          cacheLines = builtins.concatStringsSep "" (
            map (c: "extra-substituters = ${c.url}\nextra-trusted-public-keys = ${c.key}\n") cacheData.caches
          );
          nixConf = pkgs.writeTextDir "etc/nix/nix.conf" ''
            build-users-group =
            max-jobs = auto
            auto-optimise-store = true
            use-xdg-base-directories = true
            experimental-features = nix-command flakes
            ${cacheLines}
          '';

          fakeNss = pkgs.dockerTools.fakeNss.override {
            extraPasswdLines = [ "user:x:1000:1000::${home}:/bin/bash" ];
            extraGroupLines = [ "user:x:1000:" ];
          };

          # The entrypoint receives the registration paths through the image
          # environment, so it can itself be included without a dependency cycle.
          entrypoint = import ./nix/entrypoint.nix {
            inherit pkgs home hmActivation;
          };

          # Registration info for the packages and startup scripts in the image.
          imageClosureInfo = pkgs.closureInfo {
            rootPaths = containerPackages ++ [
              fakeNss
              nixConf
              hmActivation
              entrypoint
            ];
          };

          # closureInfo doesn't include itself in its own registration.
          # Without this, the GC root (which points to imageClosureInfo)
          # is dangling from Nix's perspective and nix store gc ignores it,
          # collecting unreferenced leaf paths like nixConf and fakeNss.
          closureInfoReg = pkgs.closureInfo {
            rootPaths = [ imageClosureInfo ];
          };

          container = import ./nix/container.nix {
            inherit
              pkgs
              containerPackages
              nixConf
              entrypoint
              home
              fakeNss
              imageClosureInfo
              closureInfoReg
              ;
          };

          launcher = import ./nix/launcher.nix {
            pkgs = hostPkgs;
            inherit
              container
              podmanFlags
              variant
              registryImage
              ;
            networkConfig = {
              inherit (containerConfig)
                networkPolicy
                network
                dns
                hostPorts
                allowedEndpoints
                ports
                ;
              # Raw Podman options can replace the network or add privileges.
              compatible =
                containerConfig.capabilities.NET_ADMIN == false
                && containerConfig.capabilities.NET_RAW == false
                && !(containerConfig.environment ? BOTILLE_NETWORK)
                && !(containerConfig.environment ? BOTILLE_NETNS)
                && builtins.all (
                  flag:
                  flag == "--passwd=false"
                  || builtins.match "--(memory|cpus|cpu-quota|cpu-period)=[0-9.]+[a-zA-Z]*" flag != null
                ) containerConfig.extraOptions;
            };
            # Raw options can add mounts or bypass the entrypoint.
            allowProtected =
              containerConfig.volumes == [ ]
              && builtins.all (flag: flag == "--passwd=false") containerConfig.extraOptions
              && (containerConfig.environment.BOTILLE_DEVSHELL or "0") != "1"
              && builtins.all (cap: cap == "SYS_ADMIN" || containerConfig.capabilities.${cap} != true) (
                builtins.attrNames containerConfig.capabilities
              );
            inherit (containerConfig) resourceProfile volumePrefix;
          };

        in
        {
          inherit
            pkgs
            hostPkgs
            container
            launcher
            ;
          app = {
            type = "app";
            program = pkgs.lib.getExe launcher;
            meta.description = "Run coding agents in a rootless Podman container";
          };
        };

    in
    inputs.flake-parts.lib.mkFlake { inherit inputs; } {
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "aarch64-darwin"
      ];

      perSystem =
        { system, ... }:
        let
          built = mkBotille { inherit system; };
          inherit (built) hostPkgs container launcher;
          inherit (hostPkgs) lib;
          images = lib.genAttrs variants (variant: mkBotille { inherit system variant; });
          tests = import ./nix/tests.nix {
            pkgs = hostPkgs;
            inherit launcher;
          };
        in
        {
          packages =
            lib.mapAttrs' (name: value: lib.nameValuePair "container-${name}" value.container) images
            // {
              inherit container;
              default = container;
            };

          apps =
            lib.mapAttrs (_: value: value.app) images
            // lib.mapAttrs' (
              variant: refs:
              lib.nameValuePair "registry-${variant}"
                (mkBotille {
                  inherit system variant;
                  registryImage = refs.${linuxSystem system};
                }).app
            ) registry
            // {
              default = built.app;
            };

          checks = {
            inherit (tests) launcher-args;
            cache-config =
              let
                declared = (import ./flake.nix).nixConfig;
              in
              assert declared.extra-substituters == map (cache: cache.url) cacheData.caches;
              assert declared.extra-trusted-public-keys == map (cache: cache.key) cacheData.caches;
              hostPkgs.runCommand "botille-cache-config" { } "touch $out";
            statix = hostPkgs.runCommand "statix" { nativeBuildInputs = [ hostPkgs.statix ]; } ''
              statix check ${inputs.self}
              touch $out
            '';

            deadnix = hostPkgs.runCommand "deadnix" { nativeBuildInputs = [ hostPkgs.deadnix ]; } ''
              deadnix --fail ${inputs.self}
              touch $out
            '';
          }
          // hostPkgs.lib.optionalAttrs hostPkgs.stdenv.hostPlatform.isLinux {
            inherit (tests) ai-tools store-lifecycle;
          };

          formatter = hostPkgs.nixfmt;
        };

      # mkBotille exposes both the app and its Linux container for wrapper
      # flakes.  Keep mkApp as the compatible app-only interface.
      # See README.md for a wrapper that also supports the macOS builder.
      flake.lib = {
        inherit mkBotille variants;
        mkApp = args: (mkBotille args).app;
      };
    };
}
