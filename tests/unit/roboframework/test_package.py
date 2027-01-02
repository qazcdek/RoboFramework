"""패키지 루트 모듈 roboframework의 버전 조회와, 가져오는 바깥 패키지가 설치 묶음에 적혀 있는지를 검증한다.

개발 환경에는 다 깔려 있어, 의존성에 빠진 패키지는 다른 시험으로 알 수 없다.

@doc: knowledge/semantic/design/Engine.md#4-테스트
@doc: knowledge/semantic/design/Engine.md#14-가져오는-패키지와-설치-묶음
"""

import ast
import json
import re
import subprocess
import sys
import tomllib
from importlib import metadata
from pathlib import Path

import pytest

import roboframework

ROOT = Path(__file__).resolve().parents[3]
PYPROJECT = ROOT / "pyproject.toml"
SOURCE = ROOT / "src" / "roboframework"
# 기본 의존성과 native만 설치한 이미지가 쓰는 폴더.
BASE_FOLDERS = ("storage", "collector", "trading", "services", "risk", "broker", "notify", "feedback", "marketdata", "secrets")
# 기본 폴더에서 선택 묶음의 패키지를 가져와도 되는 곳과 까닭.
OPTIONAL_IN_BASE = {
    ("services/gpu_check.py", "torch"): "GPU 이미지에서만 부르는 GPU 확인. 함수 안에서 가져온다",
    ("services/gpu_check.py", "xgboost"): "위와 같다",
}
# 어느 묶음에도 없지만 가져와도 되는 곳과 까닭. 없으면 무엇을 깔라고 말하고 끝난다.
_FOREIGN = "밖의 예측 모델의 실험. 그 모델의 환경에서만 돌고 없으면 까닭을 말한다"
OUTSIDE = {
    ("models/index_foundation.py", name): _FOREIGN for name in ("chronos", "einops", "huggingface_hub", "model", "pandas", "tqdm")
} | {("models/index_finetune.py", "peft"): _FOREIGN}


def test_get_version_matches_pyproject() -> None:
    """설치된 버전이 pyproject.toml의 version과 같다.

    @doc: knowledge/semantic/design/Engine.md#3-버전-조회
    """
    with PYPROJECT.open("rb") as f:
        expected = tomllib.load(f)["project"]["version"]

    assert roboframework.get_version() == expected


def test_get_version_raises_when_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """배포판 메타데이터가 없으면 PackageNotFoundError를 그대로 낸다.

    @doc: knowledge/semantic/design/Engine.md#3-버전-조회
    """

    def missing(name: str) -> str:
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(roboframework.metadata, "version", missing)

    with pytest.raises(metadata.PackageNotFoundError):
        roboframework.get_version()


# 글자로 준 이름을 가져오는 함수.
_BY_NAME = ("import_module", "__import__", "_import", "_require")


def _normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _names(requirements: list[str]) -> set[str]:
    # 우리 의존성은 배포판의 이름과 가져오는 이름이 밑줄만 다르다.
    return {_normal(re.match(r"[\w.-]+", text)[0]).replace("-", "_") for text in requirements}


def _imports(tree: ast.AST) -> set[str]:
    """맨 위와 함수 안, 타입 검사용, 글자로 준 이름의 가져오기. 표준 라이브러리와 우리 것은 뺀다."""
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            found.append(node.module or "")
        elif isinstance(node, ast.Call) and node.args:
            called = getattr(node.func, "attr", getattr(node.func, "id", None))
            if called in _BY_NAME and isinstance(node.args[0], ast.Constant):
                found.append(str(node.args[0].value))
        elif isinstance(node, ast.For) and isinstance(node.iter, ast.Tuple) and isinstance(node.target, ast.Name):
            # 이름 여럿을 차례로 가져오는 되풀이
            calls = [call for call in ast.walk(node) if isinstance(call, ast.Call) and call.args]
            if any(getattr(call.func, "id", None) in _BY_NAME and getattr(call.args[0], "id", None) == node.target.id for call in calls):
                found += [str(item.value) for item in node.iter.elts if isinstance(item, ast.Constant)]
    return {name.split(".")[0] for name in found} - {"roboframework", *sys.stdlib_module_names}


def _problems(project: dict) -> list[str]:
    base = _names(project["dependencies"])
    optional = {name for group in project["optional-dependencies"].values() for name in _names(group)} - base
    found, used = [], set()
    for file in sorted(SOURCE.rglob("*.py")):
        place = file.relative_to(SOURCE).as_posix()
        for name in sorted(_imports(ast.parse(file.read_text(encoding="utf-8"))) - base):
            if (place, name) in OUTSIDE or (place, name) in OPTIONAL_IN_BASE:
                used.add((place, name))
            elif name not in optional:
                found.append(f"{place}: {name} is in no group")
            elif place.split("/")[0] in BASE_FOLDERS:
                found.append(f"{place}: {name} is optional")
    return found + [f"{place}: {name} is not imported" for place, name in sorted({*OUTSIDE, *OPTIONAL_IN_BASE} - used)]


def _project() -> dict:
    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]


def test_every_import_is_declared() -> None:
    """함수 안의 것까지, 가져오는 바깥 패키지는 모두 기본 의존성이나 선택 묶음에 있다. 예외 목록에 안 쓰는 줄도 없다.

    @doc: knowledge/semantic/design/Engine.md#14-가져오는-패키지와-설치-묶음
    """
    assert _problems(_project()) == []


def test_a_missing_package_is_found() -> None:
    """기본 의존성에서 하나를 빼면 진다. 선택 묶음에만 두어도 기본 이미지가 쓰는 폴더에서는 진다.

    @doc: knowledge/semantic/design/Engine.md#14-가져오는-패키지와-설치-묶음
    """
    for name, place in (("numpy", "storage/daily_bars.py"), ("pyarrow", "storage/daily_bars.py"), ("cryptography", "secrets/store.py")):
        project = _project()
        project["dependencies"] = [text for text in project["dependencies"] if not text.startswith(name)]
        assert f"{place}: {name} is in no group" in _problems(project)
        project["optional-dependencies"]["trees"].append(name)
        assert f"{place}: {name} is optional" in _problems(project)


def test_how_imports_are_found() -> None:
    """맨 위, 함수 안, 타입 검사용, 글자로 준 이름, 되풀이로 준 이름을 모두 찾는다.

    @doc: knowledge/semantic/design/Engine.md#14-가져오는-패키지와-설치-묶음
    """
    text = """
import a.b, os
if TYPE_CHECKING:
    from c import d
def f():
    from e.f import g
    from . import near
    importlib.import_module("h.i")
    for name in ("j", "k"):
        _import(name, "x")
    from roboframework import market
"""
    assert _imports(ast.parse(text)) == {"a", "c", "e", "h", "j", "k"}


def _base_distributions() -> set[str]:
    """잠금 파일에서 기본 의존성과 그것이 데려오는 배포판."""
    packages = {_normal(item["name"]): item for item in tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]}
    found, left = set(), ["roboframework"]
    while left:
        name = left.pop()
        if name not in found:
            found.add(name)
            left += [_normal(item["name"]) for item in packages[name].get("dependencies", ())]
    return found


# 다른 패키지를 없는 것으로 만든 새 프로세스에서 돈다. 기본 폴더의 모듈을 모두 가져오고 일봉을 쓰고 읽는다.
_CHILD = """
import importlib, json, pkgutil, sys, tempfile
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

hidden, folders = json.loads(sys.argv[1])

class Hide:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in hidden:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)

sys.meta_path.insert(0, Hide())
count = 0
for folder in folders:
    package = importlib.import_module("roboframework." + folder)
    for item in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
        if not item.name.endswith(".__main__"):
            importlib.import_module(item.name)
            count += 1
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import RawDailyBarStore
from roboframework.trading.prices import read_market
day, one = date(2026, 12, 23), Decimal(100)
stock = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
bar = Bar(instrument=stock, interval=BarInterval.DAY, start=datetime(2026, 12, 23, tzinfo=Market.KR.timezone),
          open=one, high=one, low=one, close=one, volume=one)
with tempfile.TemporaryDirectory() as folder:
    RawDailyBarStore(Path(folder)).replace_day(Market.KR, day, [bar], listed_shares={stock: 1000})
    prices = read_market(Path(folder), date(2026, 12, 24)).prices
assert prices == {stock: one}, prices
print(count)
"""


def test_the_base_folders_run_with_the_base_packages() -> None:
    """기본 의존성만 있는 것처럼 해도 기본 이미지가 쓰는 폴더의 모듈이 모두 가져와지고 일봉이 읽힌다.

    @doc: knowledge/semantic/design/Engine.md#14-가져오는-패키지와-설치-묶음
    """
    base = _base_distributions()
    hidden = [name for name, owners in metadata.packages_distributions().items() if base.isdisjoint(map(_normal, owners))]
    assert {"xgboost", "fastapi", "pytest"} <= set(hidden) and "numpy" not in hidden
    ran = subprocess.run(
        [sys.executable, "-c", _CHILD, json.dumps([hidden, BASE_FOLDERS])], capture_output=True, text=True, timeout=120, check=False
    )
    assert ran.returncode == 0, ran.stderr[-2000:]
    assert int(ran.stdout) > 100
