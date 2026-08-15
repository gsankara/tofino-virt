#!/usr/bin/env bash
set -euo pipefail
cd /home/fabric/tofino-virt/consolidator
python3 vsh.py alpha info
python3 vsh.py alpha tables
python3 vsh.py alpha add l2_fwd send ether_type=0x0800 port=1
python3 vsh.py alpha dump l2_fwd
python3 vsh.py alpha clear l2_fwd
