"""
Is this process really shut in? It tries, instead of trusting the settings.

The answer goes to the site with every look at a model file. The site counts a gate only when all of it is true.
"""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

# What systemd and this package set themselves. Any other name could carry something that belongs to the site.
KNOWN_SETTINGS = {
    'HOME', 'INVOCATION_ID', 'JOURNAL_STREAM', 'LANG', 'LC_CTYPE', 'LISTEN_FDNAMES', 'LISTEN_FDS', 'LISTEN_PID',
    'LISTEN_PIDFDID', 'LOGNAME', 'MANAGERPIDFDID', 'MEMORY_PRESSURE_WATCH', 'MEMORY_PRESSURE_WRITE',
    'ORT_DISABLE_TELEMETRY', 'PATH', 'PYTHONDONTWRITEBYTECODE', 'SHELL', 'SYSTEMD_EXEC_PID', 'USER',
}
# Folders that a program could write to if the unit did not forbid it. Its own temporary folder is not one of them.
FOLDERS = ('/', '/dev/shm', '/etc', '/home', '/opt', '/root', '/run', '/run/lock', '/srv', '/usr', '/var', '/var/lib')


def look() -> dict[str, bool]:
    if not sys.platform.startswith('linux'):
        return dict.fromkeys(('no_internet', 'no_sockets', 'no_writing', 'no_secrets', 'memory_limit'), False)
    return {
        'no_internet': not _opens(socket.AF_INET) and not _opens(socket.AF_INET6) and not other_networks(),
        'no_sockets': not _opens(socket.AF_UNIX),
        'no_writing': not writable_folders(),
        'no_secrets': not unknown_settings(),
        'memory_limit': memory_limit() is not None,
    }


def _opens(family) -> bool:
    try:
        socket.socket(family, socket.SOCK_STREAM).close()
    except OSError:
        return False
    return True


def other_networks() -> list[str]:
    """Network devices besides the one that only reaches this machine."""
    names = [line.split(':')[0].strip() for line in Path('/proc/net/dev').read_text().splitlines()[2:]]
    return [name for name in names if name != 'lo']


def writable_folders() -> list[str]:
    here = Path(__file__).resolve().parent
    return [str(folder) for folder in (*FOLDERS, here, here.parent) if _writes(Path(folder))]


def _writes(folder: Path) -> bool:
    file = folder / f'.model-runtime-{os.getpid()}'
    try:
        file.touch(exist_ok=False)
    except OSError:
        return False
    file.unlink()
    return True


def unknown_settings() -> list[str]:
    return sorted(set(os.environ) - KNOWN_SETTINGS)


def memory_limit() -> int | None:
    """The hard limit of the unit in bytes."""
    try:
        group = Path('/proc/self/cgroup').read_text().strip().rpartition('::')[2]
        limit = Path(f'/sys/fs/cgroup{group}/memory.max').read_text().strip()
    except OSError:
        return None
    return None if limit == 'max' else int(limit)
