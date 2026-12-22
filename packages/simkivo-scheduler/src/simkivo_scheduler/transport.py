"""Command execution and file transfer to a cluster login/scheduler node."""

from __future__ import annotations

import asyncio
import os
import shlex
import shutil
import warnings
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Self

# asyncssh loads DSA support at import time; the cryptography deprecation is irrelevant to us.
warnings.filterwarnings("ignore", message="DSA is deprecated")
import asyncssh


class TransportError(RuntimeError):
    pass


# what an unreachable cluster or a lost connection raises, in any transport
CONNECTION_ERRORS = (TransportError, OSError, asyncssh.Error)

# Channels (commands, file copies) open at once on one SSH connection: OpenSSH refuses more than
# MaxSessions (10 by default), which a study of tens of runs monitored together reaches.
MAX_CHANNELS = 8
CHANNEL_RETRIES = (1.0, 3.0, 10.0)  # seconds to wait before trying a refused channel again


@dataclass
class CommandResult:
    returncode: int
    stdout: str
    stderr: str

    def check(self, cmd: str) -> CommandResult:
        if self.returncode != 0:
            raise TransportError(
                f"command failed ({self.returncode}): {cmd}\n{self.stderr.strip()}"
            )
        return self


class Shell(ABC):
    """A pseudo-terminal session: raw bytes both ways (stderr arrives on the terminal)."""

    @abstractmethod
    async def read(self, n: int = 65536) -> bytes:
        """Up to n bytes of output; b"" once the shell has ended."""

    @abstractmethod
    def write(self, data: bytes) -> None: ...

    @abstractmethod
    def resize(self, cols: int, rows: int) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...


class _SSHShell(Shell):
    def __init__(self, proc: asyncssh.SSHClientProcess, transport: SSHTransport) -> None:
        self.proc, self.transport = proc, transport

    async def read(self, n: int = 65536) -> bytes:
        return await self.proc.stdout.read(n)

    def write(self, data: bytes) -> None:
        self.proc.stdin.write(data)

    def resize(self, cols: int, rows: int) -> None:
        self.proc.change_terminal_size(cols, rows)

    async def close(self) -> None:
        self.proc.close()
        await self.transport.close()


class Transport(ABC):
    @abstractmethod
    async def run(self, cmd: str, check: bool = True, input: str | None = None) -> CommandResult:
        """Run in a login shell. `input` goes to stdin (keeps secrets off the command line)."""

    @abstractmethod
    async def write_text(self, remote_path: str, content: str, mode: int = 0o644) -> None: ...

    @abstractmethod
    async def put(self, local_path: Path, remote_path: str) -> None:
        """Copy a local file or directory (recursively) to remote_path."""

    @abstractmethod
    async def get(self, remote_path: str, local_path: Path) -> None:
        """Copy a remote file or directory (recursively) to local_path."""

    async def close(self) -> None:
        return None

    async def open_shell(self, cols: int, rows: int, command: str | None = None) -> Shell:
        """An interactive shell on a pseudo-terminal (the browser terminal)."""
        raise TransportError(f"{type(self).__name__} has no interactive shell")

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()


class LocalTransport(Transport):
    """Runs on this machine; for a scheduler installed locally and for tests."""

    async def run(self, cmd: str, check: bool = True, input: str | None = None) -> CommandResult:
        proc = await asyncio.create_subprocess_exec(
            "bash", "-lc", cmd,
            stdin=asyncio.subprocess.PIPE if input is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, err = await proc.communicate(input.encode() if input is not None else None)
        result = CommandResult(proc.returncode or 0, out.decode(), err.decode())
        return result.check(cmd) if check else result

    async def write_text(self, remote_path: str, content: str, mode: int = 0o644) -> None:
        path = Path(os.path.expanduser(remote_path))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        path.chmod(mode)

    async def put(self, local_path: Path, remote_path: str) -> None:
        dest = Path(os.path.expanduser(remote_path))
        if local_path.is_dir():
            shutil.copytree(local_path, dest, dirs_exist_ok=True)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(local_path, dest)

    async def get(self, remote_path: str, local_path: Path) -> None:
        await LocalTransport.put(self, Path(os.path.expanduser(remote_path)), str(local_path))


class SSHTransport(Transport):
    """SSH with key auth (ssh-agent or key file), optional jump host.

    Secrets never live in config: `key_file` is a path, and without it the
    ssh-agent from SSH_AUTH_SOCK is used.
    """

    def __init__(
        self,
        host: str,
        user: str,
        port: int = 22,
        key_file: str | None = None,
        jump_host: str | None = None,
        known_hosts: str | None = None,
        strict_host_key: bool = True,
        max_channels: int = MAX_CHANNELS,
        jump_login: tuple[str, str | None] | None = None,
    ) -> None:
        """`jump_login`: (user, key file or None for the ssh-agent) for the jump host when they are
        not the target's. The target then gets `key_file` only: no agent, no password."""
        self.host, self.user, self.port = host, user, port
        self.key_file = os.path.expanduser(key_file) if key_file else None
        self.jump_host, self.jump_login = jump_host, jump_login
        self.known_hosts = os.path.expanduser(known_hosts) if known_hosts else ()
        self.strict_host_key = strict_host_key
        self._conn: asyncssh.SSHClientConnection | None = None
        self._jump: asyncssh.SSHClientConnection | None = None
        self._lock = asyncio.Lock()
        self._channels = asyncio.Semaphore(max_channels)

    async def _on_channel(self, fn):
        """Run fn(conn) holding one of the connection's channels; a channel the server refuses
        (asyncssh.ChannelOpenError, e.g. over MaxSessions) is tried again after a pause."""
        for wait in (*CHANNEL_RETRIES, None):
            conn = await self._connection()
            async with self._channels:
                try:
                    return await fn(conn)
                except asyncssh.ChannelOpenError:
                    if wait is None:
                        raise
                    if conn.is_closed():
                        continue  # the server went away: the next try connects again at once
            await asyncio.sleep(wait)

    async def _connection(self) -> asyncssh.SSHClientConnection:
        async with self._lock:
            if self._conn is not None and self._conn.is_closed():
                # the server closed the connection (restarted, idle timeout, network): asyncssh
                # never reopens one, so connect again instead of failing every later call
                if self._jump is not None:
                    self._jump.close()
                self._conn = self._jump = None
            if self._conn is None:
                opts: dict = {
                    "username": self.user,
                    "port": self.port,
                    # () = use ~/.ssh/known_hosts; None = disable checking (dev only)
                    "known_hosts": self.known_hosts if self.strict_host_key else None,
                }
                if self.key_file:
                    opts["client_keys"] = [self.key_file]
                jump_opts = dict(opts)
                if self.jump_login:
                    jkey = self.jump_login[1]
                    jump_opts.pop("client_keys", None)
                    if jkey:
                        jump_opts["client_keys"] = [os.path.expanduser(jkey)]
                    opts.update(agent_path=None, preferred_auth="publickey")
                try:
                    if self.jump_host:
                        # the jump host uses the same key and known_hosts as the target (a cloud
                        # cluster's manager VM and its private nodes share both)
                        juser, _, jaddr = self.jump_host.rpartition("@")
                        jhost, _, jport = jaddr.partition(":")
                        jdefault = self.jump_login[0] if self.jump_login else self.user
                        self._jump = await asyncssh.connect(
                            jhost, **{**jump_opts, "username": juser or jdefault,
                                      "port": int(jport or 22)})
                        opts["tunnel"] = self._jump
                    self._conn = await asyncssh.connect(self.host, **opts)
                except (OSError, asyncssh.Error) as e:
                    raise TransportError(
                        f"ssh {self.user}@{self.host}:{self.port} failed: {e}"
                    ) from e
            return self._conn

    async def run(self, cmd: str, check: bool = True, input: str | None = None) -> CommandResult:
        # Login shell so that `module`, scheduler PATH and site profiles are loaded.
        # stdin closed unless input is given: a command that falls back to reading stdin
        # (e.g. `tail` with no file) must not hang the connection
        stdin = {"input": input} if input is not None else {"stdin": asyncssh.DEVNULL}
        proc = await self._on_channel(
            lambda c: c.run(f"bash -lc {shlex.quote(cmd)}", check=False, **stdin))
        result = CommandResult(
            proc.exit_status if proc.exit_status is not None else -1,
            str(proc.stdout or ""),
            str(proc.stderr or ""),
        )
        return result.check(cmd) if check else result

    async def write_text(self, remote_path: str, content: str, mode: int = 0o644) -> None:
        parent = remote_path.rsplit("/", 1)[0] if "/" in remote_path else "."
        await self.run(f"mkdir -p {shlex.quote(parent)}")

        async def write(conn):
            async with conn.start_sftp_client() as sftp:
                async with sftp.open(remote_path, "w") as f:
                    await f.write(content)
                await sftp.chmod(remote_path, mode)
        await self._on_channel(write)

    async def put(self, local_path: Path, remote_path: str) -> None:
        await self.run(f"mkdir -p {shlex.quote(remote_path.rsplit('/', 1)[0] or '/')}")
        await self._on_channel(lambda c: asyncssh.scp(str(local_path), (c, remote_path),
                                                      recurse=local_path.is_dir()))

    async def get(self, remote_path: str, local_path: Path) -> None:
        local_path.parent.mkdir(parents=True, exist_ok=True)
        await self._on_channel(lambda c: asyncssh.scp((c, remote_path), str(local_path), recurse=True))

    async def open_shell(self, cols: int, rows: int, command: str | None = None) -> Shell:
        """Login shell (or `command`) on a PTY. Closing the shell closes this transport's
        connection, so give each terminal its own SSHTransport. No agent or X11 forwarding."""
        conn = await self._connection()
        try:
            proc = await conn.create_process(command, term_type="xterm-256color",
                                             term_size=(cols, rows), encoding=None,
                                             env={"LANG": "C.UTF-8"})
        except asyncssh.Error as e:
            raise TransportError(f"opening a shell on {self.host} failed: {e}") from e
        return _SSHShell(proc, self)

    async def close(self) -> None:
        for conn in (self._conn, self._jump):
            if conn is not None:
                conn.close()
                await conn.wait_closed()
        self._conn = self._jump = None
