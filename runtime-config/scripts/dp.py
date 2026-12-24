#!/usr/bin/env python3
"""Measure pipe-0 tenant continuity during configuration changes."""

import argparse
import contextlib
import csv
import io
import json
import os
import statistics
import threading
import time

import fpc

gc = fpc.gc

V2 = os.environ.get("V2", "alpha_v2")
fpc.ENTRY.setdefault(V2, fpc.ENTRY["alpha"])
fpc.ENTRY.setdefault("alpha_v2", fpc.ENTRY["alpha"])
for _n in ("alpha_v2", V2):
  if _n not in fpc.CLIENT:
    fpc.CLIENT[_n] = max(fpc.CLIENT.values()) + 1


def error_text(exc):
    return "{}: {}".format(type(exc).__name__, str(exc))


def tear_down(client):
    if client is not None:
        try:
            client.tear_down_stream()
        except Exception:
            pass


def capture(function, *args):
    """Capture fpc's printed JSON without leaking extra stdout lines."""
    stream = io.StringIO()
    with contextlib.redirect_stdout(stream):
        function(*args)
    records = []
    for line in stream.getvalue().splitlines():
        try:
            records.append(json.loads(line))
        except ValueError:
            pass
    if not records:
        raise RuntimeError("fpc did not print a JSON result")
    return records[-1]


def entry_exists(exc):
    text = str(exc).lower()
    compact = "".join(c for c in text if c.isalnum())
    return (
        "alreadyexists" in compact
        or "entryexists" in compact
        or "duplicateentry" in compact
    )


def upsert(table, target, key, data):
    # Fixed-function pktgen tables have pre-existing rows: modify first, add as fallback.
    try:
        table.entry_mod(target, [key], [data])
    except Exception:
        table.entry_add(target, [key], [data])


def pktgen_setup(prog, rate_ns=10000):
    start = time.monotonic()
    client = None
    try:
        client, info = fpc.bound(prog)
        target = gc.Target(device_id=0, pipe_id=0)

        table = info.table_get("tf1.pktgen.port_cfg")
        upsert(
            table, gc.Target(device_id=0, pipe_id=0xffff),
            table.make_key([gc.KeyTuple("dev_port", 68)]),
            table.make_data([gc.DataTuple("pktgen_enable", bool_val=True)]),
        )

        # TF1 pktgen here PREPENDS a 6-byte header (observed 74 B/pkt on the wire for pkt_len 64),
        # so alpha parses ether_type from buffer bytes 6-7. 0x0800 also sits at 12-13 for the overwrite case.
        packet = bytes.fromhex("001122334455" "0800" "aabbccdd" "0800") + bytes(50)
        table = info.table_get("tf1.pktgen.pkt_buffer")
        upsert(
            table, target,
            table.make_key([
                gc.KeyTuple("pkt_buffer_offset", 0),
                gc.KeyTuple("pkt_buffer_size", len(packet)),
            ]),
            table.make_data([
                gc.DataTuple("buffer", val=bytearray(packet)),
            ]),
        )

        table = info.table_get("tf1.pktgen.app_cfg")
        fields = {
            "timer_nanosec": rate_ns,
            "pkt_len": 64,
            "pkt_buffer_offset": 0,
            "pipe_local_source_port": 68,
            "batch_count_cfg": 0,
            "packets_per_batch_cfg": 0,
            "ibg": 0,
            "ibg_jitter": 0,
            "ipg": 0,
            "ipg_jitter": 0,
        }
        # Toggle app_enable off -> on: after a hitless warm init the SW state still says
        # "enabled" while the HW timer is stopped, so rewriting the same values is a no-op.
        for enable in (False, True):
            data = [gc.DataTuple(name, val=value) for name, value in fields.items()]
            data.extend([
                gc.DataTuple("app_enable", bool_val=enable),
                gc.DataTuple("increment_source_port", bool_val=False),
            ])
            upsert(
                table, target,
                table.make_key([gc.KeyTuple("app_id", 0)]),
                table.make_data(data, "trigger_timer_periodic"),
            )
    finally:
        tear_down(client)
    return time.monotonic() - start


def pktgen_count(prog):
    client = None
    try:
        client, info = fpc.bound(prog)
        t = info.table_get("tf1.pktgen.app_cfg")
        d, _ = next(t.entry_get(gc.Target(device_id=0, pipe_id=0),
                                [t.make_key([gc.KeyTuple("app_id", 0)])], {"from_hw": True}))
        return int(d.to_dict()["pkt_counter"])
    except Exception:
        return None
    finally:
        tear_down(client)


class Sampler(threading.Thread):
    """All sampler clients are independent of fpc's loader/program clients."""

    def __init__(self, candidates):
        super().__init__(name="dataplane-sampler", daemon=True)
        self.candidates = list(candidates)
        self.stop_event = threading.Event()
        self.paused = threading.Event()
        self.idle = threading.Event()
        self.lock = threading.Lock()
        self.samples = []
        self.next_client_id = max(20, max(fpc.CLIENT.values()) + 1)
        self.client = None
        self.table = None
        self.key = None
        self.target = gc.Target(device_id=0, pipe_id=0xffff)  # program-symmetric table; pktgen only on pipe 0

    def record(self, packets=None, error=None):
        with self.lock:
            self.samples.append((time.time(), packets, error))

    def snapshot(self):
        with self.lock:
            return list(self.samples)

    def disconnect(self):
        tear_down(self.client)
        self.client = self.table = self.key = None

    def read(self):
        rows = list(self.table.entry_get(
            self.target, [self.key], {"from_hw": True}
        ))
        if len(rows) != 1:
            raise RuntimeError("expected one pipe-0 alpha counter entry")
        return int(rows[0][0].to_dict()["$COUNTER_SPEC_PKTS"])

    def connect_and_read(self):
        for prog in self.candidates:
            if self.stop_event.is_set():
                return
            try:
                client_id = self.next_client_id
                self.next_client_id += 1
                self.client = gc.ClientInterface(
                    fpc.GRPC, client_id=client_id, device_id=0, num_tries=3
                )
                self.client.bind_pipeline_config(prog)
                info = self.client.bfrt_info_get(prog)
                table_name, fields, _, _ = fpc.ENTRY[prog]
                self.table = info.table_get(table_name)
                self.key = self.table.make_key(fpc.key_tuples(fields))
                self.record(self.read())
                return
            except Exception as exc:
                self.record(error="{}: {}".format(prog, error_text(exc)))
                self.disconnect()
                if self.stop_event.wait(0.050):
                    return

    def run(self):
        try:
            while not self.stop_event.is_set():
                tick = time.monotonic()
                if self.paused.is_set():
                    if self.client is not None:
                        self.disconnect()
                    self.idle.set()
                    self.stop_event.wait(0.010)
                    continue
                self.idle.clear()
                try:
                    if self.client is None:
                        self.connect_and_read()
                    else:
                        self.record(self.read())
                except Exception as exc:
                    self.record(error=error_text(exc))
                    self.disconnect()
                    if self.stop_event.wait(0.050):
                        break
                    self.connect_and_read()
                self.stop_event.wait(max(0.0, 0.020 - (time.monotonic() - tick)))
        except Exception as exc:
            # Even unexpected sampler errors are represented in the trace.
            self.record(error=error_text(exc))
        finally:
            self.disconnect()


def analyze(samples, origin, baseline_start, baseline_end):
    rates = []
    resets = []
    previous_valid = None

    for timestamp, packets, error in samples:
        if packets is not None and error is None:
            if previous_valid is not None and packets < previous_valid[1]:
                resets.append({
                    "time": timestamp - origin,
                    "previous_packets": previous_valid[1],
                    "packets": packets,
                })
            previous_valid = (timestamp, packets)

    gap_start = None
    longest = (0.0, None, None)

    for previous, current in zip(samples, samples[1:]):
        t0, p0, e0 = previous
        t1, p1, e1 = current
        dt = t1 - t0
        valid = p0 is not None and p1 is not None and e0 is None and e1 is None

        if (baseline_start <= t0 < t1 <= baseline_end
                and valid and p1 >= p0):
            rates.append((p1 - p0) / dt)

        # Merge consecutive non-increasing/failed sample intervals.
        bad = not valid or p1 <= p0
        if bad:
            if gap_start is None:
                gap_start = t0
            duration = max(0.0, t1 - gap_start)
            if duration > longest[0]:
                longest = (duration, gap_start, t1)
        else:
            gap_start = None

    baseline_rate = statistics.median(rates) if rates else None
    delta_loss = None
    if longest[1] is not None and baseline_rate:
        before = [(t, p) for t, p, e in samples if p is not None and e is None and t <= longest[1]]
        after = [(t, p) for t, p, e in samples if p is not None and e is None and t >= longest[2]]
        if before and after:
            (ta, pa), (tb, pb) = before[-1], after[0]
            if pb >= pa:
                delta_loss = {"window_s": tb - ta, "expected": baseline_rate * (tb - ta),
                              "counted": pb - pa, "lost": baseline_rate * (tb - ta) - (pb - pa),
                              "outage_s_equiv": (baseline_rate * (tb - ta) - (pb - pa)) / baseline_rate}
            else:
                delta_loss = {"counter_reset_in_gap": True}
    return {
        "loss_by_counter_delta": delta_loss,
        "baseline_rate_pps": baseline_rate,
        "baseline_rate_intervals": len(rates),
        "longest_gap": {
            "seconds": longest[0],
            "start": None if longest[1] is None else longest[1] - origin,
            "end": None if longest[2] is None else longest[2] - origin,
        },
        "counter_resets_detected": len(resets),
        "counter_resets": resets,
        "estimated_lost_packets": (
            None if baseline_rate is None else baseline_rate * longest[0]
        ),
        "error_count": sum(error is not None for _, _, error in samples),
        "sample_count": len(samples),
    }


def increased_after(samples, start, end):
    previous = None
    for timestamp, packets, error in samples:
        if not (start <= timestamp <= end):
            continue
        if packets is None or error is not None:
            continue
        if previous is not None and packets > previous:
            return True
        previous = packets
    return False


def run(experiment, rate_ns):
    result = {
        "experiment": experiment,
        "rate_ns": rate_ns,
        "fpc_results": {},
        "pktgen_setup_seconds": {},
        "pktgen_re_setup_needed": False,
        "errors": [],
    }
    stamps = {}
    sampler = None
    origin = None
    baseline_start = baseline_end = None
    unix = int(time.time())

    try:
        result["fpc_results"]["clear_state"] = capture(fpc.clear_state)
        specs = ["alpha:0,1"] if experiment == "d2" else ["alpha:0", "beta:1"]
        result["fpc_results"]["initial_load"] = capture(fpc.load, specs, "fast")
        result["fpc_results"]["initial_add"] = capture(fpc.add, "alpha")
        result["pktgen_setup_seconds"]["initial"] = pktgen_setup("alpha", rate_ns)

        sampler = Sampler(["alpha", V2])
        baseline_start = time.time()
        stamps["baseline_start"] = baseline_start
        sampler.start()
        time.sleep(3)
        baseline_end = time.time()
        stamps["baseline_end"] = baseline_end

        origin = time.time()
        stamps["change_start"] = origin

        if experiment == "d1":
            result["fpc_results"]["change"] = capture(
                fpc.load, ["alpha:0", "beta_v2:1"], "fast"
            )
            stamps["change_end"] = time.time()
            result["fpc_results"]["restore_add"] = capture(fpc.add, "alpha")
            result["pktgen_setup_seconds"]["restore"] = pktgen_setup("alpha", rate_ns)
            stamps["restore_end"] = time.time()
        elif experiment == "d2":
            sampler.paused.set()
            sampler.idle.wait(2.0)
            stamps["sampler_paused"] = time.time()
            result["fpc_results"]["change"] = capture(
                fpc.swap, [V2 + ":0,1"], "hitless", "yes", "end", "all"
            )
            stamps["change_end"] = time.time()
            a = pktgen_count(V2)
            result["pktgen_setup_seconds"]["restore"] = pktgen_setup(V2, rate_ns)
            stamps["restore_end"] = time.time()
            time.sleep(0.3); b = pktgen_count(V2)
            result["pktgen_counter_after_swap"] = [a, b]
            result["pktgen_re_setup_needed"] = True
            sampler.paused.clear()
            stamps["sampler_resumed"] = time.time()
        else:
            # The control has a six-second no-change observation window,
            # after the common baseline, followed by the common four seconds.
            stamps["change_end"] = origin
            time.sleep(6)
            stamps["control_end"] = time.time()

        time.sleep(4)
    except Exception as exc:
        result["errors"].append(error_text(exc))
    finally:
        if sampler is not None:
            sampler.stop_event.set()
            sampler.join()
        stamps["sampling_end"] = time.time()

    samples = sampler.snapshot() if sampler is not None else []
    if origin is None:
        origin = stamps["sampling_end"]
    result["change_start_unix"] = origin
    result["timestamps"] = {name: value - origin for name, value in stamps.items()}
    result.update(analyze(
        samples, origin,
        baseline_start if baseline_start is not None else origin,
        baseline_end if baseline_end is not None else origin,
    ))

    directory = os.path.expanduser("~/p4-virt/run")
    path = os.path.join(directory, "dp_{}_{}.csv".format(experiment, unix))
    try:
        os.makedirs(directory, exist_ok=True)
        with open(path, "w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["time_unix", "time_relative", "packets", "error"])
            for timestamp, packets, error in samples:
                writer.writerow([
                    timestamp, timestamp - origin,
                    "" if packets is None else packets,
                    "" if error is None else error,
                ])
        result["samples_csv"] = path
    except Exception as exc:
        result["samples_csv"] = None
        result["errors"].append(error_text(exc))

    print(json.dumps(result, separators=(",", ":"), allow_nan=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiment", choices=["d0", "d1", "d2"])
    parser.add_argument("--rate-ns", type=int, default=10000)
    args = parser.parse_args()
    if args.rate_ns <= 0:
        parser.error("--rate-ns must be positive")
    run(args.experiment, args.rate_ns)


if __name__ == "__main__":
    main()
