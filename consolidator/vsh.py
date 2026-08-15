#!/usr/bin/env python3
"""
vsh.py -- per-pipe VIRTUALIZED control-plane SHELL, scoped by NAMESPACE.

A user runs `vsh <namespace> <cmd> ...` and can only ever see/modify the tables
that live in THEIR pipe. The namespace is resolved (via registry.json produced
by consolidate.py) to a physical pipe and a bfrt profile node bfrt.<prog>.<ns>.
Every bfrt access vsh generates is pre-bound to that node and to `pipe=<n>`, so
there is no syntax through which a user can reach another namespace's tables or
another physical pipe.

It talks to the LIVE switchd/tofino-model by wrapping the SDE's
`run_bfshell.sh -b <script> -d 0` (bfrt_python batch mode).

Usage:
    vsh <ns> tables                       list the namespace's tables
    vsh <ns> info                         show ns -> pipe / program binding
    vsh <ns> dump  <table>                read table back from hardware
    vsh <ns> clear <table>                clear all entries in a table
    vsh <ns> add   <table> <action> k=v [k=v ...]
    vsh <ns> del   <table> k=v [k=v ...]

Numeric values accept decimal or 0x hex. A `pipe=` kwarg is REJECTED (a user
cannot rebind their pipe). A <table> not present in the namespace is REJECTED.

REPL:  vsh <ns> repl        (simple interactive loop over the commands above)
"""
import json, os, re, sys, tempfile, shutil, time, pexpect

HERE = os.path.dirname(os.path.abspath(__file__))
SDE_ENV = ("source /nix/var/nix/profiles/default/etc/profile.d/nix-daemon.sh; "
           "export NIX_REMOTE=daemon; ")
SDE_ENV_BIN = os.environ.get(
    "VSH_SDE_ENV_BIN", "/nix/var/nix/profiles/default/bin/sde-env-9.13.3")


def load_registry(path=None):
    path = path or os.path.join(HERE, "registry.json")
    if not os.path.exists(path):
        sys.exit("vsh: registry not found: %s (run consolidate.py first)" % path)
    return json.load(open(path))


def resolve(reg, ns):
    if ns not in reg["namespaces"]:
        sys.exit("vsh: unknown namespace '%s'. known: %s"
                 % (ns, ", ".join(sorted(reg["namespaces"]))))
    return reg["program"], reg["namespaces"][ns]["pipe"]


def parse_kvs(tokens):
    """['ether_type=0x0800','port=5'] -> {'ether_type':2048,'port':5} as py ints."""
    kvs = {}
    for t in tokens:
        if "=" not in t:
            sys.exit("vsh: expected key=value, got '%s'" % t)
        k, v = t.split("=", 1)
        k = k.strip()
        if k == "pipe":
            sys.exit("vsh: refusing 'pipe=' -- namespace is bound to its own "
                     "physical pipe and cannot be rebound.")
        v = v.strip()
        try:
            kvs[k] = int(v, 0)
        except ValueError:
            kvs[k] = v  # leave as string literal for bfrt
        if not re.match(r'^[A-Za-z_]\w*$', k):
            sys.exit("vsh: bad field name '%s'" % k)
    return kvs


def kwargs_src(kvs, pipe):
    # NOTE: the bfrt node bfrt.<prog>.<ns>.<control>.<table> is ALREADY bound to
    # this namespace's single physical pipe (via the Switch() slot position in
    # the consolidated program). Passing an explicit pipe= target kwarg to
    # add_with_*/delete on such a single-pipe (asymmetric) profile node is
    # REJECTED by bfrt as "Invalid arguments" and the write silently never
    # commits. So we do NOT append pipe= here. Isolation is unaffected: it comes
    # from the namespace-scoped node, and parse_kvs() still rejects any
    # user-supplied pipe= before we ever get here. (pipe kept for signature/msg.)
    parts = []
    for k, v in kvs.items():
        parts.append("%s=%r" % (k, v))
    return ", ".join(parts)


# ---- bfrt_python preamble: bind STRICTLY to bfrt.<prog>.<ns> and nothing else --
PREAMBLE = r'''
import sys
PROG = {prog!r}
NS   = {ns!r}
PIPE = {pipe}

def _nm(o):
    return [n for n in dir(o) if not n.startswith('_')]

try:
    _prog = getattr(bfrt, PROG)
except Exception as e:
    print("VSH_ERR: program node bfrt.%s not present on device (%s)" % (PROG, e)); sys.exit(0)

try:
    NSNODE = getattr(_prog, NS)
except Exception as e:
    print("VSH_ERR: namespace node bfrt.%s.%s not present (%s)" % (PROG, NS, e)); sys.exit(0)

# Discover ONLY the tables reachable under this namespace node. Nothing outside
# NSNODE is ever bound, so cross-namespace access is impossible by construction.
def _tables():
    found = {{}}   # table_name -> (control_name, node)
    for cn in _nm(NSNODE):
        c = getattr(NSNODE, cn)
        for tn in _nm(c):
            t = getattr(c, tn)
            if hasattr(t, 'dump') and (hasattr(t, 'clear') or hasattr(t, 'info')):
                found[tn] = (cn, t)
    return found

TABLES = _tables()

def _get(tbl):
    if tbl not in TABLES:
        print("VSH_DENY: table '%s' is not visible in namespace '%s' "
              "(visible: %s)" % (tbl, NS, ", ".join(sorted(TABLES)) or "<none>"))
        sys.exit(0)
    return TABLES[tbl][1]
'''


def gen_script(prog, ns, pipe, op, argv):
    s = PREAMBLE.format(prog=prog, ns=ns, pipe=pipe)
    body = ""
    if op == "tables":
        body = r'''
print("VSH_MARK VSH_OK ns=%s pipe=%d prog=%s -- tables:" % (NS, PIPE, PROG))
for tn in sorted(TABLES):
    cn, t = TABLES[tn]
    try:
        u = t.info(return_info=True)['usage']
    except Exception:
        u = "?"
    print("VSH_MARK   %-14s (control %s)  usage=%s" % (tn, cn, u))
print("VSH_MARK VSH_END")
'''
    elif op == "info":
        body = r'''
print("VSH_MARK VSH_OK namespace=%s -> physical pipe=%d  bfrt node=bfrt.%s.%s" % (NS, PIPE, PROG, NS))
print("VSH_MARK   tables: %s" % (", ".join(sorted(TABLES)) or "<none>"))
print("VSH_MARK VSH_END")
'''
    elif op == "dump":
        tbl = argv[0]
        body = ('\nT = _get(%r)\n'
                'print("VSH_MARK VSH_OK dump %s (ns=%s pipe=%d) from_hw:")\n'
                'T.dump(from_hw=True)\n'
                'print("VSH_MARK VSH_END")\n' % (tbl, tbl, ns, pipe))
    elif op == "clear":
        tbl = argv[0]
        body = ('\nT = _get(%r)\nT.clear()\nbfrt.complete_operations()\n'
                'print("VSH_MARK VSH_OK cleared %s (ns=%s pipe=%d)")\n'
                'print("VSH_MARK VSH_END")\n' % (tbl, tbl, ns, pipe))
    elif op == "add":
        tbl, action = argv[0], argv[1]
        kvs = parse_kvs(argv[2:])
        kw = kwargs_src(kvs, pipe)
        body = ('\nT = _get(%r)\n'
                'T.add_with_%s(%s)\nbfrt.complete_operations()\n'
                'print("VSH_MARK VSH_OK add %s.%s(%s) [ns=%s pipe=%d]")\n'
                'print("VSH_MARK VSH_END")\n'
                % (tbl, action, kw, tbl, action, kw, ns, pipe))
    elif op == "del":
        tbl = argv[0]
        kvs = parse_kvs(argv[1:])
        kw = kwargs_src(kvs, pipe)
        body = ('\nT = _get(%r)\n'
                'T.delete(%s)\nbfrt.complete_operations()\n'
                'print("VSH_MARK VSH_OK del %s(%s) [ns=%s pipe=%d]")\n'
                'print("VSH_MARK VSH_END")\n'
                % (tbl, kw, tbl, kw, ns, pipe))
    else:
        sys.exit("vsh: unknown command '%s'" % op)
    return s + body


def run_on_device(script_text):
    """Run the generated bfrt_python script against the LIVE switchd via a PTY
    (pexpect) -- bfshell writes to a console, so a pipe would miss its output."""
    fd, path = tempfile.mkstemp(prefix="vsh_", suffix=".py", dir="/tmp")
    with os.fdopen(fd, "w") as f:
        f.write(script_text)
    bfshell = shutil.which("run_bfshell.sh")
    if bfshell:
        cmd = "'%s' --no-status-srv -b '%s' -d 0" % (bfshell, path)
    else:
        platform = os.environ.get("VSH_PLATFORM", "model").strip().lower()
        platform_arg = " --platform=model" if platform == "model" else ""
        cmd = SDE_ENV + ("'%s'%s --command "
                         "'run_bfshell.sh --no-status-srv -b %s -d 0'"
                         % (SDE_ENV_BIN, platform_arg, path))
    child = pexpect.spawn("/bin/bash", ["-lc", cmd], timeout=180,
                          encoding="utf-8", codec_errors="replace")
    try:
        child.expect(pexpect.EOF)
    except Exception:
        pass
    out = child.before or ""
    try:
        child.close(force=True)
    except Exception:
        pass
    # Hardware run_bfshell may fork bfshell and return before the batch file is opened.
    # Keep the file alive briefly to avoid a delete-before-open race.
    time.sleep(2)
    try:
        os.unlink(path)
    except OSError:
        pass
    return out


def filter_output(raw):
    """Extract the deterministic VSH_MARK-tagged block (markers + dump body)."""
    lines = raw.splitlines()
    keep, in_block = [], False
    for ln in lines:
        s = ln.rstrip()
        if "VSH_MARK" in s:
            tag = s.split("VSH_MARK", 1)[1]
            if "VSH_OK" in tag or "VSH_ERR" in tag or "VSH_DENY" in tag:
                keep.append(tag.strip()); in_block = ("dump" in tag)
            elif "VSH_END" in tag:
                in_block = False
            else:
                keep.append(tag.rstrip())
            continue
        # also surface guard messages printed by the preamble (VSH_ERR/VSH_DENY)
        if "VSH_ERR" in s or "VSH_DENY" in s:
            keep.append(s.strip()); continue
        if in_block and s.strip():
            keep.append(s)
    return "\n".join(keep) if keep else raw.strip()


def one_shot(ns, op, argv, reg=None, raw=False):
    reg = reg or load_registry()
    prog, pipe = resolve(reg, ns)
    script = gen_script(prog, ns, pipe, op, argv)
    out = run_on_device(script)
    return out if raw else filter_output(out)


def repl(ns):
    reg = load_registry()
    prog, pipe = resolve(reg, ns)
    print("vsh REPL -- namespace '%s' bound to physical pipe %d (bfrt.%s.%s)"
          % (ns, pipe, prog, ns))
    print("commands: tables | info | dump <t> | clear <t> | add <t> <act> k=v.. | del <t> k=v.. | quit")
    while True:
        try:
            line = input("vsh:%s> " % ns).strip()
        except (EOFError, KeyboardInterrupt):
            print(); break
        if not line:
            continue
        if line in ("quit", "exit", "q"):
            break
        toks = line.split()
        try:
            print(one_shot(ns, toks[0], toks[1:], reg=reg))
        except SystemExit as e:
            print(e)


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    ns, op = sys.argv[1], sys.argv[2]
    argv = sys.argv[3:]
    if op == "repl":
        repl(ns); return
    print(one_shot(ns, op, argv))


if __name__ == "__main__":
    main()
