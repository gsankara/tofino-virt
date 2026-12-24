#!/usr/bin/env python3
"""mirtm_check.py set|get <prog>: mirror session 5 -> dev 136, and TM port shaping on dev 136 (10 Gb/s)."""
import sys, json, fpc
gc = fpc.gc
op, prog = sys.argv[1], sys.argv[2]
c, info = fpc.bound(prog)
ALL = gc.Target(device_id=0, pipe_id=0xffff)
P1 = gc.Target(device_id=0, pipe_id=1)
out = {"op": op}
def tgt_try(fn):
    for t, lbl in ((ALL, "all"), (P1, "pipe1")):
        try:
            return fn(t), lbl
        except Exception as e:
            err = str(e)[:160]
    return "ERR " + err, None
try:
    mir = info.table_get("$mirror.cfg")
    sh = info.table_get("tf1.tm.port.sched_shaping")
    sc = info.table_get("tf1.tm.port.sched_cfg")
    if op == "set":
        mir.entry_add(ALL, [mir.make_key([gc.KeyTuple("$sid", 5)])],
                      [mir.make_data([gc.DataTuple("$direction", str_val="BOTH"),
                                      gc.DataTuple("$session_enable", bool_val=True),
                                      gc.DataTuple("$ucast_egress_port", 136),
                                      gc.DataTuple("$ucast_egress_port_valid", bool_val=True),
                                      gc.DataTuple("$max_pkt_len", 128)], "$normal")])
        out["shaping_mod"] = tgt_try(lambda t: sh.entry_mod(t, [sh.make_key([gc.KeyTuple("dev_port", 136)])],
                      [sh.make_data([gc.DataTuple("unit", str_val="BPS"), gc.DataTuple("provisioning", str_val="UPPER"),
                                     gc.DataTuple("max_rate", 10000000), gc.DataTuple("max_burst_size", 16384)])]) or "OK")
        out["sched_cfg_fields"] = sc.info.data_field_name_list_get()
        out["sched_cfg_mod"] = tgt_try(lambda t: sc.entry_mod(t, [sc.make_key([gc.KeyTuple("dev_port", 136)])],
                      [sc.make_data([gc.DataTuple("max_rate_enable", bool_val=True)])]) or "OK")
    try:
        out["mirror"] = [d.to_dict() for d, k in mir.entry_get(ALL, [mir.make_key([gc.KeyTuple("$sid", 5)])], {"from_hw": False})]
        out["mirror"] = [{k: v for k, v in m.items() if k in ("$session_enable", "$ucast_egress_port", "$direction", "$max_pkt_len")} for m in out["mirror"]]
    except Exception as e:
        out["mirror"] = "ABSENT " + str(e)[:120]
    out["shaping"] = tgt_try(lambda t: [{k: v for k, v in d.to_dict().items() if k in ("max_rate", "unit", "provisioning")} for d, k in
                     sh.entry_get(t, [sh.make_key([gc.KeyTuple("dev_port", 136)])], {"from_hw": False})])
    out["sched_cfg"] = tgt_try(lambda t: [{k: v for k, v in d.to_dict().items() if k == "max_rate_enable"} for d, k in
                     sc.entry_get(t, [sc.make_key([gc.KeyTuple("dev_port", 136)])], {"from_hw": False})])
    print(json.dumps(out, default=str))
finally:
    c.tear_down_stream()
