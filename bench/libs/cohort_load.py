"""Record transient correctness load throughout long timing cohorts."""
from threading import Event,Thread
from .timing_runner import test_processes


class LoadWatch:
    def __init__(self,poll=test_processes,interval=10):
        self.poll=poll;self.interval=interval;self.seen={};self.stop=Event();self.error=None
    @property
    def observed(self):return list(self.seen.values())
    def record(self):
        for row in self.poll():self.seen[row['ProcessId']]=row
    def __enter__(self):
        self.record()
        def watch():
            try:
                while not self.stop.wait(self.interval):self.record()
            except BaseException as error:self.error=error
        self.thread=Thread(target=watch,daemon=True);self.thread.start();return self
    def __exit__(self,*error):
        self.stop.set();self.thread.join(timeout=20)
        if self.thread.is_alive():raise RuntimeError('correctness-load sampler did not stop')
        if self.error is not None:raise self.error
        self.record()
