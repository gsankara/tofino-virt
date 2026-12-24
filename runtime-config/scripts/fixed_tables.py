#!/usr/bin/env python3
"""fixed_tables.py <prog> [pattern] [table-to-describe ...]: list fixed tables and describe key/data fields."""
import sys, json, fpc
prog = sys.argv[1]; pat = sys.argv[2] if len(sys.argv) > 2 else ""
c, info = fpc.bound(prog)
try:
    names = sorted(n for n in info.table_name_list_get() if pat in n)
    print("TABLES", names)
    for t in sys.argv[3:]:
        tb = info.table_get(t)
        ti = tb.info
        keys = ti.key_field_name_list_get()
        acts = ti.action_name_list_get() if hasattr(ti, "action_name_list_get") else []
        print("==", t, "type", getattr(ti, "type_get", lambda: "?")(), "keys", keys, "actions", acts)
        for a in (acts or [None]):
            try:
                print("   data", a, ti.data_field_name_list_get(a) if a else ti.data_field_name_list_get())
            except Exception as e:
                print("   data err", a, e)
finally:
    c.tear_down_stream()
