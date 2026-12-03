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


def requirements():
    """Requirement strings from requirements.txt (comments and blanks skipped)."""
    reqs = []
    if os.path.isfile(REQUIREMENTS):
        with open(REQUIREMENTS, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.split("#", 1)[0].strip()
                if line and not line.startswith("-"):
                    reqs.append(line)
    return reqs or ["anthropic"]


def install(on_progress, cancelled=None, lib_dir=LIB_DIR, use_pip=False):
    """Install requirements into lib_dir. on_progress(percent, step, log_line).

    The built-in wheel installer runs inside this process and needs no pip.
    pip (with timeouts) is only used when the built-in installer can't find
    a suitable wheel, or when use_pip is set.
    """
    from . import wheels

    if not use_pip:
        try:
            return wheels.install(requirements(), lib_dir, on_progress)
        except wheels.WheelError as exc:
            if "No compatible wheel" not in str(exc):
                raise RuntimeError(str(exc))
            on_progress(10, "Trying pip instead…", "Built-in installer: {}".format(exc))
    return install_with_pip(on_progress, cancelled, lib_dir=lib_dir)


def _clean_env():
    env = dict(os.environ)
    for k in ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONEXECUTABLE", "__PYVENV_LAUNCHER__"):
        env.pop(k, None)
    env["PIP_NO_INPUT"] = "1"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    return env


def install_with_pip(on_progress, cancelled=None, python=None, lib_dir=LIB_DIR, idle_timeout=120, total_timeout=900):
    """Fallback: run pip with Fusion's Python. Never waits forever."""
    import threading
    import time

    py = python or python_exe()
    flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    os.makedirs(lib_dir, exist_ok=True)
    kw = dict(stdin=subprocess.DEVNULL, env=_clean_env(), creationflags=flags)

    on_progress(4, "Checking pip…", py)
    try:
        check = subprocess.run([py, "-m", "pip", "--version"], capture_output=True, text=True, timeout=30, **kw)
    except subprocess.TimeoutExpired:
        raise RuntimeError("Fusion's Python ({}) did not respond within 30 s, so pip can't be used here.".format(py))
    if check.returncode != 0:
        raise RuntimeError("pip is not available in Fusion's Python ({}):\n{}".format(py, (check.stderr or check.stdout)[-600:]))

    cmd = [py, "-m", "pip", "install", "--upgrade", "--only-binary=:all:", "--progress-bar", "off",
           "--target", lib_dir] + requirements()
    parser = ProgressParser()
    on_progress(parser.percent, parser.step, " ".join(cmd[2:]))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1, **kw)
    state = {"last": time.time(), "start": time.time(), "killed": None}

    def watchdog():
        while proc.poll() is None:
            now = time.time()
            if now - state["last"] > idle_timeout:
                state["killed"] = "no output for {} s".format(idle_timeout)
            elif now - state["start"] > total_timeout:
                state["killed"] = "took longer than {} s".format(total_timeout)
            elif cancelled and cancelled():
                state["killed"] = "cancelled"
            if state["killed"]:
                proc.kill()
                return
            time.sleep(1)

    threading.Thread(target=watchdog, daemon=True).start()
    tail = []
    for raw in proc.stdout:
        state["last"] = time.time()
        line = raw.rstrip()
        if not line:
            continue
        tail = (tail + [line])[-25:]
        update = parser.feed(line)
        on_progress(update[0] if update else parser.percent, update[1] if update else parser.step, line)
    code = proc.wait()
    if state["killed"]:
        raise RuntimeError("pip was stopped: {}.".format(state["killed"]))
    if code != 0:
        raise RuntimeError("pip failed (exit {}):\n{}".format(code, "\n".join(tail[-12:])))
    on_progress(100, "Installed", "")
    return {"packages": [], "restart_needed": False}
