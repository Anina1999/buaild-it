"""The command log that makes every sent response survive a restart (spec §2, §12).

The log is one file of framed records: 4 bytes of length, 4 bytes of CRC-32, then the
record's bytes. The first record is the reset body; each later one is a request whose
response was stored. A record is written and fsync-ed before its response is sent, so a
torn last record was never answered and is cut off on recovery. A reset or an import
replaces the whole file atomically.
"""
from __future__ import annotations

import os
import struct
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

    def append(self, record: bytes) -> None:
        """Write one record and make it durable."""
        data = frame(record)
        written = os.write(self.fd, data)
        if written != len(data):
            raise OSError(f"short write to the log: {written} of {len(data)} bytes")
        os.fsync(self.fd)

    def replace(self, records: list[bytes]) -> None:
        """Make `records` the whole log, atomically."""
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
