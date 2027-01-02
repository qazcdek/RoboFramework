"""매매 컨테이너가 붙인 것이 엔진 API의 폴더와 정말 같은지, 긴급 정지 파일이 그 안에서 보이는지 본다. 읽기만 한다.

@doc: knowledge/semantic/design/Deploy.md#175-정지가-매매에-닿는지-끝까지-보기
"""

import json
import os
import posixpath
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

YES, NO, UNKNOWN = "yes", "no", "unknown"
_TRADING, _RISK = "/trading", "/risk"
_TRADING_ENV, _RISK_ENV, _RISK_DIR_ENV = (
    "ROBOFRAMEWORK_TRADING_DIR", "ROBOFRAMEWORK_RISK_SETTINGS", "ROBOFRAMEWORK_RISK_DIR",
)  # fmt: skip
_DEFAULT_HALT = "HALT"
# (까닭의 이름, 뜻, 글). 글의 {where}에는 부르는 쪽이 어느 컨테이너인지 넣는다.
WHERE = "{where}"
Problem = tuple[str, str, str]


class InspectError(Exception):
    """매매 컨테이너를 볼 수 없다.

    @doc: knowledge/semantic/design/Deploy.md#175-정지가-매매에-닿는지-끝까지-보기
    """


class _Unseen(Exception):
    """프로세스의 파일 시스템을 볼 수 없다."""


@dataclass(frozen=True)
class ContainerView:
    """docker inspect에서 읽은 것. 환경 변수는 경로 둘만이다.

    @doc: knowledge/semantic/design/Deploy.md#175-정지가-매매에-닿는지-끝까지-보기
    """

    number: str
    state: str
    pid: int
    started_at: str
    mounts: tuple[dict[str, Any], ...]
    tmpfs: tuple[str, ...]
    environ: dict[str, str] = field(default_factory=dict)

    @property
    def life(self) -> tuple[int, str]:
        """다시 뜨면 바뀌는 것."""
        return self.pid, self.started_at

    def source(self, target: str) -> str | None:
        """그 자리에 붙인 호스트 폴더. 호스트 폴더를 붙인 것(bind)이 아니면 None이다."""
        for mount in self.mounts:
            if mount.get("Destination") == target and mount.get("Type") == "bind":
                return str(mount.get("Source"))
        return None

    def deepest(self, path: str) -> str | None:
        """컨테이너의 경로를 덮는 가장 깊은 붙임의 자리."""
        places = [str(mount.get("Destination")) for mount in self.mounts] + list(self.tmpfs)
        covering = [place for place in map(posixpath.normpath, places) if path == place or path.startswith(f"{place}/")]
        return max(covering, key=len, default=None)


@dataclass(frozen=True)
class HostView:
    """엔진 API가 쓸 위험 관리 폴더와 파일. 한도 파일을 읽지 못했으면 halt_file이 None이다.

    @doc: knowledge/semantic/design/Deploy.md#175-정지가-매매에-닿는지-끝까지-보기
    """

    risk_dir: Path
    risk_name: str
    halt_file: Path | None = None
    written_halt: str | None = None

    @property
    def settings_file(self) -> Path:
        return self.risk_dir / self.risk_name

    @property
    def settings_inside(self) -> str:
        """컨테이너에서의 위험 관리 파일."""
        return f"{_RISK}/{self.risk_name}"

    @property
    def halt_inside(self) -> str:
        """컨테이너에서의 정지 파일. `own_problems`가 비었을 때만 뜻이 있다."""
        return posixpath.normpath(posixpath.join(posixpath.dirname(self.settings_inside), self.written_halt or _DEFAULT_HALT))

    def own_problems(self) -> list[tuple[str, str]]:
        """컨테이너를 보지 않아도 아는, 정지가 닿지 않을 설정의 (이름, 글). 볼 권한이 없으면 OSError다."""
        if self.halt_file is None:
            return []
        found = []
        written = self.written_halt or _DEFAULT_HALT
        if os.path.isabs(written) or ".." in Path(written).parts:
            found.append((
                "halt_outside_risk",
                f"위험 관리 설정의 halt_file({written})이 폴더 안의 이름이 아니어서 컨테이너에서는 다른 파일이다. "
                "긴급 정지가 닿지 않는다. 그 줄을 지우거나 폴더 안의 이름으로 적는다.",
            ))  # fmt: skip
            return found
        steps = (*_steps(self.risk_dir, self.settings_file), *_steps(self.risk_dir, self.halt_file))
        links = [path for path in steps if _is_link(path)]
        if links:
            found.append(("halt_symlink", f"{links[0]}이 링크라 컨테이너에서는 다른 곳을 가리킬 수 있다. 링크가 아닌 파일로 둔다."))
        return found


def _steps(folder: Path, path: Path) -> list[Path]:
    """폴더 아래에서 그 파일까지의 이름마다의 경로."""
    try:
        parts = path.relative_to(folder).parts
    except ValueError:
        return [path]
    return [folder.joinpath(*parts[: count + 1]) for count in range(len(parts))]


def _is_link(path: Path) -> bool:
    try:
        return stat.S_ISLNK(os.lstat(path).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False


def inspect_template() -> str:
    """상태, 프로세스, 붙인 것과 경로를 담은 환경 변수 둘만 한 줄씩 내는 docker의 틀. 다른 환경 변수(키)는 읽지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#175-정지가-매매에-닿는지-끝까지-보기
    """
    wanted = " ".join(f'(eq $name "{name}")' for name in (_TRADING_ENV, _RISK_ENV))
    return (
        "{{.State.Status}}\n{{json .Mounts}}\n{{json .HostConfig.Tmpfs}}\n{{.State.Pid}}\n{{.State.StartedAt}}\n"
        '{{range .Config.Env}}{{$name := index (split . "=") 0}}'
        f"{{{{if or {wanted}}}}}{{{{json .}}}}\n{{{{end}}}}{{{{end}}}}"
    )


def parse_inspected(number: str, text: str) -> ContainerView:
    """`inspect_template`의 출력을 읽는다. 모양이 다르면 InspectError다.

    @doc: knowledge/semantic/design/Deploy.md#175-정지가-매매에-닿는지-끝까지-보기
    """
    lines = text.splitlines()
    try:
        state, started_at, pid = lines[0].strip(), lines[4].strip(), int(lines[3])
        mounts, tmpfs = json.loads(lines[1]), json.loads(lines[2])
        environ = dict(json.loads(line).split("=", 1) for line in lines[5:] if line.strip())
        if not isinstance(mounts, list) or not all(isinstance(mount, dict) for mount in mounts):
            raise TypeError("mounts")
        return ContainerView(number, state, pid, started_at, tuple(mounts), tuple(tmpfs or ()), environ)
    except (IndexError, ValueError, TypeError, AttributeError):
        raise InspectError("매매 컨테이너가 붙인 폴더를 읽지 못했다.") from None


def reach_problems(
    view: ContainerView, host: HostView | None, trading_dir: Path, proc: Path = Path("/proc")
) -> list[Problem]:
    """정지가 닿는다고 할 수 없는 까닭 모두. 비었으면 끝까지 보아 닿는다.

    @doc: knowledge/semantic/design/Deploy.md#175-정지가-매매에-닿는지-끝까지-보기
    """
    found: list[Problem] = []
    risk_dir = None if host is None else host.risk_dir
    for target, mine, name, env in (
        (_TRADING, trading_dir, "trading", _TRADING_ENV),
        (_RISK, risk_dir, "risk", _RISK_DIR_ENV),
    ):
        theirs = view.source(target)
        if theirs is None:
            found.append((f"{name}_mount_missing", NO, f"{WHERE}의 {target}에 호스트 폴더가 붙어 있지 않다."))
        elif mine is None or os.path.realpath(mine) != os.path.realpath(theirs):
            found.append((f"{name}_differs", NO, f"{WHERE}의 {target}는 {theirs}인데 엔진 API의 {env}는 {mine}다."))
    if (inside := view.environ.get(_TRADING_ENV)) != _TRADING:
        found.append(("trading_differs", NO, f"{WHERE}의 {_TRADING_ENV}는 {inside}인데 {_TRADING}이어야 한다."))
    if host is not None:
        found += _risk_file_problems(view, host)
    if any(reach == NO for _, reach, _ in found) or not (view.pid or view.state == "running"):
        return found
    try:
        found += _live_problems(view, host, trading_dir, proc)
    except _Unseen as error:
        found.append((
            "mounts_unreadable", UNKNOWN,
            f"{WHERE}의 프로세스가 붙인 것을 볼 수 없어({error}) 긴급 정지가 닿는지 끝까지 확인하지 못했다. "
            "컨테이너의 사용자가 이 사용자와 같아야 볼 수 있다.",
        ))  # fmt: skip
    return found


def _risk_file_problems(view: ContainerView, host: HostView) -> list[Problem]:
    found: list[Problem] = []
    inside, expected = view.environ.get(_RISK_ENV), host.settings_inside
    if inside != expected or posixpath.normpath(expected) != expected:
        found.append(("risk_settings_differs", NO, f"{WHERE}의 위험 관리 파일은 {inside}인데 엔진 API의 파일은 {expected}에 있다."))
    elif view.source(_RISK) is not None and view.deepest(expected) != _RISK:
        found.append(("risk_settings_differs", NO, f"{WHERE}의 {expected} 위에 다른 것({view.deepest(expected)})이 붙어 있다."))
    own = host.own_problems()
    found += [(code, NO, text) for code, text in own]
    if host.halt_file is not None and not own and view.source(_RISK) is not None:
        if (covering := view.deepest(host.halt_inside)) != _RISK:
            found.append(("halt_shadowed", NO, f"{WHERE}의 정지 파일 자리 {host.halt_inside} 위에 다른 것({covering})이 붙어 있다."))
    return found


def _live_problems(view: ContainerView, host: HostView | None, trading_dir: Path, proc: Path) -> list[Problem]:
    """지금 도는 프로세스가 보는 폴더와 파일의 장치와 inode를 호스트의 것과 견준다."""
    process = proc / str(view.pid)
    try:
        # 번호가 이 컴퓨터의 그 컨테이너가 아니면(다른 Docker 데몬) 남의 프로세스를 보게 된다.
        if not view.pid or view.number not in (process / "cgroup").read_text(encoding="utf-8", errors="replace"):
            raise _Unseen("이 컴퓨터에서 그 컨테이너의 프로세스를 찾지 못함")
    except OSError as error:
        raise _Unseen(type(error).__name__) from None
    root = process / "root"
    pairs = [(trading_dir, _TRADING)]
    if host is not None:
        pairs.append((host.risk_dir, _RISK))
        if host.halt_file is not None:
            pairs += [
                (host.settings_file, host.settings_inside),
                (host.halt_file.parent, posixpath.dirname(host.halt_inside)),
                (host.halt_file, host.halt_inside),
            ]
    for mine, inside in pairs:
        if not _is_same_node(mine, root / inside.lstrip("/"), root):
            return [("folder_replaced", NO, 
                f"{WHERE}가 보는 {inside}가 지금의 {mine}가 아니다. 폴더를 옮기고 새로 만들었으면 컨테이너를 다시 만든다.",
            )]
    return []


def _is_same_node(mine: Path, theirs: Path, root: Path) -> bool:
    """둘이 같은 파일인가. 둘 다 없으면 같다. 그 사이에 정지를 걸거나 풀었을 수 있어 다르면 한 번 더 본다."""
    return any(_node(mine, None) == _node(theirs, root) for _ in range(2))


def _node(path: Path, root: Path | None) -> tuple[int, int] | None:
    try:
        found = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        if root is not None and not root.exists():
            raise _Unseen("프로세스가 끝남") from None
        return None
    except OSError as error:
        raise _Unseen(type(error).__name__) from None
    return found.st_dev, found.st_ino
