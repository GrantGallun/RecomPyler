"""Validate live source snapshots without persisting OS handles or versions."""
import os

try:
    from _sha2 import sha256
except ImportError:
    from hashlib import sha256


MAX_WATCHED_SOURCES = 32


class _Reader:
    def __init__(self, adapter):
        self.stamp = adapter.source_stamp
        self.watch = getattr(adapter, "watch_source", None)
        self.config = getattr(adapter, "script_config", None)

    def __call__(self, path):
        return self.stamp(path)


def stamp_reader(enabled):
    if enabled and os.environ.get("RECOMPYLER_JIT") != "0":
        try:
            from _recompyler_adapter import adapter
            if hasattr(adapter, "source_stamp"):
                return _Reader(adapter)
        except (ImportError, OSError):
            pass
    return None


def subscribe(reader, path, directory=False):
    watch = getattr(reader, "watch", None)
    if watch is not None:
        try:
            return watch(path, directory)
        except OSError:
            pass
    return None


class SourceGuard:
    """A content snapshot plus optional one-shot change notification.

    Each token belongs to one path and one snapshot. An event can arrive
    during a read, so only a continuously covered interval earns reuse.
    """
    def __init__(self, path, source, reader=None, stamp=None, watch=None):
        self.path = path
        self.reader = reader
        self.stamp = stamp
        self.watch = watch
        self._monitor = reader if watch is not None else None
        self.text = isinstance(source, str)
        self.digest = self._digest(source.encode() if self.text else source)

    def _digest(self, raw):
        # Direct policy callers may pass text read with universal newlines.
        # CLI callers retain the exact original bytes.
        if self.text:
            raw = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        return sha256(raw).digest()

    @classmethod
    def read(cls, path, reader):
        watch = subscribe(reader, path)
        before = reader(path) if reader else None
        with open(path, "rb") as stream:
            raw = stream.read()
        if before is not None and (before[-1] != len(raw) or reader(path) != before):
            before = watch = None
        if watch is not None and not watch():
            # A broken watch cannot vouch for the bytes we just read.
            before = watch = None
        return raw, cls(path, raw, reader, before, watch)

    def matches(self):
        if self.watch is not None:
            if self.watch():
                return True
            self.watch = None
        elif self.stamp is not None:
            current = self.reader(self.path)
            if current is not None:
                return current == self.stamp

        # A notification, a lost subscription, or no reliable Windows version.
        # Subscribe before comparing, never after. Only a complete, matching
        # reread can arm the next interval. An old stamp cannot authorize it.
        self.stamp = None
        watch = subscribe(self._monitor, self.path)
        with open(self.path, "rb") as stream:
            if self._digest(stream.read()) != self.digest:
                return False
        if watch is not None:
            if not watch():
                return False
            self.watch = watch
        return True

    def stable(self):
        """Calibration spans multiple jobs. A break can hide an edit and undo."""
        if self.watch is not None:
            return self.watch()
        return self.matches()
