"""Install Python dependencies into the add-in's lib folder with live progress.

Runs pip with Fusion's own Python and turns pip's output into progress
events: (percent, step text, log line).
"""

import os
import re
import subprocess
import sys

ADDIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB_DIR = os.path.join(ADDIN_DIR, "lib")
REQUIREMENTS = os.path.join(ADDIN_DIR, "requirements.txt")

# The Anthropic SDK pulls in about 15 packages; used only to scale the bar.
EXPECTED_PACKAGES = 15

_COLLECT = re.compile(r"^\s*Collecting\s+([A-Za-z0-9_.\-]+)")
_DOWNLOAD = re.compile(r"^\s*Downloading\s+(\S+?)(?:-\d[^\s]*)?(?:\.whl|\.tar\.gz)?\s*\(([^)]+)\)")
_CACHED = re.compile(r"^\s*Using cached\s+(\S+?)-\d")
_INSTALLING = re.compile(r"^\s*Installing collected packages:\s*(.+)$")
_SUCCESS = re.compile(r"^\s*Successfully installed\s+(.+)$")


class ProgressParser:
    """Maps pip output lines to (percent, step) updates."""

    def __init__(self, expected=EXPECTED_PACKAGES):
        self.expected = max(1, expected)
        self.collected = 0
        self.percent = 5
        self.step = "Starting pip…"

    def feed(self, line):
        """Return (percent, step) if the line changes progress, else None."""
        m = _COLLECT.match(line)
        if m:
            self.collected += 1
            frac = min(1.0, self.collected / float(self.expected))
            self.percent = max(self.percent, int(10 + 60 * frac))
            self.step = "Resolving {} ({} packages so far)".format(m.group(1), self.collected)
            return self.percent, self.step
        m = _DOWNLOAD.match(line)
        if m:
            self.step = "Downloading {} ({})".format(os.path.basename(m.group(1)), m.group(2))
            return self.percent, self.step
        m = _CACHED.match(line)
        if m:
            self.step = "Using cached {}".format(os.path.basename(m.group(1)))
            return self.percent, self.step
        m = _INSTALLING.match(line)
        if m:
            names = [n.strip() for n in m.group(1).split(",") if n.strip()]
            self.percent = max(self.percent, 75)
            self.step = "Installing {} packages…".format(len(names))
            return self.percent, self.step
        m = _SUCCESS.match(line)
        if m:
            self.percent = 100
            self.step = "Installed " + m.group(1).strip()
            return self.percent, self.step
        return None


def python_exe():
    """Path of the Python interpreter that runs inside Fusion."""
    cands = []
    exe = sys.executable or ""
    if os.path.basename(exe).lower().startswith("python"):
        cands.append(exe)
    if os.name == "nt":
        cands += [os.path.join(sys.prefix, "python.exe"), os.path.join(sys.prefix, "Python", "python.exe")]
    else:
        cands += [os.path.join(sys.prefix, "bin", "python3"), os.path.join(sys.prefix, "bin", "python")]
    for c in cands:
        if os.path.isfile(c):
            return c
    raise RuntimeError("Could not find Fusion's Python executable (sys.prefix = {}).".format(sys.prefix))


def _requirements():
    if os.path.isfile(REQUIREMENTS):
        return ["-r", REQUIREMENTS]
    return ["anthropic"]


def install(on_progress, cancelled=None, python=None, lib_dir=LIB_DIR):
    """Install requirements into lib_dir. on_progress(percent, step, log_line)."""
    py = python or python_exe()
    flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    os.makedirs(lib_dir, exist_ok=True)

    on_progress(2, "Checking pip…", "")
    check = subprocess.run([py, "-m", "pip", "--version"], capture_output=True, text=True, creationflags=flags)
    if check.returncode != 0:
        on_progress(4, "Setting up pip (first time only)…", "")
        boot = subprocess.run([py, "-m", "ensurepip", "--upgrade"], capture_output=True, text=True, creationflags=flags)
        if boot.returncode != 0:
            raise RuntimeError("Could not set up pip: " + (boot.stderr or boot.stdout)[-800:])

    cmd = [py, "-m", "pip", "install", "--upgrade", "--no-input", "--disable-pip-version-check",
           "--progress-bar", "off", "--target", lib_dir] + _requirements()
    parser = ProgressParser()
    on_progress(parser.percent, parser.step, " ".join(cmd[2:]))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            bufsize=1, creationflags=flags)
    tail = []
    try:
        for raw in proc.stdout:
            line = raw.rstrip()
            if not line:
                continue
            tail = (tail + [line])[-25:]
            if cancelled and cancelled():
                proc.kill()
                raise RuntimeError("Cancelled.")
            update = parser.feed(line)
            if update:
                on_progress(update[0], update[1], line)
            else:
                on_progress(parser.percent, parser.step, line)
    finally:
        code = proc.wait()
    if code != 0:
        raise RuntimeError("pip failed (exit {}):\n{}".format(code, "\n".join(tail[-12:])))
    on_progress(100, parser.step if parser.percent == 100 else "Done", "")
