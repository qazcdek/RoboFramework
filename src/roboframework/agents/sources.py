"""수집이 읽는 항목 하나의 모양(4.2, 4.3)과 공개 알파 목록의 절 나누기. 네트워크를 쓰지 않는다.

공개 알파 목록의 절과 arXiv의 논문(`roboframework.papers`의 `Paper`)은 모두 SourceItem 하나로 바뀌어 같은 길로
읽힌다. arXiv를 실제로 받는 이음은 10절의 단계 4다.

@doc: knowledge/semantic/design/EngineAgents.md#141-항목의-모양과-절-나누기
"""

import datetime as dt
import hashlib
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

# 출처의 종류(4.2). 설정의 sources(결정 2)와 같은 이름이다.
# @doc: knowledge/semantic/design/EngineAgents.md#141-항목의-모양과-절-나누기
SOURCE_KINDS = ("alpha_list", "arxiv")
# 항목 글 하나의 한도(UTF-8 바이트). 넘으면 자르지 않고 `source`로 실패한다(4.1의 3).
# @doc: knowledge/semantic/design/EngineAgents.md#141-항목의-모양과-절-나누기
ITEM_MAX_BYTES = 12_000
# 공개 알파 목록의 이용 조건(우리가 쓴 조사 노트).
# @doc: knowledge/semantic/design/EngineAgents.md#141-항목의-모양과-절-나누기
ALPHA_LIST_LICENSE = "own_note"
# arXiv 메타데이터(제목과 요약)의 이용 조건.
# @doc: knowledge/semantic/design/EngineAgents.md#141-항목의-모양과-절-나누기
ARXIV_LICENSE = "arxiv_metadata_cc0"
_KEEP = frozenset("\n\t")
_SOURCE_ID = re.compile(r"[A-Za-z0-9.:_-]{1,40}")
_UNSAFE = re.compile(r"[^A-Za-z0-9._:-]")
_ARXIV_ID = re.compile(r"(?:[0-9]{4}\.[0-9]{4,5}|[a-z-]+(?:\.[A-Z]{2})?/[0-9]{7})")
_CONFIDENCE = re.compile(r"확인 정도:?\s*`([^`]{1,10})`")
_H2 = re.compile(r"^## (\d+)\. ")
_H3 = re.compile(r"^### (.+)$")
_ENTRY = re.compile(r"^([BC]\d{1,2})\. (.+)$")
_ROW = re.compile(r"^\|\s*(\d{1,3})\s*\|(.*)\|\s*$")


def clean_text(text: str) -> tuple[str, int]:
    """NFC로 맞추고 줄바꿈·탭을 뺀 유니코드 범주 C(제어, 서식, 방향 바꾸기, 폭 없는 빈칸)를 지운다.
    지운 글과 지운 수를 돌려준다(4.3, 피드백의 정리와 같은 생각이고 피드백 모듈을 가져오지 않는다).

    @doc: knowledge/semantic/design/EngineAgents.md#141-항목의-모양과-절-나누기
    """
    if not isinstance(text, str):
        raise TypeError(f"text must be str, got {type(text).__name__}")
    normal = unicodedata.normalize("NFC", text)
    kept = [ch for ch in normal if ch in _KEEP or not unicodedata.category(ch).startswith("C")]
    return "".join(kept), len(normal) - len(kept)


@dataclass(frozen=True)
class SourceItem:
    """LLM 호출 하나가 읽는 항목(목록의 절 하나, 논문 요약 하나). 모든 칸을 코드가 채우고, 카드의 `source`가 된다.
    `text`는 정리한 글이고 `removed_characters`는 정리에서 지운 수다.

    @doc: knowledge/semantic/design/EngineAgents.md#141-항목의-모양과-절-나누기
    """

    kind: str
    source_id: str
    title: str
    text: str
    retrieved_at: dt.datetime
    license: str
    url: str | None = None
    confidence: str | None = None
    removed_characters: int = 0

    def __post_init__(self) -> None:
        if self.kind not in SOURCE_KINDS:
            raise ValueError(f"kind must be one of {SOURCE_KINDS}")
        if not isinstance(self.source_id, str) or not _SOURCE_ID.fullmatch(self.source_id):
            raise ValueError("source_id must be 1 to 40 safe characters")
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("an item needs text")
        if self.retrieved_at.tzinfo is None:
            raise ValueError("retrieved_at must be aware")

    @property
    def text_sha256(self) -> str:
        """정리한 글의 SHA-256."""
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    @property
    def size(self) -> int:
        """정리한 글의 UTF-8 바이트 수."""
        return len(self.text.encode("utf-8"))

    @property
    def item_id(self) -> str:
        """실행기의 할 일 ID: 종류, 출처 ID, 글의 SHA-256 앞 12자. 글이 바뀌면 새 할 일이다."""
        return f"{self.kind}.{_UNSAFE.sub('_', self.source_id)}.{self.text_sha256[:12]}"

    def source_record(self) -> dict[str, Any]:
        """카드의 `source` 칸(3.2). LLM의 답은 들지 않는다."""
        return {"kind": self.kind, "id": self.source_id, "url": self.url, "title": self.title,
                "license": self.license, "retrieved_at": self.retrieved_at.isoformat(),
                "text_sha256": self.text_sha256, "confidence": self.confidence,
                "removed_characters": self.removed_characters}


def _item(kind: str, source_id: str, title: str, text: str, retrieved_at: dt.datetime, license: str,
          url: str | None = None, confidence: str | None = None, removed: int = 0) -> SourceItem:
    clean_title, title_removed = clean_text(" ".join(title.split()))
    clean_body, body_removed = clean_text(text)
    return SourceItem(kind, source_id, clean_title[:300], clean_body, retrieved_at, license, url, confidence,
                      removed + title_removed + body_removed)


def split_alpha_list(text: str, retrieved_at: dt.datetime) -> tuple[SourceItem, ...]:
    """공개 알파 목록을 항목으로 나눈다(4.2): 1.3절 표의 줄마다(`1.3:<번호>`), 2·3절의 `B<n>`·`C<n>` 절마다,
    5절 표의 줄마다(`5:<순서>`). 표의 줄은 그 절의 머리글, 표 앞의 글, 표의 머리 줄과 함께 한 항목이 된다.
    목록의 다른 절은 읽지 않는다. 같은 출처 ID가 두 번 나오면 ValueError.

    @doc: knowledge/semantic/design/EngineAgents.md#141-항목의-모양과-절-나누기
    """
    items: list[SourceItem] = []
    chapter: str | None = None
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        if (match := _H2.match(line)) is not None:
            chapter = match.group(1)
            if chapter == "5":
                index = _table_items(lines, index, "5", items, retrieved_at)
                continue
            index += 1
            continue
        heading = _H3.match(line)
        if heading is None:
            index += 1
            continue
        title = heading.group(1).strip()
        if chapter == "1" and title.startswith("1.3 "):
            index = _table_items(lines, index, "1.3", items, retrieved_at)
            continue
        entry = _ENTRY.match(title)
        if chapter in ("2", "3") and entry is not None:
            end = _section_end(lines, index + 1)
            body = "\n".join(lines[index:end]).strip()
            found = _CONFIDENCE.search(body)
            items.append(_item("alpha_list", entry.group(1), entry.group(2), body, retrieved_at, ALPHA_LIST_LICENSE,
                               confidence=found.group(1) if found else None))
            index = end
            continue
        index += 1
    seen: set[str] = set()
    for item in items:
        if item.source_id in seen:
            raise ValueError(f"the alpha list has {item.source_id} twice")
        seen.add(item.source_id)
    return tuple(items)


def _section_end(lines: list[str], start: int) -> int:
    for position in range(start, len(lines)):
        if lines[position].startswith(("## ", "### ")) or lines[position].strip() == "---":
            return position
    return len(lines)


def _table_items(lines: list[str], start: int, prefix: str, items: list[SourceItem],
                 retrieved_at: dt.datetime) -> int:
    end = _section_end(lines, start + 1)
    heading = lines[start].lstrip("#").strip()
    before: list[str] = []
    header: list[str] = []
    position = start + 1
    while position < end and not lines[position].startswith("|"):
        before.append(lines[position])
        position += 1
    while position < end and lines[position].startswith("|") and _ROW.match(lines[position]) is None:
        header.append(lines[position])
        position += 1
    confidence = "원문" if prefix == "1.3" else None
    while position < end and lines[position].startswith("|"):
        row = _ROW.match(lines[position])
        if row is not None:
            cells = [cell.strip() for cell in row.group(2).split("|")]
            name = cells[0] if cells and cells[0] else row.group(1)
            body = "\n".join([f"{heading}", *[line for line in before if line.strip()], *header, lines[position]])
            items.append(_item("alpha_list", f"{prefix}:{row.group(1)}", f"{heading} {row.group(1)}. {name}",
                               body, retrieved_at, ALPHA_LIST_LICENSE, confidence=confidence))
        position += 1
    return end


def item_from_paper(paper: Any, retrieved_at: dt.datetime) -> SourceItem:
    """arXiv 논문(`roboframework.papers`의 `Paper`: `arxiv_id`, `version`, `title`, `summary`,
    `removed_characters`)을 항목으로. 글은 제목과 요약이고, 주소는 코드가 ID로 만든다(받은 글의 주소를 쓰지 않음).
    출처 ID는 판을 뺀 arXiv ID라 새 판은 같은 출처다(4.6의 3).

    @doc: knowledge/semantic/design/EngineAgents.md#141-항목의-모양과-절-나누기
    """
    arxiv_id = getattr(paper, "arxiv_id", None)
    version = getattr(paper, "version", None)
    if not isinstance(arxiv_id, str) or not _ARXIV_ID.fullmatch(arxiv_id):
        raise ValueError("paper.arxiv_id is not an arXiv ID")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ValueError("paper.version must be a positive integer")
    title, summary = str(paper.title), str(paper.summary)
    return _item("arxiv", arxiv_id.replace("/", "_"), title, f"{title}\n\n{summary}", retrieved_at, ARXIV_LICENSE,
                 url=f"https://arxiv.org/abs/{arxiv_id}v{version}", confidence="초록",
                 removed=int(getattr(paper, "removed_characters", 0)))
