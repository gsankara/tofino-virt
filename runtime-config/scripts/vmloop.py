#!/usr/bin/env python3
"""Measure reflected Ethernet/IPv4/UDP continuity using Linux AF_PACKET."""

import argparse
import errno
import json
import math
import os
import socket
import struct
import sys
import threading
import time

ETH_P_ALL = 0x0003
MAGIC = b"P4VL"
SRC_PORT = 4000
DST_PORT = 4001
MAX_SEQ = 0xFFFFFFFF


def mac_address(value):
    try:
        parts = value.split(":")
        if len(parts) != 6 or any(len(part) != 2 for part in parts):
            raise ValueError
        return bytes(int(part, 16) for part in parts)
    except ValueError:
        raise argparse.ArgumentTypeError("expected six colon-separated MAC octets")


def ipv4_address(value):
    try:
        return socket.inet_pton(socket.AF_INET, value)
    except OSError:
        raise argparse.ArgumentTypeError("expected an IPv4 address")


def positive_number(value):
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a positive finite number")
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("expected a positive finite number")
    return number


def checksum(data):
    if len(data) % 2:
        data += b"\x00"
    total = sum(struct.unpack("!%dH" % (len(data) // 2), data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return (~total) & 0xFFFF


def frame_prefix(own_mac, peer_mac, src, dst):
    # IPv4 permits a zero UDP checksum.
    udp_header = struct.pack("!HHHH", SRC_PORT, DST_PORT, 24, 0)
    ip_header = struct.pack(
        "!BBHHHBBH4s4s", 0x45, 0, 44, 1, 0, 64, 17, 0, src, dst
    )
    ip_header = (
        ip_header[:10]
        + struct.pack("!H", checksum(ip_header))
        + ip_header[12:]
    )
    return peer_mac + own_mac + b"\x08\x00" + ip_header + udp_header + MAGIC


def decode_frame(frame, own_mac):
    if len(frame) < 14 + 20 + 8 + 16:
        return None
    if frame[:6] != own_mac or frame[12:14] != b"\x08\x00":
        return None

    ip_offset = 14
    version_ihl = frame[ip_offset]
    ihl = (version_ihl & 0x0F) * 4
    if version_ihl >> 4 != 4 or ihl < 20:
        return None
    if len(frame) < ip_offset + ihl + 8 + 16:
        return None
    if frame[ip_offset + 9] != socket.IPPROTO_UDP:
        return None

    total_length = struct.unpack_from("!H", frame, ip_offset + 2)[0]
    fragment = struct.unpack_from("!H", frame, ip_offset + 6)[0]
    if fragment & 0x3FFF:  # Reject fragment offsets and the more-fragments flag.
        return None
    if total_length < ihl + 8 + 16:
        return None
    if len(frame) < ip_offset + total_length:
        return None

    udp_offset = ip_offset + ihl
    _, dst_port, udp_length, _ = struct.unpack_from("!HHHH", frame, udp_offset)
    if dst_port != DST_PORT or udp_length < 24:
        return None
    if udp_length > total_length - ihl:
        return None

    payload_offset = udp_offset + 8
    if frame[payload_offset:payload_offset + 4] != MAGIC:
        return None
    return struct.unpack_from("!IQ", frame, payload_offset + 4)


def receive_loop(sock, own_mac, stop, records, errors):
    outgoing = getattr(socket, "PACKET_OUTGOING", 4)
    while not stop.is_set():
        try:
            frame, address = sock.recvfrom(65535)
            receive_ns = time.perf_counter_ns()
        except socket.timeout:
            continue
        except OSError as exc:
            if exc.errno == errno.EINTR:
                continue
            errors.append(str(exc))
            return

        # Do not mistake locally transmitted packets for reflected packets.
        if len(address) > 2 and address[2] == outgoing:
            continue
        decoded = decode_frame(frame, own_mac)
        if decoded is not None:
            seq, send_ns = decoded
            records.append((receive_ns, seq, send_ns))


def wait_until(deadline_ns):
    """Sleep for the coarse interval, then spin for the final 100 microseconds."""
    while True:
        remaining = deadline_ns - time.perf_counter_ns()
        if remaining <= 0:
            return
        if remaining > 200_000:
            time.sleep((remaining - 100_000) / 1_000_000_000)


def percentile(values, fraction):
    if not values:
        return None
    position = (len(values) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(values) - 1)
    weight = position - lower
    return values[lower] * (1 - weight) + values[upper] * weight


def analyze(sent_times, records, start_ns, start_unix, elapsed_ns,
            rate, send_errors, receiver_errors):
    sent = len(sent_times)
    seen = bytearray(sent)
    unique = 0
    duplicates = 0
    reordered = 0
    highest_seq = -1
    rtts_ms = []

    for receive_ns, seq, payload_send_ns in records:
        # Timestamp matching excludes stale frames and unrelated test runs.
        if seq >= sent or payload_send_ns != sent_times[seq]:
            continue
        if receive_ns < payload_send_ns:
            continue
        if seen[seq]:
            duplicates += 1
            continue
        seen[seq] = 1
        unique += 1
        if seq < highest_seq:
            reordered += 1
        highest_seq = max(highest_seq, seq)
        rtts_ms.append((receive_ns - payload_send_ns) / 1_000_000)

    gaps = []
    seq = 0
    last_received_seq = None
    while seq < sent:
        if seen[seq]:
            last_received_seq = seq
            seq += 1
            continue

        first = seq
        while seq < sent and not seen[seq]:
            seq += 1
        count = seq - first
        # Leading loss has no preceding received packet; anchor it at run start.
        gap_start_ns = (
            start_ns if last_received_seq is None
            else sent_times[last_received_seq]
        )
        gaps.append({
            "start_seq": first,
            "end_seq": seq - 1,
            "count": count,
            "start_time_s": (gap_start_ns - start_ns) / 1_000_000_000,
            "duration_s": count / rate,
        })

    rtts_ms.sort()
    lost = sent - unique
    return {
        "start_unix": start_unix,
        "sent": sent,
        "send_errors": send_errors,
        "received": unique,
        "lost": lost,
        "loss_pct": 100.0 * lost / sent if sent else 0.0,
        "achieved_send_rate": (
            sent * 1_000_000_000 / elapsed_ns if elapsed_ns > 0 else 0.0
        ),
        "duplicates": duplicates,
        # Unique arrivals below the highest sequence already received.
        "reordered": reordered,
        "rtt_ms": {
            "p50": percentile(rtts_ms, 0.50),
            "p99": percentile(rtts_ms, 0.99),
        },
        "gaps": gaps,
        "longest_gap": max(gaps, key=lambda gap: gap["count"], default=None),
        "receiver_errors": receiver_errors,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ifc", required=True)
    parser.add_argument("--own-mac", required=True, type=mac_address)
    parser.add_argument("--peer-mac", required=True, type=mac_address)
    parser.add_argument("--src", required=True, type=ipv4_address)
    parser.add_argument("--dst", required=True, type=ipv4_address)
    parser.add_argument("--rate", required=True, type=positive_number,
                        help="target packets per second")
    parser.add_argument("--duration", required=True, type=positive_number,
                        help="sending duration in seconds")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    if not sys.platform.startswith("linux"):
        parser.error("Linux is required")
    if os.geteuid() != 0:
        parser.error("run as root")
    if args.duration * 1_000_000_000 < 1:
        parser.error("--duration must be at least one nanosecond")
    if args.rate * args.duration > MAX_SEQ:
        parser.error("requested run exceeds the 32-bit sequence space")

    prefix = frame_prefix(
        args.own_mac, args.peer_mac, args.src, args.dst
    )
    records = []
    sent_times = []
    receiver_errors = []
    send_errors = 0
    stop = threading.Event()

    with socket.socket(
        socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL)
    ) as rx_sock, socket.socket(
        socket.AF_PACKET, socket.SOCK_RAW
    ) as tx_sock:
        rx_sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        rx_sock.settimeout(0.2)
        rx_sock.bind((args.ifc, 0))
        tx_sock.bind((args.ifc, 0))
        # A full TX queue must not block indefinitely past the run deadline.
        tx_sock.setblocking(False)

        receiver = threading.Thread(
            target=receive_loop,
            args=(rx_sock, args.own_mac, stop, records, receiver_errors),
            name="vmloop-receiver",
        )
        receiver.start()

        start_ns = time.perf_counter_ns()
        start_unix = time.time_ns() / 1_000_000_000
        end_ns = start_ns + int(args.duration * 1_000_000_000)
        attempts = 0
        interrupted = False
        try:
            while True:
                deadline_ns = start_ns + int(
                    attempts * 1_000_000_000 / args.rate
                )
                if deadline_ns >= end_ns:
                    wait_until(end_ns)
                    break
                wait_until(deadline_ns)
                if time.perf_counter_ns() >= end_ns:
                    break

                seq = len(sent_times)
                if seq > MAX_SEQ:
                    raise RuntimeError("32-bit sequence space exhausted")
                send_ns = time.perf_counter_ns()
                # 58-byte frame, padded to 60 bytes excluding the Ethernet FCS.
                frame = prefix + struct.pack("!IQ", seq, send_ns) + b"\x00\x00"
                try:
                    written = tx_sock.send(frame)
                except OSError:
                    send_errors += 1
                else:
                    if written == len(frame):
                        sent_times.append(send_ns)
                    else:
                        send_errors += 1
                # Failed sends consume a pacing slot, but not a sequence number.
                attempts += 1
        except KeyboardInterrupt:
            interrupted = True
        finally:
            sending_finished_ns = time.perf_counter_ns()
            try:
                time.sleep(1.0)
            except KeyboardInterrupt:
                interrupted = True
            finally:
                stop.set()
                receiver.join()

    result = analyze(
        sent_times, records, start_ns, start_unix,
        sending_finished_ns - start_ns, args.rate,
        send_errors, receiver_errors,
    )
    if interrupted:
        result["interrupted"] = True
    output = json.dumps(result, separators=(",", ":"), allow_nan=False)
    with open(args.out, "w", encoding="utf-8") as out:
        out.write(output + "\n")
    print(output)


if __name__ == "__main__":
    main()

