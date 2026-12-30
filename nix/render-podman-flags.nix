# Return one literal argument per element, including values with whitespace.
{ lib }:
let
  inherit (lib)
    concatLists
    filterAttrs
    mapAttrsToList
    optional
    ;
  capAdds = filterAttrs (_: v: v != null && v);
  capDrops = filterAttrs (_: v: v != null && !v);
in
cfg:
concatLists [
  [
    "--log-driver=${cfg.logDriver}"
  ]
  (concatLists (
    map (v: [
      "-v"
      v
    ]) cfg.volumes
  ))
  (concatLists (
    mapAttrsToList (k: v: [
      "-e"
      "${k}=${v}"
    ]) cfg.environment
  ))
  (map (k: "--cap-add=${k}") (builtins.attrNames (capAdds cfg.capabilities)))
  (map (k: "--cap-drop=${k}") (builtins.attrNames (capDrops cfg.capabilities)))
  (concatLists (
    map (s: [
      "--security-opt"
      s
    ]) cfg.securityOpt
  ))
  (optional (cfg.userns != null) "--userns=${cfg.userns}")
  (concatLists (
    mapAttrsToList (k: v: [
      "--annotation"
      "${k}=${v}"
    ]) cfg.annotations
  ))
  cfg.extraOptions
]
