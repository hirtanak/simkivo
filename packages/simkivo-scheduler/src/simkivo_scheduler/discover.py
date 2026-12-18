"""What is this cluster? Read-only discovery for connecting an existing Slurm or PBS cluster.

`probe()` connects with a transport configuration that is not registered yet and reports either the
host key to confirm, why the connection failed, or the scheduler with its queues, node sizes and
limits, so that the cluster's settings can be filled in instead of looked up by hand. Nothing is
written on the cluster and no job is submitted.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import asyncssh

from .config import SSHTransportConfig, TransportConfig
from .transport import LocalTransport, SSHTransport, Transport, TransportError

PROBE_TIMEOUT_S = 45.0
# the order ssh itself prefers, so that the fingerprint is the one a person sees there
_KEY_ALGS = ["ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521",
             "rsa-sha2-512", "rsa-sha2-256"]
_MARK = "__simkivo_discover__"
_MODULES = re.compile(r"mpi|openfoam|hpcx", re.IGNORECASE)


class DiscoverError(RuntimeError):
    pass


@dataclass
class Queue:
    name: str
    default: bool = False
    up: bool = True
    nodes: int | None = None
    # MPI ranks that fit on one node: physical cores where the scheduler reports them (Slurm
    # counts hardware threads as CPUs), else its CPUs; the smallest node of the queue
    cores_per_node: int | None = None
    cpus_per_node: int | None = None
    memory_mb: int | None = None
    max_walltime_s: int | None = None  # None = no limit (or not reported)


@dataclass
class Discovery:
    scheduler: str
    version: str
    host: str
    arch: str
    os: str
    queues: list[Queue] = field(default_factory=list)
    modules: list[str] = field(default_factory=list)  # MPI and OpenFOAM modules on this host
    openfoam: list[str] = field(default_factory=list)  # OPENFOAM_ROOT candidates seen from this host
    accounts: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def walltime_seconds(text: str | None) -> int | None:
    """Slurm "1-02:00:00" | "30:00" | "45" (minutes) | "infinite"; PBS "24:00:00"."""
    m = re.fullmatch(r"(?:(\d+)-)?(\d+)(?::(\d+))?(?::(\d+))?", (text or "").strip())
    if not m:
        return None
    days, a, b, c = m.groups()
    n = [int(x) for x in (a, b, c) if x is not None]
    if days is not None:  # D-HH[:MM[:SS]]
        h, mi, s = (n + [0, 0])[:3]
    elif len(n) == 3:
        h, mi, s = n
    elif len(n) == 2:
        h, mi, s = 0, *n
    else:
        h, mi, s = 0, n[0], 0
    return int(days or 0) * 86400 + h * 3600 + mi * 60 + s


def _int(text: str | None) -> int | None:
    m = re.match(r"\d+", text or "")  # "16+" = at least 16
    return int(m.group()) if m else None


def _least(a: int | None, b: int | None) -> int | None:
    return b if a is None else a if b is None else min(a, b)


OPENFOAM = ("ls -d /usr/lib/openfoam/openfoam[0-9]* /opt/openfoam[0-9]* "
            "{/opt,/apps,/sw,/shared,/shared/apps}/{,OpenFOAM/}OpenFOAM-v[0-9]* 2>/dev/null; true")
# one row per partition, node size and state
SINFO = "sinfo -h -o '%P|%a|%D|%c|%m|%l|%z|%T'"


def parse_sinfo(text: str) -> list[Queue]:
    out: dict[str, Queue] = {}
    for line in text.splitlines():
        f = line.strip().split("|")
        if len(f) < 8 or not f[0]:
            continue
        name = f[0].rstrip("*")
        q = out.setdefault(name, Queue(name, default=f[0].endswith("*"), nodes=0))
        q.up = f[1] == "up"
        q.max_walltime_s = walltime_seconds(f[5])
        n = _int(f[2]) or 0
        q.nodes = (q.nodes or 0) + n
        if not n:
            continue
        cpus = _int(f[3])
        sct = [_int(x) for x in f[6].split(":")]
        cores = sct[0] * sct[1] if len(sct) == 3 and sct[0] and sct[1] else None
        # a node defined with CPUs only reports its CPUs as sockets or cores: never more than CPUs
        q.cores_per_node = _least(q.cores_per_node, min(cores, cpus) if cores and cpus else cpus)
        q.cpus_per_node = _least(q.cpus_per_node, cpus)
        q.memory_mb = _least(q.memory_mb, _int(f[4]))
    return list(out.values())


def _pbs_mb(text: str | None) -> int | None:
    m = re.fullmatch(r"(\d+)(b|kb|mb|gb|tb)?", (text or "").lower())
    scale = {None: 2**-20, "b": 2**-20, "kb": 2**-10, "mb": 1, "gb": 2**10, "tb": 2**20}
    return int(int(m.group(1)) * scale[m.group(2)]) if m else None


def _pbs_json(text: str, what: str) -> dict[str, Any]:
    try:
        return json.loads(text, strict=False)
    except ValueError as e:
        raise DiscoverError(f"{what} gave no JSON: OpenPBS or PBS Professional is needed (Torque is "
                            "not supported)") from e


def parse_pbs(queues: str, nodes: str, server: str) -> tuple[list[Queue], list[str]]:
    """Queues, hosts (the vnodes of one host added up) and server settings -> queues, warnings."""
    srv = next(iter(_pbs_json(server, "qstat -B").get("Server", {}).values()), {})
    hosts: dict[str, dict[str, Any]] = {}
    for name, v in _pbs_json(nodes or "{}", "pbsnodes").get("nodes", {}).items():
        if any(s in str(v.get("state", "")) for s in ("offline", "down", "unknown")):
            continue
        res = v.get("resources_available", {})
        h = hosts.setdefault(str(res.get("host", name)), {"cpus": 0, "mb": 0, "queue": v.get("queue")})
        h["cpus"] += _int(str(res.get("ncpus", ""))) or 0
        h["mb"] += _pbs_mb(res.get("mem")) or 0
    warnings = []
    out = []
    for name, q in _pbs_json(queues, "qstat -Q").get("Queue", {}).items():
        # nodes can be tied to a queue; the others serve every queue
        mine = [h for h in hosts.values() if h["queue"] in (None, name) and h["cpus"]]
        limits = q.get("resources_max", {})
        routing = str(q.get("queue_type", "")).lower().startswith("r")
        cpus = min((h["cpus"] for h in mine), default=None)
        out.append(Queue(name, default=name == srv.get("default_queue"),
                         up=q.get("enabled") == "True" and q.get("started") == "True",
                         nodes=None if routing else len(mine), cores_per_node=cpus, cpus_per_node=cpus,
                         memory_mb=min((h["mb"] for h in mine if h["mb"]), default=None),
                         max_walltime_s=walltime_seconds(limits.get("walltime"))))
    if str(srv.get("job_history_enable", "False")) != "True":
        warnings.append("job_history_enable is not set on the PBS server: Simkivo cannot see how a "
                        "job ended. Ask the administrator for `qmgr -c 'set server "
                        "job_history_enable=True'`")
    return out, warnings


def parse_modules(text: str) -> list[str]:
    """`module -t avail`: one module per line; directory headings end in ':'."""
    names = {ln.strip().removesuffix("(default)") for ln in text.splitlines()
             if re.fullmatch(r"[\w.+/@-]+(\(default\))?", ln.strip()) and not ln.strip().startswith("/")}
    return sorted(n for n in names if _MODULES.search(n) and not n.endswith("/"))[:60]


async def discover(t: Transport, scheduler: str | None = None) -> Discovery:
    """Ask the scheduler about itself. `scheduler` (slurm | pbs) is needed only to insist on one."""
    async def ask(cmd: str) -> str:
        # login profiles may print: keep what follows the marker
        r = await t.run(f"echo {_MARK}; {cmd}", check=False)
        return r.stdout.split(f"{_MARK}\n", 1)[-1]

    out = await ask("hostname; uname -m; (. /etc/os-release 2>/dev/null; echo \"$PRETTY_NAME\"); "
                    "for c in sbatch sinfo qsub pbsnodes; do command -v $c >/dev/null && echo has:$c; done; true")
    lines = out.splitlines()
    host, arch, os_name = (lines + ["", "", ""])[:3]
    has = {ln[4:] for ln in lines if ln.startswith("has:")}
    # Slurm first: its PBS wrappers also provide qsub and pbsnodes
    found = [s for s, need in (("slurm", {"sbatch", "sinfo"}), ("pbs", {"qsub", "pbsnodes"})) if need <= has]
    if not found:
        raise DiscoverError(f"neither Slurm (sbatch, sinfo) nor PBS (qsub, pbsnodes) is on the PATH of a "
                            f"login shell on {host}. Is this the login or scheduler node?")
    kind = scheduler or found[0]
    if kind not in found:
        raise DiscoverError(f"{host} runs {found[0].replace('pbs', 'PBS').replace('slurm', 'Slurm')}, not "
                            f"{kind.replace('pbs', 'PBS').replace('slurm', 'Slurm')}")
    d = Discovery(kind, "", host, arch, os_name)
    if kind == "slurm":
        version, rows, accounts = await asyncio.gather(
            ask("sinfo --version"), ask(SINFO),
            ask('sacctmgr -nP show associations user="$(id -un)" format=account 2>/dev/null; true'))
        d.version, d.queues = version.strip(), parse_sinfo(rows)
        d.accounts = sorted({a.strip() for a in accounts.splitlines() if re.fullmatch(r"[\w.+@-]+", a.strip())})
    else:
        version, queues, nodes, server = await asyncio.gather(
            ask("qstat --version 2>&1"), ask("qstat -Q -f -F json"), ask("pbsnodes -a -F json"),
            ask("qstat -B -f -F json"))
        d.version = version.strip().replace("pbs_version = ", "PBS ")
        d.queues, d.warnings = parse_pbs(queues, nodes, server)
    modules, foam = await asyncio.gather(ask("module -t avail 2>&1; true"), ask(OPENFOAM))
    d.modules = parse_modules(modules)
    d.openfoam = sorted({p for p in foam.split() if p.startswith("/")}, reverse=True)
    if not d.queues:
        d.warnings.append("the scheduler lists no queues for this user")
    d.queues.sort(key=lambda q: (not q.default, not q.up, q.name))
    return d


# --- host keys -------------------------------------------------------------------------------


@dataclass
class HostKey:
    """A server key that known_hosts does not vouch for."""

    host: str
    port: int
    type: str
    fingerprint: str  # SHA256:..., as ssh prints it
    changed: bool  # known_hosts has a different key for this host
    line: str  # its known_hosts entry

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if k != "line"}


def known_hosts_path(cfg: SSHTransportConfig) -> Path:
    return Path(cfg.known_hosts or "~/.ssh/known_hosts").expanduser()


def _known_keys(path: Path, host: str, port: int) -> list[asyncssh.SSHKey]:
    if not path.is_file():
        return []
    return list(asyncssh.match_known_hosts(str(path), host, "", port)[0])


async def unverified_key(cfg: SSHTransportConfig) -> HostKey | None:
    """The first hop (jump host, then target) whose key known_hosts does not have."""
    path = known_hosts_path(cfg)
    jump = None
    try:
        hops: list[tuple[str, int]] = []
        if cfg.jump_host:
            juser, _, jaddr = cfg.jump_host.rpartition("@")
            jhost, _, jport = jaddr.partition(":")
            hops.append((jhost, int(jport or 22)))
        hops.append((cfg.host, cfg.port))
        for i, (host, port) in enumerate(hops):
            key = await asyncssh.get_server_host_key(host, port, server_host_key_algs=_KEY_ALGS,
                                                     **({"tunnel": jump} if jump else {}))
            if key is None:
                raise TransportError(f"{host}:{port} sent no host key")
            known = _known_keys(path, host, port)
            if not any(k.public_data == key.public_data for k in known):
                name = host if port == 22 else f"[{host}]:{port}"
                pub = key.export_public_key("openssh").decode().split()[:2]
                return HostKey(host, port, pub[0], key.get_fingerprint(), bool(known),
                               " ".join([name, *pub]))
            if i + 1 < len(hops):
                opts: dict[str, Any] = {"client_keys": [os.path.expanduser(cfg.key_file)]} if cfg.key_file else {}
                jump = await asyncssh.connect(host, port, username=juser or cfg.user,
                                              known_hosts=str(path), **opts)
        return None
    finally:
        if jump is not None:
            jump.close()


async def trust_host(cfg: SSHTransportConfig, fingerprint: str) -> HostKey:
    """Add the key with this fingerprint (confirmed by a person) to known_hosts. The key is read
    again: another key than the confirmed one, or a changed key, is refused."""
    try:
        key = await asyncio.wait_for(unverified_key(cfg), PROBE_TIMEOUT_S)
    except (asyncssh.Error, OSError, TimeoutError) as e:
        raise TransportError(f"could not read the host key: {e or type(e).__name__}") from e
    if key is None:
        raise ValueError("the host key is already known")
    if key.changed:
        raise ValueError(f"known_hosts has a different key for {key.host}: check why it changed and remove "
                         "the old entry with ssh-keygen -R")
    if key.fingerprint != fingerprint:
        raise ValueError(f"{key.host} now shows another key ({key.fingerprint}); nothing was saved")
    path = known_hosts_path(cfg)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    old = path.read_bytes() if path.is_file() else b""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "ab") as f:
        f.write((b"" if not old or old.endswith(b"\n") else b"\n") + key.line.encode() + b"\n")
    return key


def _hint(e: BaseException) -> str:
    text = str(e).lower()
    code = getattr(e.__cause__ or e, "errno", None)
    if isinstance(e.__cause__, asyncssh.PermissionDenied) or "permission denied" in text:
        return ("The login node refused the key: add its public key to ~/.ssh/authorized_keys of that user, "
                "and check the user name. Keys with a passphrase work through ssh-agent only (leave the key "
                "file empty).")
    if code in (errno.EHOSTUNREACH, errno.ENETUNREACH) or "no route to host" in text:
        return ("The network does not reach the host: check the address, VPN and firewall. On macOS the server "
                "also needs the Local Network permission (System Settings > Privacy & Security), or an SSH "
                "tunnel to a local port.")
    if "passphrase" in text:
        return "The key has a passphrase: load it into ssh-agent and leave the key file empty."
    if code == errno.ECONNREFUSED or "refused" in text:
        return "Nothing listens on that port: check the port and that sshd runs."
    if "name or service not known" in text or "nodename nor servname" in text:
        return "The host name does not resolve on the Simkivo server."
    if code == errno.ENOENT:
        return "The key file does not exist on the Simkivo server."
    return ""


async def probe(cfg: TransportConfig, scheduler: str | None = None,
                transport: Transport | None = None) -> dict[str, Any]:
    """{"status": "ok", "discovery"} | {"status": "host_key", "host_key"} | {"status": "error", ...}."""
    if transport is None:
        transport = (SSHTransport(host=cfg.host, user=cfg.user, port=cfg.port, key_file=cfg.key_file,
                                  jump_host=cfg.jump_host, known_hosts=cfg.known_hosts,
                                  strict_host_key=cfg.strict_host_key)
                     if isinstance(cfg, SSHTransportConfig) else LocalTransport())

    async def work() -> dict[str, Any]:
        try:
            return {"status": "ok", "discovery": (await discover(transport, scheduler)).to_dict()}
        except TransportError as e:
            # no known_hosts file yet counts as an unknown key
            if isinstance(cfg, SSHTransportConfig) and cfg.strict_host_key and (
                    isinstance(e.__cause__, asyncssh.HostKeyNotVerifiable) or not known_hosts_path(cfg).is_file()):
                key = await unverified_key(cfg)
                if key is not None:
                    return {"status": "host_key", "host_key": key.to_dict()}
            raise

    try:
        return await asyncio.wait_for(work(), PROBE_TIMEOUT_S)
    except TimeoutError:
        return {"status": "error", "error": f"no answer within {PROBE_TIMEOUT_S:.0f} s",
                "hint": "Check the host name, port, VPN and firewall."}
    except (TransportError, DiscoverError, OSError, asyncssh.Error, ValueError) as e:
        return {"status": "error", "error": str(e).splitlines()[0] if str(e) else type(e).__name__,
                "hint": _hint(e)}
    finally:
        await transport.close()
