"""
Two ways to start.

- ``python -m model_runtime``: Linux, under systemd. systemd opens the socket and hands it over.
- ``python -m model_runtime --development``: on a developer's computer, on 127.0.0.1 and with a word that is valid
  for one start. It keeps the time limit, but nothing shuts the process in. Never use it on a server.
"""

from __future__ import annotations

import os
import secrets
import socket
import sys

from model_runtime import place
from model_runtime.parent import Parent

FIRST_HANDED_OVER = 3  # The number of the first open file that systemd hands over.


def main(arguments: list[str]) -> int:
    if arguments == ['--development']:
        return _development()
    if arguments:
        print(__doc__, file=sys.stderr)
        return 2
    if os.environ.get('LISTEN_PID') != str(os.getpid()) or os.environ.get('LISTEN_FDS') != '1':
        print('Start this with its systemd socket unit, or with --development on your own computer.', file=sys.stderr)
        return 2
    found = place.look()
    print('Place:', found, flush=True)
    if not all(found.values()):
        print(
            'NOT SHUT IN. Folders that can be written:', place.writable_folders(), 'Settings:', place.unknown_settings(),
            flush=True,
        )
    with socket.socket(fileno=FIRST_HANDED_OVER) as listener:
        if listener.family != socket.AF_UNIX:
            print('The socket has to be a file, not a network address.', file=sys.stderr)
            return 2
        Parent(listener, found).serve()
    return 0


def _development() -> int:
    word = secrets.token_urlsafe(24)
    with socket.create_server(('127.0.0.1', 0)) as listener:
        port = listener.getsockname()[1]
        print('Development only: the time limit works, but the model is NOT shut in.', flush=True)
        print(f'AI_RUNTIME=tcp:127.0.0.1:{port}:{word}', flush=True)
        Parent(listener, place.look(), word).serve()
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(0)
