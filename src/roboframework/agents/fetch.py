"""수집의 arXiv 받기(4단계): `roboframework.papers`로 세 분류의 새 논문을 받아 원문을 남기고, 어디까지 받았는지를 적는다.

받은 논문은 `collect/raw/arxiv/<ID>v<판>.json`에 없을 때만 쓰고 지우지 않는다(11절의 결정 3). 어디까지 받았는지는
`collect/arxiv/state.json`에 분류마다 적는다(다음 `since`, 다 받지 못한 묶음의 이어 받을 자리). 받기 함수는 부르는
쪽이 만들어 넘긴다(`ArxivClient`, 시험은 가짜).

@doc: knowledge/semantic/design/EngineAgents.md#151-arxiv-받기
"""

import datetime as dt
import hashlib
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.files import create_json, file_lock, read_json, write_json
from roboframework.agents.paths import AgentPaths
from roboframework.agents.sources import SourceItem, item_from_paper

# 받는 분류(`roboframework.papers.ArxivCategory`의 값과 같음).
# @doc: knowledge/semantic/design/EngineAgents.md#151-arxiv-받기
CATEGORIES = ("q-fin.TR", "q-fin.PM", "q-fin.ST")
# 같은 이어 받을 자리에서 새 논문 없이 이만큼 돌아오면 그 실행의 받기를 그친다.
# @doc: knowledge/semantic/design/EngineAgents.md#151-arxiv-받기
EMPTY_RESUMES_TO_STOP = 2
# 한 실행에 분류마다 부르는 fetch의 수 한도(이어 받기 포함).
# @doc: knowledge/semantic/design/EngineAgents.md#151-arxiv-받기
ROUNDS_PER_CATEGORY = 10
# 상태 파일과 남긴 논문 파일의 판 이름.
# @doc: knowledge/semantic/design/EngineAgents.md#151-arxiv-받기
STATE_FORMAT = "roboframework.agents.arxiv_state"
# @doc: knowledge/semantic/design/EngineAgents.md#151-arxiv-받기
PAPER_FORMAT = "roboframework.agents.arxiv_paper"
_STATE_MAX_BYTES = 64 * 1024
_PAPER_MAX_BYTES = 64 * 1024
_FILE_ID = re.compile(r"[A-Za-z0-9._-]{1,80}v[0-9]{1,4}")


class PaperClient(Protocol):
    """받기 함수의 모양(`roboframework.papers.ArxivClient`).

    @doc: knowledge/semantic/design/EngineAgents.md#151-arxiv-받기
    """

    def fetch(self, category: Any, *, since: dt.datetime | None = None, resume: Any = None) -> Any:
        """한 묶음을 받는다."""
        ...


@dataclass(frozen=True)
class FetchResult:
    """한 번 받은 것: 새로 남긴 논문 수, 이미 있던 논문 수, 분류마다 끝난 까닭(`complete`, `partial`,
    `stalled`, `rounds`, `error:<종류>`, `stopped`), 실행을 그친 까닭(없으면 None).

    @doc: knowledge/semantic/design/EngineAgents.md#151-arxiv-받기
    """

    stored: int
    known: int
    categories: Mapping[str, str]
    stopped: str | None


def state_file(paths: AgentPaths) -> Path:
    """어디까지 받았는지의 파일.

    @doc: knowledge/semantic/design/EngineAgents.md#151-arxiv-받기
    """
    return paths.root / "collect" / "arxiv" / "state.json"


def raw_dir(paths: AgentPaths) -> Path:
    """받은 논문을 남기는 폴더(지우지 않음).

    @doc: knowledge/semantic/design/EngineAgents.md#151-arxiv-받기
    """
    return paths.root / "collect" / "raw" / "arxiv"


def pace_file(paths: AgentPaths) -> Path:
    """여러 프로세스가 함께 쓰는 arXiv 요청 간격 파일(`ArxivClient`의 `pace_file`).

    @doc: knowledge/semantic/design/EngineAgents.md#151-arxiv-받기
    """
    return paths.root / "collect" / "arxiv" / "pace"


def read_state(paths: AgentPaths) -> dict[str, dict[str, Any]]:
    """분류마다 `{"since": 시각|None, "resume": {"since", "next_start", "newest_updated"}|None}`. 파일이 없으면
    모두 처음이다. 깨졌으면 AgentFileError(받지 않고 사람이 본다).

    @doc: knowledge/semantic/design/EngineAgents.md#151-arxiv-받기
    """
    content = read_json(state_file(paths), _STATE_MAX_BYTES)
    state: dict[str, dict[str, Any]] = {category: {"since": None, "resume": None} for category in CATEGORIES}
    if content is None:
        return state
    try:
        if content.get("format") != STATE_FORMAT or content.get("format_version") != 1:
            raise ValueError("not an arXiv state of version 1")
        for category, entry in dict(content["categories"]).items():
            if category not in CATEGORIES:
                raise ValueError("unknown category")
            resume = entry.get("resume")
            if resume is not None:
                start = resume["next_start"]
                if isinstance(start, bool) or not isinstance(start, int) or start < 0:
                    raise ValueError("next_start must be a whole number")
                resume = {"since": _time_or_none(resume.get("since")), "next_start": start,
                          "newest_updated": _time_or_none(resume.get("newest_updated"))}
            state[category] = {"since": _time_or_none(entry.get("since")), "resume": resume}
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise AgentFileError(f"arXiv state is broken: {type(error).__name__}") from None
    return state


def fetch_arxiv(client: PaperClient, paths: AgentPaths, *, now: Callable[[], dt.datetime],
                categories: Sequence[str] = CATEGORIES, stopped: Callable[[], bool] | None = None) -> FetchResult:
    """분류마다 남긴 기준으로 받는다. 다 받지 못한 묶음이 남았으면 그 자리부터 이어 받고, 다 받았으면 묶음의
    `next_since`를 다음 기준으로 적는다. 묶음마다 논문을 먼저 남기고 그다음 기준을 적으므로 죽어도 잃지 않는다.
    같은 이어 받을 자리에서 새 논문 없이 EMPTY_RESUMES_TO_STOP번 돌아오면 실행의 받기를 그친다(`stalled`).
    받기가 실패하면 기준을 그대로 두고(다음 실행에 같은 기준으로) 다음 분류로 간다. 실행의 요청 한도
    (`DAILY_LIMIT`)면 그친다. `locks/collect-fetch.lock`을 기다리지 않고 쥐며, 못 쥐면 AgentRefused다.

    @doc: knowledge/semantic/design/EngineAgents.md#151-arxiv-받기
    """
    _check_place(paths)
    stored = known = 0
    ended: dict[str, str] = {}
    halted: str | None = None
    with file_lock(paths.lock_file("collect-fetch"), wait=False) as held:
        if not held:
            raise AgentRefused("another arXiv fetch is running")
        state = read_state(paths)
        for category in categories:
            if category not in CATEGORIES:
                raise ValueError(f"category must be one of {CATEGORIES}")
            if halted is not None:
                ended[category] = halted
                continue
            empty_at: int | None = None
            empty_count = 0
            ended[category] = "rounds"
            for _ in range(ROUNDS_PER_CATEGORY):
                if stopped is not None and stopped():
                    halted = ended[category] = "stopped"
                    break
                entry = state[category]
                try:
                    batch = _fetch_once(client, category, entry)
                except Exception as error:
                    # 받기의 실패(종류가 있는 ArxivError)는 그 분류만 그친다. 그 밖의 예외는 프로그램의 잘못이다.
                    kind = getattr(error, "kind", None)
                    if kind is None:
                        raise
                    ended[category] = f"error:{kind}"
                    if str(kind) == "DAILY_LIMIT":
                        halted = "request_limit"
                    break
                new, old = _store(paths, batch.papers, now())
                stored, known = stored + new, known + old
                if batch.complete:
                    state[category] = {"since": batch.next_since, "resume": None}
                    _write_state(paths, state)
                    ended[category] = "complete"
                    break
                position = batch.next_start
                if new == 0 and position == (entry["resume"] or {}).get("next_start"):
                    empty_count = empty_count + 1 if empty_at == position else 1
                    empty_at = position
                else:
                    empty_count, empty_at = 0, None
                state[category] = {"since": entry["since"], "resume": {
                    "since": batch.since, "next_start": position, "newest_updated": batch.newest_updated}}
                _write_state(paths, state)
                ended[category] = "partial"
                if empty_count >= EMPTY_RESUMES_TO_STOP:
                    halted = ended[category] = "stalled"
                    break
    return FetchResult(stored, known, ended, halted)


def stored_items(paths: AgentPaths) -> tuple[SourceItem, ...]:
    """남긴 논문 모두를 항목으로(파일 이름 차례). 받은 때는 남긴 때다. 깨진 파일은 건너뛴다(실행기의 할 일 기록이
    끝난 것을 거른다).

    @doc: knowledge/semantic/design/EngineAgents.md#151-arxiv-받기
    """
    folder = raw_dir(paths)
    if folder.is_symlink() or not folder.is_dir():
        return ()
    items = []
    for path in sorted(folder.iterdir()):
        if not path.name.endswith(".json") or not _FILE_ID.fullmatch(path.name[:-5]):
            continue
        try:
            record = paper_record(path)
            items.append(item_from_paper(_Stored(record), dt.datetime.fromisoformat(record["retrieved_at"])))
        except (AgentFileError, KeyError, TypeError, ValueError):
            continue
    return tuple(items)


def paper_record(path: Path) -> dict[str, Any]:
    """남긴 논문 파일 하나. 판이 틀리면 ValueError, 읽지 못하면 AgentFileError.

    @doc: knowledge/semantic/design/EngineAgents.md#151-arxiv-받기
    """
    record = read_json(path, _PAPER_MAX_BYTES)
    if not isinstance(record, dict) or record.get("format") != PAPER_FORMAT or record.get("format_version") != 1:
        raise ValueError("not an arXiv paper record of version 1")
    return record


def paper_file(paths: AgentPaths, arxiv_id: str, version: int) -> Path:
    """논문 하나의 파일 자리(`/`는 `_`로).

    @doc: knowledge/semantic/design/EngineAgents.md#151-arxiv-받기
    """
    name = f"{arxiv_id.replace('/', '_')}v{int(version)}"
    if not _FILE_ID.fullmatch(name):
        raise ValueError("not an arXiv ID")
    return raw_dir(paths) / f"{name}.json"


class _Stored:
    def __init__(self, record: Mapping[str, Any]) -> None:
        self.arxiv_id = record["arxiv_id"]
        self.version = record["version"]
        self.title = record["title"]
        self.summary = record["summary"]
        self.removed_characters = record.get("removed_characters", 0)


def _fetch_once(client: PaperClient, category: str, entry: Mapping[str, Any]) -> Any:
    from roboframework.papers import ArxivCategory, PaperBatch

    chosen = ArxivCategory(category)
    resume = entry["resume"]
    if resume is None:
        return client.fetch(chosen, since=entry["since"])
    carried = PaperBatch(category=chosen, since=resume["since"], papers=(), total=0, complete=False,
                         next_start=resume["next_start"], newest_updated=resume["newest_updated"],
                         next_since=None, removed_characters=0)
    return client.fetch(chosen, resume=carried)


def _store(paths: AgentPaths, papers: Iterable[Any], retrieved_at: dt.datetime) -> tuple[int, int]:
    new = old = 0
    for paper in papers:
        text = f"{paper.title}\n\n{paper.summary}"
        record = {"format": PAPER_FORMAT, "format_version": 1, "arxiv_id": paper.arxiv_id,
                  "version": paper.version, "title": paper.title, "summary": paper.summary,
                  "published": paper.published.isoformat(), "updated": paper.updated.isoformat(),
                  "removed_characters": paper.removed_characters, "retrieved_at": retrieved_at.isoformat(),
                  "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}
        if create_json(paper_file(paths, paper.arxiv_id, paper.version), record):
            new += 1
        else:
            old += 1
    return new, old


def _write_state(paths: AgentPaths, state: Mapping[str, Mapping[str, Any]]) -> None:
    categories = {}
    for category, entry in state.items():
        resume = entry["resume"]
        categories[category] = {"since": _iso(entry["since"]), "resume": None if resume is None else {
            "since": _iso(resume["since"]), "next_start": resume["next_start"],
            "newest_updated": _iso(resume["newest_updated"])}}
    write_json(state_file(paths), {"format": STATE_FORMAT, "format_version": 1, "categories": categories})


def _check_place(paths: AgentPaths) -> None:
    collect = paths.root / "collect"
    for folder in (paths.root, collect, collect / "arxiv", collect / "raw", raw_dir(paths), paths.root / "locks"):
        if folder.is_symlink():
            raise AgentRefused(f"{folder.name} must not be a symbolic link")
    for folder in (collect / "arxiv", raw_dir(paths), paths.root / "locks"):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)


def _iso(value: dt.datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _time_or_none(value: object) -> dt.datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("a time must be text")
    moment = dt.datetime.fromisoformat(value)
    if moment.utcoffset() is None:
        raise ValueError("a time must have a time zone")
    return moment
