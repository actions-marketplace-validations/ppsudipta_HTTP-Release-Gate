"""Divide one HTTP attempt into consecutive phases, each with one reading of the clock at its end."""
import time

PHASES = ("connect", "tls", "send", "first_byte", "headers", "body", "validate")


class PhaseClock:
    """A phase starts where the one before it ended. One that did not complete is absent."""

    def __init__(self):
        self.ended_ns: dict[str, int] = {}
        self._last = time.perf_counter_ns()

    def restart(self):
        self._last = time.perf_counter_ns()

    def end(self, phase):
        now = time.perf_counter_ns()
        self.ended_ns[phase] = now - self._last
        self._last = now


def phase_report(clocks):
    """Every phase by itself: a sum of percentiles would mix different requests."""
    report = {}
    for phase in PHASES:
        values = [clock.ended_ns.get(phase) for clock in clocks]
        seen = sorted(value for value in values if value is not None)
        count = len(seen)
        report[phase] = {
            "observed": count,
            "p50_ms": seen[(50 * count - 1) // 100] / 1_000_000 if count else None,
            "p95_ms": seen[(95 * count - 1) // 100] / 1_000_000 if count else None,
            "values_ms": [None if value is None else value / 1_000_000 for value in values],
        }
    return report


def phase_lines(report):
    """One text line for each phase that any attempt completed, beside the baseline's."""
    builds = [("", report)] + ([("baseline ", report["baseline"])] if "baseline" in report else [])
    lines = []
    for phase in PHASES:
        parts = []
        for label, build in builds:
            row = build["phases"][phase]
            if row["observed"]:
                parts.append(f"{label}{row['p95_ms']:.3f} ms ({row['observed']}/{build['samples']})")
        if parts:
            lines.append(f"  {phase:<11}{', '.join(parts)}\n")
    heading = "p95 of each phase by itself, they do not add up to the p95 above" if lines else "skipped"
    return f"Phases      {heading}\n" + "".join(lines)
