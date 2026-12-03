import hashlib
import io
import json
import os
import sys
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "IdeaTo3D"))

from core import wheels  # noqa: E402

MAC_ARM_312 = dict(py=(3, 12), py_full="3.12.4", os="darwin", machine="arm64", mac_ver=(14, 5), glibc=None, implementation="cpython")
WIN_312 = dict(py=(3, 12), py_full="3.12.4", os="win32", machine="amd64", mac_ver=None, glibc=None, implementation="cpython")
LINUX_313 = dict(py=(3, 13), py_full="3.13.1", os="linux", machine="x86_64", mac_ver=None, glibc=(2, 36), implementation="cpython")


def test_specs():
    assert wheels.specs_ok("2.16.0", wheels.parse_specs(">=2.16,<3"))
    assert not wheels.specs_ok("3.0", wheels.parse_specs("<3"))
    assert wheels.specs_ok("1.4.2", wheels.parse_specs("~=1.4"))
    assert not wheels.specs_ok("2.0", wheels.parse_specs("~=1.4"))
    assert wheels.specs_ok("1.2.7", wheels.parse_specs("==1.2.*"))
    assert wheels.parse_version("2.0.0rc1")[1] is True


def test_markers():
    menv = wheels.marker_env(MAC_ARM_312)
    assert wheels.eval_marker('python_version < "3.13"', menv)
    assert not wheels.eval_marker('python_version < "3.11"', menv)
    assert wheels.eval_marker('sys_platform == "darwin" and (platform_machine == "arm64" or os_name == "nt")', menv)
    assert not wheels.eval_marker('extra == "aiohttp"', menv)
    assert wheels.eval_marker('platform_system != "Windows"', menv)
    assert wheels.eval_marker("'darwin' in sys_platform", menv)


def test_parse_requirement():
    assert wheels.parse_requirement('httpx<1,>=0.25.0') == ("httpx", [("<", "1"), (">=", "0.25.0")], "")
    name, specs, marker = wheels.parse_requirement('typing_extensions (>=4.5); python_version < "3.13"')
    assert name == "typing-extensions" and specs == [(">=", "4.5")] and "3.13" in marker
    assert wheels.parse_requirement("aiohttp[speedups]; extra == 'aiohttp'")[0] == "aiohttp"


@pytest.mark.parametrize("fname,env,ok", [
    ("pydantic_core-2.50.5-cp312-cp312-macosx_11_0_arm64.whl", MAC_ARM_312, True),
    ("pydantic_core-2.50.5-cp312-cp312-macosx_10_12_x86_64.whl", MAC_ARM_312, False),
    ("pydantic_core-2.50.5-cp311-cp311-macosx_11_0_arm64.whl", MAC_ARM_312, False),
    ("x-1.0-cp312-cp312-macosx_15_0_arm64.whl", MAC_ARM_312, False),       # needs newer macOS
    ("x-1.0-cp38-abi3-macosx_10_9_universal2.whl", MAC_ARM_312, True),
    ("pydantic_core-2.50.5-cp312-cp312-win_amd64.whl", WIN_312, True),
    ("x-1.0-cp313-cp313-manylinux_2_17_x86_64.manylinux2014_x86_64.whl", LINUX_313, True),
    ("anthropic-2.16.0-py3-none-any.whl", WIN_312, True),
    ("x-1.0.tar.gz", WIN_312, False),
])
def test_wheel_tags(fname, env, ok):
    assert (wheels.wheel_score(fname, env) is not None) == ok


def make_wheel(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


class FakeHttp:
    """Serves a tiny fake PyPI: pkg 'alpha' depends on 'beta' (and a marker-excluded 'gamma')."""

    def __init__(self):
        self.files = {
            "alpha": make_wheel({"alpha/__init__.py": "VERSION = '1.1'", "alpha-1.1.dist-info/METADATA": "x"}),
            "beta": make_wheel({"beta/__init__.py": "", "beta-2.0.data/purelib/beta_extra.py": "X = 1",
                                "beta-2.0.data/scripts/tool": "#!"}),
        }

    def _release(self, name, ver, py_tag="py3-none-any"):
        data = self.files[name]
        return [{"filename": "{}-{}-{}.whl".format(name, ver, py_tag), "packagetype": "bdist_wheel", "yanked": False,
                 "url": "mem://" + name, "size": len(data), "requires_python": ">=3.8",
                 "digests": {"sha256": hashlib.sha256(data).hexdigest()}}]

    def json(self, url):
        if url.endswith("/alpha/json"):
            return {"releases": {"1.0": self._release("alpha", "1.0"), "1.1": self._release("alpha", "1.1"),
                                 "1.2rc1": self._release("alpha", "1.2rc1")}}
        if url.endswith("/beta/json"):
            return {"releases": {"2.0": self._release("beta", "2.0"), "3.0": self._release("beta", "3.0")}}
        if "/alpha/" in url:
            return {"info": {"requires_dist": ["beta<3", 'gamma; python_version < "3.0"', "delta; extra == 'x'"]}}
        if "/beta/" in url:
            return {"info": {"requires_dist": None}}
        raise AssertionError(url)

    def get(self, url, on_chunk=None):
        data = self.files[url[len("mem://"):]]
        if on_chunk:
            on_chunk(len(data), len(data))
        return data


def test_offline_install(tmp_path):
    lib = str(tmp_path / "lib")
    os.makedirs(lib)
    open(os.path.join(lib, "stale.py"), "w").close()
    events = []
    res = wheels.install(["alpha>=1"], lib, lambda p, s, l: events.append(p), env=WIN_312, http=FakeHttp())
    assert [(p["name"], p["version"]) for p in res["packages"]] == [("alpha", "1.1"), ("beta", "2.0")]
    assert os.path.isfile(os.path.join(lib, "alpha", "__init__.py"))
    assert os.path.isfile(os.path.join(lib, "beta_extra.py"))          # .data/purelib flattened
    assert not os.path.exists(os.path.join(lib, "beta-2.0.data"))      # scripts skipped
    assert not os.path.exists(os.path.join(lib, "stale.py"))           # fresh lib swapped in
    assert events == sorted(events) and events[-1] == 100
    assert not res["restart_needed"]


def test_checksum_mismatch(tmp_path):
    http = FakeHttp()
    orig = http.get
    http.get = lambda url, cb=None: orig(url, cb) + b"tamper"
    with pytest.raises(wheels.WheelError, match="Checksum"):
        wheels.install(["alpha"], str(tmp_path / "lib"), lambda *a: None, env=WIN_312, http=http)


def test_no_compatible_wheel():
    http = FakeHttp()
    with pytest.raises(wheels.WheelError, match="No compatible wheel"):
        wheels.resolve(["beta>5"], WIN_312, http)


def test_pending_activation(tmp_path):
    lib = str(tmp_path / "lib")
    os.makedirs(lib + ".new")
    open(os.path.join(lib + ".new", "new.py"), "w").close()
    wheels.activate_pending(lib)
    assert os.path.isfile(os.path.join(lib, "new.py"))
    assert not os.path.exists(lib + ".new")
