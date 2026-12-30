"""The full text report for one capture.

Sections run roughly in order of how badly a failure in one spoils the rest:
health, distribution, jig overhead, model fit, stability over time.

The model is a FIT. Once-per-tick sampling predicts the width of the
distribution, not where it sits, so shape is tested and the fixed offset is then
read off. Nothing is trimmed: outliers are left out of the fit only.
"""

import csv
import math
import random
import statistics
from bisect import bisect_left

from lagjig_log import (CORE_TICKS, core_population, model_quantile,
                        offset_from_median, pctl)
from lagjig_stats import bootstrap_ci, chi2_sf, stability

# The jig's HID endpoint declares bInterval=1, so a synthetic trial waits a
# uniformly random fraction of one poll interval for its report to go out and
# trigger->wire should average ~500 us. It is the one number in the capture with
# a known answer, which makes it a free check on the clock and on t0 itself.
WIRE_EXPECT_US = 500.0

# Below this many samples the extreme percentiles are estimated from a handful
# of observations each and move by whole frames between runs. p95 of 35 samples
# is essentially "the second largest value".
TAIL_MIN_N = 200

# Equal-probability bins for the goodness-of-fit test. Enough to see a shape go
# wrong, few enough that each bin still holds ~50 samples at a typical n.
GOF_BINS = 8

# Below this many trials the temporal diagnostics are noise: a runs test wants
# both signs represented enough times for its normal approximation to mean
# anything, and a half-vs-half median drift on twenty samples is a coin flip.
TEMPORAL_MIN_N = 30


# ---------------------------------------------------------------------------
# Reporting

def histogram(ui, values, frame_us, width=40):
    """Frame-aligned bins over the region the model can reach, plus one
    overflow row.

    Fixed-count bins over the full range were useless in the presence of
    outliers: three stutters at 100-170 ms stretched twenty bins to 7.9 ms each,
    so a clean 16.7 ms-wide uniform occupied two of them and read as bimodal.
    Binning at an eighth of a tick makes the shape the eye is looking for --
    flat across one tick -- the shape that appears.
    """
    lo = min(values)
    step = frame_us / 8.0
    # Align the first edge to a whole number of steps below the fastest trial so
    # the edges mean something across runs instead of floating with the minimum.
    start = math.floor(lo / step) * step
    nbins = int(CORE_TICKS * 8)
    counts = [0] * nbins
    over = 0
    for v in values:
        i = int((v - start) / step)
        if 0 <= i < nbins:
            counts[i] += 1
        else:
            over += 1
    peak = max(counts) or 1
    while counts and not counts[-1]:
        counts.pop()

    ui.raw(ui.c("  %8s %8s  %-*s %s" % ("ms", "frames", width, "", "n"), "dim"))
    for i, c in enumerate(counts):
        edge = start + i * step
        bar = ui.bar(c / peak, width)
        ui.raw("  %8.2f %8.3f  %s %s"
               % (edge / 1000.0, edge / frame_us,
                  ui.c(bar.ljust(width), "cyan"), ui.c(str(c), "brwhite")))
    if not over:
        return
    edge = start + nbins * step
    tail = ui.c(("+" * min(width, over)).ljust(width), "yellow" if over else "dim")
    ui.raw("  %8.2f %8.3f  %s %s   %s"
           % (edge / 1000.0, edge / frame_us, tail,
              ui.c(str(over), "brwhite"),
              ui.c("<- beyond the model's reach", "dim")))


def describe(ui, name, us, frame_us):
    ui.subsection("%s  (n=%d)" % (name, len(us)))
    if not us:
        return
    srt = sorted(us)
    mean = statistics.fmean(us)
    stdev = statistics.stdev(us) if len(us) > 1 else 0.0
    sem = stdev / (len(us) ** 0.5) if len(us) > 1 else 0.0

    # Mark the statistics this sample size cannot actually support, rather than
    # printing all of them to the same two decimal places and letting the
    # formatting imply they are equally solid.
    thin = len(us) < TAIL_MIN_N
    rows = []
    for label, value, shaky in [
            ("min", srt[0], thin), ("p25", pctl(srt, 25), False),
            ("median", pctl(srt, 50), False), ("mean", mean, False),
            ("p75", pctl(srt, 75), False), ("p95", pctl(srt, 95), thin),
            ("max", srt[-1], thin)]:
        rows.append((label, (value / 1000.0, value / frame_us),
                     "(?)" if shaky else ""))
    rows.append(("sem", (sem / 1000.0, sem / frame_us), ""))
    ui.stat_table(rows)
    ui.note("stdev %.2f ms" % (stdev / 1000.0))
    if thin:
        ui.note("(?) n < %d: the tails are a few observations each and will "
                "move between runs. The mean and median are fine." % TAIL_MIN_N)


def report_health(ui, cap, frame_us):
    """Everything about the capture that is not the latency itself.

    Separate section because these are not nuisance warnings -- a capture that
    lost a fifth of its trials to a misaimed sensor produces a perfectly
    respectable-looking distribution, and the only sign is here.
    """
    events, latency = cap.events, cap.latency_us
    impossible, aborted = cap.impossible_us, cap.aborted
    total = len(events)
    timeouts = [i for i, (_, kind, _v) in enumerate(events) if kind == "timeout"]

    ui.section("CAPTURE HEALTH")
    if cap.set_aside:
        ui.status("warn", "Mixed trigger sources. This is the %s trials only; "
                          "left out: %s. They have a different t0, so pooling "
                          "them would shift the result."
                  % (cap.source_name,
                     ", ".join("%d %s" % (n, s)
                               for s, n in sorted(cap.set_aside.items()))))
    ui.kv("trials logged", total)
    pct = 100.0 * len(latency) / (total or 1)
    ui.kv("completed", "%d" % len(latency), "%.1f%%" % pct,
          level="ok" if pct >= 99.0 else "warn" if pct >= 90.0 else "bad")

    if not timeouts and not aborted and not impossible:
        ui.status("ok", "Every trial completed. Nothing was lost to the sensor, "
                        "and nothing tripped it early.")

    if timeouts:
        # Split at the first completion. Timeouts before it are the sensor not
        # yet aimed -- a setup cost, and excludable without touching the
        # distribution. Timeouts after it are losses from a rig that was
        # working, which is a different and more troubling fault.
        first_ok = next((i for i, (_, k, _v) in enumerate(events)
                         if k in ("latency", "impossible")), None)
        before = sum(1 for i in timeouts if first_ok is None or i < first_ok)
        after = len(timeouts) - before
        # Longest streak since the sensor first worked.
        longest, run = 0, 0
        for _, kind, _v in events[first_ok or 0:]:
            run = run + 1 if kind == "timeout" else 0
            longest = max(longest, run)
        ui.kv("TIMEOUT", len(timeouts),
              "%.1f%% of trials" % (100.0 * len(timeouts) / (total or 1)),
              level="warn" if not after else "bad")
        ui.kv("  before first hit", before, "sensor not yet aimed; setup cost")
        ui.kv("  after first hit", after, "lost from a rig that was working",
              level="bad" if after else None)
        if after:
            ui.kv("  longest streak", longest)
            ui.status("bad", "Trials lost to a timeout after the sensor had been "
                             "working: %d, at most %d in a row. The aim drifted, or "
                             "the response left the sensor's spot."
                      % (after, longest))

    if aborted:
        ui.kv("ABORTED", aborted, level="bad")
        ui.status("bad", "Presses that came before the screen had answered the "
                         "last one: %d. Some readings may belong to the wrong "
                         "press. Press more slowly, or suspect switch chatter."
                  % aborted)

    if impossible:
        # Reported as a defect rate, not folded into the distribution. A rig
        # producing these is triggering on something that is not the game, and
        # the trials it did complete were measured by the same sensor.
        rate = 100.0 * len(impossible) / ((len(impossible) + len(latency)) or 1)
        ui.kv("IMPOSSIBLE", len(impossible),
              "%.1f%% of completions, fastest %d us" % (rate, min(impossible)),
              level="bad")
        ui.status("bad", "Impossibly fast readings: %d. The sensor saw "
                         "something other than the screen's response, usually "
                         "the marker LED or a PWM-dimmed backlight. Shield it "
                         "and record again." % len(impossible))

    # Censoring. The single most important number for reading the tail, and it
    # is knowable only from the firmware's params line.
    bound = cap.params.get("timeout")
    ui.subsection("CENSORING")
    if bound is None:
        ui.status("warn", "No `params` line in this capture, so the timeout is "
                          "unknown and slow trials may be missing from the "
                          "tail.")
    else:
        ui.kv("bound", "%.0f ms" % (bound / 1000.0),
              "%.1f frames" % (bound / frame_us))
        if latency:
            worst = max(latency)
            near = worst > 0.8 * bound
            ui.kv("slowest trial", "%.2f ms" % (worst / 1000.0),
                  "%.0f%% of the bound" % (100.0 * worst / bound),
                  level="warn" if near else "ok")
            if near:
                ui.status("warn", "The tail is up against the bound. Trials "
                                  "slower than it were recorded as TIMEOUT, so "
                                  "the high end of this distribution is "
                                  "clipped, not measured. Raise "
                                  "PHOTO_TIMEOUT_US and re-run.")
            else:
                ui.status("ok", "The tail is well inside the bound, so the "
                                "distribution ends where the machine ended it, "
                                "not where the firmware gave up.")
    spacing = cap.params.get("spacing")
    if bound is not None and spacing is not None and bound >= spacing:
        ui.status("bad", "timeout (%.0f ms) >= trial spacing (%.0f ms): a late "
                         "photon can be timed against the following trigger."
                  % (bound / 1000.0, spacing / 1000.0))


def report_model(ui, latency, frame_us, ref_us, refresh_hz, bootstrap):
    """Fit `offset + sampling phase` and say how well it holds."""
    srt = sorted(latency)
    floor = srt[0]
    core, dropped = core_population(latency, frame_us)

    ui.section("MODEL   latency = fixed offset + U(0, tick)%s"
               % (" + U(0, refresh)" if ref_us else ""))
    if refresh_hz:
        ui.kv("tick", "%.3f ms" % (frame_us / 1000.0),
              "refresh %.3f ms at %.2f Hz" % (ref_us / 1000.0, refresh_hz))
    else:
        ui.kv("tick", "%.3f ms" % (frame_us / 1000.0))
        ui.note("No --refresh given, so the present interval is not modelled "
                "and the offset below absorbs it.")
    ui.kv("fit population", "%d of %d" % (len(core), len(srt)),
          "%d beyond %.0f ticks past the floor, excluded from the FIT only"
          % (dropped, CORE_TICKS))
    if len(core) < 30:
        ui.status("warn", "Too few trials to work out the fixed part.")
        return None

    # SHAPE FIRST. The spread is what the model actually predicts, and it
    # predicts it independently of how large the fixed cost is. Both quartiles
    # fall on the trapezoid's flat top, so the predicted IQR is exactly half a
    # tick whatever the refresh rate -- a clean, assumption-light check.
    obs_iqr = pctl(core, 75) - pctl(core, 25)
    pred_iqr = (model_quantile(0.75, frame_us, ref_us)
                - model_quantile(0.25, frame_us, ref_us))
    ratio = obs_iqr / pred_iqr
    ui.subsection("SHAPE", "the part the model genuinely predicts")
    ui.kv("observed IQR", "%.2f ms" % (obs_iqr / 1000.0),
          "%.3f frames" % (obs_iqr / frame_us))
    ui.kv("predicted IQR", "%.2f ms" % (pred_iqr / 1000.0),
          "%.3f frames" % (pred_iqr / frame_us))
    ui.kv("ratio", "%.3f" % ratio,
          level="ok" if abs(ratio - 1.0) <= 0.25 else "bad")
    if abs(ratio - 1.0) > 0.25:
        if obs_iqr > pred_iqr:
            ui.status("bad", "The spread is wider than one game tick. Either the "
                             "game does not read input once per tick (check "
                             "--fps), or the run mixes two machine states.")
        else:
            ui.status("bad", "The spread is narrower than one game tick, so "
                             "presses are not landing evenly across it. They may "
                             "be in step with the game; also check --fps.")
    else:
        ui.status("ok", "Consistent with once-per-tick sampling.")

    # LOCATION SECOND, and read off rather than tested. Three estimators that
    # fail in different ways: the median is robust, the mean is efficient but
    # moves with the tail, and the minimum is a hard floor biased upward by
    # roughly one tick over n. Agreement between them is the real evidence.
    off_median = offset_from_median(core, frame_us, ref_us)
    off_mean = statistics.fmean(core) - (frame_us + ref_us) / 2.0
    sem = statistics.stdev(core) / (len(core) ** 0.5)

    # The fastest trial is offset plus the smallest phase anyone drew, so it
    # sits ABOVE the offset by an amount that depends only on n and the shape --
    # and it is worth correcting for, because otherwise the min disagrees with
    # the other two estimators by half a millisecond on every healthy run and
    # the disagreement gets read as a fault. Near zero the trapezoid rises as
    # x^2/(2ab), so E[min-offset] = sqrt(pi*a*b/2n); with no refresh term the
    # rise is linear and it degenerates to a/(n+1).
    a, b = max(frame_us, ref_us), min(frame_us, ref_us)
    n = len(core)
    min_bias = math.sqrt(math.pi * a * b / (2.0 * n)) if b > 0.0 else a / (n + 1.0)
    off_min = floor - min_bias

    ui.subsection("OFFSET", "everything the model does not describe: host USB "
                            "stack, OS input queue, the game's present path, "
                            "panel scanout, pixel response")
    ui.kv("from median", "%.2f ms" % (off_median / 1000.0),
          "%.3f frames" % (off_median / frame_us))
    ui.kv("from mean", "%.2f ms" % (off_mean / 1000.0),
          "+/- %.2f sem" % (sem / 1000.0))
    ui.kv("from fastest trial", "%.2f ms" % (off_min / 1000.0),
          "%.2f ms observed, less the %.2f ms a minimum of %d draws sits high by"
          % (floor / 1000.0, min_bias / 1000.0, n))
    spread = (max(off_median, off_mean, off_min)
              - min(off_median, off_mean, off_min))
    agree = spread <= 2.0 * frame_us / 8.0
    ui.kv("estimators agree to", "%.2f ms" % (spread / 1000.0),
          level="ok" if agree else "warn")
    if not agree:
        ui.status("warn", "Median, mean and minimum disagree about the fixed "
                          "part, so the distribution is skewed and one number "
                          "does not describe it.")

    # An interval on the primary estimator, resampled rather than assumed. The
    # sem above belongs to the mean; the offset is read off a median, and
    # quoting one for the other is how a figure acquires more precision than it
    # has. This is the number to carry into a comparison of two programs.
    lo = hi = None
    if bootstrap > 0:
        _, lo, hi = bootstrap_ci(
            core, lambda vs: offset_from_median(vs, frame_us, ref_us),
            bootstrap, 202)
        ui.kv("median offset 95% CI", "%.2f to %.2f ms" % (lo / 1000.0, hi / 1000.0),
              "%d resamples" % bootstrap)
        ui.note("Sampling uncertainty on the offset only. It says nothing about "
                "whether the model is right; that is the FIT below.")

    # GOODNESS OF FIT. Equal-probability bins under the fitted model, so the
    # expected count is n/GOF_BINS everywhere and no bin is thin by
    # construction. One parameter was fitted, hence the second lost degree.
    counts = _gof_counts(core, off_median, frame_us, ref_us)
    expect = len(core) / GOF_BINS
    chi2 = _chi2(counts)
    df = GOF_BINS - 2
    p = chi2_sf(chi2, df)
    ui.subsection("FIT")
    ui.kv("chi2", "%.1f on %d df" % (chi2, df), "p = %.3f" % p)
    ui.kv("bins", " ".join("%d" % c for c in counts),
          "expect %.1f each" % expect)

    if bootstrap > 0:
        # The df above is a convention: one location parameter was fitted, so a
        # degree is deducted. That is only asymptotically right, and fitting the
        # offset to the same data the test then bins pulls chi2 down by an
        # amount the deduction only approximates. Simulating the whole procedure
        # -- draw from the fitted model, RE-FIT the offset, re-bin -- gives a
        # p-value that accounts for it exactly.
        p = _bootstrap_gof(core, frame_us, ref_us, chi2, bootstrap, 303)
        ui.kv("parametric bootstrap p", "%.3f" % p,
              "%d replicates, offset re-fitted in each" % bootstrap)
        ui.note("Believe this p-value over the asymptotic one above.")

    if p < 0.01:
        ui.status("bad", "The distribution does not have the flat shape that "
                         "once-per-tick sampling gives, so treat the fixed part "
                         "as approximate.")
        ui.note("In the bins above, a pile-up at one end means presses in step "
                "with the game, and a hollow middle means two machine states "
                "averaged together.")
    else:
        ui.status("ok", "Consistent with the model at this sample size.")
    return off_median, lo, hi


def _gof_counts(values, offset, frame_us, ref_us):
    """Bin under the fitted model at equal probability per bin."""
    edges = [offset + model_quantile(i / GOF_BINS, frame_us, ref_us)
             for i in range(1, GOF_BINS)]
    counts = [0] * GOF_BINS
    for v in values:
        counts[bisect_left(edges, v)] += 1
    return counts


def _chi2(counts):
    expect = sum(counts) / len(counts)
    return sum((c - expect) ** 2 / expect for c in counts)


def _bootstrap_gof(core, frame_us, ref_us, observed_chi2, iterations, seed):
    """P(chi2 >= observed) under the fitted model, simulating the fit itself."""
    rng = random.Random(seed)
    off = offset_from_median(core, frame_us, ref_us)
    exceed = 0
    for _ in range(iterations):
        synth = [off + rng.random() * frame_us + rng.random() * ref_us
                 for _ in range(len(core))]
        refit = offset_from_median(synth, frame_us, ref_us)
        if _chi2(_gof_counts(synth, refit, frame_us, ref_us)) >= observed_chi2:
            exceed += 1
    # Add-one, so a p-value is never reported as exactly zero on finite
    # replicates -- "smaller than 1/iterations" is what was actually learned.
    return (exceed + 1) / (iterations + 1)


def report_temporal(ui, latency, frame_us):
    """Is the run STATIONARY -- does trial 700 come from the same machine state
    as trial 1?

    Every statistic above pools the run into one distribution, which silently
    assumes the rig did not change during it. An eleven-minute capture is long
    enough for a GPU to heat up, for a background process to start, for the
    compositor to change state. Drift does not widen the distribution
    symmetrically; it shifts it, so the pooled spread still passes the shape
    check while the mean describes no moment that actually occurred.
    """
    if len(latency) < TEMPORAL_MIN_N:
        return
    r, z, p, drift, settled = stability(latency, frame_us)
    mid = len(latency) // 2
    first, second = latency[:mid], latency[mid:]

    ui.section("TEMPORAL STABILITY",
               "is the run one machine state, or several?")
    ui.kv("lag-1 correlation", "%+.3f" % r,
          "consecutive trials; ~0 is independent")
    if math.isfinite(z):
        ui.kv("runs test", "z=%+.2f p=%.3f" % (z, p),
              "blocks above/below the median")
        ui.note("The runs test catches what the correlation misses: a run that "
                "was fast for four minutes then slow for four has a near-zero "
                "lag-1 correlation and obvious block structure.")
    ui.kv("median, first half", "%.2f ms" % (statistics.median(first) / 1000.0))
    ui.kv("median, second half", "%.2f ms" % (statistics.median(second) / 1000.0))
    ui.kv("drift", "%+.2f ms" % (drift / 1000.0),
          "%+.3f frames" % (drift / frame_us))

    if settled:
        ui.status("ok", "Stationary: the run describes one machine state, so "
                        "pooling it into a single distribution is legitimate.")
    else:
        ui.status("bad", "Latency changed during the run (first half to second "
                         "half: %+.2f ms), so the averages mix more than one "
                         "machine state." % (drift / 1000.0))
        ui.note("Look for thermal throttling, a background process, or the "
                "sensor drifting off its spot. Split the capture and re-run.")


def report(ui, cap, name, refresh_hz=None, content_hz=None, bootstrap=2000):
    """Write the whole report to `ui`. Returns the headline numbers, or None if
    no trial completed."""
    latency, wire = cap.latency_us, cap.wire_us
    frame_us, src = cap.frame_us(content_hz)

    subtitles = ["one game frame = %.3f ms at %.3f Hz   (from %s)"
                 % (frame_us / 1000.0, 1e6 / frame_us, src)]
    if cap.params:
        subtitles.append("  ".join(
            "%s=%s" % (k, "%g" % v if isinstance(v, float) else v)
            for k, v in sorted(cap.params.items())))
    ui.banner("lagjig  %s" % name, subtitles)

    if cap.events:
        report_health(ui, cap, frame_us)

    if not latency:
        ui.section("RESULT")
        ui.status("bad", "No trial completed, so there is nothing to measure.")
        if cap.moved is False:
            ui.status("bad", "The sensor never changed state (moved=NO), so check "
                             "its wiring before its aim.")
        elif cap.moved:
            ui.status("bad", "The sensor does change state (moved=yes), so the "
                             "wiring works. Aim it at the part of the screen that "
                             "reacts to the press.")
        return None

    ui.section("END-TO-END", "t0 -> photons")
    describe(ui, "distribution", latency, frame_us)
    ui.blank()
    histogram(ui, latency, frame_us)

    ui.section("JIG OVERHEAD", "trigger -> report on wire")
    if wire:
        describe(ui, "distribution", wire, frame_us)
        # One HID poll interval wide by construction, so the mean is known in
        # advance and a large miss indicts the measurement.
        wmean = statistics.fmean(wire)
        if abs(wmean - WIRE_EXPECT_US) > 400.0:
            ui.status("bad", "Expected ~%.0f us (half a 1 ms poll interval), got "
                             "%.0f us. The host may be polling more slowly, or t0 "
                             "is wrong. The end-to-end figure is suspect until "
                             "this reads right." % (WIRE_EXPECT_US, wmean))
        else:
            ui.status("ok", "Mean %.0f us, against ~%.0f us expected for a 1 ms "
                            "poll interval." % (wmean, WIRE_EXPECT_US))
    else:
        ui.status("ok", "None: every trial came from the tap, so the jig sent "
                        "nothing.")

    fit = report_model(ui, latency, frame_us,
                       1e6 / refresh_hz if refresh_hz else 0.0, refresh_hz,
                       bootstrap)
    report_temporal(ui, latency, frame_us)
    ui.blank()

    srt = sorted(latency)
    return {"tick": frame_us, "median": pctl(srt, 50),
            "mean": statistics.fmean(latency), "p95": pctl(srt, 95),
            "max": srt[-1], "fit": fit}


def write_csv(path, cap, tick):
    """One row per trial, joined on the trial number: a timed-out trial has an
    overhead reading and no latency, so the two lists do not line up."""
    wire = cap.wire_by_trial
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["trial", "source", "event", "latency_us", "latency_ms",
                    "latency_frames", "wire_us"])
        for trial, kind, us in cap.events:
            shown = (["", "", ""] if us is None else
                     [us, "%.3f" % (us / 1000.0), "%.4f" % (us / tick)])
            w.writerow([trial, cap.source_name or "", kind] + shown
                       + [wire.get(trial, "")])
