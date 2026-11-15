{ system ? builtins.currentSystem }:
let
  source = builtins.fetchTree {
    type = "github"; owner = "NixOS"; repo = "nixpkgs";
    rev = "f9a75f41be3a74eab55d3a7679d34ad6cc0da977";
    narHash = "sha256-Wojg9lIH/hDH91iDVH2/EPw8oDSpxjxhXONbU1yf4Zg=";
  };
  pkgs = import source.outPath { inherit system; };
  application = pkgs.rustPlatform.buildRustPackage {
    pname = "agent-platform";
    version = "0.1.0";
    src = pkgs.lib.cleanSourceWith {
      src = ./.;
      filter = path: type:
        let name = baseNameOf path;
        in name != "target" && name != ".env" && pkgs.lib.cleanSourceFilter path type;
    };
    cargoLock.lockFile = ./Cargo.lock;
    nativeBuildInputs = [ pkgs.pkg-config pkgs.protobuf ];
    PROTOC = "${pkgs.protobuf}/bin/protoc";
    doCheck = true;
  };
in {
  inherit application;
  image = pkgs.dockerTools.buildLayeredImage {
    name = "agent-platform";
    tag = "0.1.0";
    created = "1970-01-01T00:00:01Z";
    contents = [ application pkgs.cacert ];
    config = {
      User = "65532:65532";
      Entrypoint = [ "${application}/bin/agent-api" ];
      Env = [ "SSL_CERT_FILE=${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt" ];
      Labels."org.opencontainers.image.source" = "https://git.rcrumana.xyz/rcrumana/k8s-cluster";
    };
  };
}
