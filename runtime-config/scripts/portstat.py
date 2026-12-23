#!/usr/bin/env python3
"""portstat.py <prog> <dev_port>...  -> RX/TX frame counters + prog's l2_fwd hit/default counters (JSON line)."""
import sys, json, time, fpc
gc = fpc.gc
prog, devs = sys.argv[1], [int(x) for x in sys.argv[2:]]
c, info = fpc.bound(prog)
tgt = gc.Target(0, 0xffff)
st = info.table_get("$PORT_STAT")
out = {"t": round(time.time(), 3)}
for dp in devs:
    d, _ = next(st.entry_get(tgt, [st.make_key([gc.KeyTuple("$DEV_PORT", dp)])], {"from_hw": True}))
    dd = d.to_dict()
    out[dp] = {"rx": dd.get("$FramesReceivedOK"), "rx_all": dd.get("$FramesReceivedAll"), "tx": dd.get("$FramesTransmittedOK"),
               "rx_vlan": dd.get("$FramesReceivedwithVLAN") or dd.get("$FramesReceivedWithVLAN")}
try:
    t = info.table_get("Ingress.l2_fwd")
    d, _ = next(t.default_entry_get(tgt, {"from_hw": True}))
    out["default_pkts"] = d.to_dict().get("$COUNTER_SPEC_PKTS")
    out["entries"] = [(k.to_dict(), dd.to_dict().get("$COUNTER_SPEC_PKTS")) for dd, k in t.entry_get(tgt, [], {"from_hw": True})]
except Exception as e:
    out["l2"] = str(e)[:100]
print(json.dumps(out))
c.tear_down_stream()
