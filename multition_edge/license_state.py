"""
What the appliance must remember between checks of a license: the latest time its clock ever had, when it last
reached Multition, and what Multition refused. Without it a clock that is set back would make a license last forever.

The file is on the client's own machine, so it stops mistakes and simple tricks, not somebody who changes the program.
Every problem with the file refuses the analysis.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

LATEST_TIME = 'latest_time'
DEVICE_REFUSED = 'device_refused'
CONTACT = 'contact:'  # followed by the license key
LICENSE_REFUSED = 'license_refused:'  # followed by the license key

# A clock that is corrected over the network may step back a little.
CLOCK_TOLERANCE = timedelta(minutes=5)

DAMAGED = 'The license state file of this device cannot be used. Sync with Multition to create it again.'
CLOCK_SET_BACK = (
    'The clock of this device shows an earlier time than before. Set the correct date and time, then sync with Multition.'
)
CLOCK_BEFORE_ISSUE = (
    'The clock of this device shows a time before this license was issued. Set the correct date and time.'
)
ISSUE_DATE_UNREADABLE = 'The license has no usable issue date. Ask Multition to reissue it.'
UNTIL_CLEARED = 'The analysis stays off until a sync with Multition clears this.'


def read_time(raw: Any) -> datetime:
    """A time with a time zone, or ValueError."""
    try:
        moment = datetime.fromisoformat(raw.replace('Z', '+00:00'))
        return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)
    except (AttributeError, TypeError, OverflowError) as exc:
        raise ValueError('Not a time.') from exc


class LicenseState:
    """A small SQLite file beside the usage queue. The server and the `sync` command may use it at the same time."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    @classmethod
    def beside(cls, telemetry_db: str | Path) -> 'LicenseState':
        return cls(Path(telemetry_db).with_name('edge_license_state.sqlite3'))

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=10, isolation_level=None)
        try:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute('CREATE TABLE IF NOT EXISTS license_state (name TEXT PRIMARY KEY, value TEXT NOT NULL)')
            yield conn
            conn.execute('COMMIT')
        finally:
            conn.close()  # without COMMIT nothing is changed

    def problem(self, license_key: str, issued_at: Any, grace_days: int, now: datetime) -> str:
        """Why this license may not be used now, or an empty text. Also remembers the time."""
        try:
            with self._open() as conn:
                rows = dict(conn.execute('SELECT name, value FROM license_state'))
                latest = read_time(rows[LATEST_TIME]) if LATEST_TIME in rows else None
                if latest is None or now > latest:
                    _write(conn, LATEST_TIME, now.isoformat())
                contact = read_time(rows[CONTACT + license_key]) if CONTACT + license_key in rows else None
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return DAMAGED

        if DEVICE_REFUSED in rows:
            return f'{rows[DEVICE_REFUSED]} {UNTIL_CLEARED}'
        if LICENSE_REFUSED + license_key in rows:
            return f'Multition refused this license: {rows[LICENSE_REFUSED + license_key]} {UNTIL_CLEARED}'
        if latest is not None:
            if now < latest - CLOCK_TOLERANCE:
                return CLOCK_SET_BACK
            now = max(now, latest)
        return grace_problem(issued_at, contact, grace_days, now)

    def remember(self, changes: dict[str, str | None], *, complete: bool) -> None:
        """
        Save what Multition answered. None deletes an entry. A damaged file is replaced only when the answers are
        ``complete``, because a new file has forgotten every earlier refusal.
        """
        try:
            self._apply(changes)
        except sqlite3.OperationalError:
            raise  # busy, or no right to write: the file itself may be fine
        except (sqlite3.DatabaseError, ValueError, TypeError):
            if not complete:
                raise
            self.path.unlink()
            Path(f'{self.path}-journal').unlink(missing_ok=True)
            self._apply(changes)

    def _apply(self, changes: dict[str, str | None]) -> None:
        with self._open() as conn:
            for name, value in conn.execute('SELECT name, value FROM license_state').fetchall():
                if name == LATEST_TIME or name.startswith(CONTACT):
                    read_time(value)  # ValueError when the file is damaged
            for name, value in changes.items():
                if value is None:
                    conn.execute('DELETE FROM license_state WHERE name = ?', (name,))
                else:
                    _write(conn, name, value)


def _write(conn: sqlite3.Connection, name: str, value: str) -> None:
    conn.execute('INSERT OR REPLACE INTO license_state (name, value) VALUES (?, ?)', (name, value))


def grace_problem(issued_at: Any, contact: datetime | None, grace_days: int, now: datetime) -> str:
    """Why the time without contact is too long, or an empty text. Without any contact it runs from the issue date."""
    try:
        since = read_time(issued_at)
    except ValueError:
        return ISSUE_DATE_UNREADABLE
    if now < since - CLOCK_TOLERANCE:
        return CLOCK_BEFORE_ISSUE
    # A contact in the future was saved while the clock was wrong.
    if contact is not None and contact <= now + CLOCK_TOLERANCE:
        since = max(since, contact)
    if now - since > timedelta(days=grace_days):
        return (
            f'This device has not reached Multition for more than {grace_days} days, the limit of this license. '
            'Connect it and sync with Multition.'
        )
    return ''
