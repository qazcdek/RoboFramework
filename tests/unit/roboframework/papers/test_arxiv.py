"""arXiv 받기 roboframework.papers.arxiv를 가짜 HTTP와 가짜 시계로 검증한다. 실제 arXiv는 부르지 않는다.

@doc: knowledge/semantic/design/Connectors.md#114-테스트
"""

import http.client
import io
import itertools
import multiprocessing
import socket
import time
import urllib.parse
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.source import FailureKind
from roboframework.papers import (
    ArxivCategory,
    ArxivClient,
    ArxivError,
    arxiv,
    clean_text,
)
from roboframework.papers.arxiv import MAX_RESPONSE_BYTES, USER_AGENT, read_limited

ATOM = "application/atom+xml; charset=utf-8"


def _entry(
    number: int,
    updated: str = "2026-12-24T10:00:00Z",
    *,
    title: str = "A  title",
    version: int = 2,
) -> str:
    return f"""<entry>
    <id>http://arxiv.org/abs/2612.{number:05d}v{version}</id>
    <updated>{updated}</updated>
    <published>2026-12-20T08:00:00Z</published>
    <title>{title}</title>
    <summary>  Momentum
 and value.  </summary>
    <link href="http://arxiv.org/abs/2612.{number:05d}v{version}" rel="alternate" type="text/html"/>
    <link title="pdf" href="http://arxiv.org/pdf/2612.{number:05d}v{version}" rel="related"/>
  </entry>"""


def _feed(entries: list[str], total: int | None = None) -> bytes:
    count = len(entries) if total is None else total
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/"
      xmlns:arxiv="http://arxiv.org/schemas/atom">
  <title>arXiv Query</title>
  <opensearch:totalResults>{count}</opensearch:totalResults>
  <opensearch:startIndex>0</opensearch:startIndex>
  {"".join(entries)}
</feed>""".encode()


def _ok(
    body: bytes, content_type: str = ATOM, status: int = 200, **headers: str
) -> HttpResponse:
    return HttpResponse(
        status=status, body=body, headers={"content-type": content_type, **headers}
    )


class FakeArxiv:
    """정해 둔 답을 차례로 주고 보낸 요청과 그때의 시계를 남기는 가짜 HTTP.

    @doc: knowledge/semantic/design/Connectors.md#114-테스트
    """

    def __init__(self, clock: "Clock", *responses: HttpResponse) -> None:
        self.clock = clock
        self.responses = list(responses)
        self.requests: list[tuple[HttpRequest, int, float]] = []

    def __call__(self, request: HttpRequest, max_bytes: int) -> HttpResponse:
        self.requests.append((request, max_bytes, self.clock.now))
        return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]

    def queries(self) -> list[dict[str, str]]:
        return [
            dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(r.url).query))
            for r, _, _ in self.requests
        ]


class Clock:
    """sleep이 흘려보내는 가짜 벽시계.

    @doc: knowledge/semantic/design/Connectors.md#114-테스트
    """

    def __init__(self) -> None:
        self.now = 1_800_000_000.0
        self.slept: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _client(tmp_path: Path, fake: FakeArxiv, **options: object) -> ArxivClient:
    return ArxivClient(
        pace_file=tmp_path / "pace",
        http=fake,
        clock=fake.clock.time,
        sleep=fake.clock.sleep,
        **options,  # type: ignore[arg-type]
    )


def test_fetch_sends_only_the_fixed_query_and_parses_papers(tmp_path: Path) -> None:
    """정해진 질의만 HTTPS로 이 호스트에 보내고, 제목·요약·ID·판·날짜를 받는다. User-Agent는 일반적인 이름이다.

    @doc: knowledge/semantic/design/Connectors.md#112-받기
    """
    clock = Clock()
    fake = FakeArxiv(clock, _ok(_feed([_entry(1), _entry(2, "2026-12-23T10:00:00Z")])))
    batch = _client(tmp_path, fake).fetch(ArxivCategory.TRADING)
    ((request, max_bytes, _),) = fake.requests
    assert (
        request.url.startswith("https://export.arxiv.org/api/query?")
        and request.method == "GET"
    )
    assert fake.queries() == [
        {
            "search_query": "cat:q-fin.TR",
            "sortBy": "lastUpdatedDate",
            "sortOrder": "descending",
            "start": "0",
            "max_results": "100",
        }
    ]
    assert (
        request.headers["User-Agent"] == USER_AGENT == "paper-reader/1.0"
        and max_bytes == MAX_RESPONSE_BYTES
    )
    first = batch.papers[0]
    assert (first.arxiv_id, first.version, first.title, first.summary) == (
        "2612.00001",
        2,
        "A  title",
        "Momentum\n and value.",
    )
    assert first.updated == datetime(
        2026, 12, 24, 10, tzinfo=UTC
    ) and first.published == datetime(2026, 12, 20, 8, tzinfo=UTC)
    assert batch.complete and batch.next_start is None and batch.total == 2
    assert batch.newest_updated == first.updated
    with pytest.raises(ValueError):
        _client(tmp_path, fake).fetch("cs.LG")
    with pytest.raises(TypeError):
        _client(tmp_path, fake).fetch(ArxivCategory.TRADING, start="0")  # type: ignore[arg-type]


def test_since_stops_and_resume_continues(tmp_path: Path) -> None:
    """since 이하를 만나면 멈추고, 쪽 수가 모자라면 next_start로 이어 간다.

    @doc: knowledge/semantic/design/Connectors.md#112-받기
    """
    clock = Clock()
    page1 = _ok(
        _feed(
            [_entry(1, "2026-12-24T10:00:00Z"), _entry(2, "2026-12-24T09:00:00Z")],
            total=5,
        )
    )
    page2 = _ok(
        _feed(
            [_entry(3, "2026-12-24T08:00:00Z"), _entry(4, "2026-12-23T00:00:00Z")],
            total=5,
        )
    )
    fake = FakeArxiv(clock, page1, page2)
    since = datetime(2026, 12, 23, 12, tzinfo=UTC)
    partial = _client(tmp_path, fake).fetch(
        ArxivCategory.PORTFOLIO, since=since, page_size=2, max_pages=1
    )
    assert [p.arxiv_id for p in partial.papers] == ["2612.00001", "2612.00002"]
    assert not partial.complete and partial.next_start == 2
    assert partial.next_since is None
    rest = _client(tmp_path, fake).fetch(
        ArxivCategory.PORTFOLIO, resume=partial, page_size=2
    )
    assert [p.arxiv_id for p in rest.papers] == ["2612.00003"] and rest.complete
    assert fake.queries()[1]["start"] == "2" and rest.since == since
    # 이어 받은 묶음의 newest_updated는 앞 묶음까지 합친 가장 늦은 값이고, 다음 since는 14일 앞이다.
    newest = datetime(2026, 12, 24, 10, tzinfo=UTC)
    assert rest.newest_updated == newest
    assert rest.next_since == newest - timedelta(days=14)
    with pytest.raises(ValueError):
        _client(tmp_path, fake).fetch(ArxivCategory.PORTFOLIO, resume=rest)
    with pytest.raises(ValueError):
        _client(tmp_path, fake).fetch(ArxivCategory.TRADING, resume=partial)
    with pytest.raises(ValueError):
        _client(tmp_path, fake).fetch(
            ArxivCategory.PORTFOLIO, resume=partial, since=since
        )
    with pytest.raises(ValueError):
        _client(tmp_path, fake).fetch(
            ArxivCategory.PORTFOLIO, since=datetime(2026, 12, 23)
        )


def test_empty_result_is_complete(tmp_path: Path) -> None:
    """빈 결과는 실패가 아니라 빈 papers와 complete다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    clock = Clock()
    batch = _client(tmp_path, FakeArxiv(clock, _ok(_feed([])))).fetch(
        ArxivCategory.STATISTICAL
    )
    assert batch.papers == () and batch.complete and batch.newest_updated is None


@pytest.mark.parametrize(
    "response",
    [
        _ok(b"", status=301, location="https://evil.example/api"),
        _ok(b"", status=302, location="https://export.arxiv.org/api/query"),
        _ok(b"", status=307),
    ],
)
def test_redirects_are_never_followed(tmp_path: Path, response: HttpResponse) -> None:
    """넘겨주기는 어디로 가든 따르지 않고 실패한다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    clock = Clock()
    fake = FakeArxiv(clock, response)
    with pytest.raises(ArxivError) as raised:
        _client(tmp_path, fake).fetch(ArxivCategory.TRADING)
    assert raised.value.kind is FailureKind.UNKNOWN and len(fake.requests) == 1
    assert "redirect" in str(raised.value) and raised.value.status == response.status


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (_ok(_feed([_entry(1)]) + b" " * MAX_RESPONSE_BYTES), FailureKind.MALFORMED),
        (_ok(_feed([_entry(1)]), content_type="text/html"), FailureKind.MALFORMED),
        (
            _ok(
                _feed([_entry(1)]),
                content_type="application/atom+xml; charset=iso-8859-1",
            ),
            FailureKind.MALFORMED,
        ),
        (
            _ok(_feed([_entry(1)]), content_type="application/xml"),
            FailureKind.MALFORMED,
        ),
        (
            _ok(_feed([_entry(1)]).replace(b"Momentum", b"Mom\xffentum")),
            FailureKind.MALFORMED,
        ),
        (
            _ok(b'<?xml version="1.0"?><!DOCTYPE feed [<!ENTITY x "y">]><feed/>'),
            FailureKind.MALFORMED,
        ),
        (
            _ok(
                b'<?xml version="1.0"?><!doctype feed SYSTEM "http://evil.example/x.dtd"><feed/>'
            ),
            FailureKind.MALFORMED,
        ),
        (_ok(b"<feed"), FailureKind.MALFORMED),
        (
            _ok(b'<feed xmlns="http://www.w3.org/2005/Atom"></feed>'),
            FailureKind.MALFORMED,
        ),
        (
            _ok(_feed([_entry(1).replace("2026-12-24T10:00:00Z", "yesterday")])),
            FailureKind.MALFORMED,
        ),
        (
            _ok(
                _feed(
                    [
                        _entry(1).replace(
                            "http://arxiv.org/abs/", "https://evil.example/abs/"
                        )
                    ]
                )
            ),
            FailureKind.MALFORMED,
        ),
        (_ok(b"", status=403), FailureKind.AUTH),
        (_ok(b"", status=400), FailureKind.UNKNOWN),
        (_ok(b"", status=500), FailureKind.TRANSIENT),
    ],
)
def test_bad_answers_are_refused(
    tmp_path: Path, response: HttpResponse, kind: FailureKind
) -> None:
    """크기, Content-Type, 깨진 UTF-8, DOCTYPE·ENTITY, 모양이 틀린 답, 오류 상태는 읽지 않고 실패한다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    with pytest.raises(ArxivError) as raised:
        _client(tmp_path, FakeArxiv(Clock(), response)).fetch(ArxivCategory.TRADING)
    assert raised.value.kind is kind


@pytest.mark.parametrize(
    ("body", "words"),
    [
        (_feed([_entry(1)]) + b" " * MAX_RESPONSE_BYTES, "larger"),
        (
            _feed([_entry(1)]).replace(
                b"<feed", b'<!DOCTYPE feed [<!ENTITY x "y">]><feed', 1
            ),
            "DOCTYPE",
        ),
        (
            _feed([_entry(1)]).replace(
                b"<title>A", b'<title><!ENTITY x SYSTEM "file:///etc/passwd">A', 1
            ),
            "DOCTYPE",
        ),
    ],
)
def test_size_and_dtd_are_refused_before_parsing(
    tmp_path: Path, body: bytes, words: str
) -> None:
    """크기를 넘거나 DOCTYPE·ENTITY가 있으면 XML을 풀기 전에 끊는다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    with pytest.raises(ArxivError) as raised:
        _client(tmp_path, FakeArxiv(Clock(), _ok(body))).fetch(ArxivCategory.TRADING)
    assert raised.value.kind is FailureKind.MALFORMED and words in str(raised.value)


def test_arxiv_error_feed_is_reported_briefly(tmp_path: Path) -> None:
    """arXiv의 오류 답은 UNKNOWN이고 글에는 오류 글의 앞 200자만 넣는다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    error_entry = f"<entry><id>http://arxiv.org/api/errors#incorrect_id</id><summary>{'bad ' * 100}</summary></entry>"
    with pytest.raises(ArxivError) as raised:
        _client(tmp_path, FakeArxiv(Clock(), _ok(_feed([error_entry], total=1)))).fetch(
            ArxivCategory.TRADING
        )
    assert (
        raised.value.kind is FailureKind.UNKNOWN
        and len(str(raised.value)) <= len("arXiv query error: ") + 200
    )


def test_requests_are_spaced_three_seconds_and_retried_on_503_and_429(
    tmp_path: Path,
) -> None:
    """요청은 3초 넘게 띄우고, 503과 429에서는 기다렸다 정해진 횟수만 다시 한다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    clock = Clock()
    fake = FakeArxiv(
        clock,
        _ok(b"", status=503, **{"retry-after": "10"}),
        _ok(b"", status=429),
        _ok(_feed([_entry(1)])),
    )
    client = _client(tmp_path, fake)
    batch = client.fetch(ArxivCategory.TRADING)
    assert len(batch.papers) == 1 and client.requests_sent == 3
    times = [at for _, _, at in fake.requests]
    assert all(later - earlier >= 3 for earlier, later in itertools.pairwise(times))
    assert clock.slept == [10.0, 6.0]
    # 정해진 횟수를 넘으면 실패한다.
    always = FakeArxiv(clock, _ok(b"", status=503))
    with pytest.raises(ArxivError) as raised:
        _client(tmp_path, always, max_retries=2).fetch(ArxivCategory.TRADING)
    assert raised.value.kind is FailureKind.TRANSIENT and len(always.requests) == 3
    # 다른 객체도 같은 간격 파일로 앞 요청과 3초를 띄운다.
    other = FakeArxiv(clock, _ok(_feed([])))
    _client(tmp_path, other).fetch(ArxivCategory.TRADING)
    assert other.requests[0][2] - always.requests[-1][2] >= 3


def test_one_run_sends_at_most_fifty_requests(tmp_path: Path) -> None:
    """한 실행(한 객체)은 다시 하기를 합쳐 50번까지만 보낸다.

    @doc: knowledge/semantic/design/Connectors.md#112-받기
    """
    clock = Clock()
    fake = FakeArxiv(clock, _ok(_feed([_entry(n) for n in range(2)], total=10_000)))
    client = _client(tmp_path, fake)
    for _ in range(2):
        client.fetch(ArxivCategory.TRADING, page_size=2, max_pages=20)
    with pytest.raises(ArxivError) as raised:
        client.fetch(ArxivCategory.TRADING, page_size=2, max_pages=20)
    assert raised.value.kind is FailureKind.DAILY_LIMIT and len(fake.requests) == 50
    with pytest.raises(ValueError):
        ArxivClient(pace_file=tmp_path / "p", max_requests=51)


def test_clean_text_normalizes_removes_controls_and_cuts() -> None:
    """NFC로 맞추고 줄바꿈·탭을 뺀 범주 C를 지워 센 뒤 자른다.

    @doc: knowledge/semantic/design/Connectors.md#112-받기
    """
    text = "e\u0301\u200bta\x00\tb\nc\u202e\ue000"
    cleaned, removed = clean_text(text, 300)
    assert cleaned == "\u00e9ta\tb\nc" and removed == 4
    assert clean_text("x" * 400, 300) == ("x" * 300, 0)


def test_long_title_and_summary_are_cut(tmp_path: Path) -> None:
    """제목은 300자, 요약은 5,000자에서 자르고 지운 수를 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#112-받기
    """
    entry = _entry(1, title="T" * 400 + "\u200b").replace("Momentum", "M" * 6000)
    batch = _client(tmp_path, FakeArxiv(Clock(), _ok(_feed([entry])))).fetch(
        ArxivCategory.TRADING
    )
    (paper,) = batch.papers
    assert len(paper.title) == 300 and len(paper.summary) == 5000
    assert paper.removed_characters == 1 and batch.removed_characters == 1


def test_read_limited_stops_at_the_limit() -> None:
    """조각 읽기는 한도를 넘는 순간 그만 읽고 MALFORMED를 낸다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    assert read_limited(io.BytesIO(b"a" * 100), 100, chunk=7) == b"a" * 100
    stream = io.BytesIO(b"a" * 1000)
    with pytest.raises(ArxivError) as raised:
        read_limited(stream, 100, chunk=7)
    assert raised.value.kind is FailureKind.MALFORMED and stream.tell() <= 101


def test_http_failures_are_transient(tmp_path: Path) -> None:
    """HTTP 함수가 예외를 내면 종류만 담은 TRANSIENT다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """

    def broken(request: HttpRequest, max_bytes: int) -> HttpResponse:
        raise ConnectionResetError("secret detail")

    clock = Clock()
    client = ArxivClient(
        pace_file=tmp_path / "pace", http=broken, clock=clock.time, sleep=clock.sleep
    )
    with pytest.raises(ArxivError) as raised:
        client.fetch(ArxivCategory.TRADING)
    assert client.requests_sent == 3
    assert raised.value.kind is FailureKind.TRANSIENT and "secret" not in str(
        raised.value
    )


def _process_fetch(pace: str, log: str) -> None:
    def record(request: HttpRequest, max_bytes: int) -> HttpResponse:
        import time

        with open(log, "a") as handle:
            handle.write(f"start {time.time()}\n")
        time.sleep(0.05)
        with open(log, "a") as handle:
            handle.write(f"end {time.time()}\n")
        return _ok(_feed([]))

    client = ArxivClient(pace_file=pace, http=record)
    for _ in range(2):
        client.fetch(ArxivCategory.TRADING)


def test_processes_share_the_interval_and_one_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """여러 프로세스가 같은 간격 파일을 쓰면 요청이 겹치지 않고 간격을 지킨다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    monkeypatch.setattr(arxiv, "REQUEST_INTERVAL_SECONDS", 0.2)
    pace, log = tmp_path / "pace", tmp_path / "log"
    context = multiprocessing.get_context("fork")
    processes = [
        context.Process(target=_process_fetch, args=(str(pace), str(log)))
        for _ in range(3)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(30)
    events = [line.split() for line in log.read_text().splitlines()]
    assert len(events) == 12
    # 시작과 끝이 번갈아 나오면 연결은 한 번에 하나다.
    assert [kind for kind, _ in events] == ["start", "end"] * 6
    starts = [float(at) for kind, at in events if kind == "start"]
    assert all(
        later - earlier >= 0.2 - 0.01 for earlier, later in itertools.pairwise(starts)
    )


class _FakeConnection:
    """http.client 연결을 흉내 낸다. sock은 socketpair의 한쪽이라 타이머가 끊으면 막혀 있던 읽기가 풀린다.

    @doc: knowledge/semantic/design/Connectors.md#114-테스트
    """

    def __init__(
        self,
        chunks: list[bytes],
        *,
        slow_head: bool = False,
        slow_body: bool = False,
        connect_seconds: float = 0.0,
        length: int | None = None,
    ) -> None:
        self.connect_seconds = connect_seconds
        self.length = length
        self.connected = False
        self.sock, self._peer = socket.socketpair()
        # 타이머가 끊지 못하면 멈추지 않고 실패하게 한다.
        self.sock.settimeout(5)
        self.chunks = list(chunks)
        self.slow_head = slow_head
        self.slow_body = slow_body
        self.sent: list[tuple[str, str, dict[str, str]]] = []
        self.closed = False

    def connect(self) -> None:
        # 이름 찾기와 연결은 타이머가 끊지 못한다(소켓이 아직 없다).
        time.sleep(self.connect_seconds)
        self.connected = True

    def request(self, method: str, target: str, headers: dict[str, str]) -> None:
        assert self.connected
        self.sent.append((method, target, headers))

    def getresponse(self) -> "_FakeConnection":
        if self.slow_head and not self.sock.recv(1):
            raise http.client.RemoteDisconnected("closed")
        return self

    status = 200

    def getheaders(self) -> list[tuple[str, str]]:
        extra = [] if self.length is None else [("Content-Length", str(self.length))]
        return [("Content-Type", ATOM), *extra]

    def read1(self, size: int) -> bytes:
        if self.chunks:
            return self.chunks.pop(0)
        return self.sock.recv(size) if self.slow_body else b""

    def close(self) -> None:
        self.closed = True
        self.sock.close()
        self._peer.close()


def test_default_http_sends_only_to_the_query_url_and_reads_with_the_limit() -> None:
    """기본 HTTP 함수는 arXiv 질의 주소에만 HTTPS로 보내고, 소켓 기다림 30초로 열고, 한도까지만 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    opened: list[tuple[str, float]] = []
    made: list[_FakeConnection] = []

    def connect(host: str, timeout: float) -> _FakeConnection:
        opened.append((host, timeout))
        made.append(_FakeConnection([b"a" * 30, b"b" * 20]))
        return made[-1]

    url = f"{arxiv.ARXIV_QUERY_URL}?search_query=cat%3Aq-fin.TR&start=0"
    request = HttpRequest(method="GET", url=url, headers={"User-Agent": USER_AGENT})
    response = arxiv.https_limited_http(request, 50, connect=connect)  # type: ignore[arg-type]
    assert (
        response.body == b"a" * 30 + b"b" * 20
        and response.headers["content-type"] == ATOM
    )
    assert opened == [("export.arxiv.org", 30.0)]
    assert made[0].sent == [
        (
            "GET",
            "/api/query?search_query=cat%3Aq-fin.TR&start=0",
            {"User-Agent": USER_AGENT},
        )
    ]
    assert made[0].closed
    with pytest.raises(ArxivError) as raised:
        arxiv.https_limited_http(request, 49, connect=connect)  # type: ignore[arg-type]
    assert raised.value.kind is FailureKind.MALFORMED
    for other in (
        "http://export.arxiv.org/api/query?x=1",
        "https://evil.example/api/query?x=1",
        "https://export.arxiv.org/other?x=1",
    ):
        with pytest.raises(ArxivError) as raised:
            arxiv.https_limited_http(
                HttpRequest(method="GET", url=other), 50, connect=connect
            )  # type: ignore[arg-type]
        assert raised.value.kind is FailureKind.UNKNOWN
    assert len(opened) == 2


@pytest.mark.parametrize(
    "connection",
    [
        lambda: _FakeConnection([], slow_head=True),
        lambda: _FakeConnection([b"<feed"], slow_body=True),
    ],
)
def test_default_http_cuts_the_socket_at_the_deadline(connection: object) -> None:
    """머리가 늦거나 본문이 멈춰도 전체 한도에 타이머가 소켓을 끊고 TRANSIENT다. 끊긴 본문을 답으로 주지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    made = connection()  # type: ignore[operator]
    started = time.monotonic()
    with pytest.raises(ArxivError) as raised:
        arxiv.https_limited_http(
            HttpRequest(method="GET", url=f"{arxiv.ARXIV_QUERY_URL}?x=1"),
            1000,
            deadline_seconds=0.2,
            connect=lambda host, timeout: made,  # type: ignore[arg-type,return-value]
        )
    assert raised.value.kind is FailureKind.TRANSIENT and "too long" in str(
        raised.value
    )
    assert time.monotonic() - started < 5 and made.closed


def test_timeouts_connection_failures_and_server_errors_are_retried_twice(
    tmp_path: Path,
) -> None:
    """시간 초과와 연결 실패, 500·502·504는 간격과 요청 수 안에서 2번까지 다시 한다. MALFORMED는 다시 하지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    clock = Clock()
    outcomes: list[object] = [
        ArxivError("slow", kind=FailureKind.TRANSIENT),
        ConnectionResetError("reset"),
        _ok(_feed([_entry(1)])),
    ]
    times: list[float] = []

    def flaky(request: HttpRequest, max_bytes: int) -> HttpResponse:
        times.append(clock.now)
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome  # type: ignore[return-value]

    client = ArxivClient(
        pace_file=tmp_path / "pace", http=flaky, clock=clock.time, sleep=clock.sleep
    )
    assert len(client.fetch(ArxivCategory.TRADING).papers) == 1
    assert client.requests_sent == 3
    assert all(later - earlier >= 3 for earlier, later in itertools.pairwise(times))
    for status in (500, 502, 504):
        fake = FakeArxiv(
            Clock(), _ok(b"", status=status), _ok(b"", status=status), _ok(_feed([]))
        )
        assert _client(tmp_path, fake).fetch(ArxivCategory.TRADING).complete
        assert len(fake.requests) == 3
    always = FakeArxiv(Clock(), _ok(b"", status=502))
    with pytest.raises(ArxivError) as raised:
        _client(tmp_path, always).fetch(ArxivCategory.TRADING)
    assert raised.value.kind is FailureKind.TRANSIENT and raised.value.status == 502
    assert len(always.requests) == 3
    malformed = FakeArxiv(Clock(), _ok(_feed([]), content_type="text/html"))
    with pytest.raises(ArxivError):
        _client(tmp_path, malformed).fetch(ArxivCategory.TRADING)
    assert len(malformed.requests) == 1
    for status in (400, 404):
        once = FakeArxiv(Clock(), _ok(b"", status=status))
        with pytest.raises(ArxivError):
            _client(tmp_path, once).fetch(ArxivCategory.TRADING)
        assert len(once.requests) == 1


def test_next_since_is_cut_at_now(tmp_path: Path) -> None:
    """고친 날이 앞날로 적혀 와도 다음 since는 지금에서 14일 앞이다.

    @doc: knowledge/semantic/design/Connectors.md#112-받기
    """
    clock = Clock()
    now = datetime.fromtimestamp(clock.now, UTC)
    fake = FakeArxiv(clock, _ok(_feed([_entry(1, "2100-01-01T00:00:00Z")])))
    batch = _client(tmp_path, fake).fetch(ArxivCategory.TRADING)
    assert batch.next_since == now - timedelta(days=14)


def test_resume_with_total_zero_is_not_complete(tmp_path: Path) -> None:
    """이어 받는데 전체가 0으로 오면 끝으로 보지 않고 같은 자리부터 다시 받게 한다.

    @doc: knowledge/semantic/design/Connectors.md#112-받기
    """
    clock = Clock()
    fake = FakeArxiv(
        clock, _ok(_feed([_entry(1), _entry(2)], total=10)), _ok(_feed([], total=0))
    )
    first = _client(tmp_path, fake).fetch(
        ArxivCategory.TRADING, page_size=2, max_pages=1
    )
    assert first.next_start == 2
    again = _client(tmp_path, fake).fetch(
        ArxivCategory.TRADING, resume=first, page_size=2
    )
    assert not again.complete and again.next_start == 2 and again.next_since is None


def test_next_since_without_new_papers_keeps_since(tmp_path: Path) -> None:
    """새 논문이 없으면 다음 since는 준 since 그대로다(뒤로 밀리지 않는다).

    @doc: knowledge/semantic/design/Connectors.md#112-받기
    """
    since = datetime(2026, 12, 24, 12, tzinfo=UTC)
    fake = FakeArxiv(Clock(), _ok(_feed([_entry(1, "2026-12-24T10:00:00Z")], total=9)))
    batch = _client(tmp_path, fake).fetch(ArxivCategory.TRADING, since=since)
    assert batch.papers == () and batch.complete and batch.next_since == since
    first = _client(tmp_path, FakeArxiv(Clock(), _ok(_feed([])))).fetch(
        ArxivCategory.TRADING
    )
    assert first.next_since is None and first.complete


def test_empty_page_before_the_total_is_not_complete(tmp_path: Path) -> None:
    """더 있다는데 빈 쪽이 오면 끝으로 보지 않고 그 자리부터 이어 받게 한다.

    @doc: knowledge/semantic/design/Connectors.md#112-받기
    """
    clock = Clock()
    fake = FakeArxiv(
        clock,
        _ok(_feed([_entry(1), _entry(2)], total=10)),
        _ok(_feed([], total=10)),
    )
    batch = _client(tmp_path, fake).fetch(
        ArxivCategory.TRADING, page_size=2, max_pages=5
    )
    assert not batch.complete and batch.next_start == 2 and batch.next_since is None
    assert len(fake.requests) == 2


@pytest.mark.parametrize(
    ("written", "expected"), [("9999999999.5", 3.0), ("x" * 40, 3.0)]
)
def test_pace_wait_is_capped_at_one_interval(
    tmp_path: Path, written: str, expected: float
) -> None:
    """간격 파일의 시각이 앞날이거나 깨졌어도 간격 하나보다 오래 기다리지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    (tmp_path / "pace").write_text(written)
    clock = Clock()
    _client(tmp_path, FakeArxiv(clock, _ok(_feed([])))).fetch(ArxivCategory.TRADING)
    assert clock.slept == [expected]


def test_pace_file_symlink_is_refused(tmp_path: Path) -> None:
    """간격 파일이 심볼릭 링크면 따라가지 않고 STORAGE다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    target = tmp_path / "elsewhere"
    target.write_text("")
    (tmp_path / "pace").symlink_to(target)
    with pytest.raises(ArxivError) as raised:
        _client(tmp_path, FakeArxiv(Clock(), _ok(_feed([])))).fetch(
            ArxivCategory.TRADING
        )
    assert raised.value.kind is FailureKind.STORAGE


def test_long_retry_after_is_not_waited(tmp_path: Path) -> None:
    """Retry-After가 60초를 넘으면 기다리지 않고 다시 하지도 않는다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    for header in ("61", "99999999999999999999"):
        clock = Clock()
        fake = FakeArxiv(clock, _ok(b"", status=429, **{"retry-after": header}))
        with pytest.raises(ArxivError) as raised:
            _client(tmp_path, fake).fetch(ArxivCategory.TRADING)
        assert raised.value.kind is FailureKind.RATE_LIMIT and len(fake.requests) == 1
        assert all(wait <= 3 for wait in clock.slept)


@pytest.mark.parametrize(
    "body",
    [
        _feed([_entry(1)], total=0).replace(b">0<", b">" + b"9" * 5000 + b"<", 1),
        _feed([_entry(1)]).replace(b"v2</id>", b"v" + b"9" * 5000 + b"</id>", 1),
        _feed([_entry(1, "0001-01-01T00:00:00+01:00")]),
        _feed([_entry(1, "9999-12-31T23:00:00Z")]),
        _feed([_entry(1, "1980-01-01T00:00:00Z")]),
    ],
)
def test_long_numbers_and_out_of_range_dates_are_malformed(
    tmp_path: Path, body: bytes
) -> None:
    """긴 숫자와 범위 밖의 날짜는 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    with pytest.raises(ArxivError) as raised:
        _client(tmp_path, FakeArxiv(Clock(), _ok(body))).fetch(ArxivCategory.TRADING)
    assert raised.value.kind is FailureKind.MALFORMED


class _Drip:
    """read1 한 번에 한 바이트씩 주고 read는 쓰지 못하게 하는 가짜 스트림.

    @doc: knowledge/semantic/design/Connectors.md#114-테스트
    """

    def __init__(self) -> None:
        self.calls = 0

    def read1(self, size: int) -> bytes:
        self.calls += 1
        return b"a"

    def read(self, size: int) -> bytes:
        raise AssertionError("read must not be used")


def test_read_limited_uses_read1_and_stops_at_the_deadline() -> None:
    """조각은 read1로 읽고, 시간 한도가 지나면 다음 조각을 읽지 않고 TRANSIENT다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    ticks = iter(range(100))
    stream = _Drip()
    with pytest.raises(ArxivError) as raised:
        read_limited(
            stream,  # type: ignore[arg-type]
            1000,
            deadline=5,
            monotonic=lambda: float(next(ticks)),
        )
    assert raised.value.kind is FailureKind.TRANSIENT and stream.calls == 5


def _send_with(made: _FakeConnection, deadline_seconds: float = 60.0) -> HttpResponse:
    return arxiv.https_limited_http(
        HttpRequest(method="GET", url=f"{arxiv.ARXIV_QUERY_URL}?x=1"),
        1000,
        deadline_seconds=deadline_seconds,
        connect=lambda host, timeout: made,  # type: ignore[arg-type,return-value]
    )


def test_slow_connect_is_checked_against_the_deadline_before_sending() -> None:
    """연결을 먼저 하고, 그사이 한도가 지났으면 보내지 않고 TRANSIENT다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    made = _FakeConnection([b"x"], connect_seconds=0.3)
    with pytest.raises(ArxivError) as raised:
        _send_with(made, deadline_seconds=0.1)
    assert raised.value.kind is FailureKind.TRANSIENT and "too long" in str(
        raised.value
    )
    assert made.sent == [] and made.closed


def test_body_shorter_than_content_length_is_transient_and_retried(
    tmp_path: Path,
) -> None:
    """Content-Length보다 짧게 끝난 본문은 TRANSIENT이고 ArxivClient가 다시 한다. 길이가 맞으면 받는다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    assert _send_with(_FakeConnection([b"abc"], length=3)).body == b"abc"
    with pytest.raises(ArxivError) as raised:
        _send_with(_FakeConnection([b"abc"], length=10))
    assert raised.value.kind is FailureKind.TRANSIENT and "Content-Length" in str(
        raised.value
    )
    body = _feed([_entry(1)])
    made = [
        _FakeConnection([body[:20]], length=len(body)),
        _FakeConnection([body], length=len(body)),
    ]
    clock = Clock()

    def http(request: HttpRequest, max_bytes: int) -> HttpResponse:
        return arxiv.https_limited_http(
            request,
            max_bytes,
            connect=lambda host, timeout: made.pop(0),  # type: ignore[arg-type,return-value]
        )

    client = ArxivClient(
        pace_file=tmp_path / "pace", http=http, clock=clock.time, sleep=clock.sleep
    )
    assert len(client.fetch(ArxivCategory.TRADING).papers) == 1
    assert client.requests_sent == 2


def test_default_connection_ignores_proxy_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """기본 연결은 프록시 환경 변수를 따르지 않고 export.arxiv.org에 바로 붙는다.

    @doc: knowledge/semantic/design/Connectors.md#113-요청의-규칙
    """
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "HTTP_PROXY"):
        monkeypatch.setenv(name, "http://proxy.invalid:3128")
    connection = arxiv._https_connection("export.arxiv.org", 30.0)
    assert isinstance(connection, http.client.HTTPSConnection)
    assert (connection.host, connection.port, connection.timeout) == (
        "export.arxiv.org",
        443,
        30.0,
    )
    assert connection._tunnel_host is None  # type: ignore[attr-defined]
