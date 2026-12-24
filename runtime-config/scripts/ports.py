#!/usr/bin/env python3
"""Bring up front-panel ports via BfRt $PORT and report oper state.  ports.py <prog> <conn> [<conn>...]"""
import sys, time, fpc
gc = fpc.gc
prog, conns = sys.argv[1], [int(x) for x in sys.argv[2:]]
c, info = fpc.bound(prog)
tgt = gc.Target(device_id=0, pipe_id=0xffff)
hdl = info.table_get("$PORT_HDL_INFO"); port = info.table_get("$PORT")
devs = {}
for cn in conns:
    d, _ = next(hdl.entry_get(tgt, [hdl.make_key([gc.KeyTuple("$CONN_ID", cn), gc.KeyTuple("$CHNL_ID", 0)])], {"from_hw": False}))
    devs[cn] = d.to_dict()["$DEV_PORT"]
print("conn -> dev_port (pipe = dev_port>>7):", {cn: (dp, dp >> 7) for cn, dp in devs.items()})
def state(dp):
    d, _ = next(port.entry_get(tgt, [port.make_key([gc.KeyTuple("$DEV_PORT", dp)])], {"from_hw": False}))
    dd = d.to_dict(); return {k: dd.get(k) for k in ("$SPEED", "$FEC", "$PORT_ENABLE", "$PORT_UP", "$AUTO_NEGOTIATION")}
for cn, dp in devs.items():
    try:
        if state(dp).get("$PORT_UP"):
            print(f"conn {cn}/0 dev {dp}: already up, untouched"); continue
    except Exception:
        pass
    for fec in ("BF_FEC_TYP_NONE", "BF_FEC_TYP_RS"):  # NONE is what these FABRIC links use
        k = [port.make_key([gc.KeyTuple("$DEV_PORT", dp)])]
        try: port.entry_del(tgt, k)
        except Exception: pass
        port.entry_add(tgt, k, [port.make_data([gc.DataTuple("$SPEED", str_val="BF_SPEED_100G"), gc.DataTuple("$FEC", str_val=fec),
                                                gc.DataTuple("$PORT_ENABLE", bool_val=True)])])
        for _ in range(16):
            time.sleep(0.5)
            st = state(dp)
            if st.get("$PORT_UP"): break
        print(f"conn {cn}/0 dev {dp} fec {fec}: {st}")
        if st.get("$PORT_UP"): break
c.tear_down_stream()
