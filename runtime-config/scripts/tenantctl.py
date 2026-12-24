#!/usr/bin/env python3
"""Device-wide tenant loader re-adding ports, TM, multicast, mirror and entries inside FAST warm init for a two-pipe Tofino-1."""
import argparse
import itertools
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import fpc


TENANTS_DIR = Path(os.path.expanduser("~/p4-virt/run/tenants"))
PHASES = ("A", "B", "C")


class Errors:
    """Retain at most 20 records without losing the total error count."""

    def __init__(self):
        self.records = []
        self.count = 0

    def add(self, phase, stage, error, **fields):
        self.count += 1
        if len(self.records) < 20:
            self.records.append(fpc.error_record(phase, stage, error, **fields))


def integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def cli_integer(text):
    try:
        return int(text, 0)
    except ValueError:
        try:
            return int(text, 10)
        except ValueError:
            raise argparse.ArgumentTypeError("expected an integer")


def positive_integer(text):
    value = cli_integer(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def nonnegative_integer(text):
    value = cli_integer(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must be nonnegative")
    return value


def read_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def load_manifests(errors):
    records = []
    if not TENANTS_DIR.exists():
        return records
    for path in sorted(TENANTS_DIR.glob("*.json")):
        try:
            records.append((path, read_json(path)))
        except Exception as exc:
            errors.add("VALIDATE", "read-manifest", exc, file=str(path))
    return records


def validate_manifests(records, errors, check_artifacts=True):
    tenants = []
    names = set()
    programs = set()
    pipe_owners = {}
    port_owners = {}
    node_owners = {}
    mgid_owners = {}
    mirror_owners = {}
    tm_owners = {}

    for path, raw in records:
        fields = {"file": str(path)}

        def invalid(message, **extra):
            errors.add("VALIDATE", "manifest", ValueError(message),
                       **dict(fields, **extra))

        if not isinstance(raw, dict):
            invalid("manifest must be a JSON object")
            continue

        name = raw.get("name")
        program = raw.get("program")
        pipes = raw.get("pipes")
        ports = raw.get("ports")
        entries = raw.get("entries", [])

        name_ok = isinstance(name, str) and bool(name)
        if not name_ok:
            invalid("name must be a nonempty string")
        elif name in (".", "..") or "/" in name or "\\" in name or "\0" in name:
            invalid("name must be a safe filename component")
            name_ok = False
        else:
            if name in names:
                invalid("duplicate tenant name", name=name)
            names.add(name)
            fields["tenant"] = name

        program_ok = isinstance(program, str) and bool(program)
        if not program_ok:
            invalid("program must be a nonempty string")
        else:
            if program == "loader":
                invalid("program must not be loader")
            if program in programs:
                invalid("duplicate program", program=program)
            programs.add(program)

        valid_pipes = []
        if not isinstance(pipes, list) or not pipes:
            invalid("pipes must be a nonempty list")
        else:
            local_pipes = set()
            for pipe in pipes:
                if not integer(pipe) or pipe not in (0, 1):
                    invalid("each pipe must be integer 0 or 1")
                    continue
                if pipe in local_pipes:
                    invalid("duplicate pipe in tenant", pipe=pipe)
                    continue
                local_pipes.add(pipe)
                valid_pipes.append(pipe)
                if pipe in pipe_owners:
                    invalid("pipe assigned to more than one tenant",
                            pipe=pipe, owner=pipe_owners[pipe])
                else:
                    pipe_owners[pipe] = name

        normalized_ports = []
        if not isinstance(ports, list):
            invalid("ports must be a list")
        else:
            for index, port in enumerate(ports):
                if not isinstance(port, dict):
                    invalid("port must be an object", port_index=index)
                    continue
                dev_port = port.get("dev_port")
                speed = port.get("speed", "BF_SPEED_100G")
                fec = port.get("fec", "BF_FEC_TYP_NONE")
                good = True
                if not integer(dev_port) or dev_port < 0:
                    invalid("dev_port must be a nonnegative integer",
                            port_index=index)
                    good = False
                else:
                    if (dev_port >> 7) not in valid_pipes:
                        invalid("port's pipe is not assigned to its tenant",
                                dev_port=dev_port, port_index=index)
                    if dev_port in port_owners:
                        invalid("dev_port appears more than once",
                                dev_port=dev_port, owner=port_owners[dev_port])
                    else:
                        port_owners[dev_port] = name
                if not isinstance(speed, str) or not speed:
                    invalid("speed must be a nonempty string", port_index=index)
                    good = False
                if not isinstance(fec, str) or not fec:
                    invalid("fec must be a nonempty string", port_index=index)
                    good = False
                if good:
                    normalized_ports.append({
                        "dev_port": dev_port, "speed": speed, "fec": fec
                    })

        tm = raw.get("tm", [])
        normalized_tm = []
        if not isinstance(tm, list):
            invalid("tm must be a list")
        else:
            for index, item in enumerate(tm):
                if not isinstance(item, dict):
                    invalid("tm item must be an object", tm_index=index)
                    continue
                table_name = item.get("table")
                key = item.get("key")
                data = item.get("data")
                good = True
                if not isinstance(table_name, str) or not table_name.startswith("tf1.tm."):
                    invalid("tm table must start with tf1.tm.", tm_index=index)
                    good = False
                if not isinstance(key, dict) or not key:
                    invalid("tm key must be a nonempty dictionary",
                            tm_index=index)
                    good = False
                else:
                    if any(not isinstance(field, str) or not integer(value)
                           or value < 0 for field, value in key.items()):
                        invalid("tm key must map field strings to nonnegative integers",
                                tm_index=index)
                        good = False
                    dev_port = key.get("dev_port")
                    if "dev_port" in key:
                        if integer(dev_port) and dev_port >= 0:
                            if (dev_port >> 7) not in valid_pipes:
                                invalid("tm port's pipe is not assigned to its tenant",
                                        dev_port=dev_port, tm_index=index)
                                good = False
                    elif "pipe" not in item:
                        invalid("tm pipe is required when key has no dev_port",
                                tm_index=index)
                        good = False
                if not isinstance(data, dict) or not data:
                    invalid("tm data must be a nonempty dictionary",
                            tm_index=index)
                    good = False
                elif any(
                        not isinstance(field, str) or not (
                            isinstance(value, (bool, str))
                            or (integer(value) and value >= 0)
                        ) for field, value in data.items()):
                    invalid("tm data must map field strings to nonnegative integers, bools or strings",
                            tm_index=index)
                    good = False
                if "action" in item and not isinstance(item["action"], str):
                    invalid("tm action must be a string", tm_index=index)
                    good = False
                if "pipe" in item:
                    pipe = item["pipe"]
                    if not integer(pipe) or pipe < 0:
                        invalid("tm pipe must be a nonnegative integer",
                                tm_index=index)
                        good = False
                    elif pipe not in valid_pipes:
                        invalid("tm pipe is not assigned to its tenant",
                                pipe=pipe, tm_index=index)
                        good = False
                if good:
                    identity = (
                        table_name, tuple(sorted(key.items())), item.get("pipe")
                    )
                    if identity in tm_owners and tm_owners[identity] != name:
                        invalid("tm setting assigned to more than one tenant",
                                table=table_name, key=key, pipe=item.get("pipe"),
                                owner=tm_owners[identity], tm_index=index)
                        good = False
                    else:
                        tm_owners[identity] = name
                if good:
                    normalized = {
                        "table": table_name, "key": key, "data": data,
                    }
                    for field in ("action", "pipe"):
                        if field in item:
                            normalized[field] = item[field]
                    normalized_tm.append(normalized)

        mirror = raw.get("mirror", [])
        normalized_mirror = []
        if not isinstance(mirror, list):
            invalid("mirror must be a list")
        else:
            for index, session in enumerate(mirror):
                if not isinstance(session, dict):
                    invalid("mirror session must be an object",
                            mirror_index=index)
                    continue
                sid = session.get("sid")
                direction = session.get("direction", "BOTH")
                egress_port = session.get("egress_port")
                max_pkt_len = session.get("max_pkt_len", 16384)
                good = True
                if not integer(sid) or not 1 <= sid <= 1015:
                    invalid("mirror sid must be an integer in 1..1015",
                            mirror_index=index)
                    good = False
                else:
                    if sid in mirror_owners:
                        invalid("mirror sid appears more than once",
                                sid=sid, owner=mirror_owners[sid],
                                mirror_index=index)
                        good = False
                    else:
                        mirror_owners[sid] = name
                if not isinstance(direction, str) or direction not in (
                        "INGRESS", "EGRESS", "BOTH"):
                    invalid("mirror direction must be INGRESS, EGRESS or BOTH",
                            mirror_index=index)
                    good = False
                if not integer(egress_port) or egress_port < 0:
                    invalid("mirror egress_port must be a nonnegative integer",
                            mirror_index=index)
                    good = False
                elif (egress_port >> 7) not in valid_pipes:
                    invalid("mirror port's pipe is not assigned to its tenant",
                            egress_port=egress_port, mirror_index=index)
                    good = False
                if not integer(max_pkt_len) or max_pkt_len < 0:
                    invalid("mirror max_pkt_len must be a nonnegative integer",
                            mirror_index=index)
                    good = False
                if "egress_port_queue" in session:
                    queue = session["egress_port_queue"]
                    if not integer(queue) or queue < 0:
                        invalid("mirror egress_port_queue must be a nonnegative integer",
                                mirror_index=index)
                        good = False
                if good:
                    normalized = {
                        "sid": sid, "direction": direction,
                        "egress_port": egress_port, "max_pkt_len": max_pkt_len,
                    }
                    if "egress_port_queue" in session:
                        normalized["egress_port_queue"] = session["egress_port_queue"]
                    normalized_mirror.append(normalized)

        multicast = raw.get("multicast", {})
        normalized_nodes = []
        normalized_groups = []
        local_nodes = set()
        if not isinstance(multicast, dict):
            invalid("multicast must be an object")
            multicast = {}

        nodes = multicast.get("nodes", [])
        if not isinstance(nodes, list):
            invalid("multicast nodes must be a list")
        else:
            for index, node in enumerate(nodes):
                if not isinstance(node, dict):
                    invalid("multicast node must be an object", node_index=index)
                    continue
                node_id = node.get("node_id")
                rid = node.get("rid", 0)
                dev_ports = node.get("dev_ports")
                lag_ids = node.get("lag_ids", [])
                good = True
                if not integer(node_id) or node_id < 0:
                    invalid("node_id must be a nonnegative integer",
                            node_index=index)
                    good = False
                else:
                    local_nodes.add(node_id)
                    if node_id in node_owners:
                        invalid("node_id appears more than once",
                                node_id=node_id, owner=node_owners[node_id])
                        good = False
                    else:
                        node_owners[node_id] = name
                if not integer(rid) or rid < 0:
                    invalid("rid must be a nonnegative integer",
                            node_index=index)
                    good = False
                for field, values in (("dev_ports", dev_ports),
                                      ("lag_ids", lag_ids)):
                    if not isinstance(values, list):
                        invalid("multicast node %s must be a list" % field,
                                node_index=index)
                        good = False
                        continue
                    for value in values:
                        if not integer(value) or value < 0:
                            invalid("multicast node %s must contain nonnegative integers"
                                    % field, node_index=index)
                            good = False
                        elif field == "dev_ports" and (value >> 7) not in valid_pipes:
                            invalid("multicast port's pipe is not assigned to its tenant",
                                    dev_port=value, node_index=index)
                            good = False
                if good:
                    normalized_nodes.append({
                        "node_id": node_id, "rid": rid,
                        "dev_ports": dev_ports, "lag_ids": lag_ids,
                    })

        groups = multicast.get("groups", [])
        if not isinstance(groups, list):
            invalid("multicast groups must be a list")
        else:
            for index, group in enumerate(groups):
                if not isinstance(group, dict):
                    invalid("multicast group must be an object",
                            group_index=index)
                    continue
                mgid = group.get("mgid")
                node_ids = group.get("nodes")
                good = True
                if not integer(mgid) or not 1 <= mgid <= 65535:
                    invalid("mgid must be an integer in 1..65535",
                            group_index=index)
                    good = False
                else:
                    if mgid in mgid_owners:
                        invalid("mgid appears more than once",
                                mgid=mgid, owner=mgid_owners[mgid])
                        good = False
                    else:
                        mgid_owners[mgid] = name
                if not isinstance(node_ids, list):
                    invalid("multicast group nodes must be a list",
                            group_index=index)
                    good = False
                else:
                    for node_id in node_ids:
                        if not integer(node_id) or node_id < 0:
                            invalid("multicast group nodes must contain nonnegative integers",
                                    group_index=index)
                            good = False
                        elif node_id not in local_nodes:
                            invalid("multicast group node must be defined in the same tenant",
                                    node_id=node_id, group_index=index)
                            good = False
                node_count = len(node_ids) if isinstance(node_ids, list) else 0
                xid_valid = group.get("xid_valid", [False] * node_count)
                xids = group.get("xids", [0] * node_count)
                for field, values in (("xid_valid", xid_valid), ("xids", xids)):
                    if not isinstance(values, list):
                        invalid("multicast group %s must be a list" % field,
                                group_index=index)
                        good = False
                        continue
                    if isinstance(node_ids, list) and len(values) != node_count:
                        invalid("multicast group %s must have the same length as nodes"
                                % field, group_index=index)
                        good = False
                    if field == "xid_valid":
                        if any(not isinstance(value, bool) for value in values):
                            invalid("xid_valid must contain bool values",
                                    group_index=index)
                            good = False
                    elif any(not integer(value) or value < 0 for value in values):
                        invalid("xids must contain nonnegative integers",
                                group_index=index)
                        good = False
                if good:
                    normalized_groups.append({
                        "mgid": mgid, "nodes": node_ids,
                        "xid_valid": xid_valid, "xids": xids,
                    })

        combined_entries = []
        if not isinstance(entries, list):
            invalid("entries must be a list")
        else:
            combined_entries.extend(entries)

        if "entries_file" in raw:
            entries_file = raw["entries_file"]
            if not isinstance(entries_file, str) or not entries_file:
                invalid("entries_file must be a nonempty path string")
            else:
                try:
                    entry_path = Path(os.path.expanduser(entries_file))
                    if not entry_path.is_absolute():
                        entry_path = TENANTS_DIR / entry_path
                    external = read_json(entry_path)
                    if not isinstance(external, list):
                        raise ValueError("entries_file must contain a JSON list")
                    combined_entries.extend(external)
                except Exception as exc:
                    errors.add("VALIDATE", "entries-file", exc,
                               **fields, entries_file=entries_file)

        normalized_entries = []
        for index, entry in enumerate(combined_entries):
            if not isinstance(entry, dict):
                invalid("entry must be an object", entry_index=index)
                continue
            good = True
            for field in ("table", "action"):
                if not isinstance(entry.get(field), str):
                    invalid("entry %s must be a string" % field,
                            entry_index=index)
                    good = False
            for field in ("key", "data"):
                values = entry.get(field)
                if not isinstance(values, dict):
                    invalid("entry %s must be a dictionary" % field,
                            entry_index=index)
                    good = False
                elif any(not isinstance(key, str) or not integer(value)
                         for key, value in values.items()):
                    invalid("entry %s must map field strings to integers" % field,
                            entry_index=index)
                    good = False
            if good:
                normalized_entries.append({
                    field: entry[field]
                    for field in ("table", "key", "action", "data")
                })

        if program_ok and check_artifacts:
            for relative in ("bf-rt.json", "pipe/context.json", "pipe/tofino.bin"):
                artifact = Path(fpc.PD) / program / relative
                if not artifact.is_file():
                    invalid("required compiled artifact does not exist",
                            artifact=str(artifact))

        if name_ok and program_ok:
            tenants.append({
                "name": name,
                "program": program,
                "pipes": valid_pipes,
                "ports": normalized_ports,
                "tm": normalized_tm,
                "multicast": {
                    "nodes": normalized_nodes, "groups": normalized_groups,
                },
                "mirror": normalized_mirror,
                "entries": normalized_entries,
            })

    return tenants


def atomic_write(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".tenantctl-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def new_report(op, tenants):
    return {
        "op": op,
        "tenants": [
            "%s:%s:%s" % (
                tenant["name"], tenant["program"],
                ",".join(str(pipe) for pipe in tenant["pipes"])
            )
            for tenant in tenants
        ],
        "result": "FAIL",
        "phase_results": {phase: "NOT-RUN" for phase in PHASES},
        "phase_seconds": {phase: 0.0 for phase in PHASES},
        "total_seconds": 0.0,
        "per_tenant": {
            tenant["name"]: {
                "ports_added": 0,
                "tm_mods": 0,
                "mc_nodes_added": 0,
                "mc_groups_added": 0,
                "mirror_added": 0,
                "entries_attempted": 0,
                "entries_added": 0,
                "entries_failed": 0,
            }
            for tenant in tenants
        },
        "errors": [],
        "t_end": 0.0,
    }


def finish_report(report, errors, started):
    report["errors"] = errors.records
    report["phase_seconds"] = {
        phase: round(value, 3)
        for phase, value in report["phase_seconds"].items()
    }
    report["total_seconds"] = round(time.monotonic() - started, 3)
    report["t_end"] = round(time.time(), 3)
    print(json.dumps(report))
    return 0 if report["result"] == "OK" else 1


def add_entries(info, target, tenant, batch_size, counts, errors):
    """Batch consecutive entries for the same table, preserving manifest order."""
    indexed = enumerate(tenant["entries"])
    for table_name, group in itertools.groupby(
            indexed, key=lambda item: item[1]["table"]):
        group = iter(group)
        while True:
            batch = list(itertools.islice(group, batch_size))
            if not batch:
                break
            prepared = []
            for index, entry in batch:
                counts["entries_attempted"] += 1
                try:
                    table = info.table_get(table_name)
                    key = table.make_key(fpc.key_tuples(entry["key"]))
                    data = table.make_data(
                        fpc.data_tuples(entry["data"]), entry["action"])
                    prepared.append((index, table, key, data))
                except Exception as exc:
                    counts["entries_failed"] += 1
                    errors.add("B", "prepare-entry", exc,
                               tenant=tenant["name"], program=tenant["program"],
                               table=table_name, entry_index=index)

            if not prepared:
                continue
            table = prepared[0][1]
            try:
                table.entry_add(
                    target,
                    [item[2] for item in prepared],
                    [item[3] for item in prepared],
                )
                counts["entries_added"] += len(prepared)
            except Exception:
                # Do not count the batch exception as an entry failure:
                # singleton calls determine each entry's final outcome.
                for index, entry_table, key, data in prepared:
                    try:
                        entry_table.entry_add(target, [key], [data])
                        counts["entries_added"] += 1
                    except Exception as exc:
                        counts["entries_failed"] += 1
                        errors.add(
                            "B", "entry_add", exc,
                            tenant=tenant["name"], program=tenant["program"],
                            table=table_name, entry_index=index,
                        )


def replay_tenant(tenant, batch_size, counts, errors):
    client = None
    try:
        # Only one bound client exists for this program, including port replay.
        client, info = fpc.bound(tenant["program"])
        target = fpc.gc.Target(device_id=0, pipe_id=0xffff)

        if tenant["ports"]:
            try:
                port_table = info.table_get("$PORT")
            except Exception as exc:
                errors.add("B", "port-table", exc,
                           tenant=tenant["name"], program=tenant["program"])
            else:
                for port in tenant["ports"]:
                    try:
                        key = port_table.make_key([
                            fpc.gc.KeyTuple("$DEV_PORT", port["dev_port"])
                        ])
                        data = port_table.make_data([
                            fpc.gc.DataTuple("$SPEED", str_val=port["speed"]),
                            fpc.gc.DataTuple("$FEC", str_val=port["fec"]),
                            fpc.gc.DataTuple("$PORT_ENABLE", bool_val=True),
                        ])
                        port_table.entry_add(target, [key], [data])
                        counts["ports_added"] += 1
                    except Exception as exc:
                        errors.add("B", "port_add", exc,
                                   tenant=tenant["name"],
                                   program=tenant["program"],
                                   dev_port=port["dev_port"])

        for item in tenant["tm"]:
            try:
                tm_table = info.table_get(item["table"])
            except Exception as exc:
                errors.add("B", "tm-table", exc,
                           tenant=tenant["name"], program=tenant["program"],
                           table=item["table"])
                continue
            try:
                key = tm_table.make_key(fpc.key_tuples(item["key"]))
                tuples = []
                for field, value in item["data"].items():
                    if isinstance(value, bool):
                        tuples.append(fpc.gc.DataTuple(field, bool_val=value))
                    elif isinstance(value, str):
                        tuples.append(fpc.gc.DataTuple(field, str_val=value))
                    else:
                        tuples.append(fpc.gc.DataTuple(field, value))
                if "action" in item:
                    data = tm_table.make_data(tuples, item["action"])
                else:
                    data = tm_table.make_data(tuples)
                tm_target = (
                    fpc.gc.Target(device_id=0, pipe_id=item["pipe"])
                    if "pipe" in item else target
                )
                tm_table.entry_mod(tm_target, [key], [data])
                counts["tm_mods"] += 1
            except Exception as exc:
                errors.add("B", "tm_mod", exc,
                           tenant=tenant["name"], program=tenant["program"],
                           table=item["table"])

        multicast = tenant["multicast"]
        if multicast["nodes"] or multicast["groups"]:
            try:
                node_table = info.table_get("$pre.node")
                mgid_table = info.table_get("$pre.mgid")
            except Exception as exc:
                errors.add("B", "pre-table", exc,
                           tenant=tenant["name"], program=tenant["program"])
            else:
                for node in multicast["nodes"]:
                    try:
                        key = node_table.make_key([
                            fpc.gc.KeyTuple("$MULTICAST_NODE_ID", node["node_id"])
                        ])
                        data = node_table.make_data([
                            fpc.gc.DataTuple("$MULTICAST_RID", node["rid"]),
                            fpc.gc.DataTuple("$MULTICAST_LAG_ID",
                                             int_arr_val=node["lag_ids"]),
                            fpc.gc.DataTuple("$DEV_PORT",
                                             int_arr_val=node["dev_ports"]),
                        ])
                        node_table.entry_add(target, [key], [data])
                        counts["mc_nodes_added"] += 1
                    except Exception as exc:
                        errors.add("B", "pre_node_add", exc,
                                   tenant=tenant["name"],
                                   program=tenant["program"],
                                   node_id=node["node_id"])

                for group in multicast["groups"]:
                    try:
                        key = mgid_table.make_key([
                            fpc.gc.KeyTuple("$MGID", group["mgid"])
                        ])
                        data = mgid_table.make_data([
                            fpc.gc.DataTuple("$MULTICAST_NODE_ID",
                                             int_arr_val=group["nodes"]),
                            fpc.gc.DataTuple("$MULTICAST_NODE_L1_XID_VALID",
                                             bool_arr_val=group["xid_valid"]),
                            fpc.gc.DataTuple("$MULTICAST_NODE_L1_XID",
                                             int_arr_val=group["xids"]),
                        ])
                        mgid_table.entry_add(target, [key], [data])
                        counts["mc_groups_added"] += 1
                    except Exception as exc:
                        errors.add("B", "pre_mgid_add", exc,
                                   tenant=tenant["name"],
                                   program=tenant["program"],
                                   mgid=group["mgid"])

        if tenant["mirror"]:
            try:
                mirror_table = info.table_get("$mirror.cfg")
            except Exception as exc:
                errors.add("B", "mirror-table", exc,
                           tenant=tenant["name"], program=tenant["program"])
            else:
                for session in tenant["mirror"]:
                    try:
                        key = mirror_table.make_key([
                            fpc.gc.KeyTuple("$sid", session["sid"])
                        ])
                        tuples = [
                            fpc.gc.DataTuple("$direction",
                                             str_val=session["direction"]),
                            fpc.gc.DataTuple("$session_enable", bool_val=True),
                            fpc.gc.DataTuple("$ucast_egress_port",
                                             session["egress_port"]),
                            fpc.gc.DataTuple("$ucast_egress_port_valid",
                                             bool_val=True),
                            fpc.gc.DataTuple("$max_pkt_len",
                                             session["max_pkt_len"]),
                        ]
                        if "egress_port_queue" in session:
                            tuples.append(fpc.gc.DataTuple(
                                "$egress_port_queue",
                                session["egress_port_queue"],
                            ))
                        data = mirror_table.make_data(tuples, "$normal")
                        mirror_table.entry_add(target, [key], [data])
                        counts["mirror_added"] += 1
                    except Exception as exc:
                        errors.add("B", "mirror_add", exc,
                                   tenant=tenant["name"],
                                   program=tenant["program"],
                                   sid=session["sid"])

        add_entries(info, target, tenant, batch_size, counts, errors)
    except Exception as exc:
        remaining = len(tenant["entries"]) - counts["entries_attempted"]
        counts["entries_attempted"] += remaining
        counts["entries_failed"] += remaining
        errors.add("B", "bind" if client is None else "replay", exc,
                   tenant=tenant["name"], program=tenant["program"])
    finally:
        if client is not None:
            try:
                client.tear_down_stream()
            except Exception as exc:
                errors.add("B", "tear_down_stream", exc,
                           tenant=tenant["name"], program=tenant["program"])


def apply_all(op, tenants, batch_size, errors, started):
    report = new_report(op, tenants)
    if not tenants:
        report["result"] = "OK"
        report["message"] = "Nothing is loaded; no configuration push performed."
        return finish_report(report, errors, started)

    client = None
    begin_attempted = False
    begin_ok = False
    mode = fpc.pb.SetForwardingPipelineConfigRequest.FAST_RECONFIG
    results = report["phase_results"]
    seconds = report["phase_seconds"]

    try:
        phase_started = time.monotonic()
        try:
            configs = [
                fpc.fwd_config(tenant["program"], tenant["pipes"])
                for tenant in tenants
            ]
            client = fpc.iface("loader")
            begin_attempted = True
            begin_ok = bool(client.send_set_forwarding_pipeline_config_request(
                action=fpc.pb.SetForwardingPipelineConfigRequest.
                VERIFY_AND_WARM_INIT_BEGIN,
                base_path=fpc.BASE,
                forwarding_config_list=configs,
                dev_init_mode=mode,
                timeout=30,
                num_tries=3,
            ))
            results["A"] = "OK" if begin_ok else "FAIL"
            if not begin_ok:
                errors.add("A", "BEGIN", RuntimeError("NO-RESPONSE"))
        except Exception as exc:
            results["A"] = "FAIL"
            errors.add("A", "BEGIN", exc)
        finally:
            seconds["A"] = time.monotonic() - phase_started

        phase_started = time.monotonic()
        try:
            if not begin_ok:
                results["B"] = "SKIPPED-BEGIN-FAILED"
            else:
                before = errors.count
                for tenant in tenants:
                    replay_tenant(
                        tenant, batch_size,
                        report["per_tenant"][tenant["name"]], errors,
                    )
                results["B"] = (
                    "OK" if errors.count == before else "WITH-ERRORS"
                )
        except Exception as exc:
            results["B"] = "FAIL"
            errors.add("B", "replay", exc)
        finally:
            seconds["B"] = time.monotonic() - phase_started
    finally:
        # Even an unconfirmed/failed BEGIN may have opened the HA window.
        # END must use this same loader, FAST_RECONFIG, and an empty list.
        phase_started = time.monotonic()
        try:
            if begin_attempted:
                ok = client.send_set_forwarding_pipeline_config_request(
                    action=fpc.pb.SetForwardingPipelineConfigRequest.WARM_INIT_END,
                    base_path=fpc.BASE,
                    forwarding_config_list=[],
                    dev_init_mode=mode,
                    timeout=30,
                    num_tries=3,
                )
                results["C"] = "OK" if ok else "FAIL"
                if not ok:
                    errors.add("C", "END", RuntimeError("NO-RESPONSE"))
        except Exception as exc:
            results["C"] = "FAIL"
            errors.add("C", "END", exc)
        finally:
            seconds["C"] = time.monotonic() - phase_started
            if client is not None:
                try:
                    client.tear_down_stream()
                except Exception as exc:
                    errors.add("C", "loader-tear_down_stream", exc)

    if results["A"] != "OK" or results["C"] != "OK" or results["B"] == "FAIL":
        report["result"] = "FAIL"
    elif errors.count:
        report["result"] = "WITH-ERRORS"
    else:
        report["result"] = "OK"
    return finish_report(report, errors, started)


def parser():
    argument_parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="FAST reloads wipe all ports, multicast (PRE) state, mirror sessions and entries, and reset TM settings; every apply re-adds ports, TM settings, multicast, mirror and entries for all tenants inside warm init. TM settings for ports not listed in any manifest are not restored.",
    )
    commands = argument_parser.add_subparsers(dest="op", required=True)
    commands.add_parser("show", help="show manifest summaries")
    commands.add_parser("validate", help="validate manifests without pushing")

    apply_parser = commands.add_parser("apply", help="apply every tenant")
    apply_parser.add_argument("--batch", type=positive_integer, default=1000)

    set_parser = commands.add_parser("set", help="install or replace a manifest")
    set_parser.add_argument("file")
    set_parser.add_argument("--batch", type=positive_integer, default=1000)

    remove_parser = commands.add_parser("remove", help="remove a tenant and reload")
    remove_parser.add_argument("name")
    remove_parser.add_argument("--batch", type=positive_integer, default=1000)

    generator = commands.add_parser("gen-entries", help="generate a JSON entry list")
    generator.add_argument("out")
    generator.add_argument("--table", required=True)
    generator.add_argument("--action", required=True)
    generator.add_argument("--key-field", required=True)
    generator.add_argument("--data-field", required=True)
    generator.add_argument("--data-value", type=cli_integer, required=True)
    generator.add_argument("--count", type=nonnegative_integer, required=True)
    generator.add_argument("--base", type=cli_integer, default=0x0A000000)
    return argument_parser


def run(args):
    started = time.monotonic()
    errors = Errors()
    tenants = []

    try:
        if args.op == "gen-entries":
            entries = [
                {
                    "table": args.table,
                    "key": {args.key_field: args.base + index},
                    "action": args.action,
                    "data": {args.data_field: args.data_value},
                }
                for index in range(args.count)
            ]
            atomic_write(
                Path(os.path.expanduser(args.out)),
                (json.dumps(entries, indent=2) + "\n").encode("utf-8"),
            )
            print(json.dumps({
                "op": args.op, "result": "OK",
                "file": args.out, "entries": args.count,
            }))
            return 0

        records = load_manifests(errors)
        replaced_paths = []
        removed_paths = []
        candidate_bytes = None
        candidate_name = None

        if args.op == "set":
            source = Path(os.path.expanduser(args.file))
            candidate_bytes = source.read_bytes()
            candidate = json.loads(candidate_bytes)
            if isinstance(candidate, dict):
                candidate_name = candidate.get("name")
            if isinstance(candidate_name, str):
                replaced_paths = [
                    path for path, raw in records
                    if isinstance(raw, dict) and raw.get("name") == candidate_name
                ]
                records = [
                    (path, raw) for path, raw in records
                    if path not in replaced_paths
                ]
            records.append((source, candidate))

        elif args.op == "remove":
            removed_paths = [
                path for path, raw in records
                if isinstance(raw, dict) and raw.get("name") == args.name
            ]
            if not removed_paths:
                errors.add("VALIDATE", "remove",
                           ValueError("unknown tenant: " + args.name))
            records = [
                (path, raw) for path, raw in records
                if path not in removed_paths
            ]

        tenants = validate_manifests(
            records, errors, check_artifacts=args.op != "show"
        )

        if args.op in ("show", "validate"):
            output = {
                "op": args.op,
                "result": "OK" if not errors.count else "FAIL",
                "tenants": [
                    {
                        "name": tenant["name"],
                        "program": tenant["program"],
                        "pipes": tenant["pipes"],
                        "ports": tenant["ports"],
                        "mc_nodes": len(tenant["multicast"]["nodes"]),
                        "mc_groups": len(tenant["multicast"]["groups"]),
                        "tm_items": len(tenant["tm"]),
                        "mirror_sessions": len(tenant["mirror"]),
                        "entry_count": len(tenant["entries"]),
                    }
                    for tenant in tenants
                ],
                "errors": errors.records,
            }
            print(json.dumps(output))
            return 0 if not errors.count else 1

        if errors.count:
            return finish_report(new_report(args.op, tenants), errors, started)

        # Validate the complete prospective set before modifying manifests or
        # touching the device. Persist changes before starting the transaction.
        if args.op == "set":
            destination = TENANTS_DIR / (candidate_name + ".json")
            if destination.exists() and destination not in replaced_paths:
                raise ValueError(
                    "destination manifest exists for a different tenant: %s"
                    % destination
                )
            atomic_write(destination, candidate_bytes)
            for path in replaced_paths:
                if path != destination:
                    path.unlink()
        elif args.op == "remove":
            for path in removed_paths:
                path.unlink()

        return apply_all(args.op, tenants, args.batch, errors, started)

    except Exception as exc:
        errors.add("LOCAL", args.op, exc)
        if args.op in ("apply", "set", "remove"):
            return finish_report(new_report(args.op, tenants), errors, started)
        print(json.dumps({
            "op": args.op, "result": "FAIL", "errors": errors.records,
        }))
        return 1


if __name__ == "__main__":
    sys.exit(run(parser().parse_args()))
