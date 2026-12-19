"""The command log that makes every sent response survive a restart (spec §2, §12).

The log is one file of framed records: 4 bytes of length, 4 bytes of CRC-32, then the
record's bytes. The first record is the reset body; each later one is a request whose
response was stored. A reset or an import replaces the whole file atomically.

Group commit: records are written (under the service's lock) in the order the state took
them, each with a sequence number; `wait(n)` returns once records up to n are fsync-ed.
One waiting thread fsyncs for every record written so far while the others wait for it,
so a burst of writes shares fsyncs. A response is sent only after `wait` for everything
written when it was made, so every response, read or write, rests on durable records,
and a torn last record was never answered and is cut off on recovery.
"""
from __future__ import annotations

import os
import struct
import threading
import zlib

HEADER = struct.Struct(">II")
NAME = "state.log"


def frame(record: bytes) -> bytes:
    """`record` with its length and checksum in front."""
    return HEADER.pack(len(record), zlib.crc32(record)) + record


class Log:
    """The log file in `directory`."""

    def __init__(self, directory: str):
        self.directory = directory
        self.path = os.path.join(directory, NAME)
        os.makedirs(directory, exist_ok=True)
        self.fd: int | None = None
        self.synced = threading.Condition()
        self.written = 0           # sequence number of the last record written
        self.durable = 0           # every record up to this one is fsync-ed
        self.syncing = False       # a thread is fsync-ing outside the condition

    def load(self) -> list[bytes]:
        """Every whole record, oldest first; a torn or corrupt tail is cut off the file."""
        try:
            with open(self.path, "rb") as file:
                data = file.read()
        except FileNotFoundError:
            data = b""
        records, at = [], 0
        while at + HEADER.size <= len(data):
            length, crc = HEADER.unpack_from(data, at)
            start, end = at + HEADER.size, at + HEADER.size + length
            if end > len(data) or zlib.crc32(data[start:end]) != crc:
                break
            records.append(data[start:end])
            at = end
        if at != len(data):
            with open(self.path, "r+b") as file:
                file.truncate(at)
                file.flush()
                os.fsync(file.fileno())
        self._open()
        return records

    def _open(self) -> None:
        self.close()
        self.fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)

    def close(self) -> None:
        """Close the file."""
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def append(self, record: bytes) -> int:
        """Write one record (not yet durable); its sequence number."""
        data = frame(record)
        written = os.write(self.fd, data)
        if written != len(data):
            raise OSError(f"short write to the log: {written} of {len(data)} bytes")
        with self.synced:
            self.written += 1
            return self.written

    def mark(self) -> int:
        """The sequence number of the last record written."""
        with self.synced:
            return self.written

    def wait(self, upto: int) -> None:
        """Return once every record up to `upto` is durable, fsync-ing them if no other
        thread is."""
        with self.synced:
            while self.durable < upto:
                if self.syncing:
                    self.synced.wait()
                    continue
                self.syncing, target, fd = True, self.written, self.fd
                self.synced.release()
                try:
                    os.fsync(fd)
                finally:
                    self.synced.acquire()
                    self.syncing = False
                    self.synced.notify_all()
                self.durable = max(self.durable, target)

    def replace(self, records: list[bytes]) -> None:
        """Make `records` the whole log, atomically and durably. Records written before it
        are superseded: whoever waits for them is released."""
        with self.synced:
            while self.syncing:
                self.synced.wait()
            partial = self.path + ".tmp"
            with open(partial, "wb") as file:
                file.write(b"".join(frame(r) for r in records))
                file.flush()
                os.fsync(file.fileno())
            os.replace(partial, self.path)
            folder = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
            self._open()
            self.durable = self.written
            self.synced.notify_all()
