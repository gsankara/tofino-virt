#!/usr/bin/env python3
"""pre_check.py add|count <prog>: create/count a PRE multicast group (mgid 10 -> node 1 -> dev_ports 128,136)."""
import sys, json, fpc
gc = fpc.gc
op, prog = sys.argv[1], sys.argv[2]
c, info = fpc.bound(prog)
tgt = gc.Target(device_id=0, pipe_id=0xffff)
node, mgid = info.table_get("$pre.node"), info.table_get("$pre.mgid")
try:
    if op == "add":
        node.entry_add(tgt, [node.make_key([gc.KeyTuple("$MULTICAST_NODE_ID", 1)])],
                       [node.make_data([gc.DataTuple("$MULTICAST_RID", 1),
                                        gc.DataTuple("$MULTICAST_LAG_ID", int_arr_val=[]),
                                        gc.DataTuple("$DEV_PORT", int_arr_val=[128, 136])])])
        mgid.entry_add(tgt, [mgid.make_key([gc.KeyTuple("$MGID", 10)])],
                       [mgid.make_data([gc.DataTuple("$MULTICAST_NODE_ID", int_arr_val=[1]),
                                        gc.DataTuple("$MULTICAST_NODE_L1_XID_VALID", bool_arr_val=[False]),
                                        gc.DataTuple("$MULTICAST_NODE_L1_XID", int_arr_val=[0])])])
    n = sum(1 for _ in node.entry_get(tgt, [], {"from_hw": False}))
    m = sum(1 for _ in mgid.entry_get(tgt, [], {"from_hw": False}))
    print(json.dumps({"op": op, "pre_nodes": n, "pre_mgids": m}))
finally:
    c.tear_down_stream()
