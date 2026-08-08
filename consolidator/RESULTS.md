# Tofino per-pipe virtualized shell (`vsh`) — validation results

Box: `csg-dev` (bare-metal, user `cc`), SDE 9.13.4 (`sde-env-9.13.4 --platform=model`).
Program: `consolidated` (one `Switch()`, one named `Pipeline()` per namespace,
slot position == physical pipe). All artifacts under `~/p4-virt/consolidator/`.

## Namespaces (renamed to the Greek sequence)

| namespace | physical pipe | bfrt node prefix        | user program        |
|-----------|---------------|-------------------------|---------------------|
| alpha     | pipe 0        | `bfrt.consolidated.alpha` | `users/alpha.p4`  |
| beta      | pipe 1        | `bfrt.consolidated.beta`  | `users/beta.p4`   |
| gamma     | pipe 2        | `bfrt.consolidated.gamma` | `users/gamma.p4`  |
| delta     | pipe 3        | `bfrt.consolidated.delta` | `users/delta.p4`  |

(Previously alice/bob/carol/dave — renamed everywhere: `pipes.json`,
`registry.json`, `users/*.p4`, generated `Pipeline()` names + identifier
prefixes (`alpha_`, `beta_`, …), regenerated `consolidated.p4` (rebuilt, 0
errors), `vsh.py` (registry-driven, no literal names), `validate.py`, this file.)

## Root cause of the non-persisting write (THE BUG)

`vsh add`/`del` generated a bfrt call that appended an explicit `pipe=<n>`
**target** kwarg, e.g.

    T.add_with_send(ether_type=2048, port=100, pipe=0)

But `T` is `bfrt.consolidated.<ns>.<ctrl>.<table>`, which is ALREADY bound to
that namespace's single physical pipe via the `Switch()` slot position. Passing
an explicit `pipe=` target to `add_with_*`/`delete` on such a single-pipe
(asymmetric) profile node is rejected by bfrt:

    BfRtTableError('Error: table_entry_add failed on table
                    alpha.alpha_Ingress.l2_fwd. [Invalid arguments]')

Because each vsh command runs as a separate `run_bfshell.sh -b <script>` batch,
bfrt_python **prints the exception but continues to the next statement**, so
`bfrt.complete_operations()` still ran and vsh still printed `VSH_OK` — the write
had silently never happened. (`complete_operations()` was already present and was
not the problem; the prompt's initial hypothesis was incomplete.)

Confirmed by an isolated same-session probe: `add_with_send(..., pipe=0)` →
`[Invalid arguments]`, no entry; `add_with_send(...)` (no `pipe=`) → OK, entry
present in `dump(from_hw=True)`.

## The fix (`vsh.py`, function `kwargs_src`)

Stop appending `pipe=<n>` in the add/del data path. The namespace-scoped bfrt
node already targets the correct physical pipe. `bfrt.complete_operations()` is
kept in add/del/clear, so writes commit and PERSIST across separate bfrt client
sessions.

Isolation is unaffected:
* visibility/binding comes from the namespace node `bfrt.consolidated.<ns>.*`
  (a user can only reach their own tables), and
* `parse_kvs()` still rejects any user-supplied `pipe=` before script generation
  (the "pipe override refused" guard).

## Validation results (from_hw), program `consolidated`

Log: `~/p4-virt/consolidator/validate.log` (== `validate.stdout`),
per-daemon logs `~/logs/val-*.log`.

**CHECK 0 — each namespace sees ONLY its own tables:** PASS. alpha/delta expose
`l2_fwd` (+snapshot/PORT_METADATA), beta `ipv4_fwd`, gamma `acl`.

**CHECK 1 — each namespace configures ONLY its own pipe (write via one vsh
session, read back from_hw via a separate one):** PASS.
* alpha `l2_fwd`  : ether_type=0x0800 -> send port=0x05
* beta  `ipv4_fwd`: dst=0x0A0A0A0A   -> fwd  port=0x09
* gamma `acl`     : src=0xC0A80101   -> allow port=0x07
* delta `l2_fwd`  : ether_type=0x0806 -> send port=0x0B

**CHECK 2 — isolation:** PASS.
* `vsh alpha dump ipv4_fwd`  -> VSH_DENY (beta's table not visible)
* `vsh alpha add acl ...`    -> VSH_DENY (gamma's table not visible)
* `vsh alpha add l2_fwd ... pipe=1` -> refused (`pipe=` rejected)
* beta's pipe unaffected by alpha's activity.

**CHECK 3 — cross-pipe independence (SAME key, DIFFERENT port, two namespaces,
read back from hardware):** PASS.

    $ vsh alpha add l2_fwd send ether_type=0x0800 port=100
    $ vsh delta add l2_fwd send ether_type=0x0800 port=103

    $ vsh alpha dump l2_fwd     (from_hw)
        hdr.ethernet.ether_type : 0x0800
        action alpha_Ingress.send  port : 0x64   (=100)

    $ vsh delta dump l2_fwd     (from_hw)
        hdr.ethernet.ether_type : 0x0800
        action delta_Ingress.send  port : 0x67   (=103)

Same key, distinct per-pipe data, no cross-pipe leakage — writes now persist
across independent vsh (separate `run_bfshell`) sessions.

## Exact reproduce command

```bash
ssh csg-dev
cd ~/p4-virt/consolidator
# (re)generate + rebuild the consolidated program from the manifest:
python3 consolidate.py pipes.json -o consolidated.p4 --build
# clean any stale model/switchd (self-safe patterns), then validate end-to-end:
sudo -n pkill -9 -f 'tofino[-_]model'; sudo -n pkill -9 -f 'bf[_]switchd'; sleep 3
python3 validate.py consolidated          # evidence -> validate.log / validate.stdout
```

Single ad-hoc command example:
`python3 vsh.py alpha add l2_fwd send ether_type=0x0800 port=100`
then `python3 vsh.py alpha dump l2_fwd` (requires switchd running on the box).

Note: `pkill -f tofino_model` / `pkill -f bf_switchd` will match (and kill) the
very shell running them if that literal string is on its command line — use the
character-class patterns above (`'tofino[-_]model'`, `'bf[_]switchd'`).
