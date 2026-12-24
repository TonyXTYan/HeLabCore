"""One thing at a time: a request that reads a run or computes is a job, done in order by one thread.

A reply waits for its job for a while; after that the agent gets the job's ID and asks again. Finished jobs are kept in
memory, the newest ``KEPT`` or ``KEPT_BYTES``."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import logging
import secrets
import threading
import time
from typing import Any

from helab.headless.errors import HeadlessError

WAITING = 4
KEPT = 20
KEPT_BYTES = 200 * 2 ** 20
LOG = logging.getLogger("helab.agent")
Work = Callable[[threading.Event, Callable[[Mapping[str, Any]], None]], Any]


@dataclass(eq=False)
class Job:
    """One request being worked on.

    Attributes:
        id: What the agent asks for it by.
        needs: What must stay allowed for it: allowed folders' IDs and script folders' names.
        work: What it does.
        state: ``waiting``, ``running``, ``completed`` or ``failed``.
        result: What ``work`` gave.
        error: Why it failed.
        progress: What the loader said last.
        reason: Why it was stopped, where the agent didn't ask for that.
    """
    id: str
    needs: frozenset[str]
    work: Work
    state: str = "waiting"
    result: Any = None
    error: HeadlessError | None = None
    progress: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    started: float = 0.0
    bytes: int = 0
    cancel: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)


class Jobs:
    """The queue and what is kept of it. ``size`` says how many bytes a result takes."""

    def __init__(self, size: Callable[[Any], int] = lambda result: 0) -> None:
        self._size = size
        self._jobs: dict[str, Job] = {}
        self._change = threading.Condition()
        self._closed = False
        self._thread = threading.Thread(target=self._loop, name="agent jobs", daemon=True)
        self._thread.start()

    def add(self, work: Work, needs: frozenset[str] = frozenset()) -> Job:
        """Put ``work`` in the queue. ``HeadlessError`` when it is full."""
        with self._change:
            if self._closed:
                raise HeadlessError("cancelled", "The server is closing.")
            waiting = [job.id for job in self._jobs.values() if job.state == "waiting"]
            if len(waiting) >= WAITING:
                raise HeadlessError("bad_request", f"{WAITING} requests are waiting already. Get or cancel one first.", {"jobs": waiting})
            job = Job("j" + secrets.token_hex(4), needs, work)
            self._jobs[job.id] = job
            self._change.notify_all()
        return job

    def find(self, identifier: str) -> Job:
        """The job. ``HeadlessError`` when there is none (any more)."""
        with self._change:
            job = self._jobs.get(identifier)
        if job is None:
            raise HeadlessError("not_found", f"There is no such job. The newest {KEPT} are kept while this server runs: ask again.")
        return job

    def stop(self, job: Job, reason: str = "") -> None:
        """Cancel a job; one that has finished stays as it is."""
        with self._change:
            job.reason = job.reason or reason
            job.cancel.set()
            if job.state == "waiting":
                self._finish(job, None, HeadlessError("cancelled", reason or "It was cancelled."))

    def forget(self, allowed: Callable[[frozenset[str]], bool], reason: str) -> None:
        """Stop every job, and drop every result, whose folders aren't ``allowed`` any more."""
        with self._change:
            for job in [job for job in self._jobs.values() if not allowed(job.needs)]:
                if job.done.is_set():
                    job.result, job.error, job.state, job.bytes = None, HeadlessError("not_found", reason), "failed", 0
                else:
                    self.stop(job, reason)

    def end(self) -> None:
        """Stop everything and take no more. Doesn't wait."""
        with self._change:
            self._closed = True
            for job in list(self._jobs.values()):
                if not job.done.is_set():
                    self.stop(job, "The server is closing.")
            self._change.notify_all()

    def close(self) -> None:
        """``end``, and wait for it."""
        self.end()
        self._thread.join(10.0)

    def _loop(self) -> None:
        while True:
            with self._change:
                while not (job := next((item for item in self._jobs.values() if item.state == "waiting"), None)):
                    if self._closed:
                        return
                    self._change.wait()
                job.state, job.started = "running", time.monotonic()
            result, error = None, None
            try:
                result = job.work(job.cancel, job.progress.update)
            except HeadlessError as failed:
                error = failed
            except Exception:
                LOG.exception("An agent's request failed")
                error = HeadlessError("failed", "HeLab itself failed at this; its log says more.")
            with self._change:
                if job.reason:  # (Also when it had just finished: what isn't allowed any more isn't given.)
                    result, error = None, HeadlessError("cancelled", job.reason)
                self._finish(job, result, error)

    def _finish(self, job: Job, result: Any, error: HeadlessError | None) -> None:
        job.result, job.error, job.state = result, error, "failed" if error else "completed"
        job.bytes = self._size(result) if error is None else 0
        job.done.set()
        self._jobs[job.id] = self._jobs.pop(job.id)  # (Kept in the order they finished.)
        finished = [item for item in self._jobs.values() if item.done.is_set()]
        while len(finished) > KEPT or len(finished) > 1 and sum(item.bytes for item in finished) > KEPT_BYTES:
            del self._jobs[finished.pop(0).id]
