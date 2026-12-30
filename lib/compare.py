"""The full text report for the difference between two captures.

Sensor threshold, panel scanout and pixel response inflate every reading by the
same amount, so they cancel between two runs on the same rig. That only holds if
nothing about the rig moved, so the checks come first and the answer second.
"""

import statistics
from pathlib import Path

from lagjig_log import core_population, offset_from_median, pctl
from lagjig_stats import bootstrap_diff_ci, ks_2samp, mannwhitney, stability

# Below this the difference of two medians is being estimated from samples whose
# own quartiles move between runs, and the interval will be wider than anything
# worth acting on.
COMPARE_MIN_N = 100


def check_comparable(ui, a, b, tick_a, tick_b, name_a, name_b,
                     refresh_a=None, refresh_b=None):
    """Everything that has to hold before a subtraction means anything.

    Returns True if the comparison is safe to believe. Printed before the
    numbers on purpose: a difference computed across two rigs that were not the
    same rig is not a smaller result, it is a wrong one, and it looks exactly
    like a real finding.
    """
    ok = True

    if refresh_a and refresh_b and abs(refresh_a - refresh_b) > 0.5:
        ui.status("bad", "Recorded at different refresh rates (%.2f and %.2f "
                         "Hz), so the panel does not cancel."
                  % (refresh_a, refresh_b))
        ok = False

    sa, sb = a.source_name, b.source_name
    if sa and sb and sa != sb:
        ui.status("warn", "Different trigger sources (%s and %s), so t0 is "
                          "different too. Tap minus synthetic is the "
                          "controller's own latency; it says nothing about "
                          "the game." % (sa, sb))
    for cap, name in ((a, name_a), (b, name_b)):
        if cap.set_aside:
            ui.status("warn", "%s mixes trigger sources; using its %s trials."
                      % (name, cap.source_name))

    if abs(tick_a - tick_b) > 0.01 * tick_a:
        ui.status("bad", "The two captures were reduced against different game "
                         "ticks (%.3f ms and %.3f ms). Frame figures below are "
                         "not on the same scale."
                  % (tick_a / 1000.0, tick_b / 1000.0))
        ok = False

    pa, pb = a.params.get("photo"), b.params.get("photo")
    if pa and pb and pa != pb:
        ui.status("bad", "Different sensor paths (%s vs %s). The digital and "
                         "analogue paths trip at different points on the "
                         "panel's ramp, so the systematic term does not cancel "
                         "-- which is the entire basis for subtracting."
                  % (pa, pb))
        ok = False

    ta, tb = a.params.get("timeout"), b.params.get("timeout")
    if ta is not None and tb is not None and abs(ta - tb) > 1.0:
        ui.status("warn", "Different censoring bounds (%.0f ms vs %.0f ms). The "
                          "two distributions are clipped at different points, "
                          "so their tails are not comparable."
                  % (ta / 1000.0, tb / 1000.0))
    elif ta is None or tb is None:
        ui.status("warn", "At least one capture has no `params` line, so its "
                          "timeout is unknown and the slowest trials may not be "
                          "comparable.")

    for cap, name in ((a, name_a), (b, name_b)):
        if cap.impossible:
            ui.status("bad", "Impossibly fast readings in %s: %d. Its sensor "
                             "was reacting to something other than the screen's "
                             "response." % (name, len(cap.impossible)))
            ok = False
        lost = len(cap.timeouts)
        if lost and lost > 0.02 * len(cap.events):
            ui.status("warn", "%s lost %d of %d trials to TIMEOUT (%.1f%%). "
                              "Any of those could have been slow ones."
                      % (name, lost, len(cap.events),
                         100.0 * lost / len(cap.events)))

        values = cap.latency_us
        if len(values) >= 30:
            _r, _z, _p, drift, stable = stability(values, tick_a)
            if not stable:
                ui.status("bad", "Latency changed during %s (first half to second "
                                 "half: %+.2f ms), so no single number describes "
                                 "it." % (name, drift / 1000.0))
                ok = False

        if len(values) < COMPARE_MIN_N:
            ui.status("warn", "%s has only %d trials; the interval below will "
                              "be wide." % (name, len(values)))

    if ok:
        ui.status("ok", "Both runs are stable and use the same tick and sensor "
                        "path, so the systematic terms should cancel.")
    return ok


def report_pair(ui, a_vals, b_vals, tick, name_a, name_b):
    """The two runs side by side, before anything is subtracted."""
    ui.section("THE TWO CAPTURES", "all figures in milliseconds")
    ui.raw(ui.c("  %-10s %12s %12s %12s"
                % ("", "A: " + _short(name_a, 9), "B: " + _short(name_b, 9),
                   "B - A"), "dim"))
    ui.raw("  %-10s %12d %12d" % ("trials", len(a_vals), len(b_vals)))
    for label, fn in (("min", lambda v: min(v)),
                      ("p25", lambda v: pctl(sorted(v), 25)),
                      ("median", lambda v: pctl(sorted(v), 50)),
                      ("mean", lambda v: statistics.fmean(v)),
                      ("p95", lambda v: pctl(sorted(v), 95)),
                      ("max", lambda v: max(v))):
        av, bv = fn(a_vals), fn(b_vals)
        delta = bv - av
        ui.raw("  %-10s %s %s %s"
               % (label,
                  ui.c("%12.2f" % (av / 1000.0), "brwhite"),
                  ui.c("%12.2f" % (bv / 1000.0), "brwhite"),
                  ui.c("%+12.2f" % (delta / 1000.0),
                       "green" if delta < 0 else "yellow" if delta > 0 else "dim")))
    ui.note("A negative B - A means B is faster. These are the raw columns; "
            "the intervals that say whether any of it is real are below.")


def _short(name, width=12):
    stem = Path(name).stem
    return stem if len(stem) <= width else stem[:width - 1] + "…"


def report_difference(ui, a_vals, b_vals, tick, refresh, bootstrap,
                      name_a, name_b):
    ui.section("DIFFERENCE   B - A", "negative means B is faster")

    core_a, _ = core_population(a_vals, tick)
    core_b, _ = core_population(b_vals, tick)
    out = {}

    def show(label, values_a, values_b, estimator, seed, explain=None):
        est, lo, hi = bootstrap_diff_ci(values_a, values_b, estimator,
                                        bootstrap, seed)
        out[label] = (est, lo, hi)
        frames = est / tick
        if bootstrap > 0 and lo == lo:
            crosses = lo <= 0.0 <= hi
            ui.kv(label, "%+.2f ms" % (est / 1000.0),
                  "%+.3f frames" % frames,
                  level="info" if crosses else
                        ("ok" if est < 0 else "warn"))
            ui.kv("  95% CI", "%+.2f to %+.2f ms" % (lo / 1000.0, hi / 1000.0),
                  "resampled %d times" % bootstrap)
            if crosses:
                ui.note("The interval contains zero: this run pair does not "
                        "establish a difference in %s. That is not the same as "
                        "showing they are equal." % label.strip())
        else:
            ui.kv(label, "%+.2f ms" % (est / 1000.0),
                  "%+.3f frames" % frames,
                  level="ok" if est < 0 else "warn")
        if explain:
            ui.note(explain)

    show("fixed part", core_a, core_b,
         lambda v: offset_from_median(v, tick, refresh), 411,
         "The number to quote. The wait for the next tick and refresh is taken "
         "out of both sides, and stutters are left out of the fit.")
    ui.blank()
    show("median", a_vals, b_vals, lambda v: statistics.median(v), 412)
    show("mean", a_vals, b_vals, lambda v: statistics.fmean(v), 413,
         "If the mean moved and the median did not, the TAIL moved: the typical "
         "frame is unchanged and the stutters are not.")

    ui.subsection("IS THE DIFFERENCE REAL?")
    z, p = mannwhitney(a_vals, b_vals)
    if p == p:
        ui.kv("Mann-Whitney", "z=%+.2f p=%.4g" % (z, p),
              level="ok" if p < 0.01 else "info")
        ui.note("Rank-based, so a trapezoid with a hard floor and the odd "
                "stutter does not mislead it the way a t-test would. Small p "
                "means B is shifted against A.")
    # KS ON CENTRED VALUES, not raw ones. Run against the raw samples it is
    # dominated by the location difference -- inject a pure 3 ms shift into a
    # capture and D jumps to 0.21, which says only what the rank test already
    # said. Subtracting each sample's own median first is what makes the two
    # tests answer different questions: the rank test asks whether B moved, this
    # asks whether anything about B's shape changed once the move is taken out.
    med_a, med_b = statistics.median(a_vals), statistics.median(b_vals)
    d, kp = ks_2samp([v - med_a for v in a_vals], [v - med_b for v in b_vals])
    if kp == kp:
        ui.kv("Kolmogorov-Smirnov", "D=%.4f p=%.4g" % (d, kp),
              level="warn" if kp < 0.01 else "info")
        ui.note("Computed after subtracting each capture's own median, so this "
                "is about SHAPE only. A pure change in latency shifts both "
                "distributions and leaves this alone; a program that is merely "
                "more erratic, or that stutters more often, moves it.")

    verdict = ("info", "Too few trials to test.")
    if p == p and kp == kp:
        if p < 0.01 and kp >= 0.01:
            verdict = ("ok", "A real shift: the second run differs from the first "
                             "by close to a constant.")
        elif p < 0.01:
            verdict = ("warn", "The second run is shifted AND a different shape, "
                               "so one number does not sum it up. Compare the "
                               "two histograms.")
        elif kp < 0.01:
            verdict = ("warn", "Same typical latency, different shape. Something "
                               "changed the spread or the stutter rate.")
        else:
            verdict = ("info", "No difference found between these two runs.")
    ui.status(*verdict)
    out["verdict"] = verdict
    return out


def report(ui, cap_a, cap_b, name_a, name_b, refresh_hz=None, content_hz=None,
           bootstrap=2000):
    """Write the whole comparison to `ui`. Returns the headline numbers."""
    tick, src = cap_a.frame_us(content_hz)
    tick_b, src_b = cap_b.frame_us(content_hz)
    # A capture that does not record its tick takes the other one's.
    if src == "default":
        tick, src = tick_b, src_b
    elif src_b == "default":
        tick_b = tick
    hz_a, hz_b = cap_a.refresh_hz(refresh_hz), cap_b.refresh_hz(refresh_hz)
    hz = hz_a or hz_b

    ui.banner("lagjig compare", [
        "A (baseline)   %s   n=%d" % (name_a, len(cap_a.latency)),
        "B (candidate)  %s   n=%d" % (name_b, len(cap_b.latency)),
        "game tick %.3f ms (from %s), %s"
        % (tick / 1000.0, src,
           "display %.2f Hz" % hz if hz else "display refresh unknown"),
    ])
    ui.section("CAN THESE BE COMPARED?")
    safe = check_comparable(ui, cap_a, cap_b, tick, tick_b, _short(name_a),
                            _short(name_b), hz_a, hz_b)
    report_pair(ui, cap_a.latency_us, cap_b.latency_us, tick, name_a, name_b)
    out = report_difference(ui, cap_a.latency_us, cap_b.latency_us, tick,
                            1e6 / hz if hz else 0.0, bootstrap, name_a, name_b)
    if not safe:
        ui.blank()
        ui.status("bad", "A check above failed, so treat this difference as "
                         "arithmetic and not as a measurement.")
    ui.blank()
    out.update(safe=safe, tick=tick)
    return out
