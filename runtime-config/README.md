# Approach 2: Runtime per-pipe configuration

## Overview

- Proposed by collaborator **EKf**: start `bf_switchd` with an empty P4 configuration, then bind separately compiled tenant programs to pipes using BfRt `SetForwardingPipelineConfig` and `pipe_scope`.
- Unlike [`consolidator/`](../consolidator/), which merges tenant sources into one P4 program, each tenant compiles independently; pipe scope is selected at load time.
- A BfRt client binds to one program and sees only that program’s tables, without `vsh` namespace filtering.
- Separate compilation and per-pipe placement **do not imply tenant-local upgrades**: configuration pushes initialize the entire device.

## Status at a glance

- **Verified on Tofino-1 / SDE 9.13.3:** empty-config startup and runtime loading of `alpha:0` and `beta:1` work.
- **Initial hypothesis reversed:** per-pipe loading works, but every warm-init push is device-wide. `FAST_RECONFIG` wipes entries on unchanged tenant pipes.
- **Split-pipe hitless fails**, including an identical-program reload with replay.
- **The single-program, whole-device layout used by consolidation supports hitless replay**, including tested upgrades with stable table handles. A full merged multi-tenant hitless upgrade remains untested.
- **Consolidated tenant handle spaces are independent:** each tenant pipeline has its own `context.json`; changing only one tenant left the other tenant’s handles unchanged. A tenant’s own edit can still renumber its tables.
- Dataplane downtime for the unchanged tenant: a FAST push costs **3.67 s** with on-switch pktgen and **10.57 s** with real VM traffic, because ports must be brought back up. A HITLESS swap to a changed program leaves forwarding dead until a FAST reload. A HITLESS same-program restart lost **0/120,000** packets. See the downtime table in [RESULTS.md](RESULTS.md) §9.
- **Best measured:** `tenantctl.py`, a three-phase FAST push that re-adds all tenants' ports and entries between BEGIN and END, costs the other tenants **11–16 ms** in 7 of 8 runs (83 ms once), independent of entry count up to 60k.

- **Real traffic through FABRIC VMs (§9):** a FAST push changing only pipe 0 cost the pipe-1 tenant a **10.6 s** outage (the push also deletes all port configuration). A hitless upgrade that **changes** the program leaves the dataplane not forwarding until a FAST reload. A hitless **same-program** restart lost **0 of 120,000** packets. **Neither approach gives a hitless program change on SDE 9.13.3.**

See [RESULTS.md](RESULTS.md) for measurements, experiments, and limitations.

## Requirements

- Tested platform: FABRIC beta, Accton Wedge100BF-32X, Tofino-1 with two logical pipes (`0,1`, mapped to physical pipes `0,2`).
- SDE **9.13.3** via nix, Python 3 with the SDE BfRt gRPC bindings, and privileges to load `bf_kdrv` and start `bf_switchd`.
- Scripts and P4 sources staged at `~/p4-virt/{scripts,p4}` on the switch; runtime files use `~/p4-virt/run`.
- Standalone TNA programs with one profile named `pipe`. `p4_build.sh <prog>.p4` produces:
  ```text
  ~/.bf-sde/9.13.3/share/tofinopd/<prog>/
  ├── bf-rt.json
  └── pipe/{context.json,tofino.bin}
  ```
- **Ingress-only tenant logic.** Egress is shared across tenants; the supplied programs have empty egress pipelines and zero compiled egress tables.

## Quick start

Run on the switch. These examples use the verified `~/p4-virt` staging paths.

1. Enable nix tools and compile the example programs:

   ```sh
   export PATH=/nix/var/nix/profiles/default/bin:$PATH
   sde-env-9.13.3 --command "bash ~/p4-virt/scripts/build.sh alpha beta beta_v2" </dev/null
   ```

2. Start `bf_switchd` without a P4 program:

   ```sh
   sde-env-9.13.3 --command "bash ~/p4-virt/scripts/start_empty.sh" </dev/null
   ```

   The script loads `bf_kdrv`, writes `"p4_programs": []`, and launches `run_switchd.sh` with `--skip-p4 -- --background`. BfRt listens on port `50052`; status is on `7777`.

3. Load tenant A, insert a test entry, and inspect it:

   ```sh
   sde-env-9.13.3 --command "cd ~/p4-virt/scripts && python3 fpc.py clear-state && python3 fpc.py load alpha:0 && python3 fpc.py add alpha && python3 fpc.py dump alpha" </dev/null
   ```

4. Add tenant B by pushing the **complete desired program list**:

   ```sh
   sde-env-9.13.3 --command "cd ~/p4-virt/scripts && python3 fpc.py load alpha:0 beta:1 && python3 fpc.py dump alpha && python3 fpc.py tables beta" </dev/null
   ```

   This succeeds, but A’s entry count changes from `1` to `0`.

5. Exercise the successful single-program hitless upgrade control:

   ```sh
   sde-env-9.13.3 --command "cd ~/p4-virt/scripts && python3 fpc.py clear-state && python3 fpc.py load beta:0,1 && python3 fpc.py add beta && python3 fpc.py swap beta_v2:0,1 --mode hitless --replay yes && python3 fpc.py dump beta_v2" </dev/null
   ```

   This replaces the split-pipe layout; it is **not** a tenant-local upgrade.

## Driver reference

Run from `~/p4-virt/scripts` inside the SDE environment.

### `fpc.py`

| Subcommand | Description |
|---|---|
| `load <prog:pipes>...` | Push the complete layout; defaults to `--mode fast --action begin_end`, with `hitless` and `verify` options. |
| `add <prog>` | Insert the predefined test entry for `alpha`, `beta`, or `beta_v2` and record it in `run/state.json`. |
| `dump <prog>` | Report the test table’s entry count. |
| `tables <prog>` | List P4 tables visible to a client bound to that program. |
| `cnt [prog]` | Synchronize and read the test entry’s hardware counters; defaults to `alpha`. |
| `swap <prog:pipes>...` | Perform BEGIN, optional per-program replay, and END; defaults to `--mode hitless --replay yes --end end --target all`. |
| `end [hitless\|fast]` | Finish an open warm initialization without configuration. |
| `clear-state` | Clear the persistent replay log, not hardware entries. |

Pipe lists use commas, for example `alpha:0,1`. Replay uses each program’s own bound client; saved `beta` entries can replay into `beta_v2`.

### `tenantctl.py` (recommended)

Manifest-driven loader: one JSON per tenant in `~/p4-virt/run/tenants/` (`name`, `program`, `pipes`, `ports`, `entries` or `entries_file`). Every change re-pushes all tenants in one three-phase FAST transaction, re-adding every tenant's ports and entries between BEGIN and END. The other tenants lose 11–16 ms (typical, up to 60k entries); see RESULTS §10.

| Subcommand | Description |
|---|---|
| `show` / `validate` | Summarize or validate manifests (pipe overlap, port-to-pipe, artifacts) |
| `apply [--batch N]` | Push all tenants |
| `set <file.json>` | Add or replace one tenant, then push all |
| `remove <name>` | Remove one tenant, then push the rest |
| `gen-entries <out> ...` | Generate N exact-match entries for testing |

Multicast (PRE) state is also wiped by FAST. Add a `multicast` field (`nodes`: `node_id`, `rid`, `dev_ports`; `groups`: `mgid`, `nodes`) and the loader re-adds it inside the window. Node IDs and MGIDs must be unique across tenants, and a tenant may replicate only to its own pipes. Mirror sessions and TM settings are wiped too. Add a `mirror` list (`sid`, `direction`, `egress_port`, `max_pkt_len`) and/or a `tm` list (`table` (any `tf1.tm.*`), `key`, `data`, optional `action` and `pipe`), and the loader re-adds them. Order: ports → TM → multicast → mirror → entries. Example:

```json
{"name": "refl", "program": "reflector", "pipes": [1],
 "ports": [{"dev_port": 128}, {"dev_port": 136}],
 "multicast": {"nodes": [{"node_id": 1, "rid": 1, "dev_ports": [128, 136]}], "groups": [{"mgid": 10, "nodes": [1]}]},
 "tm": [{"table": "tf1.tm.port.sched_shaping", "key": {"dev_port": 136},
         "data": {"unit": "BPS", "provisioning": "UPPER", "max_rate": 10000000, "max_burst_size": 16384}},
        {"table": "tf1.tm.port.sched_cfg", "key": {"dev_port": 136}, "data": {"max_rate_enable": true}}],
 "mirror": [{"sid": 5, "direction": "BOTH", "egress_port": 136, "max_pkt_len": 128}]}
```

### `dp.py`

- `python3 dp.py d0` — no-change control: pipe-0 pktgen at 100 kpps.
- `python3 dp.py d1` — split-pipe FAST push of `beta_v2`; tenant A restores its entry and pktgen afterward.
- `V2=alpha_v2b python3 dp.py d2` — single-program hitless upgrade with replay; `V2=alpha_v2` tests the handle-renumbering failure.

Samples are written to `~/p4-virt/run/dp_<exp>_<unix>.csv`. After hitless testing, recover pktgen with:

```sh
python3 fpc.py load alpha:0,1
```

## Pitfalls

- Include **all desired programs** in each configuration push; separate pipes do not isolate warm initialization or state loss.
- Split-pipe hitless HA read-back accesses tables outside their program scope and aborts; one-shot hitless loading does not perform replay.
- `WARM_INIT_END` must contain **no configuration**.
- Only one BfRt client may bind to a program; monitoring and replay must share one controller per program.
- Tables are program-symmetric: pipe-specific replay targets return `INVALID_ARGUMENT`.
- Hitless replay depends on stable existing table handles; edits can renumber a tenant’s own tables.
- `pipe_scope` binds both ingress and egress. Reloading pipe 1 also reloads its empty egress, which may carry another tenant’s traffic.
- `tf1.pktgen.port_cfg` is modify-only and requires an all-pipes target. Here TF1 pktgen prepends a six-byte header; EtherType is at buffer bytes `6–7`.
- Pktgen does not survive hitless warm initialization correctly; FAST reload restores it. Do not equate successful replay with proven packet continuity.
- The switch process is wrapped; match it with `pgrep -f "bf_switchd .*--conf-file"`.

## Layout

```text
runtime-config/
├── README.md
├── RESULTS.md
├── scripts/
│   ├── start_empty.sh   # Empty-config switchd startup
│   ├── build.sh         # Standalone program builds
│   ├── fpc.py           # Configuration, entries, and replay
│   ├── dp.py            # Dataplane continuity experiments
│   ├── handles.py       # Handle inspection
│   ├── ports.py         # Bring up front-panel ports ($PORT), skip ports already up
│   ├── portstat.py      # Per-port RX/TX counters
│   ├── portscan.py      # Add all connectors, list those with link
│   ├── ctl.py           # pktgen off, l2 port, IPv4 routes
│   ├── vmloop.py        # VM-side sequenced sender + receiver (loss/gap/RTT)
│   └── loopexp.sh       # Loop run with a switch-side change fired mid-run
├── p4/
│   ├── alpha.p4
│   ├── alpha_v2.p4
│   ├── alpha_v2b.p4
│   ├── beta.p4
│   ├── beta_v2.p4
│   ├── reflector.p4     # Link/continuity test: swap MACs, hairpin
│   └── reflector_v2.p4
└── cons/                # Consolidated handle-test manifests
```
