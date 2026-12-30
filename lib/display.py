"""The primary display's refresh rate, so nobody has to look it up.

Exact where the system knows it exactly: Windows' own settings page says 360 Hz
for a panel that runs at 359.98. Returns None when it cannot be found.
"""

import re
import struct
import subprocess
import sys


def primary_refresh_hz():
    try:
        hz = _windows() if sys.platform == "win32" else _xrandr()
    except Exception:
        return None         # a convenience must never stop a recording
    return hz if hz and 20.0 < hz < 2000.0 else None


def _windows():
    import ctypes
    user32 = ctypes.windll.user32
    active_only = 2         # QDC_ONLY_ACTIVE_PATHS
    n_paths, n_modes = ctypes.c_uint32(), ctypes.c_uint32()
    if user32.GetDisplayConfigBufferSizes(active_only, ctypes.byref(n_paths),
                                          ctypes.byref(n_modes)):
        return None
    # DISPLAYCONFIG_PATH_INFO is 72 bytes and DISPLAYCONFIG_MODE_INFO is 64.
    paths = ctypes.create_string_buffer(72 * n_paths.value)
    modes = ctypes.create_string_buffer(64 * n_modes.value)
    if user32.QueryDisplayConfig(active_only, ctypes.byref(n_paths), paths,
                                 ctypes.byref(n_modes), modes, None):
        return None
    for i in range(n_paths.value):
        source_mode, = struct.unpack_from("<I", paths, 72 * i + 12)
        num, den = struct.unpack_from("<II", paths, 72 * i + 48)
        if source_mode >= n_modes.value or not den:
            continue
        # The primary display is the one whose desktop origin is (0, 0).
        if struct.unpack_from("<ii", modes, 64 * source_mode + 28) == (0, 0):
            return num / den
    return None


def _xrandr():
    text = subprocess.run(["xrandr", "--current"], capture_output=True,
                          text=True, timeout=5).stdout
    return parse_xrandr(text)


def parse_xrandr(text):
    """The rate marked `*` on the primary output, else on the first active one."""
    primary, first, is_primary = None, None, False
    for line in text.splitlines():
        if line and not line[0].isspace():
            is_primary = " connected primary" in line
            continue
        m = re.search(r"(\d+(?:\.\d+)?)\*", line)
        if m:
            hz = float(m.group(1))
            first = first or hz
            if is_primary:
                primary = primary or hz
    return primary or first
