"""arXiv의 q-fin 새 논문의 메타데이터(제목, 요약, ID, 판, 날짜)를 받는다. 본문은 받지 않는다.

질의는 코드가 정한 것뿐이고, 여러 프로세스를 합쳐 3초에 한 번, 연결 하나로 부른다.

@doc: knowledge/semantic/design/Connectors.md#11-논문-받기arxiv
"""

import contextlib
import enum
import fcntl
import http.client
import os
import re
import socket
import ssl
import threading
import time
import unicodedata
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import BinaryIO
from xml.etree import ElementTree

from roboframework.marketdata.http import (
    HttpRequest,
    HttpResponse,
    http_failure_kind,
)
from roboframework.marketdata.source import FailureKind

# 주소는 고정이다. HTTPS만, 이 호스트만.
# @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
ARXIV_QUERY_URL = "https://export.arxiv.org/api/query"
# 답을 읽는 최대 바이트(2 MiB).
# @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
# 여러 프로세스를 합친 요청 사이의 최소 초(arXiv API Terms of Use).
# @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
REQUEST_INTERVAL_SECONDS = 3.0
# 일반적인 이름만 보낸다(이메일, 사용자 이름, 저장소 이름을 넣지 않는다).
# @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
USER_AGENT = "paper-reader/1.0"
# 다음 since를 가장 늦은 고친 날보다 이만큼 앞으로 둔다(늦게 나타난 논문이 빠지지 않게).
# @doc: knowledge/semantic/design/Connectors.md#112-받기
SINCE_OVERLAP = timedelta(days=14)
# 답 하나(연결부터 다 읽기까지)의 시간 한도. 잠금을 쥔 채 이보다 오래 멈추지 않는다.
# @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
RESPONSE_DEADLINE_SECONDS = 60.0

_TITLE_LIMIT = 300
_SUMMARY_LIMIT = 5000
_ERROR_TEXT_LIMIT = 200
_MAX_REQUESTS = 50
_MAX_RETRY_WAIT = 60
# 시간 초과, 연결 실패, 500·502·504를 다시 하는 횟수(모두 합쳐).
_MAX_FAILURE_RETRIES = 2
_RETRY_ON_SERVER_ERROR = frozenset({500, 502, 504})
# 소켓의 한 번 기다림. 전체 한도는 타이머가 지킨다.
_SOCKET_TIMEOUT_SECONDS = 30.0
_EARLIEST = datetime(1991, 1, 1, tzinfo=UTC)
_LATEST = datetime(2200, 1, 1, tzinfo=UTC)
_DIGITS = re.compile(r"[0-9]{1,9}")
_PACE_VALUE = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,9})?")
_ATOM = "{http://www.w3.org/2005/Atom}"
_OPENSEARCH = "{http://a9.com/-/spec/opensearch/1.1/}"
_ERROR_ID = "http://arxiv.org/api/errors"
_ABS_ID = re.compile(
    r"https?://arxiv\.org/abs/(?P<id>[A-Za-z0-9.\-/]{1,64}?)(?:v(?P<version>[0-9]{1,4}))?"
)
_FORBIDDEN_MARKUP = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)


class ArxivCategory(enum.StrEnum):
    """받는 분류. 이 셋뿐이다.

    @doc: knowledge/semantic/design/Connectors.md#112-받기
    """

    TRADING = "q-fin.TR"
    PORTFOLIO = "q-fin.PM"
    STATISTICAL = "q-fin.ST"


class ArxivError(Exception):
    """arXiv 받기의 실패. kind는 실패의 종류, status는 HTTP 상태(없으면 None)다.

    @doc: knowledge/semantic/design/Connectors.md#112-받기
    """

    def __init__(
        self, message: str, *, kind: FailureKind, status: int | None = None
    ) -> None:
        super().__init__(message)
        self._kind = kind
        self._status = status

    @property
    def kind(self) -> FailureKind:
        """실패의 종류."""
        return self._kind

    @property
    def status(self) -> int | None:
        """HTTP 상태. 없으면 None."""
        return self._status


@dataclass(frozen=True, slots=True, kw_only=True)
class Paper:
    """논문 하나의 메타데이터. 날짜는 UTC다.

    @doc: knowledge/semantic/design/Connectors.md#112-받기
    """

    arxiv_id: str
    version: int
    title: str
    summary: str
    published: datetime
    updated: datetime
    removed_characters: int


@dataclass(frozen=True, slots=True, kw_only=True)
class PaperBatch:
    """한 번의 fetch가 받은 것과 이어 가기에 쓸 값.

    @doc: knowledge/semantic/design/Connectors.md#112-받기
    """

    category: ArxivCategory
    since: datetime | None
    papers: tuple[Paper, ...]
    total: int
    complete: bool
    next_start: int | None
    newest_updated: datetime | None
    next_since: datetime | None
    removed_characters: int


def clean_text(text: str, limit: int) -> tuple[str, int]:
    """NFC로 맞추고 줄바꿈·탭을 뺀 유니코드 범주 C를 지운 뒤 앞뒤 공백을 떼고 limit자에서 자른다.

    지운 글자 수를 함께 돌려준다(자른 것은 세지 않는다).

    @doc: knowledge/semantic/design/Connectors.md#112-받기
    """
    normalized = unicodedata.normalize("NFC", text)
    kept = [
        ch
        for ch in normalized
        if ch in "\n\t" or not unicodedata.category(ch).startswith("C")
    ]
    removed = len(normalized) - len(kept)
    return "".join(kept).strip()[:limit], removed


def read_limited(
    stream: BinaryIO,
    limit: int,
    *,
    deadline: float | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    chunk: int = 65536,
) -> bytes:
    """스트림을 read1 조각으로 읽으며 세고, limit 바이트를 넘으면 MALFORMED를 낸다.

    deadline(monotonic 시각)이 지나면 다음 조각을 읽지 않고 TRANSIENT를 낸다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    reader = getattr(stream, "read1", None) or stream.read
    parts: list[bytes] = []
    size = 0
    while True:
        if deadline is not None and monotonic() >= deadline:
            raise ArxivError("arXiv answer took too long", kind=FailureKind.TRANSIENT)
        piece = reader(min(chunk, limit + 1 - size))
        if not piece:
            return b"".join(parts)
        size += len(piece)
        if size > limit:
            raise ArxivError(
                f"response is larger than {limit} bytes", kind=FailureKind.MALFORMED
            )
        parts.append(piece)


def https_limited_http(
    request: HttpRequest,
    max_bytes: int,
    *,
    deadline_seconds: float = RESPONSE_DEADLINE_SECONDS,
    connect: Callable[[str, float], http.client.HTTPConnection] | None = None,
) -> HttpResponse:
    """HTTPS로 GET을 보내 답을 max_bytes까지만 읽는다. 넘겨주기를 따르지 않는다.

    소켓의 한 번 기다림은 30초이고, deadline_seconds가 되면 타이머가 소켓을 끊어 연결부터 다 읽기까지를 끝낸다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    parts = urllib.parse.urlsplit(request.url)
    expected = urllib.parse.urlsplit(ARXIV_QUERY_URL)
    if (parts.scheme, parts.netloc, parts.path) != (
        expected.scheme,
        expected.netloc,
        expected.path,
    ):
        raise ArxivError(
            "refusing a URL other than the arXiv query", kind=FailureKind.UNKNOWN
        )
    opener = connect or _https_connection
    connection = opener(parts.netloc, _SOCKET_TIMEOUT_SECONDS)
    expired = threading.Event()

    def cut() -> None:
        expired.set()
        sock = getattr(connection, "sock", None)
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

    deadline = time.monotonic() + deadline_seconds
    timer = threading.Timer(deadline_seconds, cut)
    timer.daemon = True
    timer.start()
    try:
        # 이름 찾기와 연결은 타이머가 끊을 소켓이 아직 없으므로 먼저 하고, 그 뒤에 한도를 본다.
        connection.connect()
        if expired.is_set() or time.monotonic() >= deadline:
            expired.set()
            raise ArxivError(
                "arXiv connection took too long", kind=FailureKind.TRANSIENT
            )
        connection.request(
            request.method, f"{parts.path}?{parts.query}", headers=dict(request.headers)
        )
        response = connection.getresponse()
        headers = {name.lower(): value for name, value in response.getheaders()}
        body = read_limited(response, max_bytes, deadline=deadline)  # type: ignore[arg-type]
        if expired.is_set():
            # 끊긴 뒤에 끝난 것처럼 보이는 본문은 잘린 것일 수 있다.
            raise ArxivError("arXiv answer took too long", kind=FailureKind.TRANSIENT)
        declared = headers.get("content-length", "").strip()
        if declared.isascii() and declared.isdigit() and len(body) < int(declared[:12]):
            # 연결이 일찍 닫혀 Content-Length보다 짧게 끝났다. 잘린 답이므로 다시 하게 한다.
            raise ArxivError(
                "arXiv answer is shorter than its Content-Length",
                kind=FailureKind.TRANSIENT,
            )
        return HttpResponse(status=response.status, body=body, headers=headers)
    except (OSError, ValueError, http.client.HTTPException) as error:
        reason = (
            "took too long" if expired.is_set() else f"failed: {type(error).__name__}"
        )
        raise ArxivError(
            f"arXiv request {reason}", kind=FailureKind.TRANSIENT
        ) from None
    finally:
        timer.cancel()
        connection.close()


def _https_connection(host: str, timeout: float) -> http.client.HTTPConnection:
    return http.client.HTTPSConnection(
        host, timeout=timeout, context=ssl.create_default_context()
    )


class ArxivClient:
    """arXiv q-fin 새 논문의 메타데이터를 받는다. 한 객체가 한 실행이다.

    @doc: knowledge/semantic/design/Connectors.md#112-받기
    """

    def __init__(
        self,
        *,
        pace_file: str | os.PathLike[str],
        http: Callable[[HttpRequest, int], HttpResponse] | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        max_requests: int = _MAX_REQUESTS,
        max_retries: int = 3,
    ) -> None:
        if not isinstance(pace_file, (str, os.PathLike)):
            raise TypeError("pace_file must be a path")
        for name, value, low, high in (
            ("max_requests", max_requests, 1, _MAX_REQUESTS),
            ("max_retries", max_retries, 0, 5),
        ):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be int")
            if not low <= value <= high:
                raise ValueError(f"{name} must be {low}-{high}")
        self._pace_file = Path(pace_file)
        self._http = http or https_limited_http
        self._clock = clock or time.time
        self._sleep = sleep or time.sleep
        self._max_requests = max_requests
        self._max_retries = max_retries
        self._sent = 0

    def __repr__(self) -> str:
        return f"ArxivClient(sent={self._sent})"

    @property
    def requests_sent(self) -> int:
        """이 객체가 보낸 요청의 수(다시 하기 포함)."""
        return self._sent

    def fetch(
        self,
        category: ArxivCategory | str,
        *,
        since: datetime | None = None,
        resume: PaperBatch | None = None,
        page_size: int = 100,
        max_pages: int = 5,
    ) -> PaperBatch:
        """고친 날이 새것부터 받는다. since 이하의 논문을 만나면 멈춘다.

        resume에 다 받지 못한 앞 묶음을 주면 그 since와 next_start로 이어 받는다.

        @doc: knowledge/semantic/design/Connectors.md#112-받기
        """
        chosen = ArxivCategory(category)
        for name, value, low, high in (
            ("page_size", page_size, 1, 500),
            ("max_pages", max_pages, 1, 20),
        ):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be int")
            if not low <= value <= high:
                raise ValueError(f"{name} must be {low}-{high}")
        carried: datetime | None = None
        if resume is not None:
            if not isinstance(resume, PaperBatch):
                raise TypeError("resume must be a PaperBatch")
            if resume.next_start is None or resume.complete:
                raise ValueError("resume batch is already complete")
            if resume.category is not chosen:
                raise ValueError("resume batch is for another category")
            if since is not None:
                raise ValueError("give since or resume, not both")
            since, start, carried = (
                resume.since,
                resume.next_start,
                resume.newest_updated,
            )
        else:
            start = 0
        if since is not None and (
            not isinstance(since, datetime) or since.utcoffset() is None
        ):
            raise ValueError("since must be an aware datetime")
        papers: list[Paper] = []
        total = 0
        position = start
        complete = False
        for _ in range(max_pages):
            page, total = self._page(chosen, position, page_size)
            stop = False
            for paper in page:
                if since is not None and paper.updated <= since:
                    stop = True
                    break
                papers.append(paper)
            position += len(page)
            if not stop and resume is not None and total == 0:
                # 이어 받는데 전체가 0이라고 왔다. 앞 묶음이 본 것과 맞지 않으므로 끝으로 보지 않는다.
                break
            if stop or position >= total:
                complete = True
                break
            if not page:
                # 더 있다는데 빈 쪽이 왔다. 끝으로 보지 않고 같은 자리부터 다시 받게 한다.
                break
        newest = max(
            (paper.updated for paper in papers),
            default=None,
        )
        if carried is not None and (newest is None or carried > newest):
            newest = carried
        next_since: datetime | None = None
        if complete:
            # 앞날로 적힌 고친 날이 기준을 앞으로 끌지 않게 지금 시각으로 자른다.
            now = datetime.fromtimestamp(self._clock(), UTC)
            next_since = since if newest is None else min(newest, now) - SINCE_OVERLAP
        return PaperBatch(
            category=chosen,
            since=since,
            papers=tuple(papers),
            total=total,
            complete=complete,
            next_start=None if complete else position,
            newest_updated=newest,
            next_since=next_since,
            removed_characters=sum(paper.removed_characters for paper in papers),
        )

    def _page(
        self, category: ArxivCategory, start: int, size: int
    ) -> tuple[list[Paper], int]:
        query = urllib.parse.urlencode(
            {
                "search_query": f"cat:{category.value}",
                "sortBy": "lastUpdatedDate",
                "sortOrder": "descending",
                "start": start,
                "max_results": size,
            }
        )
        request = HttpRequest(
            method="GET",
            url=f"{ARXIV_QUERY_URL}?{query}",
            headers={"User-Agent": USER_AGENT, "Accept": "application/atom+xml"},
        )
        retries = 0
        failures = 0
        while True:
            try:
                response = self._send(request)
            except ArxivError as error:
                # 시간 초과와 연결 실패는 같은 간격과 요청 수 안에서 2번까지 다시 한다.
                if (
                    error.kind is FailureKind.TRANSIENT
                    and failures < _MAX_FAILURE_RETRIES
                ):
                    failures += 1
                    continue
                raise
            if (
                response.status in _RETRY_ON_SERVER_ERROR
                and failures < _MAX_FAILURE_RETRIES
            ):
                failures += 1
                continue
            if response.status in (429, 503) and retries < self._max_retries:
                retries += 1
                wait = _retry_wait(response, retries)
                if wait is not None:
                    # 잠금 밖에서 기다린다.
                    self._sleep(wait)
                    continue
            return _parse(response)

    def _send(self, request: HttpRequest) -> HttpResponse:
        if self._sent >= self._max_requests:
            raise ArxivError(
                f"this run already sent {self._max_requests} arXiv requests",
                kind=FailureKind.DAILY_LIMIT,
            )
        try:
            self._pace_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor = os.open(
                self._pace_file, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
            )
        except OSError as error:
            raise ArxivError(
                f"cannot open the arXiv pace file: {type(error).__name__}",
                kind=FailureKind.STORAGE,
            ) from None
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
                last = _read_last(descriptor)
            except OSError as error:
                raise ArxivError(
                    f"cannot lock the arXiv pace file: {type(error).__name__}",
                    kind=FailureKind.STORAGE,
                ) from None
            # 기록이 깨졌으면 간격 하나를 다 기다린다. 앞날이 적혀 있어도 간격보다 오래 기다리지 않는다.
            wait = (
                REQUEST_INTERVAL_SECONDS
                if last is None
                else last + REQUEST_INTERVAL_SECONDS - self._clock()
            )
            if wait > 0:
                self._sleep(min(wait, REQUEST_INTERVAL_SECONDS))
            try:
                os.ftruncate(descriptor, 0)
                os.pwrite(descriptor, repr(self._clock()).encode(), 0)
            except OSError as error:
                raise ArxivError(
                    f"cannot write the arXiv pace file: {type(error).__name__}",
                    kind=FailureKind.STORAGE,
                ) from None
            self._sent += 1
            # 잠금을 쥔 채 보내고 답을 다 읽는다(연결 하나).
            try:
                response = self._http(request, MAX_RESPONSE_BYTES)
            except ArxivError:
                raise
            except (OSError, ValueError, http.client.HTTPException) as error:
                # 닿았는지 모른다. 글에는 종류만 넣는다.
                raise ArxivError(
                    f"arXiv request failed: {type(error).__name__}",
                    kind=FailureKind.TRANSIENT,
                ) from None
        finally:
            os.close(descriptor)
        if not isinstance(response, HttpResponse):
            raise ArxivError(
                "http returned something other than HttpResponse",
                kind=FailureKind.MALFORMED,
            )
        if len(response.body) > MAX_RESPONSE_BYTES:
            raise ArxivError(
                f"response is larger than {MAX_RESPONSE_BYTES} bytes",
                kind=FailureKind.MALFORMED,
            )
        return response


def _read_last(descriptor: int) -> float | None:
    # 비었거나 깨졌으면 None(부르는 쪽이 간격 하나를 다 기다린다).
    raw = os.pread(descriptor, 64, 0).strip()
    if not raw:
        return 0.0
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        return None
    return float(text) if _PACE_VALUE.fullmatch(text) else None


def _retry_wait(response: HttpResponse, attempt: int) -> float | None:
    """다시 하기 전에 기다릴 초. Retry-After가 60초를 넘으면 None(다시 하지 않는다)."""
    header = response.headers.get("retry-after", "").strip()
    if header.isascii() and header.isdigit():
        seconds = int(header[:9]) if len(header) <= 9 else _MAX_RETRY_WAIT + 1
        if seconds > _MAX_RETRY_WAIT:
            return None
        if seconds >= 1:
            return float(seconds)
    return float(min(REQUEST_INTERVAL_SECONDS * 2 ** (attempt - 1), _MAX_RETRY_WAIT))


def _parse(response: HttpResponse) -> tuple[list[Paper], int]:
    status = response.status
    if 300 <= status < 400:
        # 넘겨주기는 어디로 가든 따르지 않는다.
        raise ArxivError(
            f"arXiv answered a redirect (HTTP {status})",
            kind=FailureKind.UNKNOWN,
            status=status,
        )
    if status != 200:
        raise ArxivError(
            f"arXiv answered HTTP {status}",
            kind=http_failure_kind(status),
            status=status,
        )
    content_type = response.headers.get("content-type", "")
    media, _, parameters = content_type.partition(";")
    if media.strip().lower() != "application/atom+xml":
        raise ArxivError(
            "arXiv answer is not application/atom+xml",
            kind=FailureKind.MALFORMED,
            status=status,
        )
    for parameter in parameters.split(";"):
        name, _, value = parameter.partition("=")
        if name.strip().lower() == "charset" and value.strip().strip(
            '"'
        ).lower() not in ("utf-8", "utf8"):
            raise ArxivError(
                "arXiv answer is not UTF-8", kind=FailureKind.MALFORMED, status=status
            )
    body = response.body
    if _FORBIDDEN_MARKUP.search(body):
        raise ArxivError(
            "arXiv answer has a DOCTYPE or ENTITY; not reading it",
            kind=FailureKind.MALFORMED,
        )
    try:
        text = body.decode("utf-8", errors="strict")
        root = ElementTree.fromstring(text)
    except (UnicodeDecodeError, ElementTree.ParseError):
        raise ArxivError(
            "arXiv answer is not well-formed UTF-8 XML", kind=FailureKind.MALFORMED
        ) from None
    if root.tag != f"{_ATOM}feed":
        raise ArxivError("arXiv answer is not an Atom feed", kind=FailureKind.MALFORMED)
    entries = root.findall(f"{_ATOM}entry")
    for entry in entries:
        entry_id = (entry.findtext(f"{_ATOM}id") or "").strip()
        if entry_id.startswith(_ERROR_ID):
            message, _ = clean_text(
                entry.findtext(f"{_ATOM}summary") or "", _ERROR_TEXT_LIMIT
            )
            raise ArxivError(f"arXiv query error: {message}", kind=FailureKind.UNKNOWN)
    total_text = (root.findtext(f"{_OPENSEARCH}totalResults") or "").strip()
    if not _DIGITS.fullmatch(total_text):
        raise ArxivError("arXiv answer has no totalResults", kind=FailureKind.MALFORMED)
    return [_paper(entry) for entry in entries], int(total_text)


def _paper(entry: ElementTree.Element) -> Paper:
    match = _ABS_ID.fullmatch((entry.findtext(f"{_ATOM}id") or "").strip())
    if match is None:
        raise ArxivError("arXiv entry has no usable id", kind=FailureKind.MALFORMED)
    version_text = match.group("version")
    if version_text is None:
        # id에 판이 없으면 판이 붙은 링크에서 찾는다.
        for link in entry.findall(f"{_ATOM}link"):
            found = _ABS_ID.fullmatch(link.get("href", ""))
            if (
                found
                and found.group("id") == match.group("id")
                and found.group("version")
            ):
                version_text = found.group("version")
                break
    if version_text is None:
        raise ArxivError("arXiv entry has no version", kind=FailureKind.MALFORMED)
    title, removed_title = clean_text(
        entry.findtext(f"{_ATOM}title") or "", _TITLE_LIMIT
    )
    summary, removed_summary = clean_text(
        entry.findtext(f"{_ATOM}summary") or "", _SUMMARY_LIMIT
    )
    return Paper(
        arxiv_id=match.group("id"),
        version=int(version_text),
        title=title,
        summary=summary,
        published=_time(entry, "published"),
        updated=_time(entry, "updated"),
        removed_characters=removed_title + removed_summary,
    )


def _time(entry: ElementTree.Element, name: str) -> datetime:
    text = (entry.findtext(f"{_ATOM}{name}") or "").strip()
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        raise ArxivError(
            f"arXiv entry has a bad {name}", kind=FailureKind.MALFORMED
        ) from None
    if value.utcoffset() is None:
        raise ArxivError(
            f"arXiv entry {name} has no time zone", kind=FailureKind.MALFORMED
        )
    try:
        moment = value.astimezone(UTC)
    except OverflowError:
        moment = _EARLIEST - timedelta(days=1)
    if not _EARLIEST <= moment < _LATEST:
        raise ArxivError(
            f"arXiv entry {name} is out of range", kind=FailureKind.MALFORMED
        )
    return moment
