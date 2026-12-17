"""Run an imported trajectory program (an AutoSim simulator: `fit(train)` and
`rollout(initial_window, scalars, dt, n_steps)`) for programs.py: one JSON request on stdin, one
JSON answer on stdout.

A standalone script: it imports nothing from Simkivo, so the API starts it as a fresh process
(`python -I`) in an empty directory and kills it when it runs too long. The program's code is
loaded only here, never in the API: loading a module runs it.

Modes:
- fit      load the code, call `fit` once on the training trajectories, and return the state: the
           module's variables that are numbers (float, int, bool, None, numpy arrays and scalars,
           and dicts / lists / tuples of these). A variable that is not a number and differs from
           what loading the code gave is state the program needs but that cannot be saved: an error.
- rollout  load the code, put the saved state back and call `rollout` for each design; `fit` is
           never called.

Request: {"mode": "fit" | "rollout", "code": "...", "runtime": {...} (expected, optional),
          "cpu_seconds": 600, "memory_mb": 4096,
          fit:     "train": [{"data_in": [[...]], "data_out": [[...]], "scalars": [...], "dt": 0.05}],
          rollout: "state": {...}, "designs": [{"initial": [[...]], "scalars": [...]}], "dt": 0.05,
                   "n_steps": 399, "reduce": "extremes" (optional)}
Answer:  {"runtime": {...}, "seconds": ..., fit: "state": {...}, "summary": "..." | null;
          rollout: "trajectories": [[[...]]], or with reduce "extremes" (screening many designs
          without sending every frame back) "max": [[...]] and "last": [[...]] per design and field}
         or   {"error": "..."}
"""

from __future__ import annotations

import builtins
import json
import pickle
import platform
import sys
import time
import types

# What a program may import, for the static check in programs.py and for the import guard below:
# the root packages, and the parts of them that read or write files, run code or reach outside.
ALLOWED = ("numpy", "scipy", "math")
DENIED = ("scipy.io", "scipy.datasets", "scipy.misc", "scipy._lib", "numpy.lib.npyio", "numpy.ctypeslib",
          "numpy.f2py", "numpy.distutils", "numpy.testing", "numpy.random._pickle")
# builtins a program never gets (and the static check rejects by name)
BLOCKED_BUILTINS = ("open", "exec", "eval", "compile", "input", "breakpoint", "globals", "locals",
                    "vars", "setattr", "delattr", "exit", "quit", "help", "memoryview")
MODULE = "simkivo_program"


def runtime() -> dict:
    import numpy
    out = {"python": platform.python_version(), "numpy": numpy.__version__}
    try:
        import scipy
        out["scipy"] = scipy.__version__
    except ImportError:
        out["scipy"] = None
    return out


def denied(name: str) -> bool:
    return name.split(".")[0] not in ALLOWED or any(name == d or name.startswith(d + ".") for d in DENIED)


def _guard(real_import):
    def guarded(name, globals=None, locals=None, fromlist=(), level=0):
        if (globals or {}).get("__name__") == MODULE:
            if level:
                raise ImportError("relative imports are not allowed")
            names = [name] + [f"{name}.{f}" for f in fromlist or () if f != "*"]
            if bad := [n for n in names if denied(n)]:
                raise ImportError(f"import of {bad[0]} is not allowed (allowed: {', '.join(ALLOWED)})")
        return real_import(name, globals, locals, fromlist, level)
    return guarded


def load(code: str) -> types.ModuleType:
    mod = types.ModuleType(MODULE)
    safe = {k: v for k, v in vars(builtins).items() if k not in BLOCKED_BUILTINS}
    safe["__import__"] = _guard(builtins.__import__)
    mod.__dict__["__builtins__"] = safe
    exec(compile(code, "<program>", "exec"), mod.__dict__)  # noqa: S102 - the whole point, in a sandbox process
    for fn in ("fit", "rollout"):
        if not callable(mod.__dict__.get(fn)):
            raise TypeError(f"the program has no {fn}()")
    return mod


# --- numbers to JSON and back -----------------------------------------------------------------

class NotNumeric(TypeError):
    pass


def encode(v):
    import numpy as np
    if v is None or isinstance(v, (bool, int, float)) and not isinstance(v, np.generic):
        return v
    if isinstance(v, np.ndarray):
        if v.dtype.kind not in "biuf":
            raise NotNumeric(f"array of {v.dtype}")
        return {"__ndarray__": v.ravel().tolist(), "dtype": v.dtype.str, "shape": list(v.shape)}
    if isinstance(v, np.generic) and v.dtype.kind in "biuf":
        return {"__npscalar__": v.item(), "dtype": v.dtype.str}
    if isinstance(v, dict):
        if not all(isinstance(k, str) for k in v):
            raise NotNumeric("dict with non-string keys")
        return {"__dict__": {k: encode(x) for k, x in v.items()}}
    if isinstance(v, (list, tuple)):
        return {"__list__" if isinstance(v, list) else "__tuple__": [encode(x) for x in v]}
    raise NotNumeric(type(v).__name__)


def decode(v):
    import numpy as np
    if not isinstance(v, dict):
        return v
    if "__ndarray__" in v:
        return np.array(v["__ndarray__"], dtype=np.dtype(v["dtype"])).reshape(v["shape"])
    if "__npscalar__" in v:
        return np.dtype(v["dtype"]).type(v["__npscalar__"])
    if "__dict__" in v:
        return {k: decode(x) for k, x in v["__dict__"].items()}
    if "__list__" in v:
        return [decode(x) for x in v["__list__"]]
    if "__tuple__" in v:
        return tuple(decode(x) for x in v["__tuple__"])
    raise ValueError(f"unknown state entry {sorted(v)}")


def _variables(mod: types.ModuleType) -> dict:
    return {k: v for k, v in mod.__dict__.items()
            if not k.startswith("__") and not callable(v) and not isinstance(v, types.ModuleType)}


def _snapshot(v):
    try:
        return pickle.dumps(v)
    except Exception:  # noqa: BLE001 - not picklable: compared by identity only
        return id(v)


def state_of(mod: types.ModuleType, loaded: dict) -> dict:
    """The numeric variables after fit; other variables must still be what loading gave."""
    state = {}
    for k, v in _variables(mod).items():
        try:
            state[k] = encode(v)
        except NotNumeric as e:
            if k not in loaded or _snapshot(v) != loaded[k]:
                raise ValueError(f"fit left {k} as {e}: only numbers can be saved as state") from None
    return state


# --- the modes --------------------------------------------------------------------------------

def _limit(cpu: float | None, mem_mb: float | None) -> None:
    try:
        import resource
    except ImportError:  # not on POSIX: the API's wall-clock timeout still applies
        return
    if cpu:
        resource.setrlimit(resource.RLIMIT_CPU, (int(cpu), int(cpu) + 5))
    if mem_mb:
        try:  # not enforced on macOS
            lim = int(mem_mb) << 20
            resource.setrlimit(resource.RLIMIT_AS, (lim, lim))
        except (ValueError, OSError):
            pass


def handle(req: dict) -> dict:
    import numpy as np
    rt = runtime()
    if (want := req.get("runtime")) and want != rt:
        raise ValueError(f"the runtime changed since approval: approved {want}, here {rt}")
    t0 = time.monotonic()
    mod = load(req["code"])
    if req["mode"] == "fit":
        loaded = {k: _snapshot(v) for k, v in _variables(mod).items()}
        train = [{"data_in": np.asarray(r["data_in"], float), "data_out": np.asarray(r["data_out"], float),
                  "scalars": np.asarray(r["scalars"], float), "dt": float(r["dt"])} for r in req["train"]]
        ret = mod.fit(train)
        state = state_of(mod, loaded)
        try:
            state["__fit_return__"] = encode(ret)
            summary = None
        except NotNumeric:
            summary = str(ret)[:4000]
        return {"runtime": rt, "seconds": round(time.monotonic() - t0, 3), "state": state, "summary": summary}
    if req["mode"] == "rollout":
        for k, v in req["state"].items():
            if k != "__fit_return__":
                setattr(mod, k, decode(v))
        out, top, last = [], [], []
        for d in req["designs"]:
            y = np.asarray(mod.rollout(np.asarray(d["initial"], float), np.asarray(d["scalars"], float),
                                       float(req["dt"]), int(req["n_steps"])), float)
            if y.ndim != 2 or y.shape[0] != int(req["n_steps"]):
                raise ValueError(f"rollout returned shape {y.shape}, expected ({req['n_steps']}, fields)")
            if req.get("reduce") == "extremes":
                top.append(y.max(0).tolist())
                last.append(y[-1].tolist())
            else:
                out.append(y.tolist())
        ans = {"runtime": rt, "seconds": round(time.monotonic() - t0, 3)}
        return ans | ({"max": top, "last": last} if req.get("reduce") == "extremes" else {"trajectories": out})
    raise ValueError(f"unknown mode {req['mode']!r}")


def main() -> None:
    req = json.load(sys.stdin)
    _limit(req.get("cpu_seconds"), req.get("memory_mb"))
    real_stdout = sys.stdout
    sys.stdout = sys.stderr  # prints of the program must not break the answer
    try:
        ans = handle(req)
    except Exception as e:  # noqa: BLE001 - reported to the API
        ans = {"error": f"{type(e).__name__}: {e}"}
    sys.stdout = real_stdout
    json.dump(ans, sys.stdout)


if __name__ == "__main__":
    main()
