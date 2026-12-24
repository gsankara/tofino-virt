# Results: Per-tenant virtualization on Tofino-1

## 1. Question

Can a two-pipe Tofino-1 switch support one tenant per pipe while allowing independent program upgrades and preserving tenant state?

We compared:

1. **Approach 1 — consolidation (`tofino-virt`):** merge tenant programs into one whole-device P4 program with per-pipe `Pipeline()` instances; use `vsh` to filter tenant namespaces.
2. **Approach 2 — runtime per-pipe programs:** start `bf_switchd` with an empty configuration, then bind separately compiled programs to pipes through BfRt configuration pushes.

**Initial hypothesis:** approach 2 is hot-upgradable; approach 1 is not.

**Finding on SDE 9.13.3: the hypothesis is reversed for hitless HA with state replay.** Approach 2 supports runtime per-pipe loading, but configuration pushes perform device-wide warm initialization, and hitless HA fails for split-pipe, multi-program layouts. The single-program, whole-device layout used by approach 1 supports hitless HA with replay, including the program upgrade tested in H3.

Packet continuity was **not measured**. “Hitless” results below refer to control-plane HA and state replay, not demonstrated absence of packet loss.

## 2. Setup

- **Site:** FABRIC beta, slice `p4-virt`, node `renc-p4` at RENC; 2026-12-23.
- **Hardware:** Accton Wedge100BF-32X, Tofino-1, PCI `0x0010`; logical pipes `0,1` map to physical pipes `0,2`.
- **Software:** Debian 12; SDE 9.13.3 via nix, RARE/APS NOS image.
- **Programs:** standalone TNA, separately compiled with `p4_build.sh`, approximately 11 s each; one profile named `pipe`.
  - `alpha`: L2 forwarding on `ether_type`, with a direct counter.
  - `beta`: IPv4 exact forwarding.
  - `beta_v2`: `beta` plus ternary table `v2_mark`, simulating a tenant upgrade.
- **Ingress-only tenants:** egress is shared across tenants (a packet leaving on another pipe's port runs that pipe's egress), so tenant programs carry logic only in ingress. All three programs have an empty egress parser/control/deparser; the compiled `bf-rt.json` and `context.json` contain **zero egress tables** for each. Egress is a transparent pass-through.
- **Driver:** Python `scripts/fpc.py`, using BfRt gRPC `SetForwardingPipelineConfig`. `pipe_scope` is selected at load time, not compile time.

Historical approach-1 timing measurements came from STAR on the same switch SKU, 2026-08-15; they are not same-run comparisons.

## 3. Results

| Experiment | What | Outcome | Time |
|---|---|---|---|
| E1 | Start `bf_switchd` with `"p4_programs": []` and `--skip-p4` | **PASS:** device initialized; BfRt gRPC available on `:50052` | ~10 s launch-to-gRPC |
| E2 | Runtime load of `alpha` on pipe `[0]`; `VERIFY_AND_WARM_INIT_BEGIN_AND_END`, `FAST_RECONFIG` | **PASS:** program loaded | 3.47 s |
| Isolation check | Bind separate BfRt clients to `alpha` and `beta` | Each client sees only its bound program’s tables; no `vsh`-style filter needed | Not measured |
| E3 | Add `beta` on pipe `[1]`; request lists **all** programs: `alpha:0`, `beta:1`; `FAST_RECONFIG` | Push succeeds, but `alpha` entry count on untouched pipe 0 changes **1 → 0**; warm init is device-wide | 3.50 s |
| E4 | Same layout change with one-shot `HITLESS` BEGIN_AND_END | Entries wiped; no replay occurred | Not measured |
| E5 | Split-pipe layout; three-phase `HITLESS`: BEGIN, per-program replay, END | **FAIL:** every replay rejected; HA read-back aborts and recovers nothing | BEGIN 3.4 s; END 0.39 s |
| H1 | Split-pipe control: `alpha:0`, `beta:1` → identical programs; `HITLESS` with replay | **FAIL:** same failure and entry loss, without a program change | Not measured |
| H2 | Single-program control: `alpha:[0,1]` → identical program; `HITLESS` with replay | **PASS:** entry preserved; 0 HA errors | 3.72 s total |
| H3 | Single-program upgrade: `beta:[0,1]` → `beta_v2:[0,1]`; `HITLESS` with replay | **PASS:** entry carried forward; new `v2_mark` table live | 3.85 s total; BEGIN 3.36 s, replay 0.08 s, END 0.40 s |
| Historical approach 1 | Consolidated compilation and `switchd` startup/restart at STAR | Recorded timing baseline, not a hitless-HA comparison | Compile ~13 s; cold launch-to-ready 17.2 s; fastreconfig restart 10.1 s |

### Split-pipe HA failure

Logs show HA hardware read-back attempting to find `alpha`’s table on pipe 1, where `alpha` is not scoped:

- `tbl instance not found`
- `phy_tbl_read` errors
- `pipe_mgr_hitless_ha_complete_hw_read` abort

Replay then fails with:

> Match entry ... did not match any entries existing before hitless HA. Currently not supported

An assertion also occurs. Using a pipe-specific replay target instead returns `INVALID_ARGUMENT`, because the tables are program-symmetric.

`WARM_INIT_END` must contain **no configuration**; otherwise it returns:

> Commit msg cannot contain any config

## 4. What this means

| Dimension | Approach 1: consolidated program | Approach 2: separate per-pipe programs |
|---|---|---|
| Per-tenant isolation | Per-pipe pipelines; `vsh` filters namespaces | Native BfRt program visibility: a client binds to exactly one program |
| Independent program change | A tenant change recompiles the merged program and touches every tenant’s pipe | Programs compile separately and can be bound at runtime, but applying a change is device-wide |
| State carry-forward | Single-program, whole-device layout supports replay, including H3’s upgrade | Split-pipe HA replay fails; FAST_RECONFIG wipes existing entries, including on an unchanged tenant pipe |
| Effect on other tenants during change | All tenant pipes are touched; packet impact remains open | Unchanged tenant state is wiped; packet impact remains open |
| Upgrade time | H3 single-program upgrade: 3.85 s; full consolidated tenant-upgrade workflow not measured | Runtime load/add: 3.47–3.50 s, but these are not state-preserving upgrades |
| Compile model | Merge tenant sources into one P4 program; historical compile ~13 s | Separate compilation, ~11 s per tested program; scope chosen at load |
| Hitless HA support | Verified for single-program whole-device controls and upgrade; full merged multi-tenant program not tested here | Fails for the tested multi-program split-pipe layout, even with no program change |

**Runtime loading is not tenant-local upgrading.** On this SDE, approach 2’s pushes initialize the device as a whole. H1 establishes that the HA failure is tied to the split-pipe layout, not merely to changing a program.

H2 and H3 establish that the single-program layout used by approach 1 can preserve entries through replay, including across a program upgrade. They do not establish packet continuity or validate a full consolidated multi-tenant upgrade.

### Realistic options

An “approach 2 for isolation/bring-up, approach 1-style single program for upgrades” hybrid is **not available** as a tenant-local upgrade mechanism.

The practical choices are:

- **Keep separate per-pipe programs:** retain native program visibility and separate compilation, but coordinate device-wide changes and explicitly restore all tenants’ state. Restoration completeness and traffic impact remain open.
- **Use one consolidated program:** accept merged recompilation and updates touching all pipes; use the single-program HA/replay path validated by H2/H3. Validate the actual merged tenant program next.
- **Evaluate a newer SDE:** determine whether split-scope HA read-back is fixed before relying on it.

## 5. Open items / next experiments

1. **Dataplane continuity** (partly done, see §7): use Tofino pktgen on pipe 0 and sample `alpha`’s direct counter during a pipe-1 change. No traffic source was available for these tests; an earlier STAR attempt was blocked by physical ports being down.
2. **Device-global resources:** ports and PRE/multicast are wiped by FAST and must be re-added inside the window (sections 9–10). Mirror and TM are still untested.
3. **Newer SDE:** repeat split-pipe controls and upgrades on versions later than 9.13.3.
4. **Actual consolidated upgrade:** repeat H3-style replay with the merged multi-tenant program, verifying every tenant’s state and packet continuity.

5. **Shared egress during a swap:** TNA still requires an egress pipeline per program, and `pipe_scope` binds a pipe's ingress *and* egress to one program. Swapping the program on pipe 1 therefore also reloads pipe 1's (empty) egress, which carries tenant A's traffic leaving on pipe-1 ports. Measure cross-pipe packet continuity (A ingress on pipe 0, egress on a pipe-1 port) during a pipe-1 swap.

## 6. How to reproduce

From the LoomAI container (`./sw` runs a command on `renc-p4` inside `sde-env-9.13.3`; `./sw --push` first syncs `scripts/` and `p4/`):

```sh
./sw --push 'bash ~/p4-virt/scripts/build.sh alpha beta beta_v2'   # ~11 s each
./sw 'bash ~/p4-virt/scripts/start_empty.sh'                        # E1: switchd, no P4
cd ~/p4-virt/scripts   # (on the switch, via ./sw)
python3 fpc.py load alpha:0                       # E2
python3 fpc.py add alpha; python3 fpc.py dump alpha
python3 fpc.py load alpha:0 beta:1                # E3 (alpha entry -> 0)
python3 fpc.py clear-state                        # replay log: ~/p4-virt/run/state.json
python3 fpc.py swap alpha:0 beta:1 --mode hitless --replay yes       # H1 (fails)
python3 fpc.py swap alpha:0,1 --mode hitless --replay yes            # H2 (works)
python3 fpc.py swap beta_v2:0,1 --mode hitless --replay yes          # H3 (works)
python3 fpc.py end hitless                        # finish a warm init left open
python3 fpc.py tables beta_v2                     # what a client bound to beta_v2 sees
```

`add` records each inserted entry in `state.json`; `swap` replays those entries through each
program's own bound client (an entry saved for `beta` is replayed into `beta_v2`).
`--target pipe` replays to the program's own pipe instead of all pipes (returns INVALID_ARGUMENT).

Dataplane continuity (§7), on the switch in `~/p4-virt/scripts`:

```sh
python3 dp.py d0                 # control: pktgen 100 kpps on pipe 0, no change
python3 dp.py d1                 # approach 2: FAST push of beta_v2 to pipe 1, tenant A restores
V2=alpha_v2b python3 dp.py d2    # approach 1 layout: hitless alpha -> alpha_v2b with replay
V2=alpha_v2  python3 dp.py d2    # same, but alpha_v2 renumbers l2_fwd -> replay rejected
```
Samples land in `~/p4-virt/run/dp_<exp>_<unix>.csv`. After any hitless run, `python3 fpc.py load alpha:0,1` (FAST) restores pktgen.

## 7. Dataplane continuity

On renc-p4 Tofino-1 (SDE 9.13.3), pktgen app 0 on pipe 0 fed tenant A through port 68 at 100 kpps (64 B, 10 µs timer). A direct counter on A’s `l2_fwd` entry (`ether_type 0x0800`) was sampled from hardware every 20 ms over BfRt using `scripts/dp.py`. Gaps are intervals without counter growth or with failed reads. TF1 pktgen prepends a 6-byte header (74 B/pkt observed); EtherType is read at buffer bytes 6–7.

| Run | Layout/change | Control-plane time | Tenant-A traffic gap or forwarding observed | State after |
|---|---|---|---|---|
| d0 | No-change control | — | Steady 100.0 kpps; 0 gaps in 13 s (645 samples) | Repeated after hitless runs with the same result following a fast reload |
| d1 | Approach 2: `alpha` on pipe 0, `beta` on pipe 1; push `beta_v2` with `FAST_RECONFIG`; A restores its entry and pktgen immediately afterward | 3.40 s push | 3.67 s gap, from 0.03–3.70 s after change start; ~367k packets lost at 100 kpps | A’s entry wiped and counter reset by another tenant’s change; A restored its own state |
| d2 / `alpha_v2` | Approach 1: `alpha` on pipes 0,1; HITLESS upgrade with replay; add `v2_src` | 3.84 s swap | Not established | `l2_fwd` handle changed from `0x1000002` to `0x1000003`; replay rejected; state lost |
| d2 / `alpha_v2b` | Same added table, applied before `l2_fwd`; HITLESS upgrade with replay | 3.83 s swap: BEGIN 3.40 s, replay 0.06 s, END 0.40 s | Counter delta shows ~88k packets forwarded (~0.88 s at 100 kpps) during the swap before pktgen stopped; post-swap forwarding unverified | `l2_fwd` retained `0x1000002`; replay succeeded (1/1); counter preserved, 299022 → 387065; pktgen stopped |

### Findings

- **Handle-renumbering fragility:** adding a table can renumber existing handles and invalidate hitless replay. `alpha_v2` failed with “did not match any entries existing before hitless HA”; `alpha_v2b` preserved the handle and replayed successfully. Earlier `beta_v2` retained `ipv4_fwd`’s handle (`0x1000002`), explaining H3’s success. A consolidated rebuild for one tenant can renumber other tenants’ tables.
- **Pktgen does not survive hitless:** after warm init, app 0 remained enabled in software but its packet counter froze. Toggling enable did nothing; a fresh app 1 emitted one packet then stopped. `FAST_RECONFIG` restored pktgen. Hitless HA therefore did not correctly restore device-level fixed-function state; post-swap forwarding remains unverified.
- **One client per program:** BfRt permits only one client bound to a program. A bound monitoring client blocked the tenant’s replay client. Per-tenant monitoring and replay must go through one controller per program.
- **Meaning of d1:** the unchanged tenant suffered the whole push plus its own restore: a multi-second outage and state loss despite the other tenant occupying a separate pipe. This is not tenant-isolated reconfiguration.

### Still open

- Verify forwarding throughout and after hitless upgrades using an external traffic source: VMs and working front-panel ports.
- Establish handle stability for existing tables across consolidated tenant rebuilds.
- Resolve or work around hitless restoration of pktgen fixed-function state.

### Revised bottom line

- Approach 2 `FAST_RECONFIG` does not isolate tenants: another tenant’s push caused a 3.67 s outage and wiped A’s entry.
- Approach 1 hitless replay can preserve state, but only when recompilation retains every existing table handle.
- Forwarding was observed during the successful hitless swap; continuous and post-swap forwarding are not established.
- Hitless did not restore pktgen correctly; a fast reload recovered the traffic source.
- Per-program tooling must share one BfRt controller, and continuity testing still requires external traffic.

## 8. Table-handle stability in the consolidated program (approach 1)

Hitless replay carries state only for tables whose compiler handle is unchanged (§7). To see whether one tenant's
change renumbers *another* tenant's tables, `consolidator/consolidate.py` built three 2-tenant programs
(alpha → pipe 0, beta → pipe 1), each compiled with `p4_build.sh` (~8.5 s), and `scripts/handles.py` compared handles:

| Build | Change vs `cons_v1` | Other tenant's handles | Changed tenant |
|---|---|---|---|
| `cons_v2` | beta → beta_v2 | alpha: all unchanged | beta: existing kept, `v2_mark` added |
| `cons_v3` | alpha → alpha_v2b | beta: all unchanged | alpha: existing kept, new tables added |

Each tenant pipeline has its own `context.json` and handle space, so **one tenant's rebuild does not renumber
another tenant's tables**. The remaining risk is a tenant's own edit renumbering its own tables (`alpha_v2`, §7).

## 9. Real traffic through FABRIC VMs

Verified 2026-12-23 on FABRIC beta, slice `p4-virt`, using `renc-p4` (RENC, Wedge100BF-32X), `vm-lbnl` (LBNL), and `vm-uky` (UKY); no RENC VMs. Each VM uses a NIC_Basic (`enp7s0`) on its own L2STS: `net-lbnl` → `p1`, `net-uky` → `p2`. Tenant A is a reflector P4 program on pipe 1 that swaps MACs and returns traffic through the ingress port. On UKY, `vmloop.py` sends sequence-numbered AF_PACKET traffic at 3,000 pps for 40 s; the switch change starts at approximately 6 s.

### Port mapping and link checks

Mapping verified with `$PORT_HDL_INFO` and traffic:

| Connector | Dev port | Pipe | Link | FABlib name |
|---|---:|---:|---|---|
| 1 | 128 | 1 | Up, 100G, FEC NONE | `p1` (`net-lbnl`), inferred: LBNL circuit carries no frames |
| 2 | 136 | 1 | Up, 100G, FEC NONE | `p2` (`net-uky`); UKY frames verified |
| 9 | 60 | 0 | Up, 100G, FEC NONE | Not addressable; FABlib lists only `p1`–`p8` |

- Only connectors 1, 2, and 9 have link. RS FEC does not come up.
- UKY works bidirectionally: reflector test returned 100/100 frames.
- LBNL is dead bidirectionally: VM NIC `rx_packets` remains 0 since boot; VM frames reach no switch port, and switch transmissions toward connector 1 are counted but never arrive.
- Both L2STS slivers report `Active`, without errors.
- Baseline: zero loss at 1,000 and 3,000 pps; RTT 21.3 ms. Loss at 10,000 pps was caused by the Python receiver, not the path.

### Results

| Run | Layout | Change | Control-plane time | Tenant-A packets lost / gap | Outcome |
|---|---|---|---|---|---|
| L1 | Approach 2: alpha on pipe 0, reflector on pipe 1 | FAST push; restore tried RS FEC first | 3.47 s | 22,064 / ≥7.35 s (to end of 25 s window) | Restore slowed by RS FEC attempts; not recovered in-window |
| L1b | Approach 2: alpha on pipe 0, reflector on pipe 1 | FAST push changing only pipe 0 | 3.57 s | 31,695 / 10.57 s | Push deleted all port configuration device-wide; serial port bring-up took ~5 s per port |
| L2 | Approach 1: one reflector program on both pipes | HITLESS → `reflector_v2` (adds one table); ports re-added after END | 3.70 s; swap OK | 66,973 (55.8% of run) / gap through run end | Port RX counted, TX 0; FAST reload restored forwarding (9,000/9,000) |
| L2b | Approach 1: one reflector program on both pipes | HITLESS → `reflector_v2`; ports replayed inside HA window (`PORT_REPLAY`) | 3.89 s; swap OK | 54.8% of run lost / gap through run end | Ports up, but forwarding never resumed |
| L2c | Approach 1: one reflector program on both pipes | HITLESS, same program (`reflector` → `reflector`); ports replayed inside HA window | 3.77 s | 0/120,000 / no gap | Hitless same-program restart |

### Packet-loss downtime for the unchanged tenant

The table measures downtime for tenant A, the tenant whose program was not changed. Each run had exactly one gap, and no packets were lost outside it.

- **VM runs** measure the reflected UKY traffic, at 3,000 pps (resolution about 0.33 ms), over 25 s for L1 and 40 s for the other runs.
- **pktgen runs** come from section 7: on-switch pktgen at 100 kpps, measured with tenant A's direct counter.
- A "≥" value means the gap was still open when the run ended.

| Run | Source | Change | Downtime | Packets lost | Recovered? |
|---|---|---|---|---|---|
| d1 | pktgen, pipe 0 | Approach 2: FAST push of another program on pipe 1 | **3.67 s** | ~367,000 | Yes. No front-panel ports were involved, so this is the program reload alone. |
| L1 | VM (UKY), pipe 1 | Approach 2: FAST push on pipe 0; ports restored trying RS FEC first | **≥ 7.4 s** | 22,064 | Not within the window |
| L1b | VM (UKY), pipe 1 | Approach 2: FAST push on pipe 0; ports restored with FEC NONE | **10.57 s** | 31,695 | Yes. 3.57 s reload, then about 5 s per port to bring ports back up. |
| d2 | pktgen, pipes 0,1 | Approach 1 layout: HITLESS `alpha` → `alpha_v2b` with replay | About 0.88 s of traffic forwarded during the swap, then pktgen stopped | n/a | Only after a FAST reload |
| L2 | VM (UKY), pipes 0,1 | Approach 1 layout: HITLESS `reflector` → `reflector_v2`; ports re-added after END | **≥ 22.3 s** | 66,973 | **No.** Ports counted RX but sent nothing (TX 0) until a FAST reload. |
| L2b | VM (UKY), pipes 0,1 | Same as L2, with ports replayed inside the HA window | **≥ 21.9 s** | 65,784 | **No** |
| L2c | VM (UKY), pipes 0,1 | HITLESS restart of the same program (`reflector` → `reflector`), with port replay | **0 s** | 0 / 120,000 | Never interrupted |
| L4 | VM (UKY), pipe 1 | Approach 2: FAST push of another program on pipe 0 (BEGIN_AND_END), then all 3 ports added in one batch with no per-port wait | **5.72 s** | 17,160 | Yes |
| **L3** | VM (UKY), pipe 1 | Approach 2: three-phase FAST push (`alpha:0`): BEGIN, **all tenants' ports re-added inside the window**, END | **0.097 s** | 291 | Yes |
| **L3b** | VM (UKY), pipe 1 | Same as L3 with a different pipe-0 program (`beta:0`) | **0.064 s** | 193 | Yes |
| **L3c** | VM (UKY), pipe 1 | Repeat of L3 (`alpha:0`) | **0.085 s** | 254 | Yes |

**Latency.** RTT through the switch was 21.34–21.35 ms at p50 and 21.355–21.367 ms at p99 in every run, including the runs with outages. A program change drops packets; it does not delay the packets that get through. Per-hop delay inside the switch was below the resolution of this measurement.

**What the downtime means.** Port configuration is lost when a FAST push takes the one-shot BEGIN_AND_END path, so the ports have to be added again afterwards. Added one at a time, that took 10.6 s; added in one batch, 5.7 s. **When the full port set (and every tenant's table entries) is re-added between BEGIN and END, the other tenants lose only 64–97 ms** (L3, L3b, L3c). A HITLESS swap to a *changed* program reports success but leaves forwarding dead until a FAST reload. The only run with no loss was a same-program hitless restart.

### Loading a tenant program together with its port configuration

When ports are re-added inside the FAST warm-init window instead of after it, the outage for the unchanged tenant drops from 10.57 s to under 0.1 s. Options checked on SDE 9.13.3:

| Option | Result |
|---|---|
| Serial port add after a one-shot FAST push (`ports.py`) | 10.57 s (L1b) |
| All ports added in one batch after the push (`ports_after.py`) | 5.72 s (L4) |
| **Ports re-added inside the window: BEGIN → `$PORT` adds → END** (`PORT_REPLAY=... fpc.py swap ... --mode fast`) | **64–97 ms over 3 runs** (L3, L3b, L3c) |
| `DEV_WARM_INIT_FAST_RECFG_QUICK` (fast reconfig without serdes reset) | Present in `libdriver.so`, but the BfRt gRPC `dev_init_mode` offers only `FAST_RECONFIG` and `HITLESS`. Not exposed and not tested; the in-window replay already reaches about 0.1 s. |

- Table entries survive the same way. An unchanged tenant's `alpha` entry was re-added inside a FAST window while pipe 1 changed `beta` → `beta_v2`, and its count stayed 1 → 1.
- During BEGIN (about 3 s) the old configuration keeps forwarding. The outage falls inside END, which applies the new configuration (about 0.5 s).

**Recipe.** Store each tenant as {program, pipes, ports, entries}. For every change, push the complete program list with `VERIFY_AND_WARM_INIT_BEGIN` + `FAST_RECONFIG`. Re-add **all** tenants' ports and entries through their bound clients, then send `WARM_INIT_END` with no config. Each port must lie on its tenant's pipe (`pipe = dev_port >> 7`).

### Revised conclusion

These conclusions supersede earlier conclusions where they conflict:

- **No program change is lossless on SDE 9.13.3.** Lossless HITLESS operation happens only for a same-program restart.
- **Approach 2 with three-phase FAST and in-window replay of ports and entries changes one tenant's program at a cost of 64–97 ms to the other tenants** (about 200–300 packets at 3 kpps). This is the best result measured.
- Without in-window replay, a FAST push costs about 10.6 s (ports added serially) or 5.7 s (ports added in one batch).
- Approach 1's advantage reduces to **state carry-over in the control plane plus independent tenant handles**; a successful HA swap does not ensure forwarding resumes, consistent with the pktgen observation in section 7.
- Hitless program changes would require a **newer SDE or vendor fix**.

### Still open

See section 10.

## 10. Tenant loader, entry-count sweep, and three UKY VMs

Verified 2026-12-24 on FABRIC beta, slice `p4-virt`.

### Slice: three UKY VMs

The LBNL circuit was rebuilt twice in separate modifies (delete, then add). Both times it reached `Active` but still carried no frames: VM transmissions never reached connector 1. vm-lbnl and its circuit were then removed. The slice now has three UKY VMs:

| VM | Host | Network | Switch port | Check |
|---|---|---|---|---|
| vm-uky | uky-w3 | `net-uky` (L2STS) | `p2` = connector 2, dev 136, pipe 1 | Reflected traffic, all runs |
| vm-uky2 | uky-w1 | `net-uky2` (L2STS, 3 interfaces) | `p1` = connector 1, dev 128, pipe 1 | 2,000/2,000 reflected |
| vm-uky3 | uky-w2 | `net-uky2` | `p1` = connector 1, dev 128, pipe 1 | 2,000/2,000 reflected |

- An L2STS cannot carry two NIC_Basic interfaces from VMs on the same host, so vm-uky2 and vm-uky3 are pinned to different hosts.
- Connector 9 (pipe 0) is still not addressable through FABlib, so every VM port is on pipe 1.

### `tenantctl.py`: manifest-driven loader

Each tenant is one manifest in `~/p4-virt/run/tenants/`: `{name, program, pipes, ports, entries | entries_file}`. Every `apply`, `set`, or `remove` runs one three-phase FAST transaction:

1. `VERIFY_AND_WARM_INIT_BEGIN` with **every** tenant's program;
2. for each tenant, bind its own client and re-add its `$PORT` entries and table entries (batched `entry_add`);
3. `WARM_INIT_END` with no configuration.

Validation runs before any push. It checks that pipes do not overlap, that each port lies on its tenant's pipe (`dev_port >> 7`), that no port appears twice, and that the compiled artifacts exist.

### Entry-count sweep

The pipe-0 tenant changed program from `kvbig` to `kvbig_v2` (65,536-entry exact table, plus one new table), carrying N entries. Downtime was measured for the pipe-1 reflector tenant with vm-uky traffic at 3 kpps.

| N entries re-added | Re-add phase (B) | Downtime for the other tenant | Packets lost |
|---:|---:|---:|---:|
| 0 | 0.23 s | 11 ms / 11 ms / 14 ms | 34 / 33 / 43 |
| 1,000 | 0.48 s | 14 ms | 42 |
| 10,000 | 1.34 s | 83 ms | 249 |
| 60,000 | 6.8–6.9 s | 11 ms / 16 ms / 11 ms | 33 / 49 / 34 |

- BEGIN took 3.1 s and END 0.44–0.53 s in every run. All 60,000 entries were re-added in every 60k run.
- **Downtime does not grow with entry count.** The old configuration keeps forwarding through BEGIN and the re-add phase, and the outage falls inside END. 7 of 8 runs lost 11–16 ms; one 10k run lost 83 ms.
- `tenantctl.py` runs (11–16 ms typical) beat the earlier `fpc.py swap` runs (64–97 ms, section 9). One difference: `tenantctl.py` re-adds each tenant's ports through that tenant's own client. The cause is not isolated.

### Shared resources

- A PRE multicast group (`$pre.node` + `$pre.mgid`) was **wiped** by a FAST apply (1 → 0), as ports are. Mirror sessions and TM settings are untested.

### Multicast re-add in `tenantctl.py`

Manifests take an optional `multicast` field: `{"nodes": [{node_id, rid, dev_ports, lag_ids}], "groups": [{mgid, nodes, xid_valid, xids}]}`. Inside the window the loader re-adds each tenant's ports, then its PRE nodes, then its groups (groups reference nodes), then its table entries.

PRE is device-global, so validation also checks that:
- node IDs and MGIDs are unique across tenants;
- every replicated `dev_port` lies on the tenant's own pipes;
- every group refers only to nodes of its own tenant.

| Check | Result |
|---|---|
| `refl` tenant with node 1 → dev ports 128,136 and MGID 10; `set` | OK; PRE count 0 → 1 node / 1 group |
| Second FAST `apply` | PRE still 1 / 1 |
| Conflicting manifest (`big` reusing node 1 and MGID 10, replicating to pipe-1 port 128) | Refused before any push; all three errors reported |
| Downtime for `refl` while `big` changes `kvbig` → `kvbig_v2`, multicast present, 0 entries | 11 ms (33 packets); PRE 1 / 1 afterwards |
| Same with 60,000 entries | 65 ms (194 packets); PRE 1 / 1 afterwards |

Replication through the restored groups was not exercised with traffic, because the reflector program does not set `mcast_grp`.

### Mirror and TM re-add in `tenantctl.py`

A FAST apply also wipes mirror sessions and resets TM settings. A mirror session (`$mirror.cfg` sid 5 → dev 136) went from present to absent. A port shaper (`tf1.tm.port.sched_shaping` dev 136 at 10 Gb/s, plus `tf1.tm.port.sched_cfg.max_rate_enable`) returned to the 100G default with shaping disabled.

Manifests now take two more optional fields:
- `mirror`: `[{sid, direction, egress_port, max_pkt_len, egress_port_queue}]`, added to `$mirror.cfg` with action `$normal`.
- `tm`: `[{table, key, data, action?, pipe?}]` for any `tf1.tm.*` table. These tables are modify-only, so the loader uses `entry_mod`. A `pipe` target is required for tables not keyed by `dev_port`, such as the `pg_id`-keyed queue tables.

Order inside the window: ports → TM → multicast → mirror → table entries.

Validation also checks that:
- mirror session IDs are unique across tenants;
- mirror egress ports, TM `dev_port` keys and TM `pipe` targets lie on the tenant's own pipes;
- no TM setting is claimed by two tenants.

| Check | Result |
|---|---|
| `set` with 2 TM mods, 1 multicast group, 1 mirror session | OK; all read back correctly |
| Second FAST `apply` | Mirror, shaper (10 Gb/s, enabled) and multicast all still present |
| Conflicting manifest (TM on another tenant's port, pipe-less queue table, reused mirror sid) | Refused before any push; all three errors reported |
| Other-tenant downtime during a program change, full state present, 0 entries | 31 ms (92 packets) |
| Same with 60,000 entries | 14 ms (43 packets); all state intact afterwards |

The restored mirror session and shaper were checked by read-back, not by traffic. TM settings for ports not listed in any manifest are not restored by design; they return to defaults on every apply.

### Still open

- Verify restored multicast, mirror and shaping with traffic (needs programs that set `mcast_grp` and mirror, and a rate test for the shaper). Ports, TM, multicast and mirror are all re-added by `tenantctl.py`.
- Attach a VM to connector 9 (pipe 0), to measure the downtime of the tenant being changed.
- Report the LBNL beta circuit fault (reservation `0173bbe9-b041-44b5-9be2-6d471924b0a8`).
- Repeat on a newer SDE (hitless with program change; `FAST_RECFG_QUICK`).
