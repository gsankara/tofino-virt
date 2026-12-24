#!/bin/bash
# Compile each standalone program with the stock SDE flow; time it.
cd ~/p4-virt/p4
for p in "$@"; do
  t0=$(date +%s.%N)
  p4_build.sh $p.p4 > build-$p.log 2>&1; rc=$?
  t1=$(date +%s.%N)
  printf "%-8s rc=%s %.1fs\n" $p $rc $(awk "BEGIN{print $t1-$t0}")
  [ $rc = 0 ] || tail -15 build-$p.log
done
ls ~/.bf-sde/9.13.3/share/tofinopd/ 2>/dev/null
ls ~/.bf-sde/9.13.3/share/tofinopd/alpha 2>/dev/null; ls ~/.bf-sde/9.13.3/share/p4/targets/tofino/ 2>/dev/null
