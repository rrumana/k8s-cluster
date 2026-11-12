# CPU extraction only; the workload denies network egress and mounts no secrets.
{ nixpkgs ? (builtins.getFlake "nixpkgs").outPath }:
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
