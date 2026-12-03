"""A small, dependency-free wheel installer that runs inside Fusion's Python.

Fusion's bundled Python can't always run pip as a subprocess (on macOS the
interpreter inside the app bundle may hang or not be runnable at all), so this
module installs packages without spawning anything: it resolves dependencies
with the PyPI JSON API, picks wheels that match this interpreter and platform,
downloads them with urllib and unpacks them into the target folder.

It supports what the Anthropic SDK needs: binary and pure wheels, version
specifiers and environment markers. It does not build source distributions.
"""

import io
import json
import os
import platform
import re
import shutil
import ssl
import sys
import urllib.error
import urllib.request
import zipfile

PYPI_JSON = "https://pypi.org/pypi/{}/json"
PYPI_VERSION_JSON = "https://pypi.org/pypi/{}/{}/json"


class WheelError(Exception):
    pass


# ------------------------------------------------------------- environment
def current_env():
    """Describe the running interpreter/platform (overridable for tests)."""
    machine = platform.machine().lower()
    env = {
        "py": sys.version_info[:2],
        "py_full": platform.python_version(),
        "os": sys.platform,                 # 'darwin', 'win32', 'linux'
        "machine": machine,
        "mac_ver": None,
        "glibc": None,
        "implementation": sys.implementation.name,
    }
    if sys.platform == "darwin":
        ver = platform.mac_ver()[0]
        env["mac_ver"] = tuple(int(x) for x in ver.split(".")[:2]) if ver else None
    elif sys.platform.startswith("linux"):
        lib, ver = platform.libc_ver()
        if lib == "glibc" and ver:
            env["glibc"] = tuple(int(x) for x in ver.split(".")[:2])
    return env


def marker_env(env):
    system = {"darwin": "Darwin", "win32": "Windows"}.get(env["os"], "Linux")
    return {
        "python_version": "{}.{}".format(*env["py"]),
        "python_full_version": env.get("py_full") or "{}.{}.0".format(*env["py"]),
        "sys_platform": env["os"],
        "platform_system": system,
        "platform_machine": {"amd64": "AMD64"}.get(env["machine"], env["machine"]),
        "os_name": "nt" if env["os"] == "win32" else "posix",
        "implementation_name": env.get("implementation", "cpython"),
        "platform_python_implementation": "CPython",
        "platform_release": "",
        "extra": "",
    }


# ----------------------------------------------------------------- versions
_PRE = re.compile(r"(a|b|rc|alpha|beta|pre|preview|dev|c)\d*", re.I)


def parse_version(v):
    v = str(v).strip().lower().lstrip("v")
    v = v.split("+", 1)[0]
    m = re.match(r"^(\d+(?:\.\d+)*)", v)
    if not m:
        return (), True
    release = tuple(int(x) for x in m.group(1).split("."))
    rest = v[m.end():]
    pre = bool(_PRE.search(rest))
    return release, pre


def _cmp(a, b):
    n = max(len(a), len(b))
    a = a + (0,) * (n - len(a))
    b = b + (0,) * (n - len(b))
    return (a > b) - (a < b)


def spec_ok(version, op, target):
    rel, _ = parse_version(version)
    if target.endswith(".*"):
        prefix = parse_version(target[:-2])[0]
        match = rel[:len(prefix)] == prefix
        return match if op == "==" else (not match if op == "!=" else False)
    trel, _ = parse_version(target)
    c = _cmp(rel, trel)
    if op in ("==", "==="):
        return c == 0
    if op == "!=":
        return c != 0
    if op == ">=":
        return c >= 0
    if op == "<=":
        return c <= 0
    if op == ">":
        return c > 0
    if op == "<":
        return c < 0
    if op == "~=":
        return c >= 0 and rel[:len(trel) - 1] == trel[:-1]
    return True


_SPEC = re.compile(r"\s*(~=|===|==|!=|<=|>=|<|>)\s*([A-Za-z0-9.*+!_-]+)\s*")


def parse_specs(text):
    specs = []
    for part in (text or "").split(","):
        part = part.strip()
        if not part:
            continue
        m = _SPEC.fullmatch(part)
        if not m:
            raise WheelError("Cannot parse version specifier '{}'".format(part))
        specs.append((m.group(1), m.group(2)))
    return specs


def specs_ok(version, specs):
    return all(spec_ok(version, op, t) for op, t in specs)


def requires_python_ok(text, env):
    if not text:
        return True
    try:
        return specs_ok("{}.{}.99".format(*env["py"]), parse_specs(text))
    except WheelError:
        return True


# ------------------------------------------------------------------ markers
_MARKER_CMP = re.compile(
    r"""(?P<l>[A-Za-z_][A-Za-z0-9_.]*|'[^']*'|"[^"]*")\s*
        (?P<op>===|==|!=|<=|>=|~=|<|>|not\s+in|in)\s*
        (?P<r>[A-Za-z_][A-Za-z0-9_.]*|'[^']*'|"[^"]*")""", re.X)

_VERSION_VARS = {"python_version", "python_full_version", "implementation_version", "platform_release"}


def eval_marker(marker, menv):
    """Evaluate a PEP 508 environment marker. 'extra' markers are always False."""
    if not marker or not marker.strip():
        return True

    def value(tok):
        if tok[0] in "'\"":
            return tok[1:-1], False
        return menv.get(tok, ""), tok in _VERSION_VARS

    def repl(m):
        if "extra" in (m.group("l"), m.group("r")):
            return " False "
        lv, lver = value(m.group("l"))
        rv, rver = value(m.group("r"))
        op = re.sub(r"\s+", " ", m.group("op"))
        if op == "in":
            res = lv in rv
        elif op == "not in":
            res = lv not in rv
        elif lver or rver:
            res = spec_ok(lv, op, rv)
        else:
            res = {"==": lv == rv, "===": lv == rv, "!=": lv != rv, "<": lv < rv, "<=": lv <= rv,
                   ">": lv > rv, ">=": lv >= rv}.get(op, False)
        return " True " if res else " False "

    expr = _MARKER_CMP.sub(repl, marker)
    if not re.fullmatch(r"[\s()]*((True|False|and|or|not)[\s()]*)*", expr):
        raise WheelError("Cannot evaluate marker '{}'".format(marker))
    return bool(eval(expr, {"__builtins__": {}}, {}))  # only True/False/and/or/not/() remain


_REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*\(?\s*([^;()]*?)\s*\)?\s*(?:;(.*))?$")


def parse_requirement(text):
    m = _REQ.match(text)
    if not m:
        raise WheelError("Cannot parse requirement '{}'".format(text))
    return normalize(m.group(1)), parse_specs(m.group(3)), (m.group(4) or "").strip()


def normalize(name):
    return re.sub(r"[-_.]+", "-", name).lower()


# ------------------------------------------------------------------ wheels
def _mac_tag_ok(plat, env):
    m = re.match(r"macosx_(\d+)_(\d+)_(\w+)$", plat)
    if not m:
        return False
    major, minor, arch = int(m.group(1)), int(m.group(2)), m.group(3)
    machine = env["machine"]
    arches = {machine, "universal2"}
    if machine == "x86_64":
        arches |= {"intel", "universal", "fat64", "fat3"}
    if arch not in arches:
        return False
    if env.get("mac_ver"):
        return (major, minor) <= tuple(env["mac_ver"])
    return True


def _linux_tag_ok(plat, env):
    machine = env["machine"]
    legacy = {"manylinux1": (2, 5), "manylinux2010": (2, 12), "manylinux2014": (2, 17)}
    m = re.match(r"(manylinux1|manylinux2010|manylinux2014)_(\w+)$", plat)
    if m:
        need, arch = legacy[m.group(1)], m.group(2)
    else:
        m = re.match(r"manylinux_(\d+)_(\d+)_(\w+)$", plat)
        if not m:
            return False
        need, arch = (int(m.group(1)), int(m.group(2))), m.group(3)
    if arch != machine:
        return False
    return env.get("glibc") is None or need <= tuple(env["glibc"])


def platform_ok(plat, env):
    if plat == "any":
        return True
    if env["os"] == "darwin":
        return _mac_tag_ok(plat, env)
    if env["os"] == "win32":
        want = {"amd64": "win_amd64", "x86_64": "win_amd64", "arm64": "win_arm64", "x86": "win32"}.get(env["machine"], "win_amd64")
        return plat == want
    if env["os"].startswith("linux"):
        return _linux_tag_ok(plat, env)
    return False


def wheel_score(filename, env):
    """Higher is better; None if the wheel can't be used here."""
    if not filename.endswith(".whl"):
        return None
    parts = filename[:-4].split("-")
    if len(parts) < 5:
        return None
    pys, abis, plats = parts[-3].split("."), parts[-2].split("."), parts[-1].split(".")
    major, minor = env["py"]
    best = None
    for py in pys:
        for abi in abis:
            for plat in plats:
                if not platform_ok(plat, env):
                    continue
                score = None
                if py == "cp{}{}".format(major, minor) and abi in ("cp{}{}".format(major, minor), "abi3", "none"):
                    score = 30
                elif py.startswith("cp{}".format(major)) and abi == "abi3":
                    n = py[len("cp{}".format(major)):]
                    if n.isdigit() and int(n) <= minor:
                        score = 20
                elif abi == "none" and (py in ("py{}".format(major), "py{}{}".format(major, minor))
                                        or (py.startswith("py{}".format(major)) and py[3:].isdigit() and int(py[3:]) <= minor)):
                    score = 10
                if score is not None:
                    score += 0 if plat == "any" else 1
                    best = score if best is None else max(best, score)
    return best


# --------------------------------------------------------------------- http
class Http:
    def __init__(self, timeout=30, context=None):
        self.timeout = timeout
        self.context = context or _ssl_context()

    def get(self, url, on_chunk=None):
        req = urllib.request.Request(url, headers={"User-Agent": "IdeaTo3D-installer", "Accept": "*/*"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.context) as resp:
                total = int(resp.headers.get("Content-Length") or 0)
                buf = io.BytesIO()
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    buf.write(chunk)
                    if on_chunk:
                        on_chunk(buf.tell(), total)
                return buf.getvalue()
        except urllib.error.HTTPError as exc:
            raise WheelError("{} returned HTTP {}".format(url, exc.code))
        except urllib.error.URLError as exc:
            raise WheelError("Could not download {}: {}".format(url, exc.reason))
        except OSError as exc:  # timeouts, resets
            raise WheelError("Network error for {}: {}".format(url, exc))

    def json(self, url):
        return json.loads(self.get(url).decode("utf-8"))


def _ssl_context():
    try:
        import certifi  # present after a first successful install
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


# ---------------------------------------------------------------- resolving
def _pick(name, specs, env, http):
    data = http.json(PYPI_JSON.format(name))
    candidates = []
    for ver, files in data.get("releases", {}).items():
        rel, pre = parse_version(ver)
        if pre or not rel or not specs_ok(ver, specs):
            continue
        usable = []
        for f in files:
            if f.get("yanked") or f.get("packagetype") != "bdist_wheel":
                continue
            if not requires_python_ok(f.get("requires_python"), env):
                continue
            score = wheel_score(f["filename"], env)
            if score is not None:
                usable.append((score, f))
        if usable:
            usable.sort(key=lambda x: -x[0])
            candidates.append((rel, ver, usable[0][1]))
    if not candidates:
        raise WheelError(
            "No compatible wheel of '{}' ({}) for Python {}.{} on {} {}.".format(
                name, ",".join(op + v for op, v in specs) or "any version", env["py"][0], env["py"][1],
                env["os"], env["machine"]))
    candidates.sort(key=lambda c: c[0], reverse=True)
    return candidates[0][1], candidates[0][2]


def resolve(requirements, env=None, http=None, on_progress=None):
    """Return an ordered list of {name, version, file} to install."""
    env = env or current_env()
    http = http or Http()
    menv = marker_env(env)
    chosen = {}
    constraints = {}
    queue = [parse_requirement(r) for r in requirements]
    while queue:
        name, specs, marker = queue.pop(0)
        if not eval_marker(marker, menv):
            continue
        constraints.setdefault(name, []).extend(specs)
        if name in chosen:
            if specs_ok(chosen[name]["version"], constraints[name]):
                continue
            del chosen[name]  # re-pick with the combined constraints
        if on_progress:
            on_progress(len(chosen), name)
        version, wheel = _pick(name, constraints[name], env, http)
        meta = http.json(PYPI_VERSION_JSON.format(name, version))
        chosen[name] = {"name": name, "version": version, "file": wheel}
        for req in meta.get("info", {}).get("requires_dist") or []:
            queue.append(parse_requirement(req))
    return list(chosen.values())


# ------------------------------------------------------------------ install
def unpack_wheel(data, target):
    target_abs = os.path.abspath(target)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for info in zf.infolist():
            name = info.filename
            parts = name.split("/")
            if parts[0].endswith(".data"):
                if len(parts) > 2 and parts[1] in ("purelib", "platlib"):
                    name = "/".join(parts[2:])
                else:
                    continue  # scripts, headers, data: not needed for an import-only install
            dest = os.path.abspath(os.path.join(target_abs, name))
            if not dest.startswith(target_abs + os.sep):
                raise WheelError("Unsafe path in wheel: " + info.filename)
            if info.is_dir() or name.endswith("/"):
                os.makedirs(dest, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with zf.open(info) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)


def install(requirements, lib_dir, on_progress, env=None, http=None):
    """Resolve, download and install into lib_dir. on_progress(percent, step, log)."""
    env = env or current_env()
    http = http or Http()
    on_progress(5, "Resolving dependencies…", "Python {}.{} on {} {}".format(env["py"][0], env["py"][1], env["os"], env["machine"]))

    def resolving(count, name):
        on_progress(min(35, 6 + 2 * count), "Resolving {}…".format(name), "resolve " + name)

    plan = resolve(requirements, env, http, resolving)
    total_bytes = sum(int(p["file"].get("size") or 0) for p in plan) or 1
    on_progress(36, "Downloading {} packages…".format(len(plan)),
                "\n".join("  {}=={}  ({})".format(p["name"], p["version"], p["file"]["filename"]) for p in plan))

    staging = lib_dir + ".new"
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging)
    done = 0
    for i, p in enumerate(plan):
        f = p["file"]
        size = int(f.get("size") or 0)
        label = "Downloading {} {} ({:.0f} KB) [{}/{}]".format(p["name"], p["version"], size / 1024, i + 1, len(plan))

        def chunk(got, total, base=done, label=label):
            on_progress(36 + int(54 * (base + got) / total_bytes), label, "")

        data = http.get(f["url"], chunk)
        expected = (f.get("digests") or {}).get("sha256")
        if expected:
            import hashlib
            if hashlib.sha256(data).hexdigest() != expected:
                raise WheelError("Checksum mismatch for " + f["filename"])
        unpack_wheel(data, staging)
        done += size
        on_progress(36 + int(54 * done / total_bytes), label, "installed {} {}".format(p["name"], p["version"]))

    on_progress(93, "Activating…", "")
    swapped = activate(lib_dir, staging)
    main = plan[0] if plan else {"name": "", "version": ""}
    summary = "Installed {} packages ({} {})".format(len(plan), main["name"], main["version"])
    on_progress(100, summary if swapped else summary + ". Restart Fusion to finish.", "")
    return {"packages": plan, "restart_needed": not swapped}


def activate(lib_dir, staging):
    """Swap staging into lib_dir. If lib_dir is in use (Windows locks loaded .pyd files), leave it pending."""
    old = lib_dir + ".old"
    shutil.rmtree(old, ignore_errors=True)
    try:
        if os.path.isdir(lib_dir):
            os.rename(lib_dir, old)
        os.rename(staging, lib_dir)
    except OSError:
        if not os.path.isdir(lib_dir) and os.path.isdir(old):
            os.rename(old, lib_dir)
        return False  # activate_pending() finishes this on the next start
    shutil.rmtree(old, ignore_errors=True)
    return True


def activate_pending(lib_dir):
    """Call at add-in start, before anything imports from lib."""
    staging = lib_dir + ".new"
    if os.path.isdir(staging):
        activate(lib_dir, staging)
    shutil.rmtree(lib_dir + ".old", ignore_errors=True)
