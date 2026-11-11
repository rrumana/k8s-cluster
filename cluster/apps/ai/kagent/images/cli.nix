# Pinned upstream CLI for an out-of-band GitOps migration Job.
{ nixpkgs ? (builtins.getFlake "nixpkgs").outPath }:
let
  pkgs = import nixpkgs { system = "x86_64-linux"; };
  cli = pkgs.fetchurl {
    url = "https://github.com/kagent-dev/kagent/releases/download/v1.0.0/kagent-linux-amd64";
    sha256 = "c1a0a37767c4c2526e6d42b7016cfc11e69e82e321f6b84c1499d539d0dd864d";
  };
  root = pkgs.runCommand "kagent-cli-root" {} ''
    mkdir -p $out/bin
    cp ${cli} $out/bin/kagent
    chmod 0555 $out/bin/kagent
  '';
in pkgs.dockerTools.buildLayeredImage {
  name = "kagent-migration-cli";
  tag = "1.0.0";
  created = "1970-01-01T00:00:01Z";
  contents = [ root pkgs.cacert ];
  config = {
    User = "65532:65532";
    Env = [ "HOME=/tmp" "SSL_CERT_FILE=/etc/ssl/certs/ca-bundle.crt" ];
    Entrypoint = [ "/bin/kagent" ];
  };
}
