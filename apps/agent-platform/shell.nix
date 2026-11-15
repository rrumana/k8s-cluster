# Use the repository's pinned Nixpkgs source rather than rustup's generic Linux binaries.
let
  source = builtins.fetchTree {
    type = "github";
    owner = "NixOS";
    repo = "nixpkgs";
    rev = "f9a75f41be3a74eab55d3a7679d34ad6cc0da977";
    narHash = "sha256-Wojg9lIH/hDH91iDVH2/EPw8oDSpxjxhXONbU1yf4Zg=";
  };
  pkgs = import source.outPath {};
in pkgs.mkShell {
  packages = with pkgs; [ cargo rustc rustfmt clippy pkg-config openssl protobuf postgresql_18 python3 curl ];
  PROTOC = "${pkgs.protobuf}/bin/protoc";
}
