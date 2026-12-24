#!/usr/bin/env python3
"""portscan.py <prog> add|stat : add all 32 connectors at 100G/no-FEC, or print RX of UP ports."""
import sys, json, time, fpc
gc = fpc.gc
prog, mode = sys.argv[1], sys.argv[2]
c, info = fpc.bound(prog)
tgt = gc.Target(0, 0xffff)
hdl, port, st = info.table_get("$PORT_HDL_INFO"), info.table_get("$PORT"), info.table_get("$PORT_STAT")
devs = {}
for cn in range(1, 33):
    try:
        d, _ = next(hdl.entry_get(tgt, [hdl.make_key([gc.KeyTuple("$CONN_ID", cn), gc.KeyTuple("$CHNL_ID", 0)])], {"from_hw": False}))
        devs[cn] = d.to_dict()["$DEV_PORT"]
    except Exception:
        pass
if mode == "add":
    for cn, dp in devs.items():
        try:
            port.entry_add(tgt, [port.make_key([gc.KeyTuple("$DEV_PORT", dp)])],
                           [port.make_data([gc.DataTuple("$SPEED", str_val="BF_SPEED_100G"), gc.DataTuple("$FEC", str_val="BF_FEC_TYP_NONE"),
                                            gc.DataTuple("$PORT_ENABLE", bool_val=True)])])
        except Exception:
            pass
    time.sleep(8)
up = {}
for cn, dp in devs.items():
    try:
        d, _ = next(port.entry_get(tgt, [port.make_key([gc.KeyTuple("$DEV_PORT", dp)])], {"from_hw": False}))
        if not d.to_dict().get("$PORT_UP"):
            continue
        s, _ = next(st.entry_get(tgt, [st.make_key([gc.KeyTuple("$DEV_PORT", dp)])], {"from_hw": True}))
        up[f"{cn}/{dp}"] = s.to_dict().get("$FramesReceivedAll")
    except Exception:
        pass
print(json.dumps({"t": round(time.time(), 1), "up_conn/dev:rx": up}))
c.tear_down_stream()
