"""Terminal output for the lagjig tools, and the saved report.

Styling is recorded as markers and resolved per target when a line is written,
so one pass can feed a colour terminal and a plain text file. Colour is dropped
when output is piped or NO_COLOR is set, and the box glyphs when the console
cannot encode them.
"""

import os
import re
import shutil
import sys
import textwrap

_SGR = {
    "reset": "\033[0m", "bold": "\033[1m", "dim": "\033[2m",
    "red": "\033[31m", "green": "\033[32m", "yellow": "\033[33m",
    "blue": "\033[34m", "magenta": "\033[35m", "cyan": "\033[36m",
    "brwhite": "\033[97m", "brcyan": "\033[96m", "bryellow": "\033[93m",
    "brred": "\033[91m", "brgreen": "\033[92m",
}

# Private markers. A styled run is recorded in the string and resolved when the
# line reaches a target, so one pass can feed a colour terminal and a plain file.
_OPEN, _SEP, _CLOSE = "\x00", "\x01", "\x02"
_MARKUP_RE = re.compile("%s([a-z,]*)%s(.*?)%s" % (_OPEN, _SEP, _CLOSE), re.S)

# Status vocabulary. Three levels, because a report that can say "bad" about six
# different severities says nothing. OK = as expected. WARN = look at this
# before trusting the run. BAD = the run is not measuring what it claims.
_GLYPH_UNICODE = {"ok": "✓", "warn": "!", "bad": "✗", "info": "·"}
_GLYPH_ASCII = {"ok": "[ok]", "warn": "[!]", "bad": "[X]", "info": "-"}
_LEVEL_COLOUR = {"ok": "green", "warn": "yellow", "bad": "brred", "info": "dim"}

_BLOCKS = " ▏▎▍▌▋▊▉█"   # eighth-width steps, for sub-character bar resolution


def _enable_windows_ansi():
    """Windows consoles need VT processing turned on explicitly; without this
    the codes are printed literally, which is worse than having no colour."""
    if os.name != "nt":
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        # -11 = STD_OUTPUT_HANDLE, 0x0004 = ENABLE_VIRTUAL_TERMINAL_PROCESSING
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except Exception:
        return False


def strip_markup(text):
    return _MARKUP_RE.sub(lambda m: m.group(2), text)


def _render(text, colour):
    if not colour:
        return strip_markup(text)

    def paint(m):
        codes = "".join(_SGR[s] for s in m.group(1).split(",") if s in _SGR)
        return codes + m.group(2) + _SGR["reset"] if codes else m.group(2)
    return _MARKUP_RE.sub(paint, text)


class UI:
    def __init__(self, colour=None, ascii_only=False, width=None, stream=None):
        out = stream or sys.stdout
        tty = hasattr(out, "isatty") and out.isatty()
        if colour is None:
            # NO_COLOR is a convention, not a value: its presence is the signal.
            colour = tty and "NO_COLOR" not in os.environ
        if colour:
            colour = _enable_windows_ansi()

        self.ascii = ascii_only or not _can_encode(out, "✓█━")
        self.glyphs = _GLYPH_ASCII if self.ascii else _GLYPH_UNICODE
        self.width = width or min(shutil.get_terminal_size((78, 24)).columns or 78, 78)
        self._targets = [(out, colour)]
        self.colour = colour
        self.findings = []     # every (level, text) passed to status()

    def add_screen(self, other):
        """Mirror everything to wherever another UI writes."""
        self._targets.extend(other._targets)

    def add_file(self, handle):
        """Mirror everything to a second stream, unstyled. Called after the
        report has started is fine -- but nothing does that, because a saved
        report missing its own header is worse than no saved report."""
        self._targets.append((handle, False))

    # -- primitives ---------------------------------------------------------

    def c(self, text, *styles):
        """Mark a run for styling. Do not nest, and do not wrap the result --
        textwrap counts the markers as characters."""
        if not styles:
            return text
        return _OPEN + ",".join(styles) + _SEP + str(text) + _CLOSE

    def raw(self, text=""):
        for handle, colour in self._targets:
            try:
                print(_render(text, colour), file=handle)
            except UnicodeEncodeError:
                # A console narrower in encoding than in ambition. Losing a
                # glyph must never lose the number beside it.
                rendered = _render(text, colour)
                enc = getattr(handle, "encoding", None) or "ascii"
                print(rendered.encode(enc, "replace").decode(enc), file=handle)

    def blank(self):
        self.raw()

    def banner(self, title, subtitles=()):
        bar = ("=" if self.ascii else "━") * self.width
        self.raw(self.c(bar, "brcyan"))
        self.raw(self.c(" " + title, "bold", "brwhite"))
        for sub in subtitles:
            self.raw(self.c(" " + sub, "dim"))
        self.raw(self.c(bar, "brcyan"))

    def section(self, name, hint=None):
        """A rule the eye can find when scrolling a long report."""
        lead = ("---" if self.ascii else "━━━") + " "
        text = lead + name + " "
        fill = ("-" if self.ascii else "━") * max(0, self.width - len(text))
        self.blank()
        self.raw(self.c(text + fill, "bold", "cyan"))
        if hint:
            self.note(hint, indent=4)

    def subsection(self, name, hint=None):
        self.blank()
        self.raw("  " + self.c(name, "bold"))
        if hint:
            self.note(hint, indent=4)

    def kv(self, label, value, note="", level=None, indent=2, label_w=22,
           value_w=12):
        """One measurement. Value is column-aligned so a block of them can be
        read down rather than across.

        A label wider than its column still gets a separating space, and a note
        that would push the line past the terminal moves to its own continuation
        line -- both were producing `bootstrap p0.815` and lines that wrapped
        wherever the terminal happened to end.
        """
        style = _LEVEL_COLOUR[level] if level else "brwhite"
        value = str(value)
        lab = label.ljust(label_w) if len(label) < label_w else label + " "
        head = " " * indent + lab
        line = head + self.c(value, style)
        if not note:
            self.raw(line)
            return
        if len(head) + max(len(value), value_w) + 3 + len(note) <= self.width:
            self.raw(line + " " * max(1, value_w - len(value)) + "  "
                     + self.c(note, "dim"))
        else:
            self.raw(line)
            self.note(note, indent=indent + 2)

    def stat_table(self, rows, units=("ms", "frames"), indent=2, label_w=10):
        """The distribution block: label, then one column per unit.

        Two units side by side because neither is sufficient on its own -- ms is
        what the hardware did, frames is whether it matters to the game.
        """
        pad = " " * indent
        head = pad + "".ljust(label_w) + "".join(u.rjust(11) for u in units)
        self.raw(self.c(head, "dim"))
        for label, values, flag in rows:
            cells = "".join(("%10.2f " % v) if i == 0 else ("%10.3f " % v)
                            for i, v in enumerate(values))
            line = pad + label.ljust(label_w) + self.c(cells, "brwhite")
            if flag:
                line += self.c("  " + flag, "yellow")
            self.raw(line)

    def status(self, level, text, indent=2):
        """A verdict, wrapped. The glyph is the point: it is what makes a
        problem findable without reading the sentence first."""
        self.findings.append((level, text))
        glyph = self.glyphs[level]
        lead = " " * indent + glyph + " "
        body = textwrap.wrap(text, max(20, self.width - len(lead)))
        if not body:
            return
        colour = _LEVEL_COLOUR[level] if level in ("bad", "warn") else None
        first = " " * indent + self.c(glyph, _LEVEL_COLOUR[level]) + " "
        self.raw(first + (self.c(body[0], colour) if colour else body[0]))
        for extra in body[1:]:
            pad = " " * len(lead)
            self.raw(pad + (self.c(extra, colour) if colour else extra))

    def note(self, text, indent=4):
        """Explanation. Dim on purpose: it should be there when wanted and
        invisible when skimming for numbers."""
        for line in textwrap.wrap(text, max(20, self.width - indent)):
            self.raw(self.c(" " * indent + line, "dim"))

    def bar(self, fraction, cells):
        """Horizontal bar with eighth-of-a-character resolution, so a histogram
        of similar bins does not collapse into equal-length blocks."""
        fraction = max(0.0, min(1.0, fraction))
        if self.ascii:
            return "#" * int(round(cells * fraction))
        eighths = int(round(cells * fraction * 8))
        full, rest = divmod(eighths, 8)
        return "█" * full + (_BLOCKS[rest] if rest else "")


def _can_encode(stream, probe):
    enc = getattr(stream, "encoding", None)
    if not enc:
        return False
    try:
        probe.encode(enc)
        return True
    except (UnicodeEncodeError, LookupError):
        return False


def report_path(logfile, suffix, ext=".txt"):
    """`run3.txt` -> `run3_analysis.txt`, beside the capture.

    Beside it on purpose: a report is about one capture and is worthless once
    separated from it, so the two sort together and get copied together.
    """
    from pathlib import Path
    p = Path(logfile)
    return p.with_name(p.stem + suffix + ext)
