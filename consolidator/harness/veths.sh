#!/bin/bash
source /nix/var/nix/profiles/default/etc/profile.d/nix-daemon.sh
export NIX_REMOTE=daemon
sde-env-9.13.4 --platform=model --command 'sudo $(type -p veth_setup.sh)'
