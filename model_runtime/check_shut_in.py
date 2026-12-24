"""
Is the runtime shut in? Runs on Linux as root, against the units of docker/systemd that are installed and started.

    sudo .venv/bin/python -m unittest -v model_runtime.check_shut_in

Nothing here is ever skipped: without Linux, root or the units every check fails. Each wall is also taken away once,
to see that the check notices. A check that passes without the wall would prove nothing.
"""

from __future__ import annotations

import grp
import json
import os
import pwd
import signal
import socket
import subprocess
import threading
import time
import unittest
from pathlib import Path

from model_runtime import caller, limits, place
from model_runtime.check_process import (
    DECLARED,
    FOLDER,
    ONE_COLUMN,
    TABLE_ORDER,
    checksum,
    greedy_model,
    slow_model,
)

UNIT = 'model-runtime.service'
UNIT_FILE = Path('/etc/systemd/system', UNIT)
SOCKET = '/run/model-runtime/runtime.sock'
OWN_FOLDERS = {'/tmp', '/var/tmp'}
DATABASES = ('/run/postgresql/.s.PGSQL.5432', '/run/redis/redis.sock')


def command(*words: str, check: bool = True) -> str:
    done = subprocess.run(words, check=False, capture_output=True, text=True, timeout=120)
    if check and done.returncode:
        raise AssertionError(f'{words}: {done.stdout}{done.stderr}')
    return done.stdout.strip()


def ask(message: dict, payload: bytes = b'', seconds: float = 90) -> dict:
    return caller.ask(SOCKET, message, payload, seconds=seconds)[0]


def restart() -> None:
    """Linux refuses many starts within seconds, which is right on a server, so the count starts again here."""
    command('systemctl', 'reset-failed', UNIT)
    command('systemctl', 'restart', UNIT)


def show(name: str) -> str:
    return command('systemctl', 'show', '--value', '-p', name, UNIT)


def group_file(name: str) -> str:
    return Path(f'/sys/fs/cgroup{show("ControlGroup")}', name).read_text()


def processes() -> dict[str, int]:
    """The parent and the child of the running unit."""
    parent = int(show('MainPID'))
    others = [int(pid) for pid in group_file('cgroup.procs').split() if int(pid) != parent]
    return {'parent': parent, **({'child': others[0]} if others else {})}


def settings_of(pid: int) -> set[str]:
    return {part.split('=')[0] for part in Path(f'/proc/{pid}/environ').read_text().split('\0') if part}


def setUpModule():
    if os.geteuid() != 0:
        raise AssertionError('Run this as root on Linux.')
    if command('systemctl', 'is-active', 'model-runtime.socket') != 'active':
        raise AssertionError('The socket unit is not running.')


class WallTests(unittest.TestCase):
    """Runs ``try_to_leave`` under the same unit file, whole and with single lines taken out."""

    @classmethod
    def setUpClass(cls):
        cls.listeners = [socket.create_server(('127.0.0.1', 0))]
        cls.port = str(cls.listeners[0].getsockname()[1])
        for path in DATABASES:  # Stand in for PostgreSQL and Redis, and open to everybody on the machine.
            Path(path).parent.mkdir(exist_ok=True)
            Path(path).parent.chmod(0o755)
            Path(path).unlink(missing_ok=True)
            listener = socket.socket(socket.AF_UNIX)
            listener.bind(path)
            listener.listen(16)
            os.chmod(path, 0o777)  # nosec B103 - Open on purpose: only the walls may keep the runtime out.
            cls.listeners.append(listener)
        cls.number = 0

    @classmethod
    def tearDownClass(cls):
        for listener in cls.listeners:
            listener.close()
        for path in DATABASES:
            Path(path).unlink(missing_ok=True)

    def attempt(self, *without: str) -> dict:
        type(self).number += 1
        name = f'model-runtime-attempt-{self.number}.service'
        lines, left_out = [], set()
        for line in UNIT_FILE.read_text().splitlines():
            key = line.split('=')[0]
            if key in without:
                left_out.add(key)
            elif key in ('Requires', 'After', 'Restart', 'RestartSec'):
                pass
            elif key == 'ExecStart':
                program = line.partition('-m model_runtime')[0]
                lines += [f'{program}-m model_runtime.try_to_leave {self.port} {" ".join(DATABASES)}', 'Type=oneshot']
            else:
                lines.append(line)
        self.assertEqual(left_out, set(without), 'The unit file does not have this wall.')
        file = Path('/run/systemd/system', name)
        file.parent.mkdir(exist_ok=True)
        file.write_text('\n'.join(lines) + '\n')
        try:
            command('systemctl', 'daemon-reload')
            command('systemctl', 'start', name)
            command('journalctl', '--sync')
            printed = command('journalctl', '-u', name, '-o', 'cat', '--no-pager')
        finally:
            file.unlink()
            command('systemctl', 'daemon-reload')
        found = [line for line in printed.splitlines() if line.startswith('{')]
        self.assertTrue(found, printed)
        print(f'without {without or "nothing"}: {found[-1]}', flush=True)
        return json.loads(found[-1])

    def test_nothing_gets_out(self):
        found = self.attempt()
        self.assertFalse(found['internet'])
        self.assertFalse(found['this_machine'])
        self.assertEqual(found['sockets'], [])
        self.assertLessEqual(set(found['writes']), OWN_FOLDERS)
        self.assertLessEqual(set(found['settings']), place.KNOWN_SETTINGS)
        self.assertEqual(found['user'], pwd.getpwnam('model-runtime').pw_uid)
        self.assertFalse(found['more_rights'])

    def test_a_private_network_alone_leaves_the_databases_open(self):
        found = self.attempt('RestrictAddressFamilies', 'TemporaryFileSystem')
        self.assertEqual(found['sockets'], list(DATABASES))
        self.assertFalse(found['internet'] or found['this_machine'])

    def test_no_sockets_is_enough_alone(self):
        found = self.attempt('PrivateNetwork', 'TemporaryFileSystem')
        self.assertFalse(found['internet'] or found['this_machine'] or found['sockets'])

    def test_an_empty_run_folder_is_enough_alone_for_the_databases(self):
        self.assertEqual(self.attempt('RestrictAddressFamilies')['sockets'], [])

    def test_without_the_network_walls_the_check_sees_the_network(self):
        found = self.attempt('PrivateNetwork', 'RestrictAddressFamilies')
        self.assertTrue(found['this_machine'])
        self.assertTrue(found['internet'], 'This machine has no internet, so the check for it proves nothing here.')

    def test_without_the_file_walls_the_check_sees_a_place_to_write(self):
        found = self.attempt('InaccessiblePaths', 'ProtectSystem')
        self.assertGreater(set(found['writes']), OWN_FOLDERS)


class RunningUnitTests(unittest.TestCase):
    def setUp(self):
        restart()
        self.assertNotIn('error', ask({'do': 'about'}))

    def load(self, data: bytes) -> dict:
        return ask({'do': 'load', 'sha256': checksum(data)}, data)

    def assert_still_serves(self, parent: int):
        self.assertNotIn('error', self.load(TABLE_ORDER))
        self.assertEqual(processes()['parent'], parent, 'The parent was started again.')

    def test_it_says_itself_that_it_is_shut_in(self):
        found = ask({'do': 'inspect', 'sha256': checksum(TABLE_ORDER), 'declared': DECLARED, 'max_rows': 10}, TABLE_ORDER)
        self.assertNotIn('error', found)
        self.assertEqual(found['place'], dict.fromkeys(place.look(), True))

    def test_no_secret_in_the_settings(self):
        for name, pid in processes().items():
            with self.subTest(process=name):
                self.assertLessEqual(settings_of(pid), place.KNOWN_SETTINGS)
        text = UNIT_FILE.read_text()
        for word in ('\nEnvironmentFile', '\nPassEnvironment', '\nLoadCredential', '\nSetCredential'):
            self.assertNotIn(word, text)

    def test_a_secret_of_the_whole_machine_is_noticed_and_never_reaches_the_model(self):
        command('systemctl', 'set-environment', 'MADE_UP_SECRET=1')
        try:
            restart()
            self.assertFalse(ask({'do': 'about'})['place']['no_secrets'])
            self.assertNotIn('MADE_UP_SECRET', settings_of(processes()['child']))
        finally:
            command('systemctl', 'unset-environment', 'MADE_UP_SECRET')

    def test_the_memory_limit(self):
        parent = processes()['parent']
        data = greedy_model()
        found = ask({'do': 'inspect', 'sha256': checksum(data), 'declared': ONE_COLUMN, 'max_rows': 1}, data)
        self.assertEqual(found['error'], 'stopped')
        events = dict(line.split() for line in group_file('memory.events').splitlines())
        self.assertGreater(int(events['oom_kill']), 0)
        limit = int(group_file('memory.max'))
        self.assertEqual(int(group_file('memory.swap.max')), 0)
        self.assertLessEqual(int(group_file('memory.peak')), limit)
        self.assert_still_serves(parent)

    def test_the_time_limit_ends_the_child(self):
        data = slow_model()
        self.assertNotIn('error', self.load(data))
        before = processes()
        started = time.monotonic()
        question = {
            'do': 'run', 'sha256': checksum(data), 'inputs': [['x', [1, 1]]], 'max_rows': limits.ROWS, 'time_ms': 500
        }
        self.assertEqual(ask(question, caller.to_bytes([1]))['error'], 'time_limit')
        self.assertLess(time.monotonic() - started, 5)
        self.assertFalse(Path(f'/proc/{before["child"]}').exists())
        self.assert_still_serves(before['parent'])

    def test_a_child_that_is_killed(self):
        self.load(TABLE_ORDER)
        before = processes()
        os.kill(before['child'], signal.SIGKILL)
        time.sleep(1)  # Until the kernel has ended it.
        self.assert_still_serves(before['parent'])

        data = slow_model()
        self.load(data)
        timer = threading.Timer(1, lambda: os.kill(processes()['child'], signal.SIGKILL))
        timer.start()
        question = {
            'do': 'run', 'sha256': checksum(data), 'inputs': [['x', [1, 1]]], 'max_rows': 1, 'time_ms': limits.TIME_MS
        }
        self.assertEqual(ask(question, caller.to_bytes([1]))['error'], 'stopped')
        timer.join()
        self.assert_still_serves(before['parent'])

    def test_only_the_group_of_the_website_may_ask(self):
        program = (
            f'import sys; sys.path.insert(0, {str(FOLDER)!r}); from model_runtime import caller; '
            f'print(caller.ask({SOCKET!r}, {{"do": "about"}}, seconds=30)[0]["library"])'
        )
        python = str(Path(FOLDER, '.venv/bin/python'))
        nobody = pwd.getpwnam('nobody').pw_uid

        def ask_as(*groups: int) -> int:
            return subprocess.run(
                [python, '-c', program], user=nobody, group=pwd.getpwnam('nobody').pw_gid, extra_groups=groups,
                check=False, capture_output=True, timeout=60,
            ).returncode

        self.assertEqual(ask_as(grp.getgrnam('model-callers').gr_gid), 0)
        self.assertNotEqual(ask_as(), 0)


if __name__ == '__main__':
    unittest.main()
