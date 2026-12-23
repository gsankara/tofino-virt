#!/bin/bash
# Set P4VIRT to your checkout dir; expects ./vssh (VM ssh) and ./sw (switch ssh in sde-env) helpers there.
P4VIRT=${P4VIRT:-$(cd "$(dirname "$0")/.." && pwd)}
# loopexp.sh <label> <switch-side change command>  -- UKY loop at 3 kpps for 25 s, change fired at ~6 s.
LABEL=$1; CHANGE=$2; D=$P4VIRT; R=$D/results; mkdir -p $R
$D/vssh uky "sudo rm -f /tmp/loop_$LABEL.json; setsid nohup sudo python3 /tmp/vmloop.py --ifc enp7s0 --own-mac 06:92:68:67:84:f3 --peer-mac 02:28:5d:c9:ef:55 --src 10.10.0.2 --dst 10.10.0.1 --rate 3000 --duration 40 --out /tmp/loop_$LABEL.json > /tmp/loop_$LABEL.log 2>&1 < /dev/null & echo started"
sleep 6
$D/sw "cd ~/p4-virt/scripts && echo CHANGE_START \$(date +%s.%N) && $CHANGE && echo CHANGE_END \$(date +%s.%N)" | tee $R/switch_$LABEL.log | grep -E "CHANGE|^\{" | cut -c1-400
sleep 38
$D/vssh uky "cat /tmp/loop_$LABEL.json" > $R/loop_$LABEL.json
python3 - $R/loop_$LABEL.json $R/switch_$LABEL.log <<'PY'
import json, sys, re
d = json.load(open(sys.argv[1])); log = open(sys.argv[2]).read()
cs = float(re.search(r"CHANGE_START (\S+)", log).group(1)); ce = re.search(r"CHANGE_END (\S+)", log)
print(json.dumps({"sent": d.get("sent"), "received": d.get("received"), "lost": d.get("lost"), "loss_pct": d.get("loss_pct"),
  "rtt_ms": d.get("rtt_ms"), "longest_gap": d.get("longest_gap"), "n_gaps": len(d.get("gaps") or []),
  "loop_start_unix": d.get("start_unix"), "change_start_unix(switch clock)": cs,
  "change_dur_s": (float(ce.group(1)) - cs) if ce else None}))
PY
