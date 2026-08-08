# Tofino Pipe Virtualization — Consolidator + `vsh`

Share a single Intel **Tofino 1** switch (4 hardware pipes) among up to **4
independent users, one pipe each**, from a single P4 program:

- **`consolidate.py`** merges N independent standalone TNA programs into ONE
  program — one named `Pipeline()` per user, each mapped to that user's physical
  pipe inside one `Switch()`.
- **`vsh`** is a per-user, **namespace-scoped** control shell: a user runs
  `vsh <namespace> …` and can only ever see or modify the tables in *their* pipe.

This runs on **any environment that has an Intel Tofino SDE** — a real ASIC, or
the software model (`tofino-model`) with no ASIC. Nothing here is specific to any
particular host or cloud; see [Sample environments](#sample-environments) for
concrete setups (bare-metal/VM and a Coder workspace are given as examples).

---

## Prerequisites (any environment)

1. **Intel Tofino SDE 9.x** installed, providing `bf-p4c`, `p4_build.sh`,
   `run_switchd.sh`, `run_tofino_model.sh`, `run_bfshell.sh`. These scripts
   invoke the SDE through the nix wrapper `sde-env-9.13.4 --platform=model`; if
   your SDE is installed differently, adjust the one `SDE_ENV` / `sde-env`
   invocation line at the top of `vsh.py`, `validate.py`, `consolidate.py`.
2. **Python 3** with **`pexpect`** (`pip install pexpect` or the distro package).
3. **To run the software model** (not needed for compile-only): a **privileged**
   environment —
   - hugepages reserved: `sudo sysctl -w vm.nr_hugepages=256` (switchd's DMA
     pool needs them);
   - `CAP_NET_ADMIN` + `/dev/net/tun` so the model's veth ports can be created.
   A bare-metal host, a VM, or a privileged container all qualify. An
   **unprivileged container does not** — `bf_switchd` fails at DMA init
   (`DR pool create failed`). **Compilation alone requires none of this.**
4. Tofino 1 has **4 pipes** → at most 4 namespaces (fewer is fine; empty pipes
   are back-filled with a no-op).

---

## Install

```bash
git clone https://github.com/gsankara/tofino-virt.git
cd tofino-virt/consolidator
# ensure the SDE is on PATH (sde-env-9.13.4) and pexpect is installed
```

The model harness reads a portmap at `~/tofino-portmap.json`. A sample is in
`harness/tofino-portmap.json`:

```bash
cp harness/tofino-portmap.json ~/tofino-portmap.json
```

---

## Usage

### 1. Write one standalone TNA program per user
Each is an ordinary, complete TNA program ending in its own
`Pipeline(...) X; Switch(X) main;`. Put them under `users/` (see the worked
`users/alpha.p4`, `beta.p4`, `gamma.p4`, `delta.p4` — deliberately different:
L2 forward, IPv4 forward+TTL, ACL, L2 forward).

### 2. Declare the namespace → pipe mapping (`pipes.json`)
```json
[
  {"name": "alpha", "src": "users/alpha.p4", "pipe": 0},
  {"name": "beta",  "src": "users/beta.p4",  "pipe": 1},
  {"name": "gamma", "src": "users/gamma.p4", "pipe": 2},
  {"name": "delta", "src": "users/delta.p4", "pipe": 3}
]
```
`name` is the friendly **namespace** users refer to (not a raw pipe id).

### 3. Consolidate and build
```bash
python3 consolidate.py pipes.json -o consolidated.p4 --build
```
Produces `consolidated.p4` and `registry.json` (consumed by `vsh`), and compiles
with `p4_build.sh`. Each user's logic becomes bfrt profile node
`bfrt.consolidated.<namespace>.<control>.<table>`.

### 4. Bring up the software model + switchd
```bash
python3 validate.py consolidated      # full bring-up + isolation/independence checks
# or just park it at bfshell> for interactive use:
python3 harness/run_proof.py consolidated <some-bfrt-script.py>
```
(Requires the privileged environment from prerequisites.)

### 5. Drive each pipe by namespace with `vsh`
```bash
vsh <ns> tables                       # list this namespace's tables
vsh <ns> info                         # show namespace -> pipe / program binding
vsh <ns> dump  <table>                # read a table back from hardware
vsh <ns> add   <table> <action> k=v [k=v ...]
vsh <ns> del   <table> k=v [k=v ...]
vsh <ns> clear <table>
vsh <ns> repl                         # interactive loop
```
(`vsh` = `python3 vsh.py`; alias it if you like.) Values take decimal or `0x`
hex. A `<table>` outside the namespace is **rejected**; a user-supplied `pipe=`
is **rejected** (a namespace cannot be rebound to another pipe).

**Example** — two users program the *same* match key independently:
```bash
python3 vsh.py alpha add l2_fwd send ether_type=0x0800 port=100
python3 vsh.py delta add l2_fwd send ether_type=0x0800 port=103
python3 vsh.py alpha dump l2_fwd     # -> port 0x64 (100)   [pipe 0]
python3 vsh.py delta dump l2_fwd     # -> port 0x67 (103)   [pipe 3]
# alpha cannot see delta's / beta's tables:
python3 vsh.py alpha dump ipv4_fwd   # -> VSH_DENY (not visible in namespace 'alpha')
```

---

## How it works (brief)

- **consolidate.py** strips each user program's `#include`s and trailing
  `Pipeline/Switch`, prefixes its top-level identifiers with `<ns>_` to avoid
  collisions, then emits the shared includes once, all users' definitions, one
  `Pipeline(...) <ns>;` per user (instance **named after the namespace**), and a
  single `Switch(slot0, slot1, …) main;` whose **argument position == physical
  pipe**. Table/action names are control-scoped in P4, so they are left as the
  user wrote them — which is why bfrt exposes them under
  `bfrt.consolidated.<ns>.<control>.<table>`. Limitations (prefix-based lexical
  rewrite) are documented in the `consolidate.py` header.
- **vsh** wraps `run_bfshell.sh -b` (bfrt_python batch) and binds **strictly** to
  `bfrt.consolidated.<ns>`; it discovers only the tables under that node, so
  cross-namespace access is impossible by construction. Per-pipe writes commit
  with `bfrt.complete_operations()`.

---

## Validation status

Validated end-to-end on the Tofino **software model** (see `RESULTS.md`): 4
namespaces compile into one `Switch()` (0 errors); each namespace configures only
its own pipe; isolation holds (cross-namespace and `pipe=` overrides rejected);
and the same match key programmed via two namespaces reads back independently per
pipe from hardware.

---

## Sample environments

These are **examples**, not requirements — anything meeting the prerequisites
works.

### A. Bare-metal or VM (reference setup)
A host with root/sudo (the reference validation used a 48-core bare-metal node):
```bash
sudo sysctl -w vm.nr_hugepages=256
# install the SDE (e.g. via nix: ../setup-nix-bf-sde.sh with the SDE tarballs)
git clone https://github.com/gsankara/tofino-virt.git && cd tofino-virt/consolidator
cp harness/tofino-portmap.json ~/tofino-portmap.json
python3 consolidate.py pipes.json -o consolidated.p4 --build
python3 validate.py consolidated
```

### B. Coder workspace (sample)
The repo root has a `Dockerfile` + `.devcontainer/` that bring up a base box.
**Compile-only** works in a stock workspace. To also **run the model**, the
Coder *template* (not the Dockerfile) must grant the runtime privileges — an
unprivileged workspace container cannot set hugepages or create veths:
- host reserves hugepages (`vm.nr_hugepages`) and the container mounts
  `/dev/hugepages`;
- container gets `CAP_NET_ADMIN` + `CAP_IPC_LOCK` (+ `/dev/net/tun`).
See the root `README.md` for the `docker_container` caps/mounts snippet. Once the
workspace has those, the usage steps above are identical.
