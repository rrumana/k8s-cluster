# Shared minimal interpreter for the GitOps credential bootstrap, bounded model
# gateway and read-only MCP tools. Application code is projected from ConfigMaps.
{ nixpkgs ? (builtins.getFlake "nixpkgs").outPath }:
let
  pkgs = import nixpkgs { system = "x86_64-linux"; };
in pkgs.dockerTools.buildLayeredImage {
  name = "kagent-platform-python";
  tag = "20261111";
  created = "1970-01-01T00:00:01Z";
  contents = [ (pkgs.buildEnv {
    name = "kagent-python-root";
    paths = [ pkgs.python3 pkgs.openssl pkgs.cacert pkgs.coreutils ];
    pathsToLink = [ "/bin" "/etc/ssl/certs" ];
  }) ];
  extraCommands = ''
    mkdir -p tmp
    chmod 1777 tmp
  '';
  config = {
    User = "65532:65532";
    WorkingDir = "/tmp";
    Env = [
      "PATH=/bin"
      "SSL_CERT_FILE=/etc/ssl/certs/ca-bundle.crt"
      "PYTHONDONTWRITEBYTECODE=1"
      "PYTHONUNBUFFERED=1"
    ];
    Entrypoint = [ "/bin/python3" ];
  };
}
