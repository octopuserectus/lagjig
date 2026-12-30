"""Reading a lagjig capture, and the sampling model it is read against.

Shared by every command, so a report, a plot and a comparison of the same file
cannot disagree about what is in it. Standard library only.
"""

import math
import re
import statistics

# Game logic rate assumed when neither the command line nor the capture says.
CONTENT_HZ = 60.0

# `src=` in the log. t0 differs between them (see README, "What it measures"),
# so trials from different sources must never share a distribution.
SOURCES = {0: "synthetic", 1: "tap", 2: "host"}

# Trials slower than the fastest by more than this many ticks are outside what
# sampling phase can explain: one tick plus one refresh interval is the whole
# budget, so three ticks past the floor is a dropped or repeated frame, a
# different phenomenon measured by the same stopwatch. Excluded from the MODEL
# FIT only, never from a reported distribution.
CORE_TICKS = 3.0

# Not anchored to a word start: older firmware could overflow its USB buffer and
# glue a trial line onto the text before it ("Wavtrial 16 src=0 ...").
TRIAL_RE = re.compile(r"trial\s+(\d+)\s+(.*)$")
SRC_RE = re.compile(r"src=(\d)")
LATENCY_RE = re.compile(r"LATENCY\s+(-?\d+)\s*us")
WIRE_RE = re.compile(r"trigger->wire\s+(-?\d+)\s*us")
IMPOSSIBLE_RE = re.compile(r"IMPOSSIBLE\s+(-?\d+)\s*us")
HEARTBEAT_RE = re.compile(r"(?:^|\s)hb\s.*\btrials=(\d+)")
# Not anchored to column zero: saved lines start with a timestamp.
PARAMS_LINE_RE = re.compile(r"(?:^|\s)params\s+(\w+=\S+.*)$")
# Written by `lagjig.py record`: what the PC knew that the board could not.
HOST_LINE_RE = re.compile(r"(?:^|\s)host\s+(\w+=\S+.*)$")
PARAM_RE = re.compile(r"(\w+)=([\w.]+)")


class Capture:
    """One parsed log file.

    Events are kept IN LOG ORDER as well as split by kind, because order is the
    whole of the health check: a run that lost forty consecutive trials and one
    that lost forty scattered ones have identical counts and different faults.
    """

    def __init__(self):
        self.latency = []      # (trial, us) for completed trials
        self.wire = []         # (trial, us), trigger -> report on the wire
        self.timeouts = []     # trial numbers
        self.impossible = []   # (trial, us) below the firmware's floor
        self.aborted_trials = []
        self.params = {}       # from the firmware
        self.host = {}         # from the recorder
        self.source = {}       # trial -> src number
        self.set_aside = {}    # source name -> trials left out by for_source
        self.moved = None      # last `moved=` heartbeat: True, False or None
        self.events = []       # (trial, kind, us|None) in log order

    @property
    def aborted(self):
        return len(self.aborted_trials)

    @property
    def latency_us(self):
        return [us for _, us in self.latency]

    @property
    def impossible_us(self):
        return [us for _, us in self.impossible]

    @property
    def wire_us(self):
        return [us for _, us in self.wire]

    @property
    def wire_by_trial(self):
        return dict(self.wire)

    @property
    def source_name(self):
        """The one trigger source in this capture, or None if unknown or mixed."""
        kinds = {SOURCES.get(s) for s in self.source.values()}
        return kinds.pop() if len(kinds) == 1 else None

    def for_source(self, want=None):
        """This capture restricted to one trigger source.

        A bare board fires synthetic trials until the first tap, so a tap run
        usually opens with a few trials that have a different t0. Without
        `want`, keep whichever source completed the most trials. What was left
        out is counted in `set_aside`, never dropped silently.
        """
        done = {}
        for trial, _ in self.latency:
            s = self.source.get(trial)
            if s is not None:
                done[s] = done.get(s, 0) + 1
        if want is not None:
            keep = next(k for k, v in SOURCES.items() if v == want)
        elif len(done) > 1:
            keep = max(done, key=done.get)
        else:
            return self

        out = Capture()
        out.params, out.host, out.moved = self.params, self.host, self.moved

        def mine(trial):
            return self.source.get(trial) == keep
        for name in ("latency", "wire", "impossible", "events"):
            setattr(out, name, [e for e in getattr(self, name) if mine(e[0])])
        for name in ("timeouts", "aborted_trials"):
            setattr(out, name, [t for t in getattr(self, name) if mine(t)])
        out.source = {t: s for t, s in self.source.items() if s == keep}
        for trial, _kind, _us in self.events:
            if not mine(trial):
                name = SOURCES.get(self.source.get(trial), "unknown")
                out.set_aside[name] = out.set_aside.get(name, 0) + 1
        return out

    def frame_us(self, content_hz=None):
        """(tick in us, where it came from): command line, then the recorder,
        then the firmware, then the default."""
        if content_hz:
            return 1e6 / content_hz, "--fps"
        if isinstance(self.host.get("fps"), float):
            return 1e6 / self.host["fps"], "capture"
        if isinstance(self.params.get("frame"), float):
            return self.params["frame"], "firmware"
        return 1e6 / CONTENT_HZ, "default"

    def refresh_hz(self, override=None):
        """Display refresh: command line, then what was recorded, else None."""
        hz = override or self.host.get("refresh")
        return hz if isinstance(hz, float) else None


def parse_log(path):
    """Read a capture. Unrecognised lines are ignored: a log is a transcript and
    carries heartbeats, warnings and boot banners.

    The board numbers trials from 1 after every reset. Those are renumbered to
    run on from the previous ones, so a trial number is unique in the file.
    """
    cap = Capture()
    base = last = 0
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            for regex, into in ((PARAMS_LINE_RE, cap.params),
                                (HOST_LINE_RE, cap.host)):
                m = regex.search(line)
                if m:
                    for key, raw in PARAM_RE.findall(m.group(1)):
                        into[key] = _param_value(raw)

            m = HEARTBEAT_RE.search(line)
            if m:
                n = int(m.group(1))
                if n < last:
                    base += last
                last = n
                if "moved=" in line:
                    cap.moved = "moved=yes" in line

            m = TRIAL_RE.search(line)
            if not m:
                continue
            n, rest = int(m.group(1)), m.group(2)
            if n < last:
                base += last
            last = n
            trial = base + n

            m = SRC_RE.search(rest)
            if m:
                cap.source[trial] = int(m.group(1))
            m = WIRE_RE.search(rest)
            if m:
                cap.wire.append((trial, int(m.group(1))))
                continue
            m = LATENCY_RE.search(rest)
            if m:
                cap.latency.append((trial, int(m.group(1))))
                cap.events.append((trial, "latency", int(m.group(1))))
                continue
            m = IMPOSSIBLE_RE.search(rest)
            if m:
                cap.impossible.append((trial, int(m.group(1))))
                cap.events.append((trial, "impossible", int(m.group(1))))
            elif rest.startswith("TIMEOUT"):
                cap.timeouts.append(trial)
                cap.events.append((trial, "timeout", None))
            elif rest.startswith("ABORTED"):
                cap.aborted_trials.append(trial)
    return cap


def _param_value(raw):
    """`params` values are `key=value` with the unit welded on. Strip a `us`
    suffix and return a float where there is a number, else the word itself --
    `photo=digital` and `edge=auto` are values too."""
    body = raw[:-2] if raw.endswith("us") else raw
    try:
        return float(body)
    except ValueError:
        return raw


# ---------------------------------------------------------------------------
# The model: a fixed cost, plus the phase of two independent clocks.
#
# The press waits 0..1 tick to be sampled and the resulting frame waits 0..1
# refresh interval to be scanned out. Both are uniform and independent, so their
# sum is a trapezoid -- flat-topped, with ramps one refresh interval wide at each
# end. Closed form throughout; no simulation, nothing to seed.
#
# Note what is NOT in here: the fixed cost itself. The host USB stack, the OS
# input queue, the game's present path, panel scanout and pixel response are all
# absent, which is why these functions describe the SHAPE of a capture and the
# offset has to be fitted rather than predicted.

def model_cdf(x, tick, refresh):
    """P(sampling+present phase <= x), x in us."""
    a, b = max(tick, refresh), min(tick, refresh)
    if x <= 0.0:
        return 0.0
    if b <= 0.0:
        return min(1.0, x / a)
    if x < b:
        return x * x / (2.0 * a * b)
    if x < a:
        return (x - b / 2.0) / a
    if x < a + b:
        return 1.0 - (a + b - x) ** 2 / (2.0 * a * b)
    return 1.0


def model_quantile(q, tick, refresh):
    """Inverse of model_cdf."""
    a, b = max(tick, refresh), min(tick, refresh)
    if b <= 0.0:
        return a * q
    knee = b / (2.0 * a)
    if q < knee:
        return math.sqrt(2.0 * a * b * q)
    if q < 1.0 - knee:
        return a * q + b / 2.0
    return a + b - math.sqrt(2.0 * a * b * (1.0 - q))


def model_pdf(x, tick, refresh):
    """Density of the same trapezoid. Only the plots need it, but it belongs
    beside the CDF it has to stay consistent with."""
    a, b = max(tick, refresh), min(tick, refresh)
    if b <= 0.0:
        return 1.0 / a if 0.0 <= x <= a else 0.0
    if x < 0.0 or x > a + b:
        return 0.0
    if x < b:
        return x / (a * b)
    if x < a:
        return 1.0 / a
    return (a + b - x) / (a * b)


def pctl(srt, p):
    """Interpolating percentile over an ALREADY SORTED sequence.

    The nearest-rank version this replaced moved the IQR by a whole sample,
    which is visible when the IQR is the statistic being compared against the
    model to three digits.
    """
    if not srt:
        return 0.0
    if len(srt) == 1:
        return float(srt[0])
    pos = (p / 100.0) * (len(srt) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(srt) - 1)
    return srt[lo] + (srt[hi] - srt[lo]) * (pos - lo)


def offset_from_median(values, tick, refresh):
    """The fixed cost that lines the model up with a capture.

    Median rather than mean, and shared by every command so a plotted curve, a
    reported number and a difference between two runs are the same quantity. The
    whole point of the core population is that a stutter is a different
    phenomenon; a robust estimator is what stops the fit lurching when one lands.
    """
    return statistics.median(values) - model_quantile(0.5, tick, refresh)


def core_population(latency_us, frame_us):
    """The trials the model is allowed to be fitted against. Returns
    (core, dropped) with core sorted; see CORE_TICKS."""
    srt = sorted(latency_us)
    if not srt:
        return [], 0
    core = [v for v in srt if v <= srt[0] + CORE_TICKS * frame_us]
    return core, len(srt) - len(core)
