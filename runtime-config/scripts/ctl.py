#!/usr/bin/env python3
"""ctl.py <prog> pktgen-off | setport <dev_port> : small control actions for the VM traffic tests."""
import sys, fpc
gc = fpc.gc
prog, cmd = sys.argv[1], sys.argv[2]
c, info = (None, None) if cmd == "route" else fpc.bound(prog)
if cmd == "route":
    pass
elif cmd == "pktgen-off":
    t = info.table_get("tf1.pktgen.app_cfg")
    for app in (0, 1):
        try:
            t.entry_mod(gc.Target(0, 0), [t.make_key([gc.KeyTuple("app_id", app)])],
                        [t.make_data([gc.DataTuple("app_enable", bool_val=False)], "trigger_timer_periodic")])
            print("pktgen app", app, "disabled")
        except Exception as e:
            print("pktgen app", app, "ERR", str(e)[:120])
elif cmd == "setport":
    t = info.table_get("Ingress.l2_fwd")
    t.entry_mod(gc.Target(0, 0xffff), [t.make_key([gc.KeyTuple("hdr.ethernet.ether_type", 0x0800)])],
                [t.make_data([gc.DataTuple("port", int(sys.argv[3]))], "Ingress.send")])
    print("l2_fwd ipv4 ->", sys.argv[3])
if c: c.tear_down_stream()


def route(prog, pairs):
    c, info = fpc.bound(prog)
    t = info.table_get("Ingress.ipv4_fwd"); tgt = gc.Target(0, 0xffff)
    for ip, port in pairs:
        a = [int(x) for x in ip.split(".")]; v = (a[0] << 24) | (a[1] << 16) | (a[2] << 8) | a[3]
        k = [t.make_key([gc.KeyTuple("hdr.ipv4.dst_addr", v)])]
        d = [t.make_data([gc.DataTuple("port", port)], "Ingress.fwd")]
        try: t.entry_add(tgt, k, d)
        except Exception: t.entry_mod(tgt, k, d)
        print("route", prog, ip, "->", port)
    c.tear_down_stream()

if cmd == "route":
    route(prog, [(a.split("=")[0], int(a.split("=")[1])) for a in sys.argv[3:]])
