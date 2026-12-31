"""Exit code 1 when an environment holds Gmsh or the Simkivo package for it (any one of them).

    python scripts/check_no_gmsh.py .venv/bin/python
"""

import subprocess
import sys

CODE = """
import importlib.metadata as m, importlib.util as u
found = [n for n in ("gmsh", "simkivo_gmsh") if u.find_spec(n)]
found += [d.metadata["Name"] for d in m.distributions() if "gmsh" in (d.metadata["Name"] or "").lower()]
print("found:", found)
raise SystemExit(bool(found))
"""

if __name__ == "__main__":
    sys.exit(subprocess.run([sys.argv[1], "-c", CODE], check=False).returncode)
