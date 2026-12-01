"""Beat period used for time averaging and peak detection.

The pipeline has two different lengths of time that were both called "cardiac cycle":

* the inlet table period: the time span of the inlet CSV. A table may hold several beats
  (G3_flowrate.csv holds 4 beats of 0.857 s). endTime, boundaryData tiling and purgeWrite are
  counted in table periods (``number_of_cycles``), and that stays as it is.
* the beat period: one heartbeat. Averaging windows (fieldAverage timeStart and restartPeriod,
  ``skip_cycles`` in the post-processor) and the peak-systole search must use this one.

A case states the beat period with ``simulation_control.cardiac_cycle_period``. Without it the
beat period is the top-level ``cardiac_cycle`` value, then the inlet table period, so cases whose
table holds exactly one beat behave as before.
"""

from typing import Optional, Tuple

# A table that is a whole number of beats to within this fraction of a beat is accepted.
WHOLE_BEATS_TOLERANCE = 0.01


def _positive(value) -> Optional[float]:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def beat_period(config: dict, table_period: Optional[float] = None, default: float = 0.8) -> float:
    """Length of one heartbeat in seconds.

    Order: ``simulation_control.cardiac_cycle_period``, top-level ``cardiac_cycle``, the inlet
    table period, then ``default``.
    """
    config = config or {}
    sim = config.get("simulation_control") or {}
    for candidate in (sim.get("cardiac_cycle_period"), config.get("cardiac_cycle"), table_period):
        v = _positive(candidate)
        if v is not None:
            return v
    return default


def beats_per_table(table_period: Optional[float], beat: float) -> Tuple[Optional[int], Optional[str]]:
    """Number of whole beats in the inlet table, and a CHECK message when it is not a whole number."""
    t = _positive(table_period)
    b = _positive(beat)
    if t is None or b is None:
        return None, None
    ratio = t / b
    n = int(round(ratio))
    if n >= 1 and abs(ratio - n) <= WHOLE_BEATS_TOLERANCE:
        return n, None
    return None, (
        f"CHECK: inlet table spans {t:.6g} s, which is {ratio:.3f} beats of {b:.6g} s. "
        "Averaging windows assume whole beats; set simulation_control.cardiac_cycle_period to the "
        "true beat length or trim the inlet table."
    )


def averaging_start(skip_cycles: float, beat: float, end_time: Optional[float]) -> Tuple[float, Optional[str]]:
    """fieldAverage timeStart: ``skip_cycles`` beats, moved back to the last full beat when that is
    at or after ``end_time`` (otherwise nothing would be averaged)."""
    start = float(skip_cycles) * float(beat)
    t_end = _positive(end_time)
    if t_end is None or start < t_end:
        return start, None
    fixed = max(0.0, t_end - float(beat))
    return fixed, (
        f"CHECK: skip_cycles x beat = {skip_cycles} x {beat:.6g} s = {start:.6g} s is not before "
        f"endTime {t_end:.6g} s; averaging starts at {fixed:.6g} s (last beat) instead."
    )
