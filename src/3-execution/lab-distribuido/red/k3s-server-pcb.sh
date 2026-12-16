#!/bin/sh
# k3s server on pcb (192.168.10.2), pinned version. Run on pcb.
# flannel (network between pods on different nodes) goes over the lab interface: check its name
# with ip -br addr (Hyper-V: eth0; VirtualBox: enp0s3...).
# Then: sudo cat /var/lib/rancher/k3s/server/node-token  (for pcc; do NOT store it in the repo)
#          kubectl label node pcb rol=controller
#          kubectl label node pcc rol=worker   (once pcc has joined)
IFACE="${IFACE:-eth0}"
curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION="v1.37.2+k3s1" \
  INSTALL_K3S_EXEC="server --node-ip 192.168.10.2 --flannel-iface $IFACE --write-kubeconfig-mode 644 --disable traefik --disable servicelb" sh -
