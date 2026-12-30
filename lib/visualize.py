"""One PNG per capture: histogram, ECDF, timeline, Q-Q plot, overhead, numbers.

The only module that needs matplotlib; importing it without raises ImportError.
"""

import math
import statistics

import matplotlib
matplotlib.use("Agg")   # write a file; never needs a display
import matplotlib.pyplot as plt
import numpy as np

from analyze import WIRE_EXPECT_US
from lagjig_log import (CORE_TICKS, core_population, model_cdf, model_pdf,
                        model_quantile, offset_from_median, pctl)


def fit_offset(latency_us, tick, refresh):
    """The offset that lines the model up with the capture, over the core.

    The same estimator the reports use, so the curve matches their number.
    """
    core, _ = core_population(latency_us, tick)
    return offset_from_median(core, tick, refresh), core


def rolling_median(values, window):
    """Centred rolling median, clipped at the ends rather than padded -- padding
    invents trials that were never run, right where drift is read off."""
    n = len(values)
    half = max(1, window // 2)
    return [statistics.median(values[max(0, i - half):min(n, i + half + 1)])
            for i in range(n)]


def panel_histogram(ax, values, tick, refresh, offset, core):
    """Observed counts against the model density, binned at a sixteenth of a
    tick so the flat top is resolved rather than averaged into a lump."""
    lo = min(values)
    top = lo + CORE_TICKS * tick
    step = tick / 16.0
    edges = np.arange(math.floor(lo / step) * step, top + step, step)
    ax.hist(np.array(values) / 1000.0, bins=edges / 1000.0, alpha=0.75,
            edgecolor="black", linewidth=0.3, label="Observed")

    xs = np.linspace(lo, top, 1200)
    density = np.array([model_pdf(x - offset, tick, refresh) for x in xs])
    ax.plot(xs / 1000.0, len(core) * step * density, linewidth=2.0,
            label="Fitted model")
    for q in (0.25, 0.5, 0.75):
        ax.axvline((offset + model_quantile(q, tick, refresh)) / 1000.0,
                   linestyle="--", linewidth=0.9, alpha=0.6)

    beyond = len(values) - len(core)
    if beyond:
        ax.text(0.98, 0.95,
                "%d trial(s) beyond %.0f ticks, off-plot\n"
                "(excluded from the fit, not from the data)"
                % (beyond, CORE_TICKS),
                transform=ax.transAxes, ha="right", va="top", fontsize=8)
    ax.set_title("Distribution vs fitted model")
    ax.set_xlabel("End-to-end latency (ms)")
    ax.set_ylabel("Trials")
    ax.grid(alpha=0.18)
    ax.legend(fontsize=9)


def panel_ecdf(ax, values, tick, refresh, offset):
    """Binning-free version of panel 1. A histogram's shape depends on where the
    edges landed; an ECDF has no such freedom."""
    srt = np.sort(np.array(values))
    ax.step(srt / 1000.0, np.arange(1, len(srt) + 1) / len(srt), where="post",
            linewidth=1.8, label="Observed")
    top = min(values) + CORE_TICKS * tick
    xs = np.linspace(min(values), top, 1000)
    ax.plot(xs / 1000.0, [model_cdf(x - offset, tick, refresh) for x in xs],
            linewidth=2.0, label="Fitted model")
    # Clipped to the region the model reaches. A single 80 ms stutter otherwise
    # sets the axis and squeezes the entire comparison into the left fifth of
    # the panel, where a visible gap between the two curves cannot be seen. The
    # trials past the edge are not hidden -- they are the timeline's subject,
    # and the count is stated here.
    beyond = sum(1 for v in values if v > top)
    ax.set_xlim(min(values) / 1000.0 * 0.98, top / 1000.0)
    if beyond:
        ax.text(0.98, 0.06, "%d trial(s) beyond this axis" % beyond,
                transform=ax.transAxes, ha="right", fontsize=8)
    ax.set_title("Cumulative distribution")
    ax.set_xlabel("Latency (ms)")
    ax.set_ylabel("Cumulative probability")
    ax.set_ylim(0, 1.02)
    ax.grid(alpha=0.18)
    ax.legend(fontsize=9)


def panel_qq(ax, core, tick, refresh, offset):
    """Observed quantile against model quantile, over the fit population.

    On the diagonal, the model holds everywhere. Off it, WHERE it leaves tells
    you what broke: a lifted right end is a heavy tail, a flattened middle is
    two machine states, a bend at the left is the sensor tripping early.
    """
    n = len(core)
    srt = sorted(core)
    # Hazen plotting positions ((i-0.5)/n): unbiased at the extremes, where i/n
    # would demand the model's 100th percentile of the largest sample.
    theo = [offset + model_quantile((i + 0.5) / n, tick, refresh)
            for i in range(n)]
    ax.scatter(np.array(theo) / 1000.0, np.array(srt) / 1000.0, s=8, alpha=0.6)
    span = [min(theo[0], srt[0]) / 1000.0, max(theo[-1], srt[-1]) / 1000.0]
    ax.plot(span, span, "k--", linewidth=1.2, alpha=0.7, label="Exact agreement")
    ax.set_title("Q-Q: model vs observed (fit population, n=%d)" % n)
    ax.set_xlabel("Model quantile (ms)")
    ax.set_ylabel("Observed quantile (ms)")
    ax.grid(alpha=0.18)
    ax.legend(fontsize=9)


def panel_timeline(ax, cap, tick, offset, refresh):
    """Every trial in log order. The only panel that can show a run drifting."""
    trials = [t for t, _ in cap.latency]
    values = [v for _, v in cap.latency]
    ax.scatter(trials, np.array(values) / 1000.0, s=9, alpha=0.6,
               label="Completed")

    if len(values) >= 30:
        window = max(15, len(values) // 20)
        ax.plot(trials, np.array(rolling_median(values, window)) / 1000.0,
                linewidth=2.0, color="crimson",
                label="Rolling median (%d)" % window)

    # The top of the fit window as a line, not a shaded band: the band spans
    # three ticks, which on a healthy run is most of the panel, so it read as
    # background rather than as a boundary.
    ax.axhline((min(values) + CORE_TICKS * tick) / 1000.0, linestyle=":",
               linewidth=1.2, color="grey", label="Fit window top")

    ceiling = max(values) / 1000.0
    if cap.timeouts:
        ax.scatter(cap.timeouts, np.full(len(cap.timeouts), ceiling * 1.04),
                   marker="x", s=40, linewidths=1.4, color="red",
                   label="TIMEOUT (no detection)")
    if cap.impossible:
        ax.scatter([t for t, _ in cap.impossible],
                   [v / 1000.0 for _, v in cap.impossible],
                   marker="^", s=35, color="darkorange", label="IMPOSSIBLE")
    if cap.aborted:
        ax.text(0.99, 0.94, "ABORTED: %d" % cap.aborted, transform=ax.transAxes,
                ha="right", va="top", fontsize=9, color="red")

    ax.set_title("Latency by trial — drift, clustering and lost trials")
    ax.set_xlabel("Trial")
    ax.set_ylabel("Latency (ms)")
    ax.grid(alpha=0.18)
    ax.legend(fontsize=8, ncol=5, loc="upper left")


def panel_wire(ax, wire_us):
    """The instrument checking itself. This span is one HID poll interval wide
    by construction, so its mean is known before the run starts."""
    if not wire_us:
        ax.text(0.5, 0.5,
                "No trigger->wire lines.\n\nEvery trial was tap-driven, so the\n"
                "jig injected nothing and adds no\nforwarding overhead. This is "
                "the\ncleanest rig, not missing data.",
                ha="center", va="center", transform=ax.transAxes, fontsize=10)
        ax.set_axis_off()
        return
    ax.hist(np.array(wire_us) / 1000.0, bins=40, alpha=0.8, edgecolor="black",
            linewidth=0.3)
    mean = statistics.fmean(wire_us)
    ax.axvline(mean / 1000.0, color="crimson", linewidth=1.6,
               label="Mean %.2f ms" % (mean / 1000.0))
    ax.axvline(WIRE_EXPECT_US / 1000.0, color="black", linestyle="--",
               linewidth=1.2, label="Expected %.2f ms" % (WIRE_EXPECT_US / 1000))
    ax.set_title("Jig overhead: trigger -> report on wire (n=%d)" % len(wire_us))
    ax.set_xlabel("Overhead (ms)")
    ax.set_ylabel("Trials")
    ax.grid(alpha=0.18)
    ax.legend(fontsize=9)
    if abs(mean - WIRE_EXPECT_US) > 400.0:
        ax.text(0.5, 0.92, "!! off the known answer — the measurement is suspect",
                transform=ax.transAxes, ha="center", color="red", fontsize=9)


def summary_lines(cap, tick, refresh, offset, core, refresh_hz):
    values = cap.latency_us
    srt = sorted(values)
    n = len(values)
    total = len(cap.events)
    obs_iqr = pctl(sorted(core), 75) - pctl(sorted(core), 25)
    pred_iqr = (model_quantile(0.75, tick, refresh)
                - model_quantile(0.25, tick, refresh))

    left = [
        ("CAPTURE", None),
        ("trials logged", "%d" % total),
        ("completed", "%d  (%.1f%%)" % (n, 100.0 * n / (total or 1))),
        ("TIMEOUT", "%d" % len(cap.timeouts)),
        ("IMPOSSIBLE", "%d" % len(cap.impossible)),
        ("ABORTED", "%d" % cap.aborted),
        ("", None),
        ("DISTRIBUTION", None),
        ("min", "%.2f ms  (%.3f fr)" % (srt[0] / 1000.0, srt[0] / tick)),
        ("median", "%.2f ms  (%.3f fr)"
         % (pctl(srt, 50) / 1000.0, pctl(srt, 50) / tick)),
        ("mean", "%.2f ms  (%.3f fr)"
         % (statistics.fmean(values) / 1000.0, statistics.fmean(values) / tick)),
        ("p95", "%.2f ms  (%.3f fr)"
         % (pctl(srt, 95) / 1000.0, pctl(srt, 95) / tick)),
        ("max", "%.2f ms  (%.3f fr)" % (srt[-1] / 1000.0, srt[-1] / tick)),
    ]
    if n > 1:
        sd = statistics.stdev(values)
        left.append(("sem", "%.2f ms" % (sd / math.sqrt(n) / 1000.0)))

    right = [
        ("MODEL", None),
        ("game tick", "%.3f ms" % (tick / 1000.0)),
        ("refresh", "%.3f ms (%.2f Hz)" % (refresh / 1000.0, refresh_hz)
         if refresh_hz else "not supplied"),
        ("fit population", "%d of %d" % (len(core), n)),
        ("", None),
        ("SHAPE", None),
        ("observed IQR", "%.2f ms" % (obs_iqr / 1000.0)),
        ("predicted IQR", "%.2f ms" % (pred_iqr / 1000.0)),
        ("ratio", "%.3f" % (obs_iqr / pred_iqr if pred_iqr else float("nan"))),
        ("", None),
        ("OFFSET", None),
        ("fitted", "%.2f ms  (%.3f fr)" % (offset / 1000.0, offset / tick)),
    ]
    if len(values) >= 30:
        mid = len(values) // 2
        drift = (statistics.median(values[mid:])
                 - statistics.median(values[:mid]))
        right.insert(4, ("half-to-half drift", "%+.2f ms" % (drift / 1000.0)))

    # Wrapped by hand. matplotlib's wrap=True measures against the figure, not
    # against the axes it was placed in, so on a two-column panel it runs off
    # the right edge instead of breaking.
    note = ("The offset is everything the model does not describe: the host USB "
            "stack, the OS input queue,\nthe game's present path, panel scanout "
            "and pixel response. It is fitted, not predicted -- the model\n"
            "predicts only the WIDTH of the distribution, and the offset is what "
            "lines the two up.")
    return left, right, note


def panel_summary(ax, cap, tick, refresh, offset, core, refresh_hz):
    ax.set_axis_off()
    left, right, note = summary_lines(cap, tick, refresh, offset, core,
                                      refresh_hz)
    # Row pitch is derived from the longest column rather than fixed, so the
    # panel stays legible whatever its height ratio is. A hard-coded pitch
    # overlapped every row the moment the panel was made shorter.
    top, floor = 0.97, 0.28   # below `floor` belongs to the note
    dy = (top - floor) / max(len(left), len(right))
    for col, rows in ((0.02, left), (0.52, right)):
        y = top
        for label, value in rows:
            if value is None:
                if label:
                    ax.text(col, y, label, transform=ax.transAxes, va="top",
                            fontsize=10.5, fontweight="bold")
            else:
                ax.text(col, y, label, transform=ax.transAxes, va="top",
                        fontsize=9.5, family="DejaVu Sans Mono")
                ax.text(col + 0.24, y, value, transform=ax.transAxes, va="top",
                        fontsize=9.5, family="DejaVu Sans Mono")
            y -= dy
    ax.text(0.02, 0.02, note, transform=ax.transAxes, va="bottom", fontsize=9,
            style="italic", color="#333333")


def plot(cap, name, out, refresh_hz=None, content_hz=None, dpi=140):
    tick, tick_src = cap.frame_us(content_hz)
    refresh = 1e6 / refresh_hz if refresh_hz else 0.0
    values = cap.latency_us
    offset, core = fit_offset(values, tick, refresh)

    fig = plt.figure(figsize=(15, 17))
    gs = fig.add_gridspec(4, 2, height_ratios=[1.1, 0.95, 1.0, 1.05],
                          hspace=0.33, wspace=0.22)
    panel_histogram(fig.add_subplot(gs[0, 0]), values, tick, refresh, offset,
                    core)
    panel_ecdf(fig.add_subplot(gs[0, 1]), values, tick, refresh, offset)
    panel_timeline(fig.add_subplot(gs[1, :]), cap, tick, offset, refresh)
    panel_qq(fig.add_subplot(gs[2, 0]), core, tick, refresh, offset)
    panel_wire(fig.add_subplot(gs[2, 1]), cap.wire_us)
    panel_summary(fig.add_subplot(gs[3, :]), cap, tick, refresh, offset, core,
                  refresh_hz)

    fig.suptitle("lagjig — %s\n%.3f Hz game tick (from %s) · %s"
                 % (name, 1e6 / tick, tick_src,
                    "%.3f Hz display" % refresh_hz if refresh_hz
                    else "display refresh not supplied"),
                 fontsize=15, fontweight="bold")
    fig.text(0.5, 0.008,
             "Fitted curves use the core population (within %.0f ticks of the "
             "fastest trial); every observation is drawn. Nothing is trimmed."
             % CORE_TICKS, ha="center", fontsize=8.5)

    fig.savefig(out, dpi=dpi, bbox_inches="tight")
    plt.close(fig)
