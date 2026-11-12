{ baseArchive, nixpkgs ? (builtins.fetchTree {
    type = "github"; owner = "NixOS"; repo = "nixpkgs";
    rev = "f9a75f41be3a74eab55d3a7679d34ad6cc0da977";
    narHash = "sha256-Wojg9lIH/hDH91iDVH2/EPw8oDSpxjxhXONbU1yf4Zg=";
  }).outPath }:
let
  pkgs = import nixpkgs { system = "x86_64-linux"; };
  python = pkgs.python3.withPackages (p: [ p.click p.pyyaml ]);
  base = builtins.path { path = baseArchive; name = "jellyfin-amd64-base.tar"; };
  cecil = pkgs.fetchurl {
    url = "https://api.nuget.org/v3-flatcontainer/mono.cecil/0.11.6/mono.cecil.0.11.6.nupkg";
    sha256 = "d2a23832aaa948ba9a01acc42b5726e34c5f995958f1b30d45c0e7c70b3a72d5";
  };
  markerTool = pkgs.runCommand "jellyfin-marker-fix-tool" {
    nativeBuildInputs = [ pkgs.dotnet-sdk_10 pkgs.unzip ];
    DOTNET_CLI_TELEMETRY_OPTOUT = "1";
    DOTNET_SKIP_FIRST_TIME_EXPERIENCE = "1";
  } ''
    mkdir project empty-feed
    cp ${./marker-fix/MarkerFix.csproj} project/MarkerFix.csproj
    cp ${./marker-fix/Program.cs} project/Program.cs
    unzip -p ${cecil} lib/netstandard2.0/Mono.Cecil.dll > project/Mono.Cecil.dll
    export DOTNET_CLI_HOME="$TMPDIR/cli-home"
    export NUGET_PACKAGES="$TMPDIR/nuget-packages"
    dotnet restore project/MarkerFix.csproj --source "$PWD/empty-feed"
    dotnet build project/MarkerFix.csproj --no-restore -c Release -o $out
  '';
  markerAssembly = pkgs.runCommand "jellyfin-shared-markers" {
    nativeBuildInputs = [ pkgs.dotnet-sdk_10 ];
    DOTNET_CLI_TELEMETRY_OPTOUT = "1";
  } ''
    ${pkgs.python3}/bin/python3 - ${base} <<'PY'
    import json, pathlib, sys, tarfile
    names = {'Emby.Server.Implementations.dll', 'Jellyfin.Extensions.dll'}
    with tarfile.open(sys.argv[1]) as archive:
        manifest = json.load(archive.extractfile('manifest.json'))[0]
        for layer in manifest['Layers']:
            with tarfile.open(fileobj=archive.extractfile(layer)) as contents:
                for member in contents:
                    name = member.name.removeprefix('./')
                    if name.startswith('usr/lib/jellyfin/bin/') and pathlib.Path(name).name in names:
                        pathlib.Path(pathlib.Path(name).name).write_bytes(contents.extractfile(member).read())
    PY
    mkdir -p $out
    export DOTNET_CLI_HOME="$TMPDIR/cli-home"
    dotnet ${markerTool}/MarkerFix.dll Emby.Server.Implementations.dll Jellyfin.Extensions.dll $out/Emby.Server.Implementations.dll
  '';
  upstream = pkgs.fetchurl {
    url = "https://raw.githubusercontent.com/joshuaboniface/rffmpeg/f54ac843c7c8a157562e7ce37aaebbc5cb41354e/rffmpeg";
    sha256 = "sha256-1WkpV35pofLQkowQPQ/U0zTCsJH6CZQcwNRiT/3cABc=";
  };
  glue = pkgs.runCommand "jellyfin-eva-glue" {} ''
    mkdir -p $out/opt/eva/bin
    cp ${upstream} rffmpeg
    patch rffmpeg ${./rffmpeg.patch}
    sed -i '1c#!${python}/bin/python3' rffmpeg
    install -m 0555 rffmpeg $out/opt/eva/bin/rffmpeg
    ln -s rffmpeg $out/opt/eva/bin/ffmpeg
    ln -s rffmpeg $out/opt/eva/bin/ffprobe
    ln -s ${python}/bin/python3 $out/opt/eva/bin/python3
    ln -s ${pkgs.openssh}/bin/ssh $out/opt/eva/bin/ssh
    ln -s ${pkgs.openssh}/bin/sshd $out/opt/eva/bin/sshd
    cp ${./worker.py} $out/opt/eva/worker.py
    cp ${./start-worker.py} $out/opt/eva/start-worker.py
    mkdir -p $out/usr/lib/jellyfin/bin
    cp ${markerAssembly}/Emby.Server.Implementations.dll $out/usr/lib/jellyfin/bin/
  '';
in pkgs.dockerTools.buildLayeredImage {
  name = "jellyfin-eva";
  tag = "12.4-20261112-v8";
  fromImage = base;
  created = "1970-01-01T00:00:01Z";
  # References under /opt pull their Nix store closures into the image without
  # replacing Ubuntu's merged-/usr symlinks at /bin and /lib.
  contents = [ glue ];
  extraCommands = ''
    mkdir -p etc var/empty
    ${pkgs.python3}/bin/python3 - ${builtins.path { path = baseArchive; name = "jellyfin-amd64-base.tar"; }} <<'PY'
    import json, pathlib, sys, tarfile
    with tarfile.open(sys.argv[1]) as archive:
        manifest = json.load(archive.extractfile('manifest.json'))[0]
        for layer in manifest['Layers']:
            with tarfile.open(fileobj=archive.extractfile(layer)) as contents:
                for member in contents:
                    name = member.name.removeprefix('./')
                    if name in ('etc/passwd', 'etc/group', 'etc/shadow') and member.isfile():
                        pathlib.Path(name).write_bytes(contents.extractfile(member).read())
    PY
    echo 'sshd:x:990:990:SSH privilege separation:/var/empty:/bin/false' >> etc/passwd
    echo 'eva-render:x:303:abc' >> etc/group
    sed -i -E 's/^abc:([^:]*):[0-9]+:[0-9]+:(.*):[^:]*$/abc:\1:1000:1000:\2:\/bin\/sh/' etc/passwd
    sed -i -E 's/^abc:([^:]*):[0-9]+:/abc:\1:1000:/' etc/group
    sed -i 's/^abc:[^:]*:/abc:*NP*:/' etc/shadow
    chmod 0600 etc/shadow
  '';
  config = {
    Entrypoint = [ "/init" ];
    WorkingDir = "/";
    Env = [
      "PATH=/opt/eva/bin:/lsiopy/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
      "HOME=/root" "LANGUAGE=en_US.UTF-8" "LANG=en_US.UTF-8" "TERM=xterm"
      "S6_CMD_WAIT_FOR_SERVICES_MAXTIME=0" "S6_VERBOSITY=1" "S6_STAGE2_HOOK=/docker-mods"
      "VIRTUAL_ENV=/lsiopy" "LSIO_FIRST_PARTY=true" "MALLOC_TRIM_THRESHOLD_=131072"
      "PYTHONDONTWRITEBYTECODE=1"
    ];
    Labels = {
      "org.opencontainers.image.source" = "https://git.rcrumana.xyz/rcrumana/k8s-cluster";
      "org.opencontainers.image.description" = "Pinned Jellyfin FFmpeg with Eva SSH workers and rffmpeg";
    };
  };
}
