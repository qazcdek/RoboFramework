"""사용자 글 가리기: LLM에 보내기 전에 개인 정보와 금액 모양을 [가림]으로 바꾼다.

@doc: knowledge/semantic/design/EngineFeedback.md#122-가리기
"""

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

# 가린 자리에 넣는 글.
# @doc: knowledge/semantic/design/EngineFeedback.md#122-가리기
MASK = "[가림]"

_KOREAN_NUMBER = "일이삼사오육칠팔구십백천만억조"
# 떨어진 금액 뒤에 올 수 있는 조사. 6자리 수 뒤, 떨어진 `원`, 한글 수에만 쓴다.
# `원래`, `원해`, `원하`, `삼원강재`처럼 뒤에 다른 한글이 붙으면 금액이 아니다. `천만에요`도 남는다.
_PARTICLE = (
    r"(?=$|[^가-힣]|어치|만|짜리|씩|정도|으로|에(?!요)|까지|이하|이상|밖에|부터|보다|의|선|쯤|미만|초과"
    r"|이|은|는|을|를|도|가|대)"
)
_WON = rf"원{_PARTICLE}"
# 숫자에 바로 붙은 단위. `조금`, `만큼`, `만주`만 금액이 아니다.
_UNIT = r"[만억조천]+(?!금|큼|주)"
_DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d\u30fc"
_NUMBER_GROUPS = re.compile(r"(?<![\d.])\d+(?:[ \t]*[-./][ \t]*\d+)+(?![\d])")
_SPACED_GROUPS = re.compile(r"(?<!\d)\d{2,}(?:[ \t]+\d{2,}){2,}(?!\d)")
_CODE = re.compile(r"[0-9]{6}")
_RULES = (
    # 주소
    re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE),
    # 이메일
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    # @로 시작하는 이름
    re.compile(r"(?<![\w@])@\w+"),
    # 키 모양: 영숫자·-·_가 21자 이상 이어짐
    re.compile(r"(?<![\w-])[A-Za-z0-9_-]{21,}(?![\w-])"),
    # 괄호로 싼 지역 번호의 전화번호: (02) 1234-5678
    re.compile(r"\(\s*\d{2,4}\s*\)\s*\d{3,4}\s*[-./ ]?\s*\d{4}"),
)
_MONEY = (
    # 원 표시
    re.compile(r"₩\s*[\d,.]+"),
    # 쉼표로 묶은 수. 뒤에 `주`가 붙으면 수량이라 남긴다.
    re.compile(
        rf"(?<![\d,])\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?(?!\s*주)"
        rf"(?:{_UNIT}원?|원|\s*(?:[만억조천]\s*)?{_WON})?"
    ),
    # 6자리가 아닌 수에 바로 붙은 원·만·억·조·천: 뒤의 조사와 상관없이 금액이다("100만원보다", "3억어치").
    re.compile(
        rf"(?<![\d.])(?!\d{{6}}(?![\d.]))\d+(?:\.\d+)?"
        rf"(?:{_UNIT}(?:\d+(?:\.\d+)?{_UNIT})*원?|원)"
    ),
    # 떨어진 단위나 6자리 수 뒤의 단위. 6자리 수(종목 코드) 뒤의 단위는 `원`이 이어질 때만 금액이다.
    re.compile(
        rf"(?<![\d.])(?!\d{{6}}\s*(?:만|억|조|천)(?!\s*원))\d+(?:\.\d+)?\s*(?:만|억|조|천)"
        rf"(?:\s*{_WON}|{_PARTICLE})"
    ),
    # 숫자 + 떨어진 원, 6자리 수 + 원
    re.compile(rf"(?<![\d.])\d+(?:\.\d+)?\s*{_WON}"),
    # 한글 수로 쓴 금액: "백만원보다", "삼천 원", 두 글자 이상이고 끝이 만·억·조인 것("삼백만은")
    re.compile(rf"[{_KOREAN_NUMBER}]+\s*{_WON}"),
    re.compile(rf"(?<![가-힣])[{_KOREAN_NUMBER}]*[{_KOREAN_NUMBER}][만억조]{_PARTICLE}"),
)
_LONG_NUMBER = re.compile(r"\d{8,}")


@dataclass(frozen=True)
class MaskedText:
    """가린 글. 메시지 함수는 이것만 받는다(원문이 메시지나 LLM으로 가지 않게).

    @doc: knowledge/semantic/design/EngineFeedback.md#122-가리기
    """

    text: str


def clean_text(text: str) -> str:
    """가리기 앞의 정리: NFKC, 보이지 않는 문자(서식·폭 없는 빈칸·방향 바꾸기) 지우기, 여러 줄표를 `-`로.

    @doc: knowledge/semantic/design/EngineFeedback.md#122-가리기
    """
    if not isinstance(text, str):
        raise TypeError(f"text must be str, got {type(text).__name__}")
    text = unicodedata.normalize("NFKC", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) not in ("Cf", "Co", "Cs", "Cn") and ch != "\u00ad")
    return text.translate({ord(dash): "-" for dash in _DASHES})


def mask_text(text: str, keep: Iterable[str] = ()) -> str:
    """정해진 모양을 [가림]으로 바꾼다. keep(그날 목록의 종목 이름과 6자리 종목 코드)은 그대로 둔다.

    주소·이메일·`@이름`·키를 먼저 가린 뒤 종목 이름을 지킨다(이름이 든 이메일도 가린다).
    이름은 대소문자와 빈칸을 무시하고 맞춘다. 종목 코드와 그 묶음, 그 뒤의 `만`, `원래`·`원해`·`원하`,
    `조금`, `5주`·`1,000주`, `절반`, `30%`는 남는다.
    모든 개인 정보를 가릴 수는 없다. 흔한 모양을 줄이는 것이다.

    @doc: knowledge/semantic/design/EngineFeedback.md#122-가리기
    """
    cleaned = clean_text(text)
    words = [clean_text(w).strip() for w in keep if isinstance(w, str) and w.strip()]
    codes = frozenset(w for w in words if _CODE.fullmatch(w))
    names = sorted({w for w in words if w not in codes}, key=lambda n: len(_squeeze(n)), reverse=True)[:6000]
    for rule in _RULES:
        cleaned = rule.sub(MASK, cleaned)
    # 종목 이름을 사용자 영역 문자 하나로 바꿔 두었다가 끝에 되돌린다(정리에서 그 문자들은 지웠다).
    found: list[str] = []

    def hold(match: re.Match[str]) -> str:
        found.append(match.group())
        return chr(0xE000 + len(found) - 1)

    for name in names:
        if len(found) >= 6000:
            break
        pattern = r"\s*".join(re.escape(ch) for ch in _squeeze(name))
        if pattern:
            cleaned = re.sub(pattern, hold, cleaned, flags=re.IGNORECASE)
    cleaned = _NUMBER_GROUPS.sub(lambda m: _groups(m, codes), cleaned)
    cleaned = _SPACED_GROUPS.sub(lambda m: _spaced(m, codes), cleaned)
    for rule in _MONEY:
        cleaned = rule.sub(MASK, cleaned)
    cleaned = _LONG_NUMBER.sub(MASK, cleaned)
    return re.sub("[\ue000-\uf8ff]", lambda m: found[ord(m.group()) - 0xE000], cleaned)


def mask_texts(texts: Sequence[str], keep: Iterable[str] = ()) -> tuple[MaskedText, ...]:
    """받은 글마다 가린 MaskedText.

    @doc: knowledge/semantic/design/EngineFeedback.md#122-가리기
    """
    names = tuple(keep)
    return tuple(MaskedText(mask_text(text, names)) for text in texts)


def _squeeze(name: str) -> str:
    return "".join(name.split())


def _groups(match: re.Match[str], codes: frozenset[str]) -> str:
    # 줄표·점·빗금으로 이은 숫자 묶음: 그날 종목 코드를 뺀 숫자가 7자리 이상이면 번호(전화·계좌·카드·날짜)로 본다.
    groups = re.findall(r"\d+", match.group())
    digits = sum(len(g) for g in groups if g not in codes)
    return MASK if digits >= 7 else match.group()


def _spaced(match: re.Match[str], codes: frozenset[str]) -> str:
    # 빈칸으로 이은 셋 이상의 묶음. 모두 6자리이고 그날 종목 코드가 하나라도 있으면 남긴다.
    groups = match.group().split()
    keep = all(len(g) == 6 for g in groups) and any(g in codes for g in groups)
    return match.group() if keep else MASK
