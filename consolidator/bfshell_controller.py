#!/usr/bin/env python3
import os, selectors, subprocess, sys, time

CMD = [
    "/bin/bash", "-lc",
    "source /nix/var/nix/profiles/default/etc/profile.d/nix-daemon.sh; "
    "export NIX_REMOTE=daemon; "
    "exec /nix/var/nix/profiles/default/bin/sde-env-9.13.3 "
    "--command 'run_bfshell.sh --no-status-srv'",
]

def read_until(proc, marker, timeout):
    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ)
    data = ""
    deadline = time.monotonic() + timeout
    while marker not in data:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError(f"waiting for {marker!r}; tail={data[-500:]!r}")
        for key, _ in sel.select(left):
            chunk = os.read(key.fileobj.fileno(), 4096).decode(errors="replace")
            if not chunk:
                raise RuntimeError(f"bfshell exited while waiting for {marker!r}; tail={data[-500:]!r}")
            data += chunk
    sys.stdout.write(data)
    sys.stdout.flush()
    return data

def send(proc, command):
    proc.stdin.write(command + "\n")
    proc.stdin.flush()

proc = subprocess.Popen(CMD, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, text=True, bufsize=1)
try:
    read_until(proc, "bfshell>", 45)
    send(proc, "ucli")
    read_until(proc, "bf-sde.pm>", 20)
    for command in sys.argv[1:]:
        send(proc, command)
        read_until(proc, "bf-sde.pm>", 20)
    send(proc, "exit")
    read_until(proc, "bfshell>", 10)
    send(proc, "exit")
    proc.wait(timeout=10)
finally:
    if proc.poll() is None:
        proc.terminate()
        try: proc.wait(timeout=3)
        except subprocess.TimeoutExpired: proc.kill()
