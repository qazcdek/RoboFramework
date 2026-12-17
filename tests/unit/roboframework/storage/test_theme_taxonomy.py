"""테마 분류표 테스트. 저장소에 든 분류표도 함께 본다.

@doc: knowledge/semantic/design/Data.md#124-분류표
"""

from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest

from roboframework.storage import (
    StorageError,
    Theme,
    ThemeExclusion,
    ThemeLink,
    ThemeRegion,
    ThemeSource,
    ThemeTaxonomy,
    load_theme_taxonomy,
)

KRX = ThemeSource.KRX_ETF
START, MIDDLE, END = date(2026, 12, 18), date(2027, 3, 1), date(2027, 6, 1)


def theme(name: str, parent: str | None, start: date = START, end: date | None = None) -> Theme:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return Theme(
        theme_id=name,
        parent_id=parent,
        name_ko=name,
        name_en=name,
        definition=name,
        valid_from=start,
        valid_to=end,
    )


def link(etf: str, name: str, start: date = START, end: date | None = None) -> ThemeLink:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return ThemeLink(
        source=KRX,
        source_id=etf,
        source_name=etf,
        region=ThemeRegion.DOMESTIC,
        theme_id=name,
        valid_from=start,
        valid_to=end,
    )


BIG, CHIP, GRID = theme("big", None), theme("chip", "big"), theme("grid", "big")


def test_only_rows_valid_on_the_day_are_given() -> None:
    """@doc: knowledge/semantic/design/Data.md#124-분류표"""
    taxonomy = ThemeTaxonomy(
        themes=[BIG, CHIP, GRID],
        links=[link("A", "chip", end=MIDDLE), link("A", "grid", start=MIDDLE)],
    )
    assert taxonomy.themes_on(date(2026, 12, 17)) == {}
    assert taxonomy.links_on(START, KRX)["A"].theme_id == "chip"
    # 끝난 날부터는 새 줄이 유효하다.
    assert taxonomy.links_on(MIDDLE, KRX)["A"].theme_id == "grid"
    assert taxonomy.links_on(MIDDLE, ThemeSource.US_FUND) == {}


def test_new_etfs_are_found() -> None:
    """@doc: knowledge/semantic/design/Data.md#124-분류표"""
    excluded = ThemeExclusion(
        source=KRX, source_id="B", source_name="B", reason="채권", valid_from=START
    )
    taxonomy = ThemeTaxonomy(themes=[BIG, CHIP], links=[link("A", "chip")], exclusions=[excluded])
    assert taxonomy.undecided(["A", "B", "C"], START, KRX) == ("C",)
    with pytest.raises(ValueError, match="given twice"):
        ThemeTaxonomy(themes=[BIG, CHIP], links=[link("B", "chip")], exclusions=[excluded])


@pytest.mark.parametrize(
    ("build", "message"),
    [
        (lambda: ThemeTaxonomy(themes=[BIG], links=[link("A", "none")]), "does not exist"),
        (lambda: ThemeTaxonomy(themes=[BIG], links=[link("A", "big")]), "small theme"),
        (
            lambda: ThemeTaxonomy(themes=[BIG, CHIP, theme("deep", "chip")], links=[]),
            "big theme",
        ),
        (
            lambda: ThemeTaxonomy(
                themes=[BIG, CHIP, GRID], links=[link("A", "chip"), link("A", "grid", END)]
            ),
            "given twice",
        ),
        (
            lambda: ThemeTaxonomy(
                themes=[BIG, theme("chip", "big", end=MIDDLE)], links=[link("A", "chip")]
            ),
            "does not exist",
        ),
        (lambda: link("A", "chip", MIDDLE, MIDDLE), "must be after"),
        (lambda: theme("Chip", "big"), "lowercase"),
    ],
)
def test_contradictions_are_rejected(build: Callable[[], object], message: str) -> None:
    """@doc: knowledge/semantic/design/Data.md#124-분류표"""
    with pytest.raises(ValueError, match=message):
        build()


def test_a_renamed_theme_still_covers_its_links() -> None:
    """@doc: knowledge/semantic/design/Data.md#124-분류표"""
    taxonomy = ThemeTaxonomy(
        themes=[BIG, theme("chip", "big", end=MIDDLE), theme("chip", "big", MIDDLE)],
        links=[link("A", "chip")],
    )
    assert taxonomy.themes_on(END)["chip"].valid_from == MIDDLE


def test_broken_files_are_storage_errors(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#124-분류표"""
    with pytest.raises(StorageError):
        load_theme_taxonomy(tmp_path)
    header = "theme_id,parent_id,name_ko,name_en,definition,valid_from,valid_to\n"
    (tmp_path / "themes.csv").write_text(f"{header}big,,큰,Big,뜻,soon,\n", encoding="utf-8")
    with pytest.raises(StorageError, match="themes.csv"):
        load_theme_taxonomy(tmp_path)


def test_the_shipped_taxonomy_is_complete() -> None:
    """@doc: knowledge/semantic/design/Data.md#125-첫-분류표"""
    taxonomy = load_theme_taxonomy()
    themes = taxonomy.themes_on(START)
    small = {name for name, item in themes.items() if item.parent_id is not None}
    links = taxonomy.links_on(START, KRX)
    assert len(themes) - len(small) == 10
    # 이은 ETF가 없는 작은 테마나, 작은 테마가 없는 큰 테마는 쓸모가 없다.
    assert {item.theme_id for item in links.values()} == small
    assert {themes[name].parent_id for name in small} == themes.keys() - small
    assert links["091160"].theme_id == "semi_broad"
    # 한 가지 사업의 업종은 넣는다.
    assert links["139220"].theme_id == "construction"
    assert taxonomy.undecided(["091160", "069500"], START, KRX) == ()
    assert taxonomy.links_on(date(2026, 12, 17), KRX) == {}
