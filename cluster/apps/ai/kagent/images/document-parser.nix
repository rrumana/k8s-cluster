# CPU extraction only; the workload denies network egress and mounts no secrets.
{ nixpkgs ? (builtins.fetchTree { type = "github"; owner = "NixOS"; repo = "nixpkgs"; rev = "f9a75f41be3a74eab55d3a7679d34ad6cc0da977"; narHash = "sha256-Wojg9lIH/hDH91iDVH2/EPw8oDSpxjxhXONbU1yf4Zg="; }).outPath }:
let
  pkgs = import nixpkgs { system = "x86_64-linux"; };
in pkgs.dockerTools.buildLayeredImage {
  name = "kagent-document-parser";
  tag = "20261112";
  created = "1970-01-01T00:00:01Z";
  contents = [ (pkgs.buildEnv {
    name = "document-parser-root";
    paths = [ pkgs.python3 pkgs.poppler-utils pkgs.util-linux ];
    pathsToLink = [ "/bin" ];
  }) ];
  extraCommands = ''mkdir -p tmp; chmod 1777 tmp'';
  config = {
    User = "65532:65532";
    WorkingDir = "/tmp";
    Env = [ "PATH=/bin" "PYTHONDONTWRITEBYTECODE=1" "PYTHONUNBUFFERED=1" ];
    Entrypoint = [ "/bin/python3" "/app/server.py" ];
  };
}
