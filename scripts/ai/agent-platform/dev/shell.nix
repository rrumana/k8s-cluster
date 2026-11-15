# Use the same locked Nixpkgs revision as apps/agent-platform/shell.nix.
let
  source = builtins.fetchTree {
    type = "github"; owner = "NixOS"; repo = "nixpkgs";
    rev = "f9a75f41be3a74eab55d3a7679d34ad6cc0da977";
    narHash = "sha256-Wojg9lIH/hDH91iDVH2/EPw8oDSpxjxhXONbU1yf4Zg=";
  };
  pkgs = import source.outPath {};
in pkgs.mkShell {
  packages = with pkgs; [ cargo rustc pkg-config openssl protobuf postgresql_18 python3 curl temporal-cli ];
  PROTOC = "${pkgs.protobuf}/bin/protoc";
}
