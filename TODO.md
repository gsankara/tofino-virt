# TODO / open validation items

## 1. Validate on real ASIC bf_switchd (no portmap)  ← PRIORITY
All validation so far is on the **software model**, which uses
`portmap.json` (dev_port → veth) supplied via `run_tofino_model.sh -f portmap`.
The **ASIC `bf_switchd` has no portmap file** — ports are real front-panel
ports. This path must be validated on hardware:

- **Program load:** confirm the consolidated multi-`Pipeline()` program loads and
  runs on ASIC `bf_switchd` (no `-f portmap`; `run_switchd.sh -p consolidated`).
- **Port → pipe binding:** on Tofino each physical port is hard-wired to a fixed
  pipe. Configure real ports via `pm port-add <conn>/<chan> <speed> <fec>` +
  `pm port-enb` (ucli) or the bfrt `$PORT` table, and confirm each namespace's
  ports actually land in that namespace's pipe. The model's veth/portmap scheme
  does NOT apply.
- **Control plane:** `vsh` talks bfrt/gRPC — expected identical on ASIC, but
  confirm the per-namespace profile nodes + per-pipe entries behave the same.
- **Dataplane:** real per-pipe traffic forwarding + isolation (each user's 2
  physical ports, one pipe per user), which the model could not exercise here
  (no hugepage/veth issues on real HW, but never tested).
- **Harness:** `run_proof.py` / `validate.py` are model-specific (`-f
  $PORTMAP`). Add an ASIC bring-up variant that skips portmap and does real
  `pm port-add`/`port-enb`.

Status of what IS proven (software model): consolidation compiles/places (2 & 4
pipes), per-pipe tables programmed independently, `vsh` namespace isolation +
cross-pipe independence. See `consolidator/RESULTS.md`.

## 2. `vsh` performance — persistent bfrt session
Each `vsh <ns> <cmd>` re-spawns `sde-env … run_bfshell.sh -b` (~minutes/call).
Replace with one long-lived `bfshell`/bfrt session per namespace for an
interactive-speed shell. (`repl` mode currently still re-spawns per command.)

## 3. Consolidator robustness
`consolidate.py` uses a prefix-based lexical rewrite (see its header for
documented limitations). Harden against non-standard TNA input / macros if it
needs to ingest arbitrary user programs.

## 4. Hot-reload workflow
Chip-wide recompile+reload on any user's program change (ms-scale, acceptable)
with advance CLI notification to other active users — designed but not built.

## STAR ASIC checkpoint (2026-08-15)
See `consolidator/STAR_HARDWARE_EVALUATION.md`. Two-pipe compilation and switchd device initialization pass. Cold reload is 12.343 s; compile + reload is approximately 25 s. Final VSH batch invocation and physical-port dataplane validation remain open.
