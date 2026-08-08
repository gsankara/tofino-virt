#!/usr/bin/env python3
"""Bring up tofino-model + bf_switchd (parked at bfshell>, status server up),
then run a bfrt_python control-plane script via run_bfshell.sh -b against the
live device. Keeps model+switchd alive during the control run, tears down after.
Usage: run_proof.py <prog> <bfrt_script.py>"""
import pexpect, sys, time, os
PROG   = sys.argv[1]
SCRIPT = sys.argv[2]
LOGDIR = os.path.expanduser("~/logs"); os.makedirs(LOGDIR, exist_ok=True)
SDE = ("source /nix/var/nix/profiles/default/etc/profile.d/nix-daemon.sh; "
       "export NIX_REMOTE=daemon; ")
PORTMAP = os.path.expanduser("~/tofino-portmap.json")

def spawn(cmd, log):
    lf = open(os.path.join(LOGDIR, log), "w")
    c = pexpect.spawn("/bin/bash", ["-lc", SDE + cmd], timeout=300,
                      encoding="utf-8", codec_errors="replace")
    c.logfile = lf
    return c

os.system("pkill -f tofino[-_]model 2>/dev/null; pkill -f bf[_]switchd 2>/dev/null; sleep 2")

print("[1] launch tofino-model for %s" % PROG, flush=True)
model = spawn("sde-env-9.13.4 --platform=model --command "
              "'run_tofino_model.sh -p %s -f %s'" % (PROG, PORTMAP),
              "proof-model-%s.log" % PROG)
try:
    model.expect([r"bf_model_port_add", r"Waiting for incoming",
                  r"Starting.*[Mm]odel"], timeout=90)
except Exception as e:
    print("model note:", repr(e))
time.sleep(6)
print("    model alive:", model.isalive(), flush=True)

print("[2] launch bf_switchd, park at bfshell> (status server 7777)", flush=True)
sw = spawn("sde-env-9.13.4 --platform=model --command 'run_switchd.sh -p %s'" % PROG,
           "proof-switchd-%s.log" % PROG)
sw.expect(r"bfshell>", timeout=240)
print("    >>> switchd at bfshell>", flush=True)
time.sleep(3)

print("[3] run bfrt control-plane script via run_bfshell.sh -b", flush=True)
proof = spawn("sde-env-9.13.4 --platform=model --command "
              "'run_bfshell.sh -b %s -d 0'" % SCRIPT,
              "proof-bfrt-%s.log" % PROG)
try:
    proof.expect(pexpect.EOF, timeout=180)
except Exception as e:
    print("bfrt run note:", repr(e))
print("----- BFRT CONTROL OUTPUT -----", flush=True)
print(proof.before, flush=True)
print("----- END BFRT OUTPUT -----", flush=True)

try: sw.sendline("exit")
except Exception: pass
time.sleep(2)
for c in (proof, sw, model):
    try: c.close(force=True)
    except Exception: pass
os.system("pkill -f tofino[-_]model 2>/dev/null; pkill -f bf[_]switchd 2>/dev/null")
print("=== PROOF RUN DONE (%s) ===" % PROG, flush=True)
