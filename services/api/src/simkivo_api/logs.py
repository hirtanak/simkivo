"""Structured logs: JSON Lines files per kind, a readable console, secrets masked.

    api.jsonl      the application (simkivo_api.*, simkivo_* packages, uvicorn errors)
    access.jsonl   HTTP requests (simkivo.access)
    llm.jsonl      LLM calls (simkivo.llm)
    cloud.jsonl    cloud operations (simkivo.cloud)
    audit.jsonl    who did what (simkivo.audit; also kept in the database)

One object per line: ts, level, logger, event, msg, then the request context (request_id, actor,
via, client) and whatever the call passed as `extra`. Values that look like secrets, and keys that
name them, are replaced by "***" in every record. Only the standard library is used.

Settings (environment): SIMKIVO_LOG_LEVEL (INFO), SIMKIVO_LOG_FORMAT (console: text | json),
SIMKIVO_LOG_DIR ($SIMKIVO_DATA/log), SIMKIVO_LOG_FILES (1), SIMKIVO_LOG_CONSOLE_LEVEL (WARNING
when files are written, else the log level), SIMKIVO_AUDIT_RETENTION_DAYS (365),
SIMKIVO_LOG_LLM_CONTENT (0: LLM prompts and answers are never logged). SIMKIVO_LOG_SYSLOG
forwards them to a syslog server as well (syslog_forward.py).
"""

from __future__ import annotations

import json
import logging
import logging.config
import os
import re
import traceback
import uuid
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# --- request context ---------------------------------------------------------------------

request_id: ContextVar[str | None] = ContextVar("request_id", default=None)
actor: ContextVar[str | None] = ContextVar("actor", default=None)
via: ContextVar[str | None] = ContextVar("via", default=None)
client: ContextVar[str | None] = ContextVar("client", default=None)

_CONTEXT = {"request_id": request_id, "actor": actor, "via": via, "client": client}


def new_request_id(given: str | None = None) -> str:
    """The caller's X-Request-ID when it is a plain token, else a new one."""
    if given and re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", given):
        return given
    return uuid.uuid4().hex[:16]


def context() -> dict[str, str]:
    return {k: v for k, var in _CONTEXT.items() if (v := var.get()) is not None}


def set_context(**values: str | None) -> list:
    """Set context values; returns tokens for `reset_context`."""
    return [_CONTEXT[k].set(v) for k, v in values.items()]


def reset_context(tokens: list) -> None:
    for t in reversed(tokens):
        t.var.reset(t)


# --- masking -----------------------------------------------------------------------------

MASK = "***"
_SECRET_KEY = re.compile(
    r"(pass(word|wd)?|secret|token|authorization|cookie|api[_-]?key|private[_-]?key|credential"
    r"|client[_-]?secret|^code$|_key$|^key$|signature|session)", re.IGNORECASE)
_SECRET_VALUE = re.compile(
    r"(Bearer\s+[A-Za-z0-9._~+/=-]+|skv_[A-Za-z0-9_-]+|sk-[A-Za-z0-9_-]{8,}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*)")
# keys that contain a secret-looking word but are counts or names, not secrets
_SAFE_KEYS = {"input_tokens", "output_tokens", "max_tokens", "tokens", "token_id", "token_name",
              "session_id", "chat_session_id", "key_file", "status_code"}


def redact(value: Any, key: str | None = None) -> Any:
    if key is not None and key not in _SAFE_KEYS and _SECRET_KEY.search(key):
        return MASK if value not in (None, "", [], {}) else value
    if isinstance(value, str):
        return _SECRET_VALUE.sub(lambda m: m.group(0)[:4] + MASK if m.group(0).startswith("skv_")
                                 else MASK, value)
    if isinstance(value, dict):
        return {k: redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value


# --- formatters --------------------------------------------------------------------------

_STD = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {"message", "asctime", "taskName"}


def _ts(record: logging.LogRecord) -> str:
    return datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z")


def record_fields(record: logging.LogRecord) -> dict[str, Any]:
    """The record as one flat dict (masked)."""
    default = "server" if record.name.startswith("uvicorn") else record.name.rsplit(".", 1)[-1]
    out: dict[str, Any] = {"ts": _ts(record), "level": record.levelname, "logger": record.name,
                           "event": getattr(record, "event", None) or default,
                           "msg": record.getMessage()}
    out |= context()
    for k, v in vars(record).items():  # the record's own fields win over the request context
        if k not in _STD and k not in ("event", "color_message") and not k.startswith("_"):
            out[k] = v
    if record.exc_info and record.exc_info[0] is not None:
        etype, evalue, tb = record.exc_info
        out["error"] = {"type": etype.__name__, "message": str(evalue),
                        "stack": "".join(traceback.format_exception(etype, evalue, tb))[-8000:]}
    return redact(out)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(record_fields(record), ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    """`2026-12-08T10:15:02.123Z INFO  simkivo_api.runner  run submitted  run_id=… [req …]`"""

    def format(self, record: logging.LogRecord) -> str:
        f = record_fields(record)
        extra = " ".join(f"{k}={v}" for k, v in f.items()
                         if k not in ("ts", "level", "logger", "event", "msg", "error"))
        line = f"{f['ts']} {f['level']:<7} {f['logger']}  {f['msg']}" + (f"  {extra}" if extra else "")
        if "error" in f:
            line += "\n" + f["error"]["stack"].rstrip()
        return line


# --- setup -------------------------------------------------------------------------------

FILES = {  # file -> (loggers, days kept)
    "api": (["simkivo_api", "simkivo_scheduler", "simkivo_cloud", "simkivo_llm", "simkivo_model",
             "uvicorn.error"], 14),
    "access": (["simkivo.access"], 7),
    "llm": (["simkivo.llm"], 30),
    "cloud": (["simkivo.cloud"], 90),
    "audit": (["simkivo.audit"], None),  # SIMKIVO_AUDIT_RETENTION_DAYS
}


def _flag(name: str, default: str = "0") -> bool:
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


def llm_content_enabled() -> bool:
    return _flag("SIMKIVO_LOG_LLM_CONTENT")


def audit_retention_days() -> int:
    return max(1, int(os.environ.get("SIMKIVO_AUDIT_RETENTION_DAYS", "365")))


def log_dir(data_dir: Path) -> Path:
    return Path(os.environ.get("SIMKIVO_LOG_DIR") or data_dir / "log")


def setup_logging(data_dir: Path) -> Path | None:
    """Configure logging for the server process; returns the log directory (None: console only)."""
    level = os.environ.get("SIMKIVO_LOG_LEVEL", "INFO").upper()
    files = _flag("SIMKIVO_LOG_FILES", "1")
    console_fmt = "json" if os.environ.get("SIMKIVO_LOG_FORMAT", "text") == "json" else "text"
    console_level = os.environ.get("SIMKIVO_LOG_CONSOLE_LEVEL", "WARNING" if files else level).upper()
    handlers: dict[str, dict] = {"console": {"class": "logging.StreamHandler", "formatter": console_fmt,
                                             "level": console_level}}
    loggers: dict[str, dict] = {}
    directory = None
    if files:
        directory = log_dir(data_dir)
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        for name, (names, days) in FILES.items():
            handlers[name] = {"class": "logging.handlers.TimedRotatingFileHandler",
                              "filename": str(directory / f"{name}.jsonl"), "when": "midnight",
                              "utc": True, "backupCount": days or audit_retention_days(),
                              "encoding": "utf-8", "formatter": "json", "level": "DEBUG"}
            for n in names:
                loggers[n] = {"handlers": [name, "console"], "level": level, "propagate": False}
    else:
        for names, _ in FILES.values():
            for n in names:
                loggers[n] = {"handlers": ["console"], "level": level, "propagate": False}
    # uvicorn's own access log is replaced by the access middleware
    loggers["uvicorn.access"] = {"handlers": [], "level": "WARNING", "propagate": False}
    logging.config.dictConfig({
        "version": 1, "disable_existing_loggers": False,
        "formatters": {"json": {"()": JsonFormatter}, "text": {"()": TextFormatter}},
        "handlers": handlers, "loggers": loggers,
        "root": {"handlers": ["console"], "level": level},
    })
    for f in directory.glob("*.jsonl*") if directory else ():
        f.chmod(0o600)
    _forward()
    return directory


forwarder = None  # the syslog forwarder of this process, if SIMKIVO_LOG_SYSLOG is set


def _forward() -> None:
    """Attach the syslog forwarder (SIMKIVO_LOG_SYSLOG) to the loggers of the kinds it sends."""
    global forwarder
    from . import syslog_forward

    if forwarder is not None:
        forwarder.stop()
    forwarder = syslog_forward.from_env()
    if forwarder is None:
        return
    for kind in forwarder.kinds:
        for name in FILES[kind][0]:
            logging.getLogger(name).addHandler(forwarder.handlers[kind])
    logging.getLogger(__name__).info(
        "forwarding %s logs to syslog %s", ",".join(forwarder.kinds), forwarder.url,
        extra={"event": "syslog.start"})
