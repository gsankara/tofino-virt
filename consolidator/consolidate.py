#!/usr/bin/env python3
"""
consolidate.py -- SOURCE-TO-SOURCE merge of N independent standalone TNA
programs into ONE consolidated TNA program, one named Pipeline() per user
namespace, each mapped to that user's physical pipe inside a single Switch().

Usage:
    consolidate.py <manifest.json> [-o consolidated.p4] [--build]

Manifest (JSON list):
    [{"name":"alice","src":"users/alice.p4","pipe":0},
     {"name":"bob","src":"users/bob.p4","pipe":1}, ...]

What it does
------------
* Each standalone user program is a complete TNA program that ends with its own
  `Pipeline(...) X; Switch(X) main;`. We slice off the includes and the trailing
  Pipeline/Switch instantiation, keeping the user's *definitions* (headers,
  structs, parsers, controls, consts, typedefs, enums).
* To avoid top-level identifier COLLISIONS when several programs are merged, we
  discover every top-level declared name in a user's program and rewrite each
  (whole-word) with a per-namespace prefix `<ns>_`. Table/action names live
  INSIDE controls (control-scoped in P4) so they never collide and are left
  untouched -- which is exactly why bfrt still exposes the user's own table
  names under bfrt.<prog>.<ns>.<control>.<table>.
* We then emit the shared includes once, all users' prefixed definitions, one
  `Pipeline(...) <ns>;` per user (instance NAMED after the namespace), and a
  single `Switch(slot0, slot1, ...) main;` whose argument position == physical
  pipe. Empty pipes (Tofino-1 has 4) are back-filled with a generated no-op
  filler pipeline so the Switch() arity is legal (1, 2, or 4).
* Writes a registry.json (namespace -> {pipe}) that vsh.py consumes.
* With --build, compiles the result with the SDE's p4_build.sh.

Documented limitations
----------------------
* Prefix-based lexical rewrite. It relies on the standalone inputs being
  syntactically ordinary TNA (declarations found by the regexes below). It does
  NOT rename identifiers that are introduced other than via the recognised
  declaration forms, and it does not touch preprocessor macros beyond #include.
  Standard arch/core identifiers (packet_in, PortId_t, ingress_intrinsic_*,
  PORT_METADATA_SIZE, ...) are never declared by the user program, so they are
  never rewritten -- which is what keeps the merge correct.
* One #include set is emitted (deduped). All inputs are assumed to target the
  same architecture (tna.p4).
"""
import json, os, re, sys, subprocess, argparse

TOFINO1_PIPES = 4
SDE_ENV = ("source /nix/var/nix/profiles/default/etc/profile.d/nix-daemon.sh; "
           "export NIX_REMOTE=daemon; ")

# ---- top-level declaration patterns -> captured name is group(1) ----
DECL_PATTERNS = [
    r'\bheader_union\s+(\w+)',
    r'\bheader\s+(\w+)',
    r'\bstruct\s+(\w+)',
    r'\bparser\s+(\w+)\s*\(',
    r'\bcontrol\s+(\w+)\s*\(',
    r'\benum\s+(?:bit\s*<\s*\d+\s*>\s+)?(\w+)\s*\{',
    r'\btypedef\s+[\w<>\s]+?\s+(\w+)\s*;',
    r'\bconst\s+[\w<>\s]+?\s+(\w+)\s*=',
]


def extract_balanced(s, open_idx):
    """s[open_idx] == '('. Return (inner_text, index_just_after_matching ')')."""
    depth = 0
    i = open_idx
    while i < len(s):
        if s[i] == '(':
            depth += 1
        elif s[i] == ')':
            depth -= 1
            if depth == 0:
                return s[open_idx + 1:i], i + 1
        i += 1
    raise ValueError("unbalanced parentheses")


def parse_program(text):
    """Split a standalone TNA program into includes / body / Pipeline info."""
    includes = re.findall(r'^[ \t]*#include[ \t]+.*$', text, re.M)
    stripped = re.sub(r'^[ \t]*#include[ \t]+.*$', '', text, flags=re.M)

    pm = re.search(r'\bPipeline\s*\(', stripped)
    if not pm:
        raise ValueError("no Pipeline(...) instantiation found")
    paren = stripped.index('(', pm.start())
    ctor_args, after = extract_balanced(stripped, paren)
    inst_m = re.match(r'\s*(\w+)\s*;', stripped[after:])
    if not inst_m:
        raise ValueError("could not read Pipeline instance name")
    inst_name = inst_m.group(1)

    body = stripped[:pm.start()]

    names = set()
    for pat in DECL_PATTERNS:
        for m in re.finditer(pat, body):
            names.add(m.group(1))
    # never rewrite these even if a pattern is over-eager
    names.discard('main')
    return dict(includes=includes, body=body, ctor_args=ctor_args,
                inst_name=inst_name, names=names)


def apply_prefix(text, names, prefix):
    """Whole-word rewrite of each declared name -> prefix+name (longest first)."""
    for n in sorted(names, key=len, reverse=True):
        text = re.sub(r'\b' + re.escape(n) + r'\b', prefix + n, text)
    return text


# minimal standalone no-op pipeline used to back-fill unassigned physical pipes
FILLER_SRC = r"""
#include <core.p4>
#include <tna.p4>
header ethernet_h { bit<48> dst_addr; bit<48> src_addr; bit<16> ether_type; }
struct ig_headers_t  { ethernet_h ethernet; }
struct ig_metadata_t { bit<8> unused; }
struct eg_headers_t  { }
struct eg_metadata_t { }
parser IngressParser(packet_in pkt, out ig_headers_t hdr, out ig_metadata_t meta,
        out ingress_intrinsic_metadata_t ig_intr_md) {
    state start { pkt.extract(ig_intr_md); pkt.advance(PORT_METADATA_SIZE);
        transition parse_ethernet; }
    state parse_ethernet { pkt.extract(hdr.ethernet); transition accept; }
}
control Ingress(inout ig_headers_t hdr, inout ig_metadata_t meta,
        in ingress_intrinsic_metadata_t ig_intr_md,
        in ingress_intrinsic_metadata_from_parser_t ig_prsr_md,
        inout ingress_intrinsic_metadata_for_deparser_t ig_dprsr_md,
        inout ingress_intrinsic_metadata_for_tm_t ig_tm_md) {
    action drop() { ig_dprsr_md.drop_ctl = 1; }
    table noop { key = { hdr.ethernet.ether_type : exact; }
        actions = { drop; } default_action = drop(); size = 16; }
    apply { noop.apply(); }
}
control IngressDeparser(packet_out pkt, inout ig_headers_t hdr, in ig_metadata_t meta,
        in ingress_intrinsic_metadata_for_deparser_t ig_dprsr_md) { apply { pkt.emit(hdr); } }
parser EgressParser(packet_in pkt, out eg_headers_t hdr, out eg_metadata_t meta,
        out egress_intrinsic_metadata_t eg_intr_md) {
    state start { pkt.extract(eg_intr_md); transition accept; } }
control Egress(inout eg_headers_t hdr, inout eg_metadata_t meta,
        in egress_intrinsic_metadata_t eg_intr_md,
        in egress_intrinsic_metadata_from_parser_t eg_prsr_md,
        inout egress_intrinsic_metadata_for_deparser_t eg_dprsr_md,
        inout egress_intrinsic_metadata_for_output_port_t eg_oport_md) { apply { } }
control EgressDeparser(packet_out pkt, inout eg_headers_t hdr, in eg_metadata_t meta,
        in egress_intrinsic_metadata_for_deparser_t eg_dprsr_md) { apply { pkt.emit(hdr); } }
Pipeline(IngressParser(), Ingress(), IngressDeparser(),
         EgressParser(), Egress(), EgressDeparser()) pipe;
Switch(pipe) main;
"""


def build_unit(ns, text):
    """Parse + prefix one standalone program. Return (defs_block, pipeline_decl)."""
    p = parse_program(text)
    prefix = ns + "_"
    defs = apply_prefix(p['body'], p['names'], prefix).strip("\n")
    ctor = apply_prefix(p['ctor_args'], p['names'], prefix)
    ctor = re.sub(r'\s+', ' ', ctor).strip()
    pipeline_decl = "Pipeline(%s) %s;" % (ctor, ns)
    return defs, pipeline_decl


def consolidate(manifest_path, out_path):
    base = os.path.dirname(os.path.abspath(manifest_path))
    users = json.load(open(manifest_path))

    seen_pipe = {}
    for u in users:
        for k in ("name", "src", "pipe"):
            if k not in u:
                raise SystemExit("manifest entry missing '%s': %r" % (k, u))
        if u["pipe"] in seen_pipe:
            raise SystemExit("pipe %d assigned to both %s and %s"
                             % (u["pipe"], seen_pipe[u["pipe"]], u["name"]))
        seen_pipe[u["pipe"]] = u["name"]

    max_pipe = max(u["pipe"] for u in users)
    if max_pipe >= 2:
        nslots = 4
    elif max_pipe == 1:
        nslots = 2
    else:
        nslots = 1
    if max_pipe >= TOFINO1_PIPES:
        raise SystemExit("pipe %d out of range for Tofino-1 (0..3)" % max_pipe)

    defs_blocks = []
    slot = {}            # physical pipe -> instance name
    registry = {"program": os.path.splitext(os.path.basename(out_path))[0],
                "p4": os.path.abspath(out_path),
                "arch": "tna",
                "namespaces": {}}

    for u in users:
        ns, pipe = u["name"], u["pipe"]
        src = u["src"] if os.path.isabs(u["src"]) else os.path.join(base, u["src"])
        text = open(src).read()
        defs, decl = build_unit(ns, text)
        defs_blocks.append(("/* ===== namespace '%s'  (physical pipe %d)  src=%s ===== */\n%s"
                            % (ns, pipe, u["src"], defs), decl))
        slot[pipe] = ns
        registry["namespaces"][ns] = {"pipe": pipe, "src": u["src"]}

    # back-fill empty pipes with a generated filler
    filler_decls = []
    for pp in range(nslots):
        if pp not in slot:
            fns = "filler%d" % pp
            fdefs, fdecl = build_unit(fns, FILLER_SRC)
            defs_blocks.append(("/* ===== filler (physical pipe %d, unassigned) ===== */\n%s"
                                % (pp, fdefs), fdecl))
            slot[pp] = fns
            filler_decls.append(fns)

    switch_args = ", ".join(slot[pp] for pp in range(nslots))

    out = []
    out.append("/* -*- P4_16 -*- */")
    out.append("/* AUTO-GENERATED by consolidate.py -- DO NOT EDIT BY HAND.")
    out.append(" * Consolidated %d user namespace(s) into one Switch():" % len(users))
    for u in users:
        out.append(" *   %-8s -> physical pipe %d   (bfrt: bfrt.%s.%s)"
                   % (u["name"], u["pipe"], registry["program"], u["name"]))
    if filler_decls:
        out.append(" *   fillers: %s" % ", ".join(filler_decls))
    out.append(" */")
    out.append("#include <core.p4>")
    out.append("#include <tna.p4>")
    out.append("")
    for defs, _ in defs_blocks:
        out.append(defs)
        out.append("")
    out.append("/* ==================== CONSOLIDATION ==================== */")
    for _, decl in defs_blocks:
        out.append(decl)
    out.append("")
    out.append("/* Switch() arg position == physical pipe id */")
    out.append("Switch(%s) main;" % switch_args)
    out.append("")

    with open(out_path, "w") as f:
        f.write("\n".join(out))

    reg_path = os.path.join(os.path.dirname(os.path.abspath(out_path)), "registry.json")
    with open(reg_path, "w") as f:
        json.dump(registry, f, indent=2)

    print("wrote %s" % out_path)
    print("wrote %s" % reg_path)
    print("Switch(%s) main;   [nslots=%d]" % (switch_args, nslots))
    for ns, info in registry["namespaces"].items():
        print("  namespace %-8s -> physical pipe %d" % (ns, info["pipe"]))
    return out_path, reg_path


def p4_build(p4_path):
    cmd = SDE_ENV + "sde-env-9.13.4 --platform=model --command 'p4_build.sh %s'" % os.path.abspath(p4_path)
    print("=== p4_build.sh %s ===" % p4_path, flush=True)
    r = subprocess.run(["/bin/bash", "-lc", cmd])
    print("P4_BUILD_EXIT=%d" % r.returncode)
    return r.returncode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("manifest")
    ap.add_argument("-o", "--out", default="consolidated.p4")
    ap.add_argument("--build", action="store_true")
    args = ap.parse_args()
    p4_path, _ = consolidate(args.manifest, args.out)
    if args.build:
        sys.exit(p4_build(p4_path))


if __name__ == "__main__":
    main()
