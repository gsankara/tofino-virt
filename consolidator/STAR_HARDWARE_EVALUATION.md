# STAR hardware evaluation memory (2026-08-15)

Slice: `p4-star-2vm` (`StableOK`), nodes `p4sw1`, `vm1`, `vm2`. Weave/artifact context was locally represented by the `tofino-virt` checkout; the empty `p4-star*` directories contained no run state.

## Verified

- STAR `p4sw1` is an Accton Wedge100BF Tofino-1 switch with **2 physical pipes** and SDE 9.13.3.
- Loaded matching `bf_kdrv` for kernel 6.1.0-15-amd64; `/dev/bf0` appeared.
- A four-profile image fails because this SKU has only two pipes.
- `pipes-hardware-2.json` compiles `alpha` and `beta` with 0 errors (6 warnings).
- The compiler repeats two profiles across a four-pipe target; `consolidated-star-2pipe.conf` narrows runtime scopes to alpha `[0]`, beta `[1]`.
- With that config, switchd reports `initialized 1 devices`.
- Cold reload timing from log: config processing at 01:43:16.512556 to device ready at 01:43:28.855492 = **12.343 s**. Driver-ready to device-ready = 8.273 s.
- Observed clean compile/install was approximately **13 s**; total compile plus cold reload was approximately **25 s** on this switch.
- Fixed `/etc/hosts` with `127.0.1.1 p4sw1`; `sudo: unable to resolve host p4sw1` is eliminated.

## VSH state

Model validation remains documented in `RESULTS.md`. Hardware switchd is live, but the final `alpha info` retry was blocked by inconsistent non-interactive Nix environment initialization through the LoomAI command wrapper. `vsh.py` now:

- uses an existing `run_bfshell.sh` when already inside an SDE shell;
- supports `VSH_SDE_ENV_BIN` and `VSH_PLATFORM=model|hardware` when it must enter an SDE shell;
- retains the generated batch file briefly for hardware wrappers that fork before opening it.

Resume by opening the supported SDE environment on `p4sw1`, then run:

```bash
cd /home/fabric/tofino-virt/consolidator
python3 vsh.py alpha info
python3 vsh.py alpha tables
python3 vsh.py alpha add l2_fwd send ether_type=0x0800 port=1
python3 vsh.py alpha dump l2_fwd
python3 vsh.py alpha clear l2_fwd
python3 vsh.py alpha dump ipv4_fwd   # expected VSH_DENY
```

Then configure physical ports and run dataplane traffic between `vm1` and `vm2`; control-plane initialization is proven, dataplane forwarding is not yet proven.

## Reload downtime experiment (2026-08-15)

Scope: process-level `bf_switchd` reload of the already compiled binary. No P4 compilation, host reboot, or kernel-driver reload was included.

Readiness gate: launch timestamp to switchd log `initialized 1 devices`; status port 7777 also had to accept a TCP connection.

| mode | trial | ready | elapsed |
|---|---:|---:|---:|
| cold | original log-derived baseline | yes | 12.343 s (config-processing to ready; not launch-to-ready) |
| cold | comparable launch-to-ready | yes | 17.243 s |
| fastreconfig | 1 | yes | 10.209 s |
| fastreconfig | 2 | yes | 10.011 s |

Fast-reconfiguration mean: **10.110 s**. Against the comparable cold baseline of **17.243 s**, this saves **7.133 s (41.4%)**.

Validation evidence: both fast-reconfiguration trials reported one initialized ASIC device and status port 7777 open. A stronger BFRT namespace query could not be captured because this SDE package's non-interactive `run_bfshell.sh -b` path did not execute/return the batch result under the LoomAI SSH wrapper; that remains an open validation item. Therefore fast reconfiguration is validated for device/control-service readiness, but table-state preservation and dataplane continuity are not yet proven.

Terminology: the cold baseline is a **cold switchd/P4 reload**, not a host reboot. A host reboot is unnecessary for binary reload and was not performed.
