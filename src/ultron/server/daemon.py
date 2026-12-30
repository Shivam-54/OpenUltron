"""Register daemon state only after Uvicorn has opened its listening socket."""

from __future__ import annotations

import logging
import os
import socket
from typing import Any

import uvicorn

from ultron.cli.daemon_cmd import clear_server_state, record_server_state

_QUIET_POLL_PATHS = frozenset(
    {
        "/health",
        "/v1/info",
        "/v1/models",
        "/v1/savings",
        "/v1/ultron/actions",
        "/v1/ultron/bugbounty",
        "/v1/ultron/events",
        "/v1/ultron/health",
        "/v1/ultron/history",
        "/v1/ultron/presence",
        "/v1/ultron/stats",
    }
)


class _QuietPollFilter(logging.Filter):
    """Hide repetitive 200 OK UI polling lines while keeping failures and real requests."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or len(args) < 5:
            return True
        path = str(args[2]).split("?", 1)[0]
        try:
            status = int(args[4])
        except (TypeError, ValueError):
            return True
        return not (status == 200 and path in _QUIET_POLL_PATHS)


def _install_access_log_filter() -> None:
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _QuietPollFilter) for f in access_logger.filters):
        access_logger.addFilter(_QuietPollFilter())
    ultron_logger = logging.getLogger("ultron")
    try:
        from ultron.cli.log_config import SanitizingFormatter

        formatter: logging.Formatter = SanitizingFormatter(
            "%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S"
        )
    except Exception:
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S"
        )
    console_handlers = [
        h
        for h in ultron_logger.handlers
        if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
    ]
    if console_handlers:
        for h in console_handlers:
            h.setFormatter(formatter)
    else:
        handler = logging.StreamHandler()
        handler.setFormatter(formatter)
        ultron_logger.addHandler(handler)
    ultron_logger.propagate = False


class DaemonServer(uvicorn.Server):
    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        _install_access_log_filter()
        await super().startup(sockets=sockets)
        if not self.started:
            return
        listener = next(
            sock for server in self.servers for sock in (server.sockets or [])
        )
        host, port = listener.getsockname()[:2]
        try:
            record_server_state(os.getpid(), host, port)
        except Exception:
            # A second supervised server must not take over an existing live
            # daemon's entry. Close this listener and its application cleanly.
            await self.shutdown(sockets=sockets)
            raise


def run_server(app: Any, *, host: str, port: int, log_level: str = "info") -> None:
    server = DaemonServer(
        uvicorn.Config(app, host=host, port=port, log_level=log_level)
    )
    try:
        server.run()
    finally:
        # Includes startup failure: remove a parent-created pending entry, but
        # never an entry belonging to a different server process.
        clear_server_state(os.getpid())
