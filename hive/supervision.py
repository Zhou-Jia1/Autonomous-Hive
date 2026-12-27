"""Own periodic queue consumers, not the business operations they dispatch."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Poll:
    name: str
    step: Callable[[], Awaitable[object]]
    interval: float = 1.0
    busy_interval: float | None = None
    # Only opt in for purely async steps. Cancelling asyncio.to_thread does not
    # stop its underlying transaction or make it safe to close the store.
    cancel_safe: bool = False


@dataclass(slots=True)
class _Pulse:
    started: float
    success: float | None = None
    failures: int = 0
    recoveries: int = 0
    due: float = 0.0


class QueueSupervisor:
    """One owner per consumer. Keep ordered maintenance steps on one lane.

    Only the next poll is scheduled after a failure. This class never replays
    a claim, user command, model request or external write.
    """

    def __init__(self, *, clock=time.monotonic, stale_after=60.0, retry_base=1.0, retry_cap=30.0):
        self.clock = clock
        self.stale_after = stale_after
        self.retry_base, self.retry_cap = retry_base, retry_cap
        self._stop = asyncio.Event()
        self._pulses: dict[str, _Pulse] = {}
        self._owners: dict[str, asyncio.Task] = {}
        self._cancel_safe: set[asyncio.Task] = set()

    def start(self, *polls: Poll, branches: tuple[str, ...] = ()) -> asyncio.Task:
        names = {poll.name for poll in polls}.union(branches)
        if self._stop.is_set() or not polls or len(names) != len(polls) + len(branches) or names & self._owners.keys():
            raise RuntimeError("Invalid or duplicate queue registration")
        for name in names:
            self._pulses[name] = _Pulse(self.clock())
        task = asyncio.create_task(self._run(polls), name=f"hive:{polls[0].name}")
        if all(poll.cancel_safe for poll in polls):
            self._cancel_safe.add(task)
        self._owners.update(dict.fromkeys(names, task))
        return task

    async def _run(self, polls):
        while not self._stop.is_set():
            for poll in polls:
                if self._stop.is_set():
                    return
                await self.poll_once(poll)
            delay = min(self._pulses[poll.name].due for poll in polls) - self.clock()
            if delay > 0:
                try:
                    async with asyncio.timeout(delay):
                        await self._stop.wait()
                except TimeoutError:
                    pass
            else:
                await asyncio.sleep(0)

    async def poll_once(self, poll: Poll):
        """Run a top-level poll or a capacity-dependent branch with its own backoff."""
        pulse = self._pulses.get(poll.name) or _Pulse(self.clock())
        if self.clock() < pulse.due:
            return
        try:
            busy = await poll.step()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - fault boundary between independent consumers
            pulse.failures += 1
            delay = min(self.retry_cap, self.retry_base * 2 ** min(20, pulse.failures - 1))
            # Never put task data, URLs, credentials or exception text in these diagnostics.
            LOG.warning("Queue %s poll failed (%s), next poll in %.2fs",
                        poll.name, type(exc).__name__, delay)
        else:
            pulse.success = self.clock()
            if pulse.failures:
                pulse.recoveries += 1
                pulse.failures = 0
            delay = poll.busy_interval if busy and poll.busy_interval is not None else poll.interval
        pulse.due = self.clock() + delay

    def snapshot(self):
        now = self.clock()
        result = {}
        for name, pulse in self._pulses.items():
            last = pulse.success if pulse.success is not None else pulse.started
            if self._owners[name].done():
                state = "stopped"
            elif self._stop.is_set():
                state = "draining"
            elif now - last > self.stale_after:
                state = "stale"
            elif pulse.failures:
                state = "backoff"
            elif pulse.success is None:
                state = "starting"
            else:
                state = "ready"
            result[name] = {
                "state": state,
                "last_success_age_s": None if pulse.success is None else round(max(0, now - last), 3),
                "consecutive_failures": pulse.failures,
                "recoveries": pulse.recoveries,
                "retry_in_s": round(max(0, pulse.due - now), 3) if pulse.failures else None,
            }
        return result

    async def stop(self, *, grace=5.0):
        self._stop.set()
        tasks = set(self._owners.values())
        if tasks:
            # Let in-progress maintenance leave its transaction before closing the store.
            _, pending = await asyncio.wait(tasks, timeout=grace)
            for task in pending:
                if task in self._cancel_safe:
                    task.cancel()
                else:
                    LOG.warning("Waiting for an in-progress maintenance step to leave its transaction")
            await asyncio.gather(*tasks, return_exceptions=True)
