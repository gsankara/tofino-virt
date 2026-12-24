# Handle-test manifests (paths relative to the repo root)

```sh
cd <repo>
for v in v1 v2 v3; do python3 consolidator/consolidate.py runtime-config/cons/m_$v.json -o cons_$v.p4; done
```
Compile each with `p4_build.sh`, then `python3 runtime-config/scripts/handles.py cons_v1 cons_v2 cons_v3`.
