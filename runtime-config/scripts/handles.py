import json, os, sys
PD = os.path.expanduser("~/.bf-sde/9.13.3/share/tofinopd")
def handles(prog, pipe):
    c = json.load(open(f"{PD}/{prog}/{pipe}/context.json"))
    return {t["name"]: hex(t["handle"]) for t in c["tables"]}
base = sys.argv[1]
for other in sys.argv[2:]:
    for pipe in ("alpha", "beta"):
        a, b = handles(base, pipe), handles(other, pipe)
        same = sorted(n for n in a if n in b and a[n] == b[n])
        moved = sorted(f"{n}: {a[n]}->{b[n]}" for n in a if n in b and a[n] != b[n])
        new = sorted(n for n in b if n not in a)
        print(f"{base} vs {other} | tenant {pipe}: kept {len(same)} moved {moved} new {new}")
