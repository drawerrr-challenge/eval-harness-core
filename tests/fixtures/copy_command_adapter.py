import sys
from pathlib import Path

args = sys.argv[1:]
positional = []
src = dst = None
for a in args:
    if a.startswith("--in="):
        src = a[len("--in="):]
    elif a.startswith("--out="):
        dst = a[len("--out="):]
    else:
        positional.append(a)
if src is None:
    src, dst = positional
Path(dst).write_text(Path(src).read_text(encoding="utf-8"), encoding="utf-8")
