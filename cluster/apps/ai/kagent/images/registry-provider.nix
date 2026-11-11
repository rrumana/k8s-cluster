# Init image installs a static CredentialProvider executable into an emptyDir.
# No credentials are embedded in the artifact or copied to the host filesystem.
{ nixpkgs ? (builtins.getFlake "nixpkgs").outPath }:
let
  pkgs = import nixpkgs { system = "x86_64-linux"; };
  provider = pkgs.buildGoModule {
    pname = "kagent-registry-credential-provider";
    version = "20261111";
    src = ./registry-provider;
    vendorHash = null;
    env.CGO_ENABLED = "0";
    ldflags = [ "-s" "-w" ];
  };
in pkgs.dockerTools.buildLayeredImage {
  name = "kagent-registry-credential-provider";
  tag = "20261111";
  created = "1970-01-01T00:00:01Z";
  contents = [ (pkgs.buildEnv {
    name = "kagent-registry-provider-root";
    paths = [ provider pkgs.coreutils ];
    pathsToLink = [ "/bin" ];
  }) ];
  config.Entrypoint = [ "/bin/cp" ];
}
