"""Beat period versus inlet-table period (G3ext: a 4-beat table of 0.857 s beats)."""

import numpy as np
import pytest

from aortacfd_lib.cycle_period import averaging_start, beat_period, beats_per_table
from aortacfd_lib.hemodynamics_postprocessor import HemodynamicsPostProcessor, HemodynamicsResults

T_BEAT = 0.857142857
T_TABLE = 4 * T_BEAT


def test_beat_period_order():
    assert beat_period({"simulation_control": {"cardiac_cycle_period": 0.857}, "cardiac_cycle": 3.4}) == 0.857
    assert beat_period({"cardiac_cycle": 0.95}, table_period=3.4) == 0.95
    assert beat_period({}, table_period=1.1) == 1.1
    assert beat_period({}) == 0.8
    assert beat_period({"simulation_control": {"cardiac_cycle_period": 0}}, table_period=1.1) == 1.1


def test_beats_per_table():
    assert beats_per_table(T_TABLE, T_BEAT) == (4, None)
    assert beats_per_table(0.8, 0.8) == (1, None)
    n, msg = beats_per_table(3.0, 0.857)
    assert n is None and msg.startswith("CHECK")


def test_averaging_start_moves_back_when_after_end():
    # The G3 bug: 2 x table period = endTime, so nothing was averaged.
    start, msg = averaging_start(2, T_TABLE, 2 * T_TABLE)
    assert start == pytest.approx(T_TABLE) and msg.startswith("CHECK")
    start, msg = averaging_start(2, T_BEAT, 2 * T_TABLE)
    assert start == pytest.approx(2 * T_BEAT) and msg is None


def _case(tmp_path, csv_name, times_saved):
    inlet = tmp_path / "constant" / "boundaryData" / "inlet"
    inlet.mkdir(parents=True)
    t = np.linspace(0, T_TABLE, 401)
    q = np.maximum(0, np.sin(2 * np.pi * (t % T_BEAT) / T_BEAT * 1.5)) * 1e-4  # one peak per beat
    np.savetxt(inlet / csv_name, np.c_[t, q], delimiter=",", header="time,flow", comments="")
    for ts in times_saved:
        d = tmp_path / f"{ts:g}"
        d.mkdir()
        (d / "wallShearStress").write_text("x")
    return tmp_path


def _config(csv_name):
    return {
        "boundary_conditions": {"inlet": {"type": "TIMEVARYING", "csv_file": csv_name}},
        "simulation_control": {"cardiac_cycle_period": T_BEAT},
    }


def test_peak_found_in_named_csv_and_read_in_last_beat(tmp_path):
    saved = [round(i * 0.01714, 5) for i in range(0, 401)]  # 0 .. 6.856 s
    case = _case(tmp_path, "G3_flowrate.csv", saved)
    pp = HemodynamicsPostProcessor(str(case), _config("G3_flowrate.csv"))
    assert pp.cardiac_cycle == pytest.approx(T_BEAT)
    res = HemodynamicsResults(inlet_type="TIMEVARYING", is_pulsatile=True, cardiac_cycle=pp.cardiac_cycle)
    pp._detect_peak_systole(res)
    assert res.peak_systole_detected
    assert res.peak_systole_time < T_BEAT  # first beat of the table
    chosen = float(pp._wss_time_dir(res).name)
    # The peak sits near 0.143 s into each beat, so the last one saved is in the 8th beat, near 6.14 s.
    assert chosen == pytest.approx(7 * T_BEAT + res.peak_systole_time, abs=0.0172)


def test_without_peak_falls_back_to_latest(tmp_path):
    case = _case(tmp_path, "other.csv", [0.1, 0.2, 0.3])
    (case / "constant" / "boundaryData" / "inlet" / "second.csv").write_text("0,0\n")
    pp = HemodynamicsPostProcessor(str(case), _config("missing.csv"))
    res = HemodynamicsResults(inlet_type="TIMEVARYING", is_pulsatile=True, cardiac_cycle=pp.cardiac_cycle)
    pp._detect_peak_systole(res)
    assert not res.peak_systole_detected
    assert pp._wss_time_dir(res).name == "0.3"


def test_osi_window_uses_whole_beats_and_stays_in_range(tmp_path):
    """A wall vector that reverses once per beat: OSI must come out near its exact value with no clipping."""
    n_ph = 50
    dt = T_BEAT / n_ph
    times = [round(i * dt, 6) for i in range(0, 8 * n_ph)]
    case = _case(tmp_path, "G3_flowrate.csv", [])
    n_cells = 4
    for t in times:
        ph = 2 * np.pi * (t % T_BEAT) / T_BEAT
        w = np.c_[np.full(n_cells, 1.0 + 0.5 * np.cos(ph)), np.zeros(n_cells), np.zeros(n_cells)] * 1e-3
        w[:2, 0] = 1e-3 * np.cos(ph)  # cells 0-1 reverse: OSI = 0.5 there
        d = case / f"{t:g}"
        d.mkdir()
        body = "\n".join(f"({a} {b} {c})" for a, b, c in w)
        (d / "wallShearStress").write_text(f"internalField nonuniform List<vector>\n{n_cells}\n(\n{body}\n)\n;\n")
        (d / "wallShearStressMean").write_text((d / "wallShearStress").read_text())
    pp = HemodynamicsPostProcessor(str(case), _config("G3_flowrate.csv"))
    pp.skip_cycles = 2
    res = HemodynamicsResults(inlet_type="TIMEVARYING", is_pulsatile=True, cardiac_cycle=pp.cardiac_cycle)
    pp._compute_tawss_osi_rrt(res)
    assert res.avg_beats == 5  # beats 3..7 after skipping 2 (the 8th is cut short by the last saved time)
    assert res.osi_max == pytest.approx(0.5, abs=0.01)
    assert res.tawss_mean > 0
