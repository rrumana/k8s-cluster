# Isolated test VM. Only a fresh lab SSH public key is supplied by the host.
# Build with LINKERD_LAB_SSH_PUBLIC_KEY=/path/to/lab-key.pub nix build --impure -f vm.nix.
{
  nixpkgs ? (builtins.getFlake "nixpkgs").outPath,
  publicKeyFile ? builtins.getEnv "LINKERD_LAB_SSH_PUBLIC_KEY",
}:
let
  evaluated = import (nixpkgs + "/nixos") {
    system = "x86_64-linux";
    configuration = { pkgs, ... }: {
      imports = [ (nixpkgs + "/nixos/modules/virtualisation/qemu-vm.nix") ];
      networking.hostName = "linkerd137-lab";
      networking.firewall.enable = false;
      services.openssh = {
        enable = true;
        settings = {
          PasswordAuthentication = false;
          KbdInteractiveAuthentication = false;
          PermitRootLogin = "prohibit-password";
        };
      };
      users.users.root.openssh.authorizedKeys.keys = [ (builtins.readFile publicKeyFile) ];
      virtualisation.docker.enable = true;
      boot.kernelModules = [ "br_netfilter" "overlay" ];
      boot.kernel.sysctl."net.ipv4.ip_forward" = 1;
      environment.systemPackages = with pkgs; [
        kind kubectl kubernetes-helm openssl curl jq python3 git
      ];
      environment.variables.KUBECONFIG = "/root/lab/kubeconfig";
      virtualisation = {
        graphics = false;
        memorySize = 24576;
        cores = 8;
        diskSize = 65536;
        writableStore = false;
        forwardPorts = [ {
          from = "host";
          host.address = "127.0.0.1";
          host.port = 30222;
          guest.port = 22;
        } ];
      };
      system.stateVersion = "26.05";
    };
  };
in
assert publicKeyFile != "";
evaluated.config.system.build.vm
