# Binary built from the pinned upstream source plus research-runtime/*.go.
{ runtimeBinary, imageName ? "kagent-research-runtime", nixpkgs ? (builtins.fetchTree { type = "github"; owner = "NixOS"; repo = "nixpkgs"; rev = "f9a75f41be3a74eab55d3a7679d34ad6cc0da977"; narHash = "sha256-Wojg9lIH/hDH91iDVH2/EPw8oDSpxjxhXONbU1yf4Zg="; }).outPath }:
let
  pkgs = import nixpkgs { system = "x86_64-linux"; };
  binary = builtins.path { path = runtimeBinary; name = "kagent-research-runtime-binary"; };
  root = pkgs.runCommand "kagent-research-runtime-root" {} ''
    mkdir -p $out
    cp ${binary} $out/app
    chmod 0555 $out/app
  '';
in pkgs.dockerTools.buildLayeredImage {
  name = imageName;
  tag = "1.0.0-20261112";
  created = "1970-01-01T00:00:01Z";
  contents = [ root (pkgs.buildEnv {
    name = "kagent-research-runtime-env";
    paths = [ pkgs.bash pkgs.gitMinimal pkgs.cacert ];
    pathsToLink = [ "/bin" "/etc/ssl/certs" ];
  }) ];
  extraCommands = ''
    mkdir -p tmp home/kagent config skills plugins data/plugins
    chmod 1777 tmp
    chmod 0777 home/kagent config skills plugins data data/plugins
  '';
  config = {
    User = "65532:65532";
    WorkingDir = "/";
    Env = [ "PATH=/bin" "HOME=/home/kagent" "SSL_CERT_FILE=/etc/ssl/certs/ca-bundle.crt" ];
    Entrypoint = [ "/app" ];
    Labels."org.opencontainers.image.source" = "https://github.com/kagent-dev/kagent";
  };
}
