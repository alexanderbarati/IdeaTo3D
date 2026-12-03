"""Self-update: check a GitHub repo (or a local zip) for a newer version and install it.

The add-in folder is replaced file by file. The installed ``lib`` folder
(dependencies) is kept, and the previous version is backed up to
~/.idea_to_3d/backups first so an update can be rolled back by hand.
"""

import io
import json
import os
import re
import shutil
import ssl
import sys
import time
import urllib.error
import urllib.request
import zipfile

ADDIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADDIN_NAME = "IdeaTo3D"
MANIFEST = ADDIN_NAME + ".manifest"
BACKUP_DIR = os.path.join(os.path.expanduser("~"), ".idea_to_3d", "backups")
KEEP = {"lib", "__pycache__"}
API = "https://api.github.com"


class UpdateError(Exception):
    pass


# ----------------------------------------------------------------- versions
def parse_version(text):
    nums = re.findall(r"\d+", str(text or ""))[:3]
    return tuple(int(n) for n in nums) + (0,) * (3 - len(nums))


def read_manifest_version(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh).get("version", "0.0.0")


def local_version(addin_dir=ADDIN_DIR):
    try:
        return read_manifest_version(os.path.join(addin_dir, MANIFEST))
    except (OSError, ValueError):
        return "0.0.0"


def is_newer(remote, local):
    return parse_version(remote) > parse_version(local)


# --------------------------------------------------------------------- http
def _ssl_context():
    """Fusion's Python on macOS often has no CA bundle; use certifi from lib if present."""
    lib = os.path.join(ADDIN_DIR, "lib")
    if os.path.isdir(lib) and lib not in sys.path:
        sys.path.insert(0, lib)
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _request(url, token=None, accept="application/vnd.github+json"):
    headers = {"Accept": accept, "User-Agent": "IdeaTo3D-updater", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = "Bearer " + token
    return urllib.request.Request(url, headers=headers)


def _open(req, timeout=30):
    try:
        return urllib.request.urlopen(req, timeout=timeout, context=_ssl_context())
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError("Not found on GitHub. Check the repository name and branch. A private repository needs an access token.")
        if exc.code in (401, 403):
            raise UpdateError("GitHub refused access ({}). Check the access token, or wait if you hit the rate limit.".format(exc.code))
        raise UpdateError("GitHub error {}.".format(exc.code))
    except urllib.error.URLError as exc:
        raise UpdateError("Could not reach GitHub: {}".format(exc.reason))


def _clean_repo(repo):
    repo = (repo or "").strip().rstrip("/")
    repo = re.sub(r"^(https?://)?(www\.)?github\.com/", "", repo)
    repo = re.sub(r"\.git$", "", repo)
    if not re.match(r"^[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+$", repo):
        raise UpdateError("Set the update source as owner/repository, e.g. alexanderbarati/IdeaTo3D.")
    return repo


def check_remote(source):
    """Return {"version", "repo", "branch"} of the add-in on GitHub."""
    repo = _clean_repo(source.get("repo"))
    branch = (source.get("branch") or "main").strip()
    url = "{}/repos/{}/contents/{}/{}?ref={}".format(API, repo, ADDIN_NAME, MANIFEST, branch)
    with _open(_request(url, source.get("token"), accept="application/vnd.github.raw+json")) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return {"version": data.get("version", "0.0.0"), "repo": repo, "branch": branch}


def download(source, on_progress=None):
    """Download the branch as a zip; returns the bytes."""
    repo = _clean_repo(source.get("repo"))
    branch = (source.get("branch") or "main").strip()
    url = "{}/repos/{}/zipball/{}".format(API, repo, branch)
    with _open(_request(url, source.get("token")), timeout=120) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        buf = io.BytesIO()
        got = 0
        while True:
            chunk = resp.read(64 * 1024)
            if not chunk:
                break
            buf.write(chunk)
            got += len(chunk)
            if on_progress:
                pct = int(15 + 45 * got / total) if total else min(55, 15 + got // 50000)
                size = "{:.0f} of {:.0f} KB".format(got / 1024, total / 1024) if total else "{:.0f} KB".format(got / 1024)
                on_progress(pct, "Downloading… " + size)
    return buf.getvalue()


# ------------------------------------------------------------------ install
def _find_package_root(names):
    """Path prefix (inside the zip) of the folder holding IdeaTo3D.manifest."""
    best = None
    for n in names:
        if n.endswith("/" + MANIFEST) or n == MANIFEST:
            prefix = n[: -len(MANIFEST)]
            if best is None or len(prefix) < len(best):
                best = prefix
    if best is None:
        raise UpdateError("This zip does not contain the {} add-in (no {}).".format(ADDIN_NAME, MANIFEST))
    return best


def extract_package(zip_bytes, dest):
    """Extract only the add-in folder from a repo zip into dest. Returns its version."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile:
        raise UpdateError("The downloaded file is not a valid zip.")
    names = zf.namelist()
    root = _find_package_root(names)
    dest_abs = os.path.abspath(dest)
    count = 0
    for info in zf.infolist():
        if not info.filename.startswith(root) or info.filename == root:
            continue
        rel = info.filename[len(root):]
        if rel.split("/", 1)[0] in KEEP:
            continue
        target = os.path.abspath(os.path.join(dest_abs, rel))
        if not target.startswith(dest_abs + os.sep):
            raise UpdateError("Unsafe path in zip: " + info.filename)
        if info.is_dir():
            os.makedirs(target, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with zf.open(info) as src, open(target, "wb") as out:
            shutil.copyfileobj(src, out)
        count += 1
    manifest = os.path.join(dest_abs, MANIFEST)
    if not os.path.isfile(manifest) or not os.path.isfile(os.path.join(dest_abs, ADDIN_NAME + ".py")):
        raise UpdateError("The update is incomplete (missing {} or {}.py).".format(MANIFEST, ADDIN_NAME))
    return read_manifest_version(manifest), count


def backup(addin_dir=ADDIN_DIR, backup_root=BACKUP_DIR):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(backup_root, "{}-{}".format(local_version(addin_dir), stamp))
    shutil.copytree(addin_dir, dest, ignore=shutil.ignore_patterns(*KEEP))
    return dest


def apply(staged_dir, addin_dir=ADDIN_DIR):
    """Copy the staged add-in over the installed one, keeping lib/. Removes files the new version dropped."""
    new_files = set()
    for base, dirs, files in os.walk(staged_dir):
        rel_base = os.path.relpath(base, staged_dir)
        for f in files:
            new_files.add(os.path.normpath(os.path.join(rel_base, f)))
    for base, dirs, files in os.walk(addin_dir):
        rel_base = os.path.relpath(base, addin_dir)
        top = rel_base.split(os.sep, 1)[0]
        if top in KEEP:
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if d not in KEEP]
        for f in files:
            rel = os.path.normpath(os.path.join(rel_base, f))
            if rel not in new_files:
                try:
                    os.remove(os.path.join(addin_dir, rel))
                except OSError:
                    pass
    shutil.copytree(staged_dir, addin_dir, dirs_exist_ok=True)


def requirements_changed(staged_dir, addin_dir=ADDIN_DIR):
    def read(p):
        try:
            with open(os.path.join(p, "requirements.txt"), "r", encoding="utf-8") as fh:
                return fh.read().strip()
        except OSError:
            return ""
    return read(staged_dir) != read(addin_dir)


def install_zip_bytes(zip_bytes, on_progress=None, addin_dir=ADDIN_DIR, backup_root=BACKUP_DIR, allow_same=False):
    """Stage, back up and install an update. Returns a result dict."""
    def progress(pct, step):
        if on_progress:
            on_progress(pct, step)

    staging = os.path.join(os.path.dirname(backup_root), "staging")
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging)
    try:
        progress(65, "Unpacking…")
        version, count = extract_package(zip_bytes, staging)
        current = local_version(addin_dir)
        if not allow_same and not is_newer(version, current):
            raise UpdateError("Version {} is not newer than the installed {}.".format(version, current))
        progress(75, "Backing up version {}…".format(current))
        saved = backup(addin_dir, backup_root)
        deps = requirements_changed(staging, addin_dir)
        progress(85, "Installing {} files…".format(count))
        apply(staging, addin_dir)
        progress(100, "Installed version {}.".format(version))
        return {"version": version, "previous": current, "backup": saved, "files": count, "deps_changed": deps}
    finally:
        shutil.rmtree(staging, ignore_errors=True)
