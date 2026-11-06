{ pkgs, ... }:
{
  # Linkerd CNI invokes nsenter from the container runtime's environment.
  # Adding util-linux only to kubelet.path does not make it available to CNI.
  systemd.services.containerd.path = [ pkgs.util-linux ];
}
