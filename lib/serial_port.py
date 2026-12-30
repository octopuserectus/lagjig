"""Finding and reading the jig's USB serial port on Windows and Linux.

Standard library only. SteamOS has a read-only root filesystem, so a pyserial
dependency would be the hardest part of taking the jig to a Steam Deck.

DTR HAS TO BE DROPPED AND RAISED AGAIN AFTER OPENING. The firmware prints its
`params` line when DTR goes from 0 to 1. Linux raises DTR during open, before
anyone is listening, so without the toggle the capture has no params line. The
input buffer is cleared while DTR is low: clearing it afterwards can throw away
the very line the toggle asked for.
"""

import os
import sys
import time

VID, PID = "cafe", "4004"
READ_TIMEOUT_S = 0.5
DTR_LOW_S = 0.1


class PortBusy(OSError):
    """The port exists but will not open."""


if sys.platform == "win32":
    import ctypes
    import winreg
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _INVALID = ctypes.c_void_p(-1).value
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                                 wintypes.DWORD, ctypes.c_void_p,
                                 wintypes.DWORD, wintypes.DWORD,
                                 wintypes.HANDLE]
    _k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                              ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    for _name in ("GetCommState", "SetCommState", "SetCommTimeouts"):
        getattr(_k32, _name).argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    for _name in ("EscapeCommFunction", "PurgeComm"):
        getattr(_k32, _name).argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]

    class _DCB(ctypes.Structure):
        _fields_ = [("DCBlength", wintypes.DWORD), ("BaudRate", wintypes.DWORD),
                    ("fBits", wintypes.DWORD), ("wReserved", wintypes.WORD),
                    ("XonLim", wintypes.WORD), ("XoffLim", wintypes.WORD),
                    ("ByteSize", ctypes.c_ubyte), ("Parity", ctypes.c_ubyte),
                    ("StopBits", ctypes.c_ubyte), ("Chars", ctypes.c_char * 5),
                    ("wReserved1", wintypes.WORD)]

    def _subkeys(key):
        i = 0
        while True:
            try:
                yield winreg.EnumKey(key, i)
            except OSError:
                return
            i += 1

    def present_ports():
        """COM ports that exist right now. The registry's USB tree remembers
        every device ever plugged in; this list does not."""
        names = set()
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                i = 0
                while True:
                    names.add(winreg.EnumValue(key, i)[1].upper())
                    i += 1
        except OSError:
            pass
        return names

    def usb_ports(vid, pid):
        """COM ports ever assigned to this USB device."""
        prefix = ("VID_%s&PID_%s" % (vid, pid)).upper()
        root = r"SYSTEM\CurrentControlSet\Enum\USB"
        found = []
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root) as usb:
            for dev in _subkeys(usb):
                if not dev.upper().startswith(prefix):
                    continue
                with winreg.OpenKey(usb, dev) as dev_key:
                    for instance in _subkeys(dev_key):
                        try:
                            with winreg.OpenKey(
                                    dev_key,
                                    instance + r"\Device Parameters") as p:
                                found.append(
                                    winreg.QueryValueEx(p, "PortName")[0])
                        except OSError:
                            continue
        return found

    def find_port(forced=None):
        here = present_ports()
        for name in ([forced] if forced else usb_ports(VID, PID)):
            if name.upper() in here:
                return name.upper()
        return None

    def explain_busy(port):
        return ["%s is there but will not open. Another program is probably "
                "using it: close any other serial monitor." % port]

    class Port:
        def __init__(self, name):
            self.name = name
            # GENERIC_READ | GENERIC_WRITE, exclusive, OPEN_EXISTING
            self._h = _k32.CreateFileW("\\\\.\\" + name, 0xC0000000, 0, None,
                                       3, 0, None)
            if self._h == _INVALID:
                self._h = None
                raise PortBusy(ctypes.get_last_error(), "cannot open " + name)
            try:
                self._configure()
            except BaseException:
                self.close()
                raise

        def _check(self, ok):
            if not ok:
                raise ctypes.WinError(ctypes.get_last_error())

        def _configure(self):
            dcb = _DCB()
            dcb.DCBlength = ctypes.sizeof(dcb)
            self._check(_k32.GetCommState(self._h, ctypes.byref(dcb)))
            dcb.BaudRate, dcb.ByteSize = 115200, 8
            dcb.Parity = dcb.StopBits = 0
            dcb.fBits = 1       # binary mode, no flow control, DTR low
            self._check(_k32.SetCommState(self._h, ctypes.byref(dcb)))
            # MAXDWORD, MAXDWORD, n: return as soon as there is anything, or
            # empty-handed after n ms.
            timeouts = (wintypes.DWORD * 5)(
                0xFFFFFFFF, 0xFFFFFFFF, int(READ_TIMEOUT_S * 1000), 0, 500)
            self._check(_k32.SetCommTimeouts(self._h, timeouts))
            _k32.EscapeCommFunction(self._h, 6)     # CLRDTR
            time.sleep(DTR_LOW_S)
            _k32.PurgeComm(self._h, 0x0008)         # PURGE_RXCLEAR
            self._check(_k32.EscapeCommFunction(self._h, 5))    # SETDTR

        def read(self):
            """Whatever has arrived; b"" on timeout. Raises OSError if gone."""
            buf = ctypes.create_string_buffer(4096)
            got = wintypes.DWORD()
            self._check(_k32.ReadFile(self._h, buf, len(buf),
                                      ctypes.byref(got), None))
            return buf.raw[:got.value]

        def close(self):
            if self._h is not None:
                _k32.CloseHandle(self._h)
                self._h = None

else:
    import errno
    import fcntl
    import struct
    import termios

    _SYS_TTY = "/sys/class/tty"
    _TIOCMBIS = getattr(termios, "TIOCMBIS", 0x5416)
    _TIOCMBIC = getattr(termios, "TIOCMBIC", 0x5417)
    _DTR = struct.pack("I", getattr(termios, "TIOCM_DTR", 0x002))

    def _usb_ids(tty):
        # .../device is the CDC interface; its parent carries the id files.
        base = os.path.join(_SYS_TTY, tty, "device", "..")
        try:
            with open(os.path.join(base, "idVendor")) as v, \
                    open(os.path.join(base, "idProduct")) as p:
                return v.read().strip().lower(), p.read().strip().lower()
        except OSError:
            return None, None

    def find_port(forced=None):
        if forced:
            return forced if os.path.exists(forced) else None
        try:
            names = sorted(os.listdir(_SYS_TTY))
        except OSError:
            return None
        for name in names:
            if name.startswith("ttyACM") and _usb_ids(name) == (VID, PID):
                if os.path.exists("/dev/" + name):
                    return "/dev/" + name
        return None

    def explain_busy(port):
        if os.access(port, os.R_OK | os.W_OK):
            return ["%s is there but will not open. Is another program "
                    "reading it?" % port]
        try:
            import grp
            group = grp.getgrgid(os.stat(port).st_gid).gr_name
        except (ImportError, KeyError, OSError):
            group = "uucp"      # Arch and SteamOS; Debian uses dialout
        return ["%s belongs to group '%s' and you are not in it." % (port, group),
                "Run `sudo usermod -aG %s $USER`, then log out and back in. "
                "Or run this with sudo." % group]

    class Port:
        def __init__(self, name):
            self.name = name
            self._fd = None
            try:
                # O_NONBLOCK, or the open waits for a carrier that never comes.
                self._fd = os.open(name,
                                   os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
                self._configure()
            except OSError as e:
                self.close()
                raise PortBusy(e.errno, e.strerror)
            except BaseException:
                self.close()
                raise

        def _configure(self):
            fd = self._fd
            flags = fcntl.fcntl(fd, fcntl.F_GETFL)
            fcntl.fcntl(fd, fcntl.F_SETFL, flags & ~os.O_NONBLOCK)
            try:
                attrs = termios.tcgetattr(fd)
                cc = attrs[6]
                cc[termios.VMIN] = 0
                cc[termios.VTIME] = int(READ_TIMEOUT_S * 10)
                termios.tcsetattr(fd, termios.TCSANOW, [
                    0, 0, termios.CS8 | termios.CLOCAL | termios.CREAD, 0,
                    termios.B115200, termios.B115200, cc])
            except termios.error as e:
                raise OSError(*e.args)
            try:
                fcntl.ioctl(fd, _TIOCMBIC, _DTR)
                time.sleep(DTR_LOW_S)
                termios.tcflush(fd, termios.TCIFLUSH)
                fcntl.ioctl(fd, _TIOCMBIS, _DTR)
            except OSError as e:
                # A pty has no modem lines and still streams fine.
                sys.stderr.write("warning: could not toggle DTR (%s), so the "
                                 "board may not send its params line\n"
                                 % e.strerror)

        def read(self):
            """Whatever has arrived; b"" on timeout. Raises OSError if gone."""
            data = os.read(self._fd, 4096)
            if not data and not os.path.exists(self.name):
                raise OSError(errno.ENODEV, "device is gone")
            return data

        def close(self):
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
