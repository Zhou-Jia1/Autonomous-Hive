"""Audit coverage separately from the probe's last known readiness."""
from datetime import datetime
import argparse
import json
from pathlib import Path

if __package__:
    from .soak_watch import sample_gap
else:
    from soak_watch import sample_gap


def summary(folder: Path):
    status = json.loads((folder / "progress.json").read_text("utf8"))
    samples = []
    with (folder / "samples.jsonl").open(encoding="utf8") as stream:
        for line in stream:
            if line.endswith("\n"):
                samples.append(json.loads(line))
    times = [datetime.fromisoformat(status["started"])]
    gaps = []
    segment = times[0]
    longest = 0.0
    for row in samples:
        stamp = datetime.fromisoformat(row["at"])
        gap = sample_gap(times[-1].isoformat(), row["at"])
        if gap:
            gaps.append(gap)
            segment = stamp
        longest = max(longest, (stamp - segment).total_seconds())
        times.append(stamp)
    if status.get("ended"):
        gap = sample_gap(times[-1].isoformat(), status["ended"])
        if gap:
            gaps.append({**gap, "terminal": True})
    complete = (status["state"] == "passed" and status.get("integrity") == "ok"
                and not status.get("deadline_misses") and not status.get("sample_gaps")
                and not status["readiness_failures"] and not gaps and len(samples) > 0
                and samples[-1]["verified"] == status["verified"]
                and longest >= status["seconds"] - 1)
    return {"probe_state": status["state"], "continuous_pass": complete,
            "last_sample": times[-1].isoformat(), "verified": status["verified"],
            "readiness_failures": status["readiness_failures"], "samples": len(samples),
            "deadline_misses": status.get("deadline_misses"), "late_commits": status.get("late_commits"),
            "peak_rss_mb": status.get("peak_rss_mb"), "longest_sampled_segment_s": longest,
            "sample_gaps_over_90s_or_clock_reversals": gaps}


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("run", type=Path)
    print(json.dumps(summary(p.parse_args().run), indent=2))
