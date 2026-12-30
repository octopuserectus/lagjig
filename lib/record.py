"""Recording a capture from the jig.

Waits for the board, survives it being unplugged or reflashed, and stops on
Ctrl+C or after a set number of completed trials.
"""

import re
import signal
import statistics
import sys
import time
from datetime import datetime

import serial_port

# Shown even in the compact view: the reading beside one of these is lost or
# suspect, which is worth knowing during the run.
FAILURE_RE = re.compile(r"WARNING|TIMEOUT|IMPOSSIBLE|ABORTED")
ROUTINE_RE = re.compile(r"LATENCY|trigger->wire|TAP observe|^hb |^params ")
LATENCY_RE = re.compile(r"LATENCY\s+(\d+)")


class Recorder:
    def __init__(self, ui, path, host_line, limit=None, verbose=False):
        self.ui, self.path, self.limit = ui, path, limit
        self.live = sys.stdout.isatty() and not verbose
        self.host_line = host_line
        self.file = None
        self.latency = []
        self.lost = 0
        self.unmoved = False
        self._status_len = 0

    @property
    def done(self):
        return self.limit is not None and len(self.latency) >= self.limit

    def say(self, text, *styles):
        self._clear_status()
        self.ui.raw(self.ui.c(text, *styles) if styles else text)
        sys.stdout.flush()

    def _clear_status(self):
        if self._status_len:
            sys.stdout.write("\r" + " " * self._status_len + "\r")
            self._status_len = 0

    def _show_status(self):
        n = len(self.latency)
        goal = "/%d" % self.limit if self.limit else ""
        text = "  %d%s trials" % (n, goal)
        if n:
            recent = statistics.median(self.latency[-1000:])
            text += "   median %.2f ms" % (recent / 1000.0)
        if self.lost:
            text += "   %d lost" % self.lost
        if self.unmoved and not n:
            text += "   sensor has not seen a change yet"
        self._clear_status()
        sys.stdout.write(text)
        sys.stdout.flush()
        self._status_len = len(text)

    def _save(self, text):
        stamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        if self.file is None:
            # Opened on the first line, so an abandoned wait leaves no file.
            # Line buffered, so a crash loses at most one line.
            self.file = open(self.path, "x", encoding="utf-8", buffering=1)
            if self.host_line:
                self.file.write("%s  %s\n" % (stamp, self.host_line))
        row = "%s  %s" % (stamp, text)
        self.file.write(row + "\n")
        return row

    def line(self, text):
        row = self._save(text)
        m = LATENCY_RE.search(text)
        failed = FAILURE_RE.search(text)
        if m:
            self.latency.append(int(m.group(1)))
        elif failed and text.startswith("trial"):
            self.lost += 1
        if text.startswith("hb "):
            self.unmoved = "moved=NO" in text

        if not self.live or not ROUTINE_RE.search(text):
            self.say(row, *(("brred",) if failed else
                            ("green",) if m else ("dim",)))
        if self.live:
            self._show_status()

    def stream(self, port):
        """Read until the board goes away (returns) or the run is complete."""
        buf = b""
        while not self.done:
            try:
                buf += port.read()
            except OSError:
                return
            while b"\n" in buf and not self.done:
                raw, buf = buf.split(b"\n", 1)
                text = raw.decode("utf-8", "replace").rstrip()
                if text:
                    self.line(text)

    def run(self, forced_port=None):
        """Returns True if anything was recorded."""
        # systemd stops a unit with SIGTERM; treat it like Ctrl+C so the capture
        # still gets its report.
        signal.signal(signal.SIGTERM, signal.default_int_handler)
        waiting = False
        failures = 0
        try:
            while not self.done:
                name = serial_port.find_port(forced_port)
                if not name:
                    if not waiting:
                        self.say("Waiting for %s. Plug it in whenever."
                                 % (forced_port or "the jig"), "yellow")
                        waiting = True
                    time.sleep(0.5)
                    continue
                waiting = False
                try:
                    port = serial_port.Port(name)
                except OSError:
                    # The system can list a port a moment before it will open.
                    failures += 1
                    if failures < 10:
                        time.sleep(0.3)
                        continue
                    for text in serial_port.explain_busy(name):
                        self.say(text, "brred")
                    break
                failures = 0
                self.say("Connected on %s. Ctrl+C to stop." % name, "green")
                try:
                    self.stream(port)
                finally:
                    port.close()
                if not self.done:
                    self.say("Board disconnected.", "yellow")
        except KeyboardInterrupt:
            pass
        finally:
            self._clear_status()
            if self.file:
                self.file.close()
        return self.file is not None
