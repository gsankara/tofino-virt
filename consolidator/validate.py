#!/usr/bin/env python3
"""
validate.py -- bring up the consolidated multi-user program on tofino-model +
bf_switchd (reusing run_proof.py's harness pattern, kept ALIVE), then exercise
the namespace-scoped shell vsh.py to prove:

  CHECK 0  each namespace sees ONLY its own tables
  CHECK 1  each namespace configures ONLY its own pipe
  CHECK 2  ISOLATION -- from vsh alpha, beta's/gamma's tables are denied, pipe=
           override refused, and alpha's write does not appear in beta's pipe
  CHECK 3  CROSS-PIPE INDEPENDENCE -- SAME key written via two namespaces'
           shells (alpha/delta, both l2_fwd, ether_type=0x0800) with DIFFERENT
           egress ports; hardware read-back shows each namespace its own value.

Usage: validate.py <prog>   (default: consolidated)
Evidence -> ~/p4-virt/consolidator/validate.log  + printed section banners.
"""
import pexpect, sys, time, os, subprocess

PROG = sys.argv[1] if len(sys.argv) > 1 else "consolidated"
HERE = os.path.dirname(os.path.abspath(__file__))
VSH = os.path.join(HERE, "vsh.py")
LOGDIR = os.path.expanduser("~/logs"); os.makedirs(LOGDIR, exist_ok=True)
EVID = open(os.path.join(HERE, "validate.log"), "w")
SDE = ("source /nix/var/nix/profiles/default/etc/profile.d/nix-daemon.sh; "
       "export NIX_REMOTE=daemon; ")
PORTMAP = os.path.expanduser("~/tofino-portmap.json")


def say(*a):
    line = " ".join(str(x) for x in a)
    print(line, flush=True)
    EVID.write(line + "\n"); EVID.flush()


def vsh(ns, *args):
    cmd = ["python3", VSH, ns] + list(args)
    say("\n$ vsh %s %s" % (ns, " ".join(args)))
    r = subprocess.run(cmd, capture_output=True, text=True)
    out = (r.stdout + r.stderr).strip()
    say(out)
    return out


def spawn(cmd, log):
    lf = open(os.path.join(LOGDIR, log), "w")
    c = pexpect.spawn("/bin/bash", ["-lc", SDE + cmd], timeout=300,
                      encoding="utf-8", codec_errors="replace")
    c.logfile = lf
    return c


os.system("sudo pkill -9 -f bf[_]switchd 2>/dev/null; sudo pkill -9 -f tofino[-_]model 2>/dev/null; "
          "sudo pkill -9 -f run[_]switchd 2>/dev/null; sudo pkill -9 -f run[_]tofino 2>/dev/null; sleep 3")

say("=" * 70)
say("VALIDATION of consolidated multi-user program: %s" % PROG)
say("=" * 70)

say("[1] launch tofino-model")
model = spawn("sde-env-9.13.4 --platform=model --command "
              "'run_tofino_model.sh -p %s -f %s'" % (PROG, PORTMAP),
              "val-model-%s.log" % PROG)
try:
    model.expect([r"bf_model_port_add", r"Waiting for incoming",
                  r"Starting.*[Mm]odel"], timeout=90)
except Exception as e:
    say("model note:", repr(e))
time.sleep(6)
say("    model alive:", model.isalive())

say("[2] launch bf_switchd, park at bfshell> (status server 7777)")
sw = spawn("sde-env-9.13.4 --platform=model --command 'run_switchd.sh -p %s'" % PROG,
           "val-switchd-%s.log" % PROG)
sw.expect(r"bfshell>", timeout=240)
say("    >>> switchd at bfshell>")
time.sleep(3)

try:
    # ---------------- CHECK 0 : per-namespace table visibility ----------------
    say("\n" + "#" * 70)
    say("# CHECK 0 -- each namespace sees ONLY its own tables")
    say("#" * 70)
    for ns in ("alpha", "beta", "gamma", "delta"):
        vsh(ns, "tables")

    # ---------------- CHECK 1 : each namespace configures its own pipe --------
    say("\n" + "#" * 70)
    say("# CHECK 1 -- each namespace configures ONLY its own pipe")
    say("#" * 70)
    for ns in ("alpha", "beta", "gamma", "delta"):
        vsh(ns, "clear", {"alpha": "l2_fwd", "beta": "ipv4_fwd",
                          "gamma": "acl", "delta": "l2_fwd"}[ns])
    vsh("alpha", "add", "l2_fwd", "send", "ether_type=0x0800", "port=5")
    vsh("beta", "add", "ipv4_fwd", "fwd", "dst_addr=0x0a0a0a0a", "port=9")
    vsh("gamma", "add", "acl", "allow", "src_addr=0xc0a80101", "port=7")
    vsh("delta", "add", "l2_fwd", "send", "ether_type=0x0806", "port=11")
    say("\n-- read back each namespace's own pipe --")
    vsh("alpha", "dump", "l2_fwd")
    vsh("beta", "dump", "ipv4_fwd")
    vsh("gamma", "dump", "acl")
    vsh("delta", "dump", "l2_fwd")

    # ---------------- CHECK 2 : isolation -------------------------------------
    say("\n" + "#" * 70)
    say("# CHECK 2 -- ISOLATION: alpha cannot touch beta's/gamma's tables/pipe")
    say("#" * 70)
    say("\n-- alpha tries to DUMP beta's table 'ipv4_fwd' (expect DENY) --")
    vsh("alpha", "dump", "ipv4_fwd")
    say("\n-- alpha tries to ADD into gamma's table 'acl' (expect DENY) --")
    vsh("alpha", "add", "acl", "allow", "src_addr=0x01010101", "port=1")
    say("\n-- alpha tries to override pipe binding pipe=1 (expect REJECT) --")
    vsh("alpha", "add", "l2_fwd", "send", "ether_type=0x0800", "port=1", "pipe=1")
    say("\n-- confirm alpha's earlier write did NOT appear in beta's pipe --")
    say("   (beta.ipv4_fwd should still hold ONLY dst=10.10.10.10 -> port 9)")
    vsh("beta", "dump", "ipv4_fwd")

    # ---------------- CHECK 3 : cross-pipe independence -----------------------
    say("\n" + "#" * 70)
    say("# CHECK 3 -- CROSS-PIPE INDEPENDENCE via the namespace shell")
    say("#   SAME key ether_type=0x0800 into l2_fwd, DIFFERENT port,")
    say("#   through alpha (pipe0) and delta (pipe3).")
    say("#" * 70)
    vsh("alpha", "clear", "l2_fwd")
    vsh("delta", "clear", "l2_fwd")
    vsh("alpha", "add", "l2_fwd", "send", "ether_type=0x0800", "port=100")
    vsh("delta", "add", "l2_fwd", "send", "ether_type=0x0800", "port=103")
    say("\n-- read back from hardware: alpha must see port=100, delta port=103 --")
    vsh("alpha", "dump", "l2_fwd")
    vsh("delta", "dump", "l2_fwd")

    say("\n" + "=" * 70)
    say("VALIDATION COMPLETE -- evidence in %s and ~/logs/val-*.log" % os.path.join(HERE, "validate.log"))
    say("=" * 70)
finally:
    try: sw.sendline("exit")
    except Exception: pass
    time.sleep(2)
    for c in (sw, model):
        try: c.close(force=True)
        except Exception: pass
    os.system("sudo pkill -9 -f bf[_]switchd 2>/dev/null; sudo pkill -9 -f tofino[-_]model 2>/dev/null; "
              "sudo pkill -9 -f run[_]switchd 2>/dev/null; sudo pkill -9 -f run[_]tofino 2>/dev/null")
    EVID.close()
