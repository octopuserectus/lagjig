#!/usr/bin/env python3
"""Record and analyse input latency with the lagjig board.

    python lagjig.py record vsync-on -n 300    record 300 trials, then report
    python lagjig.py report                    report on the latest capture
    python lagjig.py compare vsync-on vsync-off
    python lagjig.py list

With no command it records until Ctrl+C. Captures live in captures/ and can be
named without the folder or the .txt; any other path works too.
"""

import argparse
import io
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CAPTURES = ROOT / "captures"
sys.path.insert(0, str(ROOT / "lib"))

import analyze                              # noqa: E402
import compare                              # noqa: E402
from lagjig_log import SOURCES, parse_log   # noqa: E402
from lagjig_ui import UI, report_path       # noqa: E402

REPORT_SUFFIXES = ("_analysis", "_comparison")


# --- captures ----------------------------------------------------------------

def all_captures():
    """Oldest first."""
    if not CAPTURES.is_dir():
        return []
    files = [p for p in CAPTURES.glob("*.txt")
             if not p.stem.endswith(REPORT_SUFFIXES)]
    return sorted(files, key=lambda p: p.stat().st_mtime)


def find_capture(name):
    for p in (Path(name), Path(name + ".txt"),
              CAPTURES / name, CAPTURES / (name + ".txt")):
        if p.is_file():
            return p
    sys.exit("No capture called %s. `python lagjig.py list` shows what there is."
             % name)


def new_capture_path(name):
    """Never an existing file: a second `vsync-on` becomes `vsync-on-2`."""
    name = name or datetime.now().strftime("%Y-%m-%d_%H%M%S")
    path = Path(name if name.endswith(".txt") else name + ".txt")
    if path.parent == Path("."):
        path = CAPTURES / path
    path.parent.mkdir(parents=True, exist_ok=True)
    first, n = path, 2
    while path.exists():
        path = first.with_name("%s-%d.txt" % (first.stem, n))
        n += 1
    return path


def load(path, source=None):
    cap = parse_log(path).for_source(source)
    if source and not cap.source:
        sys.exit("%s has no %s trials." % (path.name, source))
    return cap


# --- output ------------------------------------------------------------------

def ms(us):
    return "%.2f ms" % (us / 1000.0)


def problems(screen, findings):
    seen = set()
    for level, text in findings:
        if level in ("bad", "warn") and text not in seen:
            seen.add(text)
            screen.status(level, text)


def write_report(path, args, screen, build):
    """Run `build(ui)` into the report file, and the screen too with --full.
    Returns (its result, the findings it raised)."""
    text = io.StringIO()
    ui = UI(stream=text, width=78, ascii_only=args.ascii)
    if args.full:
        ui.add_screen(screen)
    result = build(ui)
    path.write_text(text.getvalue(), encoding="utf-8")
    return result, ui.findings


def make_ui(args):
    return UI(colour=False if args.no_color else None, ascii_only=args.ascii)


def report_one(path, args, screen):
    """Report on one capture. Returns True if it measured anything."""
    cap = load(path, args.source)
    hz = cap.refresh_hz(args.refresh)
    saved = report_path(path, "_analysis")
    result, findings = write_report(
        saved, args, screen,
        lambda ui: analyze.report(ui, cap, path.name, hz, args.fps,
                                  args.bootstrap))
    written = [saved.name]

    if not args.full:
        screen.banner(path.stem, [
            "%d of %d trials completed%s%s"
            % (len(cap.latency), len(cap.events),
               ", %s trigger" % cap.source_name if cap.source_name else "",
               ", %.2f Hz display" % hz if hz else "")])
        if result:
            tick = result["tick"]
            for label in ("median", "mean", "p95", "max"):
                screen.kv(label, ms(result[label]),
                          "%.2f frames" % (result[label] / tick))
            if result["fit"]:
                offset, lo, hi = result["fit"]
                screen.kv("fixed part", ms(offset),
                          "95%% CI %.2f to %.2f" % (lo / 1000.0, hi / 1000.0)
                          if lo is not None else "")
            screen.blank()
            analyze.histogram(screen, cap.latency_us, tick)
            screen.blank()
        problems(screen, findings)
        if not hz:
            screen.note("Display refresh unknown, so the wait for a refresh is "
                        "counted in the fixed part. Pass --refresh to split it "
                        "out.", indent=2)

    if args.csv:
        out = report_path(path, "_trials", ".csv")
        analyze.write_csv(out, cap, cap.frame_us(args.fps)[0])
        written.append(out.name)
    if result and not args.no_plot:
        try:
            import visualize
        except ImportError:
            screen.note("No plot: that needs `pip install matplotlib`.", indent=2)
        else:
            out = report_path(path, "_analysis", ".png")
            visualize.plot(cap, path.name, out, hz, args.fps)
            written.append(out.name)
    screen.note("Saved %s in %s" % (", ".join(written), path.resolve().parent),
                indent=2)
    return result is not None


# --- commands ----------------------------------------------------------------

def cmd_record(args):
    from display import primary_refresh_hz
    from record import Recorder

    screen = make_ui(args)
    path = new_capture_path(args.name)
    hz = args.refresh or primary_refresh_hz()
    host = []
    if hz:
        host.append("refresh=%.3f" % hz)
        screen.note("Display: %.2f Hz%s" % (
            hz, "" if args.refresh else
            " (the primary one; use --refresh if the sensor is on another)"),
            indent=0)
    else:
        screen.note("Could not read the display's refresh rate; pass --refresh.",
                    indent=0)
    if args.fps:
        host.append("fps=%.3f" % args.fps)

    rec = Recorder(screen, path, "host " + " ".join(host) if host else None,
                   args.trials, args.verbose)
    if not rec.run(args.port):
        screen.note("Nothing recorded.", indent=0)
        return 1
    screen.raw("Saved %s" % path)
    if args.no_report:
        return 0
    return 0 if report_one(path, args, screen) else 1


def cmd_report(args):
    paths = [find_capture(n) for n in args.capture] or all_captures()[-1:]
    if not paths:
        sys.exit("No captures yet. Make one with `python lagjig.py record`.")
    screen = make_ui(args)
    results = [report_one(p, args, screen) for p in paths]
    return 0 if all(results) else 1


def cmd_compare(args):
    if len(args.capture) == 2:
        path_a, path_b = (find_capture(n) for n in args.capture)
    elif not args.capture:
        latest = all_captures()[-2:]
        if len(latest) < 2:
            sys.exit("Comparing needs two captures in %s." % CAPTURES)
        path_a, path_b = latest
    else:
        sys.exit("Name two captures, or none to compare the latest two.")

    a, b = load(path_a, args.source), load(path_b, args.source)
    for cap, path in ((a, path_a), (b, path_b)):
        if not cap.latency:
            sys.exit("%s has no completed trials to compare." % path.name)

    screen = make_ui(args)
    saved = path_a.with_name("%s_vs_%s_comparison.txt"
                             % (path_a.stem, path_b.stem))
    out, findings = write_report(
        saved, args, screen,
        lambda ui: compare.report(ui, a, b, path_a.name, path_b.name,
                                  args.refresh, args.fps, args.bootstrap))
    if not args.full:
        screen.banner("%s -> %s" % (path_a.stem, path_b.stem),
                      ["%d and %d trials. Negative means %s is faster."
                       % (len(a.latency), len(b.latency), path_b.stem)])
        for label in ("fixed part", "median", "mean"):
            est, lo, hi = out[label]
            screen.kv(label, "%+.2f ms" % (est / 1000.0),
                      "95%% CI %+.2f to %+.2f" % (lo / 1000.0, hi / 1000.0)
                      if lo == lo else "")
        screen.blank()
        screen.status(*out["verdict"])
        problems(screen, [f for f in findings if f != out["verdict"]])
    screen.note("Saved %s" % saved.resolve(), indent=2)
    return 0 if out["safe"] else 2


def cmd_list(args):
    files = all_captures()
    if not files:
        print("No captures in %s" % CAPTURES)
    for path in files:
        cap = load(path)
        values = sorted(cap.latency_us)
        median = ms(values[len(values) // 2]) if values else "-"
        when = datetime.fromtimestamp(path.stat().st_mtime)
        print("%-28s %s  %5d trials  %10s  %s"
              % (path.stem, when.strftime("%Y-%m-%d %H:%M"), len(values), median,
                 cap.source_name or ""))
    return 0


# --- command line ------------------------------------------------------------

def positive(kind):
    def convert(text):
        value = kind(text)
        if value <= 0:
            raise argparse.ArgumentTypeError("must be above zero")
        return value
    return convert


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--refresh", type=positive(float), metavar="HZ",
                        help="display refresh rate (normally recorded for you)")
    common.add_argument("--fps", type=positive(float), metavar="HZ",
                        help="the game's logic rate, if it is not 60")
    common.add_argument("--no-color", action="store_true")
    common.add_argument("--ascii", action="store_true",
                        help="no box or block characters")

    analysis = argparse.ArgumentParser(add_help=False)
    analysis.add_argument("--full", action="store_true",
                          help="print the whole report, not just the summary")
    analysis.add_argument("--source", choices=sorted(SOURCES.values()),
                          help="which trials to use (default: the commonest)")
    analysis.add_argument("--bootstrap", type=int, metavar="N", default=2000,
                          help="resamples behind the intervals; 0 turns them off")

    plots = argparse.ArgumentParser(add_help=False)
    plots.add_argument("--no-plot", action="store_true")
    plots.add_argument("--csv", action="store_true",
                       help="also write one row per trial")

    ap = argparse.ArgumentParser(
        prog="lagjig.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", metavar="command")

    p = sub.add_parser("record", parents=[common, analysis, plots],
                       help="record a capture, then report on it")
    p.add_argument("name", nargs="?", help="default: the date and time")
    p.add_argument("-n", "--trials", type=positive(int), metavar="N",
                   help="stop after N completed trials (default: on Ctrl+C)")
    p.add_argument("--port", help="serial port, if it is not found by itself")
    p.add_argument("-v", "--verbose", action="store_true",
                   help="show every line from the board")
    p.add_argument("--no-report", action="store_true")
    p.set_defaults(run=cmd_record)

    p = sub.add_parser("report", parents=[common, analysis, plots],
                       help="report on captures (default: the latest)")
    p.add_argument("capture", nargs="*")
    p.set_defaults(run=cmd_report)

    p = sub.add_parser("compare", parents=[common, analysis],
                       help="compare two captures (default: the latest two)")
    p.add_argument("capture", nargs="*", metavar="A B")
    p.set_defaults(run=cmd_compare)

    p = sub.add_parser("list", help="list the captures")
    p.set_defaults(run=cmd_list)
    return ap


def main():
    args = build_parser().parse_args(sys.argv[1:] or ["record"])
    return args.run(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
