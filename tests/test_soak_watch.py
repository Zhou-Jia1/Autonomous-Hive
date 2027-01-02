"""No real sleep or host power changes. Model scheduling gaps deterministically."""
import json

import pytest

from scripts.read_soak import summary
from scripts.soak_watch import observe, result_state, wait_for_commit


class Runner:
    def __init__(self, jump=0):
        self.now, self.jump, self.count = 0, jump, 0

    def sleep(self, seconds):
        self.now += seconds + self.jump
        self.jump = 0

    def read(self):
        self.count += 1
        return self.count if self.count == 3 else None

    def call(self, report, fn=None):
        return wait_for_commit(fn or self.read, report, clock=lambda: self.now, sleep=self.sleep, poll=1)


def test_uninterrupted_read_stops_immediately():
    runner, report = Runner(), {}
    assert runner.call(report) == 3
    assert runner.now == 2 and not report and result_state(report) == "passed"


def test_late_commit_is_identified_but_is_not_an_sla_pass():
    runner, report = Runner(3120), {}
    assert runner.call(report) == 3
    assert report == {"deadline_misses": 1, "late_commits": 1}
    assert result_state(report) == "degraded"


@pytest.mark.parametrize("jump,expected", [(0, 120), (3120, 3181)])
def test_timeout_is_bounded_even_with_no_recovery(jump, expected):
    runner, report = Runner(jump), {}
    with pytest.raises(TimeoutError):
        runner.call(report, lambda: None)
    assert runner.now == expected and report == {"deadline_misses": 1}


def test_only_one_grace_and_read_errors_propagate():
    runner, report = Runner(3120), {}
    def read():
        runner.jump = 3120
        return None
    with pytest.raises(TimeoutError):
        runner.call(report, read)
    assert runner.now == 6242
    with pytest.raises(ValueError):
        Runner().call({}, lambda: (_ for _ in ()).throw(ValueError("invalid")))


def test_gap_includes_failed_tail_and_prevents_false_positive(tmp_path):
    status = {"state": "passed", "started": "2026-12-13T00:00:00+00:00",
              "seconds": 30, "ended": "2026-12-13T00:00:31+00:00", "verified": 1,
              "readiness_failures": 0, "integrity": "ok"}
    def save():
        (tmp_path / "progress.json").write_text(json.dumps(status), encoding="utf8")
        return summary(tmp_path)
    (tmp_path / "samples.jsonl").write_text(json.dumps({
        "at": "2026-12-13T00:00:30+00:00", "verified": 1}) + "\n", encoding="utf8")
    assert save()["continuous_pass"]
    status["ended"] = "2026-12-13T00:50:30+00:00"
    report = save()
    assert not report["continuous_pass"]
    gap, = report["sample_gaps_over_90s_or_clock_reversals"]
    assert gap["terminal"] and gap["seconds"] == 3000
    assert observe(status, "2026-12-13T00:01:30+00:00") is None
    assert observe(status, "2026-12-12T23:59:59+00:00")["seconds"] == -1
    assert result_state(status) == "degraded"

