"""테마 분류표. 어떤 ETF가 어떤 테마인지 우리가 정한 것을 날짜와 함께 읽는다.

@doc: knowledge/semantic/design/Data.md#124-분류표
"""

import csv
import enum
import os
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import pairwise
from pathlib import Path

from roboframework.market import require_text
from roboframework.storage.files import StorageError, require_day

_FOLDER = Path(__file__).with_name("theme_data")
_THEME_ID = re.compile(r"[a-z][a-z0-9_]*")


class ThemeSource(enum.StrEnum):
    """테마에 잇는 것의 공급원.

    @doc: knowledge/semantic/design/Data.md#124-분류표
    """

    KRX_ETF = "krx_etf"
    US_FUND = "us_fund"
    KIS_THEME = "kis_theme"


class ThemeRegion(enum.StrEnum):
    """담은 종목의 나라. 모르면 UNKNOWN이다.

    @doc: knowledge/semantic/design/Data.md#124-분류표
    """

    DOMESTIC = "domestic"
    OVERSEAS = "overseas"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True, kw_only=True)
class Theme:
    """테마 하나. 큰 테마면 parent_id가 None이다.

    @doc: knowledge/semantic/design/Data.md#124-분류표
    """

    theme_id: str
    parent_id: str | None
    name_ko: str
    name_en: str
    definition: str
    valid_from: date
    valid_to: date | None = None

    def __post_init__(self) -> None:
        if _THEME_ID.fullmatch(require_text(self.theme_id, "theme_id")) is None:
            raise ValueError(f"theme_id must be lowercase letters and digits, got {self.theme_id}")
        for name in ("name_ko", "name_en", "definition"):
            require_text(getattr(self, name), name)
        _check_period(self.theme_id, self.valid_from, self.valid_to)


@dataclass(frozen=True, slots=True, kw_only=True)
class ThemeLink:
    """공급원의 ETF 하나를 작은 테마에 잇는 줄.

    @doc: knowledge/semantic/design/Data.md#124-분류표
    """

    source: ThemeSource
    source_id: str
    source_name: str
    region: ThemeRegion
    theme_id: str
    valid_from: date
    valid_to: date | None = None

    def __post_init__(self) -> None:
        for name in ("source_id", "source_name", "theme_id"):
            require_text(getattr(self, name), name)
        _check_period(self.source_id, self.valid_from, self.valid_to)


@dataclass(frozen=True, slots=True, kw_only=True)
class ThemeExclusion:
    """보고 나서 어느 테마에도 잇지 않기로 한 것과 그 까닭.

    @doc: knowledge/semantic/design/Data.md#124-분류표
    """

    source: ThemeSource
    source_id: str
    source_name: str
    reason: str
    valid_from: date
    valid_to: date | None = None

    def __post_init__(self) -> None:
        for name in ("source_id", "source_name", "reason"):
            require_text(getattr(self, name), name)
        _check_period(self.source_id, self.valid_from, self.valid_to)


class ThemeTaxonomy:
    """테마와 잇는 줄을 검사해 담고, 어느 날 유효한 것만 돌려준다.

    @doc: knowledge/semantic/design/Data.md#124-분류표
    """

    def __init__(
        self,
        *,
        themes: Iterable[Theme],
        links: Iterable[ThemeLink],
        exclusions: Iterable[ThemeExclusion] = (),
    ) -> None:
        self._themes = tuple(themes)
        self._links = tuple(links)
        self._exclusions = tuple(exclusions)
        _check_overlaps(self._themes, lambda item: item.theme_id)
        _check_overlaps(
            (*self._links, *self._exclusions), lambda item: (item.source, item.source_id)
        )
        rows: dict[str, list[Theme]] = defaultdict(list)
        for theme in self._themes:
            rows[theme.theme_id].append(theme)
        for theme in self._themes:
            if theme.parent_id is not None:
                _check_covered(theme, theme.theme_id, rows[theme.parent_id], is_big=True)
        for link in self._links:
            _check_covered(link, link.source_id, rows[link.theme_id], is_big=False)

    def themes_on(self, day: date) -> dict[str, Theme]:
        """그날 유효한 테마를 theme_id별로, 표에 적힌 순서로 돌려준다."""
        return {item.theme_id: item for item in self._themes if _is_valid(item, day)}

    def links_on(self, day: date, source: ThemeSource) -> dict[str, ThemeLink]:
        """그날 유효한 잇는 줄을 공급원의 코드별로 돌려준다."""
        return {
            item.source_id: item
            for item in self._links
            if item.source is source and _is_valid(item, day)
        }

    def undecided(
        self, source_ids: Iterable[str], day: date, source: ThemeSource
    ) -> tuple[str, ...]:
        """그날 잇지도 빼지도 않은 것을 돌려준다. 새로 상장된 ETF를 찾는 데 쓴다."""
        decided = {
            item.source_id
            for item in (*self._links, *self._exclusions)
            if item.source is source and _is_valid(item, day)
        }
        return tuple(item for item in source_ids if item not in decided)


def load_theme_taxonomy(folder: str | os.PathLike[str] | None = None) -> ThemeTaxonomy:
    """CSV 세 파일을 읽는다. 폴더를 주지 않으면 패키지에 든 분류표다.

    @doc: knowledge/semantic/design/Data.md#124-분류표
    """
    root = _FOLDER if folder is None else Path(folder)
    try:
        return ThemeTaxonomy(
            themes=_read(root / "themes.csv", Theme, _theme_values),
            links=_read(root / "theme_links.csv", ThemeLink, _link_values),
            exclusions=_read(root / "theme_exclusions.csv", ThemeExclusion, _source_values),
        )
    except (OSError, ValueError, TypeError, KeyError, csv.Error) as error:
        raise StorageError(f"cannot read the theme taxonomy in {root}: {error}") from error


def _read[T](
    path: Path, build: Callable[..., T], convert: Callable[[dict[str, object]], None]
) -> list[T]:
    items = []
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle, strict=True):
            values: dict[str, object] = dict(row)
            try:
                values["valid_from"] = date.fromisoformat(row["valid_from"])
                end = row["valid_to"]
                values["valid_to"] = date.fromisoformat(end) if end else None
                convert(values)
                items.append(build(**values))
            except (ValueError, TypeError, KeyError) as error:
                raise ValueError(f"{path.name}: {error} in {row}") from error
    return items


def _theme_values(values: dict[str, object]) -> None:
    values["parent_id"] = values["parent_id"] or None


def _source_values(values: dict[str, object]) -> None:
    values["source"] = ThemeSource(values["source"])


def _link_values(values: dict[str, object]) -> None:
    _source_values(values)
    values["region"] = ThemeRegion(values["region"])


def _is_valid(item: Theme | ThemeLink | ThemeExclusion, day: date) -> bool:
    return item.valid_from <= day and (item.valid_to is None or day < item.valid_to)


def _check_period(name: str, start: date, end: date | None) -> None:
    require_day(start, "valid_from")
    if end is not None and require_day(end, "valid_to") <= start:
        raise ValueError(f"valid_to {end} of {name} must be after valid_from {start}")


def _check_overlaps[T: (Theme, ThemeLink, ThemeExclusion)](
    items: Iterable[T], key: Callable[[T], object]
) -> None:
    groups: dict[object, list[T]] = defaultdict(list)
    for item in items:
        groups[key(item)].append(item)
    for name, group in groups.items():
        group.sort(key=lambda item: item.valid_from)
        for before, after in pairwise(group):
            if before.valid_to is None or before.valid_to > after.valid_from:
                raise ValueError(f"{name} is given twice on {after.valid_from}")


def _check_covered(
    item: Theme | ThemeLink, name: str, rows: Sequence[Theme], *, is_big: bool
) -> None:
    """item이 유효한 동안 가리키는 테마도 유효하고, 큰 테마인지 작은 테마인지 맞는지 본다."""
    day: date | None = item.valid_from
    for row in sorted(rows, key=lambda row: row.valid_from):
        if day is None or row.valid_from > day or not _is_valid(row, day):
            continue
        if (row.parent_id is None) is not is_big:
            raise ValueError(f"{name} must point to a {'big' if is_big else 'small'} theme")
        day = row.valid_to
        if day is not None and item.valid_to is not None and day >= item.valid_to:
            day = None
    if day is not None:
        raise ValueError(f"{name} points to a theme that does not exist on {day}")
