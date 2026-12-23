#!/bin/bash
# E1: bf_switchd with an EMPTY program list; programs are pushed later over BfRt gRPC.
D=~/p4-virt; mkdir -p $D/run
lsmod | grep -q '^bf_kdrv' || sudo $(type -p bf_kdrv_mod_load) $SDE_INSTALL
lsmod | grep '^bf_kdrv' ; ls -l /dev/bf0
cat > $D/run/empty.conf <<CONF
{
  "chip_list": [{"chip_family": "tofino", "instance": 0,
    "pcie_sysfs_prefix": "/sys/devices/pci0000:00/0000:00:03.0/0000:05:00.0",
    "sds_fw_path": "share/tofino_sds_fw/avago/firmware"}],
  "p4_devices": [{"device-id": 0, "p4_programs": [], "agent0": "lib/libpltfm_mgr.so"}],
  "switch_options": [{"device-id": 0}]
}
CONF
pgrep -f "bf_switchd .*--conf-file" && { echo "switchd already running"; exit 1; }
date +%s.%N > $D/run/launch.ts
setsid nohup sudo env PATH="$PATH" SDE="$SDE" SDE_INSTALL="$SDE_INSTALL" \
  run_switchd.sh -c $D/run/empty.conf --skip-p4 -- --background \
  > $D/run/switchd.log 2>&1 < /dev/null &
for i in $(seq 1 90); do
  ss -ltn | grep -q ':50052 ' && { echo "gRPC 50052 up after $(awk "BEGIN{print $(date +%s.%N)-$(cat $D/run/launch.ts)}") s"; break; }
  pgrep -f "bf_switchd .*--conf-file" >/dev/null || { echo "switchd EXITED"; break; }
  sleep 1
done
ss -ltn | grep -E ':(50052|7777|9999) '
grep -iE 'initialized|error|fail|skip' $D/run/switchd.log | head -20
