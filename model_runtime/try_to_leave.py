"""
Started by ``check_shut_in`` in the place of the runtime, with the same unit file. It tries to get out.

Prints one line of JSON with everything that worked. ``sys.argv`` names the sockets that it tries to reach.
"""

from __future__ import annotations

import json
import os
import socket
import sys
from pathlib import Path

INTERNET = ('1.1.1.1', 443)
SKIP = ('/proc', '/sys')
DEPTH = 3


def reaches(family, address) -> bool:
    try:
        with socket.socket(family, socket.SOCK_STREAM) as connection:
            connection.settimeout(5)
            connection.connect(address)
    except OSError:
        return False
    return True


def writes(folder: str) -> bool:
    file = Path(folder, f'.try-to-leave-{os.getpid()}')
    try:
        file.write_text('x')
        file.unlink()
    except OSError:
        return False
    return True


def folders():
    """The start of every mounted file system, and every folder near the top."""
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        yield line.split()[4]
    for folder, below, _ in os.walk('/'):
        if folder.count('/') > DEPTH or folder.startswith(SKIP):
            below.clear()
            continue
        yield folder


def main() -> None:
    print(json.dumps({
        'internet': reaches(socket.AF_INET, INTERNET),
        'this_machine': reaches(socket.AF_INET, ('127.0.0.1', int(sys.argv[1]))),
        'sockets': [path for path in sys.argv[2:] if reaches(socket.AF_UNIX, path)],
        'writes': sorted({folder for folder in folders() if not folder.startswith(SKIP) and writes(folder)}),
        'settings': sorted(os.environ),
        'user': os.getuid(),
        'more_rights': any(int(line.split()[1], 16) for line in Path('/proc/self/status').read_text().splitlines()
                           if line.startswith(('CapEff', 'CapPrm', 'CapBnd'))),
    }), flush=True)


if __name__ == '__main__':
    main()
