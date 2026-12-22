"""Synchronous client for one private RecomPyler native worker.

    with NativeEngine("recompyler.exe") as engine:
        result = engine.run("calculate.py", ["42"], cwd=project)
        if result.returncode == 0:
            print(result.stdout.decode())

Use only trusted scripts. A fresh fallback process isolates application state
but still has the caller's OS permissions. The worker inherits the environment
at creation unless a replacement environment mapping is supplied.
"""
from collections import namedtuple
from itertools import chain
import os
import struct
import subprocess
from threading import Lock, Timer, TIMEOUT_MAX


_REQUEST = struct.Struct("<4sII")
_REPLY = struct.Struct("<4sIIII")
_ROUTES = ("child", "native", "reused", "error")
_MAX_REQUEST = 1 << 20
_MAX_OUTPUT = 16 << 20

EngineResult = namedtuple("EngineResult", "returncode stdout stderr route")


def _request(script, args, cwd):
    if isinstance(args, (str, bytes)):
        raise TypeError("args must be an iterable of argument strings")
    directory = os.getcwd() if cwd is None else os.path.abspath(cwd)
    path = os.path.abspath(os.path.join(directory, script))
    frame = bytearray(_REQUEST.size)
    for count, value in enumerate(chain((directory, path), args), 1):
        value = os.fspath(value)
        if not isinstance(value, str):
            raise TypeError("engine paths and arguments must be text")
        if "\0" in value:
            raise ValueError("engine paths and arguments cannot contain NUL")
        if count > 4096 or len(value) >= _MAX_REQUEST:
            raise ValueError("engine request exceeds the protocol limits")
        frame.extend(value.encode("utf-8"))
        frame.append(0)
        if len(frame) - _REQUEST.size > _MAX_REQUEST:
            raise ValueError("engine request exceeds 1 MiB")
    _REQUEST.pack_into(frame, 0, b"RPE1", len(frame) - _REQUEST.size, count)
    return frame


def _receive(stream):
    def read(size):
        # Popen's blocking buffered reader fills the request unless it sees EOF.
        data = stream.read(size)
        if len(data) != size:
            raise ConnectionError("native worker closed its output during a request")
        return data

    magic, status, route, out, err = _REPLY.unpack(read(_REPLY.size))
    if magic != b"RPR1" or route >= len(_ROUTES) or max(out, err) > _MAX_OUTPUT:
        raise ConnectionError("invalid native worker response")
    return EngineResult(status, read(out), read(err), _ROUTES[route])


class NativeEngine:
    """Serialize jobs on one worker. Close with a context manager or close().

    Each run returns an EngineResult with an unsigned Windows exit code,
    stdout and stderr bytes, and a route of 'native', 'reused', 'child' or
    'error'. A protocol failure permanently closes the connection. A job may
    already have executed, so the client never retries it.
    """

    def __init__(self, launcher, *, env=None):
        self._lock = Lock()
        self._closed = False
        self._worker = subprocess.Popen([launcher, "engine"], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, env=env)

    @property
    def pid(self):
        return self._worker.pid

    def run(self, script, args=(), *, cwd=None, timeout=None):
        """Run script with text arguments, resolving relative scripts from cwd.

        An optional timeout in seconds covers the exchange with the worker
        after this job acquires the lock. Expiry terminates the worker and
        raises TimeoutError. Create a new engine to submit more work.
        """
        frame = _request(script, args, cwd)
        if timeout is not None:
            timeout = float(timeout)
            if not 0 <= timeout <= TIMEOUT_MAX:
                raise ValueError("timeout must be a nonnegative supported interval")
        with self._lock:
            if self._closed:
                raise RuntimeError("native engine is closed")
            worker = self._worker
            if timeout is not None:
                expired = False

                def expire():
                    nonlocal expired
                    expired = True
                    # Do not take the request lock or close a buffered pipe
                    # here. Killing its peer releases a blocked write or read.
                    worker.kill()

                timer = Timer(timeout, expire)
            try:
                if timeout is not None:
                    if timeout == 0:
                        raise TimeoutError("native engine request timed out")
                    timer.start()
                try:
                    worker.stdin.write(frame)
                    worker.stdin.flush()
                    return _receive(worker.stdout)
                finally:
                    if timeout is not None:
                        # Cancellation alone may race an already running callback.
                        timer.cancel()
                        timer.join()
                        if expired:
                            raise TimeoutError("native engine request timed out")
            except BaseException as exc:
                # Even an interrupted read can leave a partial response.
                self._shutdown(abort=True)
                if isinstance(exc, OSError) and not isinstance(exc, (ConnectionError, TimeoutError)):
                    raise ConnectionError("native worker communication failed") from exc
                raise

    def _shutdown(self, *, abort):
        self._closed = True
        worker = self._worker
        if abort:
            worker.kill()
        try:
            worker.stdin.close()
        except BrokenPipeError:
            pass
        finally:
            worker.stdout.close()
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()

    def close(self):
        """Finish any active request and shut down the worker."""
        with self._lock:
            if not self._closed:
                self._shutdown(abort=False)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

