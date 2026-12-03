import io
import json
import os
import sys
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "IdeaTo3D"))

from core import installer, updater  # noqa: E402


# ---------------------------------------------------------------- installer
PIP_OUTPUT = """Collecting anthropic>=2.16 (from -r requirements.txt (line 1))
  Downloading anthropic-2.16.0-py3-none-any.whl.metadata (31 kB)
Collecting httpx<1,>=0.25.0
  Using cached httpx-0.28.1-py3-none-any.whl.metadata (7.1 kB)
Collecting pydantic<3,>=1.9.0
  Downloading pydantic_core-2.41.5-cp312-cp312-win_amd64.whl (2.0 MB)
Installing collected packages: sniffio, idna, pydantic, httpx, anthropic
Successfully installed anthropic-2.16.0 httpx-0.28.1 idna-3.10 pydantic-2.12.4 sniffio-1.3.1
""".splitlines()


def test_progress_parser_is_monotonic_and_finishes():
    p = installer.ProgressParser(expected=3)
    seen = [u for u in (p.feed(line) for line in PIP_OUTPUT) if u]
    pcts = [u[0] for u in seen]
    assert pcts == sorted(pcts)
    assert pcts[-1] == 100
    steps = [u[1] for u in seen]
    assert any(s.startswith("Resolving anthropic") for s in steps)
    assert any("Downloading pydantic_core" in s and "2.0 MB" in s for s in steps)
    assert any(s == "Installing 5 packages…" for s in steps)


def test_install_streams_progress(tmp_path):
    # A fake "python" that prints pip-like output, so no network is needed.
    fake = tmp_path / "fakepy.py"
    fake.write_text(
        "import sys\n"
        "if sys.argv[1:3] == ['-m', 'pip'] and '--version' in sys.argv: print('pip 25'); sys.exit(0)\n"
        "print('\\n'.join({!r}))\n".format(PIP_OUTPUT))
    events = []

    class Py(str):
        pass

    # installer.install runs [python, "-m", "pip", ...]; wrap the fake script with sys.executable.
    orig_popen, orig_run = installer.subprocess.Popen, installer.subprocess.run

    def patch(cmd):
        return [sys.executable, str(fake)] + cmd[1:]

    installer.subprocess.Popen = lambda cmd, **kw: orig_popen(patch(cmd), **kw)
    installer.subprocess.run = lambda cmd, **kw: orig_run(patch(cmd), **kw)
    try:
        installer.install_with_pip(lambda pct, step, line: events.append((pct, step, line)),
                                   python="python", lib_dir=str(tmp_path / "lib"))
    finally:
        installer.subprocess.Popen, installer.subprocess.run = orig_popen, orig_run
    assert events[-1][0] == 100
    assert any("Successfully installed" in e[2] for e in events)


def test_install_reports_pip_failure(tmp_path):
    fake = tmp_path / "failpy.py"
    fake.write_text("import sys\nif '--version' in sys.argv: print('pip'); sys.exit(0)\n"
                    "print('ERROR: No matching distribution found for anthropic'); sys.exit(1)\n")
    orig_popen, orig_run = installer.subprocess.Popen, installer.subprocess.run
    installer.subprocess.Popen = lambda cmd, **kw: orig_popen([sys.executable, str(fake)] + cmd[1:], **kw)
    installer.subprocess.run = lambda cmd, **kw: orig_run([sys.executable, str(fake)] + cmd[1:], **kw)
    try:
        with pytest.raises(RuntimeError, match="No matching distribution"):
            installer.install_with_pip(lambda *a: None, python="python", lib_dir=str(tmp_path / "lib"))
    finally:
        installer.subprocess.Popen, installer.subprocess.run = orig_popen, orig_run


def test_pip_fallback_never_hangs(tmp_path):
    """A Python that stops printing (like the macOS hang) is killed by the watchdog."""
    fake = tmp_path / "hangpy.py"
    fake.write_text("import sys, time\nif '--version' in sys.argv: print('pip'); sys.exit(0)\n"
                    "print('Collecting anthropic', flush=True); time.sleep(60)\n")
    orig_popen, orig_run = installer.subprocess.Popen, installer.subprocess.run
    installer.subprocess.Popen = lambda cmd, **kw: orig_popen([sys.executable, str(fake)] + cmd[1:], **kw)
    installer.subprocess.run = lambda cmd, **kw: orig_run([sys.executable, str(fake)] + cmd[1:], **kw)
    try:
        with pytest.raises(RuntimeError, match="no output"):
            installer.install_with_pip(lambda *a: None, python="python", lib_dir=str(tmp_path / "lib"), idle_timeout=2)
    finally:
        installer.subprocess.Popen, installer.subprocess.run = orig_popen, orig_run


def test_requirements_file():
    assert any(r.startswith("anthropic") for r in installer.requirements())


# ------------------------------------------------------------------ updater
def test_versions():
    assert updater.parse_version("0.10.1") > updater.parse_version("0.9.9")
    assert updater.is_newer("0.3.0", "0.2.0")
    assert not updater.is_newer("0.2.0", "0.2.0")
    assert updater.parse_version("v1.2") == (1, 2, 0)


def test_clean_repo():
    assert updater._clean_repo("https://github.com/alexanderbarati/idea-to-3d.git") == "alexanderbarati/idea-to-3d"
    with pytest.raises(updater.UpdateError):
        updater._clean_repo("not a repo")


def make_addin(path, version, extra=None):
    os.makedirs(path, exist_ok=True)
    files = {
        "IdeaTo3D.manifest": json.dumps({"version": version}),
        "IdeaTo3D.py": "# v" + version,
        "core/a.py": "A = '{}'".format(version),
        "requirements.txt": "anthropic>=2.16\n",
    }
    files.update(extra or {})
    for rel, text in files.items():
        full = os.path.join(path, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as fh:
            fh.write(text)


def repo_zip(version, prefix="alexanderbarati-idea-to-3d-abc123/", extra=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(prefix + "README.md", "readme")
        zf.writestr(prefix + "IdeaTo3D/IdeaTo3D.manifest", json.dumps({"version": version}))
        zf.writestr(prefix + "IdeaTo3D/IdeaTo3D.py", "# v" + version)
        zf.writestr(prefix + "IdeaTo3D/core/b.py", "B = 1")
        zf.writestr(prefix + "IdeaTo3D/requirements.txt", "anthropic>=2.20\n")
        zf.writestr(prefix + "IdeaTo3D/lib/should_not_copy.py", "x")
        for name, text in (extra or {}).items():
            zf.writestr(prefix + name, text)
    return buf.getvalue()


def test_install_update_keeps_lib_and_backs_up(tmp_path):
    addin = str(tmp_path / "IdeaTo3D")
    make_addin(addin, "0.2.0", {"lib/anthropic/__init__.py": "sdk"})
    backups = str(tmp_path / "home" / "backups")
    progress = []
    res = updater.install_zip_bytes(repo_zip("0.3.0"), lambda p, s: progress.append(p),
                                    addin_dir=addin, backup_root=backups)
    assert res["version"] == "0.3.0" and res["previous"] == "0.2.0"
    assert res["deps_changed"] is True
    assert updater.local_version(addin) == "0.3.0"
    assert os.path.isfile(os.path.join(addin, "core", "b.py"))
    assert not os.path.exists(os.path.join(addin, "core", "a.py"))          # dropped file removed
    assert os.path.isfile(os.path.join(addin, "lib", "anthropic", "__init__.py"))  # deps kept
    assert not os.path.exists(os.path.join(addin, "lib", "should_not_copy.py"))
    assert os.path.isfile(os.path.join(res["backup"], "core", "a.py"))       # old version saved
    assert progress[-1] == 100


def test_refuses_older_or_same(tmp_path):
    addin = str(tmp_path / "IdeaTo3D")
    make_addin(addin, "0.3.0")
    with pytest.raises(updater.UpdateError, match="not newer"):
        updater.install_zip_bytes(repo_zip("0.3.0"), addin_dir=addin, backup_root=str(tmp_path / "b"))
    # Reinstall from a zip is allowed explicitly.
    res = updater.install_zip_bytes(repo_zip("0.3.0"), addin_dir=addin, backup_root=str(tmp_path / "b"), allow_same=True)
    assert res["version"] == "0.3.0"


def test_rejects_unrelated_zip_and_traversal(tmp_path):
    addin = str(tmp_path / "IdeaTo3D")
    make_addin(addin, "0.2.0")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("something/else.txt", "x")
    with pytest.raises(updater.UpdateError, match="does not contain"):
        updater.install_zip_bytes(buf.getvalue(), addin_dir=addin, backup_root=str(tmp_path / "b"))
    evil = repo_zip("0.9.0", extra={"IdeaTo3D/../../evil.py": "x"})
    with pytest.raises(updater.UpdateError, match="Unsafe"):
        updater.install_zip_bytes(evil, addin_dir=addin, backup_root=str(tmp_path / "b"))
    assert updater.local_version(addin) == "0.2.0"


def test_project_zip_layout_is_supported(tmp_path):
    """The zip delivered in the project files has an idea-to-3d/IdeaTo3D/ prefix."""
    addin = str(tmp_path / "IdeaTo3D")
    make_addin(addin, "0.1.0")
    res = updater.install_zip_bytes(repo_zip("0.2.0", prefix="idea-to-3d/"), addin_dir=addin,
                                    backup_root=str(tmp_path / "b"))
    assert res["version"] == "0.2.0"


def test_real_manifest_version_matches_package():
    assert updater.parse_version(updater.local_version()) >= (0, 2, 0)
