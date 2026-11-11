# Offline, immutable public embedding model; no model-hub access at runtime.
{ nixpkgs ? (builtins.getFlake "nixpkgs").outPath }:
let
  pkgs = import nixpkgs { system = "x86_64-linux"; };
  lock = builtins.fromJSON (builtins.readFile ./embedding-model-lock.json);
  files = map (f: f // { source = pkgs.fetchurl { url = f.url; sha256 = f.sha256; }; }) lock.files;
  model = pkgs.runCommand "bge-base-en-v1.5-offline" {} ("mkdir -p $out/model/onnx $out/model/1_Pooling\n" + pkgs.lib.concatMapStringsSep "\n" (f: "cp ${f.source} $out/model/${f.file}") files);
in pkgs.dockerTools.buildLayeredImage {
  name = "kagent-bge-base-en-v1.5";
  tag = "a5beb1e3";
  created = "1970-01-01T00:00:01Z";
  contents = [ model (pkgs.buildEnv { name = "model-copy-root"; paths = [ pkgs.coreutils ]; pathsToLink = [ "/bin" ]; }) ];
  config = {
    User = "65532:65532";
    Env = [ "PATH=/bin" ];
    Entrypoint = [ "/bin/cp" "-R" "/model/." "/work/model/" ];
  };
}
