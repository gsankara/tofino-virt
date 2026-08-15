#!/usr/bin/env bash
source /nix/var/nix/profiles/default/etc/profile.d/nix-daemon.sh
export NIX_REMOTE=daemon
exec /nix/var/nix/profiles/default/bin/sde-env-9.13.3 \
  --python-modules=pexpect --command /home/fabric/test-vsh.sh
