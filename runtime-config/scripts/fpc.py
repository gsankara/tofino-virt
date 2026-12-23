#!/usr/bin/env python3
"""Push per-pipe P4 programs into a running bf_switchd over BfRt gRPC.

  fpc.py load alpha:0 beta:1 [--mode fast|hitless] [--action begin_end|verify]
  fpc.py swap alpha:0 beta_v2:1 [--mode hitless|fast] [--replay yes|no] [--end end|reconcile]
  fpc.py add alpha|beta|beta_v2
  fpc.py dump alpha|beta|beta_v2
  fpc.py cnt alpha
  fpc.py tables <prog>
  fpc.py clear-state

Each program is a standalone p4_build.sh output in ~/.bf-sde/9.13.3/share/tofinopd
with the single profile "pipe"; pipe_scope is chosen here at load time.
Successful adds are recorded per program in ~/p4-virt/run/state.json.
"""
import os, sys, time, json, tempfile, fcntl
from contextlib import contextmanager
import bfrt_grpc.client as gc
from bfrt_grpc import bfruntime_pb2 as pb

PD = os.path.expanduser("~/.bf-sde/9.13.3/share/tofinopd")
GRPC = "localhost:50052"
BASE = os.path.expanduser("~/p4-virt/run/fpc")       # server-side copy of pushed configs
STATE = os.path.expanduser("~/p4-virt/run/state.json")
CLIENT = {"loader": 0, "alpha": 1, "beta": 2, "beta_v2": 3}

# One test entry per program: (table, key fields, action, data fields).
# Plain dictionaries also provide the persistent replay representation.
ENTRY = {
    "alpha":   ("Ingress.l2_fwd",   {"hdr.ethernet.ether_type": 0x0800}, "Ingress.send", {"port": 1}),
    "beta":    ("Ingress.ipv4_fwd", {"hdr.ipv4.dst_addr": 0x0A000001}, "Ingress.fwd", {"port": 129}),
    "beta_v2": ("Ingress.ipv4_fwd", {"hdr.ipv4.dst_addr": 0x0A000001}, "Ingress.fwd", {"port": 129}),
}


def iface(name):
    if name not in CLIENT:
        CLIENT[name] = max(CLIENT.values()) + 1
    return gc.ClientInterface(GRPC, client_id=CLIENT[name], device_id=0, num_tries=3)


def fwd_config(prog, pipes):
    d = os.path.join(PD, prog)
    prof = gc.ProfileInfo("pipe", os.path.join(d, "pipe", "context.json"),
                          os.path.join(d, "pipe", "tofino.bin"), pipes)
    return gc.ForwardingConfig(prog, os.path.join(d, "bf-rt.json"), [prof])


def parse_specs(specs):
    if not specs:
        raise ValueError("at least one <prog:pipes> specification is required")
    parsed = []
    seen = set()
    for s in specs:
        prog, pipes = s.split(":")
        if not prog or prog == "loader":
            raise ValueError("invalid program name: " + prog)
        if prog in seen:
            raise ValueError("duplicate program: " + prog)
        seen.add(prog)
        parsed.append((prog, [int(p) for p in pipes.split(",")]))
    return parsed


@contextmanager
def state_lock():
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE + ".lock", "a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def read_state_unlocked():
    try:
        with open(STATE) as f:
            state = json.load(f)
    except FileNotFoundError:
        return {}
    if not isinstance(state, dict):
        raise ValueError("state.json must contain a program-to-entry-list object")
    for prog, entries in state.items():
        if not isinstance(entries, list):
            raise ValueError("state entries for %s must be a list" % prog)
    return state


def write_state_unlocked(state):
    directory = os.path.dirname(STATE)
    fd, path = tempfile.mkstemp(prefix=".state-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state, f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(path, STATE)
        dfd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        if os.path.exists(path):
            os.unlink(path)


def read_state():
    with state_lock():
        return read_state_unlocked()


def append_state(prog, entry):
    with state_lock():
        state = read_state_unlocked()
        state.setdefault(prog, []).append(entry)
        write_state_unlocked(state)


def clear_state():
    with state_lock():
        write_state_unlocked({})
    print(json.dumps({"op": "clear-state", "result": "OK", "state": STATE}))


def key_tuples(fields):
    return [gc.KeyTuple(name, value) for name, value in fields.items()]


def data_tuples(fields):
    return [gc.DataTuple(name, value) for name, value in fields.items()]


def load(specs, mode="fast", action="begin_end"):
    cfgs = []
    for s in specs:
        prog, pipes = s.split(":")
        cfgs.append(fwd_config(prog, [int(p) for p in pipes.split(",")]))
    act = {"begin_end": pb.SetForwardingPipelineConfigRequest.VERIFY_AND_WARM_INIT_BEGIN_AND_END,
           "verify": pb.SetForwardingPipelineConfigRequest.VERIFY}[action]
    dm = {"fast": pb.SetForwardingPipelineConfigRequest.FAST_RECONFIG,
          "hitless": pb.SetForwardingPipelineConfigRequest.HITLESS}[mode]
    c = iface("loader")
    t0 = time.time()
    try:
        ok = c.send_set_forwarding_pipeline_config_request(
            action=act, base_path=BASE, forwarding_config_list=cfgs, dev_init_mode=dm,
            timeout=30, num_tries=3)
        res = "OK" if ok else "NO-RESPONSE"
    except Exception as e:
        res = f"FAIL {e.__class__.__name__}: {str(e)[:400]}"
    dt = time.time() - t0
    c.tear_down_stream()
    print(json.dumps({"op": "load", "specs": specs, "mode": mode, "action": action,
                      "result": res, "seconds": round(dt, 3), "t_end": round(time.time(), 3)}))


def bound(prog):
    c = iface(prog)
    try:
        c.bind_pipeline_config(prog)
        return c, c.bfrt_info_get(prog)
    except Exception:
        try:
            c.tear_down_stream()
        except Exception:
            pass
        raise


def add(prog):
    tname, keys, act, data = ENTRY[prog]
    c, info = bound(prog)
    try:
        t = info.table_get(tname)
        tgt = gc.Target(device_id=0, pipe_id=0xffff)
        t.entry_add(tgt, [t.make_key(key_tuples(keys))],
                    [t.make_data(data_tuples(data), act)])
        append_state(prog, {"table": tname, "key": keys, "action": act, "data": data})
    finally:
        c.tear_down_stream()
    print(json.dumps({"op": "add", "prog": prog, "table": tname, "result": "OK"}))


def dump(prog):
    c, info = bound(prog)
    try:
        tname = ENTRY[prog][0]
        t = info.table_get(tname)
        n = sum(1 for _ in t.entry_get(gc.Target(device_id=0, pipe_id=0xffff), [], {"from_hw": False}))
    finally:
        c.tear_down_stream()
    print(json.dumps({"op": "dump", "prog": prog, "table": tname, "entries": n}))


def cnt(prog="alpha"):
    c, info = bound(prog)
    try:
        tname, keys, _, _ = ENTRY[prog]
        t = info.table_get(tname)
        t.operations_execute(gc.Target(device_id=0, pipe_id=0xffff), "SyncCounters")
        out = []
        for d, k in t.entry_get(gc.Target(device_id=0, pipe_id=0xffff),
                               [t.make_key(key_tuples(keys))], {"from_hw": True}):
            dd = d.to_dict()
            out.append({k2: v for k2, v in dd.items() if "COUNTER" in k2})
    finally:
        c.tear_down_stream()
    print(json.dumps({"op": "cnt", "prog": prog, "t": round(time.time(), 3), "counters": out}))


def tables(prog):
    c, info = bound(prog)
    try:
        names = sorted(n for n in info.table_name_list_get() if not n.startswith(("$", "tf1.")))
    finally:
        c.tear_down_stream()
    print(json.dumps({"op": "tables", "prog": prog, "tables": names}))


def error_record(phase, stage, error, **fields):
    return dict({"phase": phase, "stage": stage,
                 "error": "%s: %s" % (error.__class__.__name__, str(error)[:400])},
                **fields)


def replay_entries(programs, state, errors, pipes_of=None):
    plans = {prog: [] for prog in programs}
    for source, entries in state.items():
        if source in plans:
            destinations = [source]
        else:
            base = source.split("_v", 1)[0]
            destinations = [prog for prog in programs if base and prog.startswith(base)]
        for prog in destinations:
            plans[prog].extend((source, index, entry)
                               for index, entry in enumerate(entries))

    counts = {"attempted": 0, "added": 0, "skipped": 0, "failed": 0}
    per_program = {}
    tgt = gc.Target(device_id=0, pipe_id=0xffff)
    for prog, entries in plans.items():
        if not entries:
            continue
        pc = {"attempted": len(entries), "added": 0, "skipped": 0, "failed": 0}
        per_program[prog] = pc
        counts["attempted"] += len(entries)
        c = None
        try:
            c, info = bound(prog)
        except Exception as e:
            pc["failed"] = len(entries)
            counts["failed"] += len(entries)
            errors.append(error_record("B", "bind", e, prog=prog, entries=len(entries)))
            continue

        tgt = gc.Target(device_id=0, pipe_id=(pipes_of[prog][0] if pipes_of else 0xffff))
        try:
            for source, index, entry in entries:
                fields = {"prog": prog, "source": source, "entry_index": index}
                try:
                    if not isinstance(entry, dict):
                        raise ValueError("saved entry must be an object")
                    tname = entry["table"]
                    keys = entry["key"]
                    action = entry["action"]
                    data = entry["data"]
                    fields["table"] = tname
                    if not isinstance(tname, str) or not isinstance(action, str):
                        raise ValueError("table and action must be strings")
                    if not isinstance(keys, dict) or not isinstance(data, dict):
                        raise ValueError("key and data must be dictionaries")
                except Exception as e:
                    pc["failed"] += 1
                    counts["failed"] += 1
                    errors.append(error_record("B", "saved-entry", e, **fields))
                    continue

                try:
                    t = info.table_get(tname)
                except Exception as e:
                    pc["skipped"] += 1
                    counts["skipped"] += 1
                    errors.append(error_record("B", "table-not-found", e,
                                               skipped=True, **fields))
                    continue

                try:
                    t.entry_add(tgt, [t.make_key(key_tuples(keys))],
                                [t.make_data(data_tuples(data), action)])
                    pc["added"] += 1
                    counts["added"] += 1
                except Exception as e:
                    pc["failed"] += 1
                    counts["failed"] += 1
                    errors.append(error_record("B", "entry_add", e, **fields))
        finally:
            try:
                c.tear_down_stream()
            except Exception as e:
                errors.append(error_record("B", "tear_down_stream", e, prog=prog))
    counts["per_program"] = per_program
    return counts


def replay_ports(prog, spec, errors):
    """Re-add front-panel ports inside the HA window: PORT_REPLAY="128,136,60" (100G, no FEC)."""
    added = 0
    c = None
    try:
        c, info = bound(prog)
        port = info.table_get("$PORT"); tgt = gc.Target(device_id=0, pipe_id=0xffff)
        for dp in [int(x) for x in spec.split(",") if x]:
            try:
                port.entry_add(tgt, [port.make_key([gc.KeyTuple("$DEV_PORT", dp)])],
                               [port.make_data([gc.DataTuple("$SPEED", str_val="BF_SPEED_100G"),
                                                gc.DataTuple("$FEC", str_val="BF_FEC_TYP_NONE"),
                                                gc.DataTuple("$PORT_ENABLE", bool_val=True)])])
                added += 1
            except Exception as e:
                errors.append(error_record("B", "port_add", e, dev_port=dp))
    finally:
        if c is not None:
            c.tear_down_stream()
    return added


def end_only(mode="hitless"):
    dm = {"fast": pb.SetForwardingPipelineConfigRequest.FAST_RECONFIG,
          "hitless": pb.SetForwardingPipelineConfigRequest.HITLESS}[mode]
    c = iface("loader")
    try:
        ok = c.send_set_forwarding_pipeline_config_request(
            action=pb.SetForwardingPipelineConfigRequest.WARM_INIT_END, base_path=BASE,
            forwarding_config_list=[], dev_init_mode=dm, timeout=30, num_tries=3)
        res = "OK" if ok else "NO-RESPONSE"
    except Exception as e:
        res = f"FAIL {str(e)[:300]}"
    c.tear_down_stream()
    print(json.dumps({"op": "end", "result": res}))


def swap(specs, mode="hitless", replay="yes", end="end", target="all"):
    t0 = time.time()
    seconds = {"A": 0.0, "B": 0.0, "C": 0.0}
    results = {"A": "NOT-RUN", "B": "NOT-RUN", "C": "NOT-RUN"}
    counts = {"attempted": 0, "added": 0, "skipped": 0, "failed": 0, "per_program": {}}
    errors = []
    c = None
    begin_attempted = False
    begin_ok = False
    cfgs = []
    dm = None

    ta = time.time()
    try:
        if replay not in ("yes", "no"):
            raise ValueError("--replay must be yes or no")
        if end not in ("end", "reconcile"):
            raise ValueError("--end must be end or reconcile")
        dm = {"fast": pb.SetForwardingPipelineConfigRequest.FAST_RECONFIG,
              "hitless": pb.SetForwardingPipelineConfigRequest.HITLESS}[mode]
        parsed = parse_specs(specs)
        programs = [prog for prog, pipes in parsed]
        cfgs = [fwd_config(prog, pipes) for prog, pipes in parsed]
        c = iface("loader")
        begin_attempted = True
        begin_ok = bool(c.send_set_forwarding_pipeline_config_request(
            action=pb.SetForwardingPipelineConfigRequest.VERIFY_AND_WARM_INIT_BEGIN,
            base_path=BASE, forwarding_config_list=cfgs, dev_init_mode=dm,
            timeout=30, num_tries=3))
        results["A"] = "OK" if begin_ok else "NO-RESPONSE"
        if not begin_ok:
            errors.append({"phase": "A", "stage": "BEGIN", "error": "NO-RESPONSE"})
    except Exception as e:
        results["A"] = "FAIL"
        errors.append(error_record("A", "BEGIN", e))
    finally:
        seconds["A"] = time.time() - ta

    # The loader remains open throughout replay. Each program gets a separate
    # ClientInterface, bound only to that program, and closed after its replay.
    try:
        tb = time.time()
        try:
            if not begin_ok:
                results["B"] = "SKIPPED-BEGIN-FAILED"
            elif replay == "no":
                results["B"] = "SKIPPED"
            else:
                before = len(errors)
                counts = replay_entries(programs, read_state(), errors,
                                        dict(parsed) if target == "pipe" else None)
                if os.environ.get("PORT_REPLAY"):
                    counts["ports"] = replay_ports(programs[0], os.environ["PORT_REPLAY"], errors)
                results["B"] = "OK" if len(errors) == before else "WITH-ERRORS"
        except Exception as e:
            results["B"] = "FAIL"
            errors.append(error_record("B", "replay", e))
        finally:
            seconds["B"] = time.time() - tb

        tc = time.time()
        try:
            # A timed-out BEGIN may still have started warm init on the server.
            # Attempt END on the same loader even if BEGIN was unconfirmed.
            if c is not None and begin_attempted:
                act = (pb.SetForwardingPipelineConfigRequest.WARM_INIT_END
                       if end == "end" else
                       pb.SetForwardingPipelineConfigRequest.RECONCILE_AND_WARM_INIT_END)
                ok = c.send_set_forwarding_pipeline_config_request(
                    action=act, base_path=BASE, forwarding_config_list=[],
                    dev_init_mode=dm, timeout=30, num_tries=3)
                results["C"] = "OK" if ok else "NO-RESPONSE"
                if not ok:
                    errors.append({"phase": "C", "stage": "END", "error": "NO-RESPONSE"})
        except Exception as e:
            results["C"] = "FAIL"
            errors.append(error_record("C", "END", e))
        finally:
            seconds["C"] = time.time() - tc
    finally:
        if c is not None:
            try:
                c.tear_down_stream()
            except Exception as e:
                errors.append(error_record("C", "loader-tear_down_stream", e))

    now = time.time()
    print(json.dumps({"op": "swap", "specs": specs, "mode": mode,
                      "replay": replay, "end": end,
                      "result": "OK" if not errors and results["C"] == "OK" else "WITH-ERRORS",
                      "phase_results": results,
                      "phase_seconds": {k: round(v, 3) for k, v in seconds.items()},
                      "total_seconds": round(now - t0, 3),
                      "replay_counts": counts, "errors": errors,
                      "t_end": round(now, 3)}))


if __name__ == "__main__":
    cmd = None
    try:
        a = sys.argv[1:]
        if not a:
            raise ValueError("expected load, swap, add, dump, cnt, tables or clear-state")
        cmd = a.pop(0)
        opts = {}
        pos = []
        i = 0
        while i < len(a):
            if a[i].startswith("--"):
                if i + 1 >= len(a) or a[i + 1].startswith("--"):
                    raise ValueError("missing value for " + a[i])
                opts[a[i][2:]] = a[i + 1]
                i += 2
            else:
                pos.append(a[i])
                i += 1
        if cmd == "load":
            load(pos, opts.get("mode", "fast"), opts.get("action", "begin_end"))
        elif cmd == "swap":
            swap(pos, opts.get("mode", "hitless"), opts.get("replay", "yes"),
                 opts.get("end", "end"), opts.get("target", "all"))
        elif cmd == "end":
            end_only(*(pos or ["hitless"]))
        else:
            {"add": add, "dump": dump, "cnt": cnt, "tables": tables,
             "clear-state": clear_state}[cmd](*pos)
    except Exception as e:
        print(json.dumps({"op": cmd, "result": "FAIL",
                          "error": "%s: %s" % (e.__class__.__name__, str(e)[:400])}))
        sys.exit(1)
