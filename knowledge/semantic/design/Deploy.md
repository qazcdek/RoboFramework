# 컨테이너 배치 설계

이 문서는 엔진의 학습, 추론, 수집을 서로 다른 컨테이너로 띄우는 Docker Compose 구성과, 각 컨테이너가 돌리는 서비스 실행기 `roboframework.services`의 상세 설계다. 이미지 빌드, Compose 서비스, 서비스 실행기의 동작, 시세를 날마다 받는 [수집 서비스](#8-수집-서비스), 테스트를 정한다. 엔진 패키지 전체의 구조는 [엔진 설계](Engine.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 범위

- 학습 서비스와 추론 서비스를 각자의 컨테이너로 띄운다. 두 컨테이너는 같은 이미지를 쓰고 실행 인자만 다르다.
- 컨테이너의 프로세스가 죽으면 Docker의 재시작 정책이 컨테이너를 다시 띄운다. 엔진은 화면과 따로 계속 돌아야 하기 때문이다.
- 수집 서비스는 테마·업종 파일, 일봉, 1분봉을 날마다 받는다([8절](#8-수집-서비스)). 컨테이너로도, Docker 없이도 같은 명령으로 돈다.
- 지금 학습과 추론 서비스는 실제 학습·추론을 하지 않는다. 살아 있음을 로그와 heartbeat 파일로 알리며 멈추라는 신호를 기다리기만 한다.
- 만들지 않는 것: 컨테이너 사이의 통신과 작업 대기열(아직 정하지 않았다), GPU, 다른 구성 요소(API, 주문 등)의 컨테이너.

## 2. 파일 구성

| 파일 | 내용 |
| --- | --- |
| [deploy/Dockerfile](../../../deploy/Dockerfile) | 엔진 이미지. 3절 |
| [deploy/compose.yaml](../../../deploy/compose.yaml) | 학습·추론 서비스의 Compose 구성. 4절 |
| [deploy/compose.collection.yaml](../../../deploy/compose.collection.yaml) | 수집 서비스의 Compose 구성. 4.1절 |
| [.dockerignore](../../../.dockerignore) | 빌드 컨텍스트에 넣을 파일 목록. 3절 |
| [roboframework.services](../../../src/roboframework/services/__init__.py) | 서비스 실행기 패키지. 5절 |

빌드 컨텍스트는 저장소 루트다. 그래서 `.dockerignore`는 저장소 루트에 둔다.

## 3. 이미지

이미지는 다단계 빌드로 만든다. 빌드 단계에서 uv로 가상 환경을 만들고, 실행 단계에는 그 가상 환경만 복사한다. 실행 이미지에 uv와 소스 트리가 남지 않게 하기 위해서다.

- 기반 이미지는 `python:3.12-slim`이다. `.python-version`의 개발 버전 `3.12`와 같다.
- uv는 Astral이 Docker Hub에 내는 `astral/uv` 이미지에서 실행 파일 `/uv`만 복사한다. 버전은 `0.11.32`로 고정한다. `pyproject.toml`의 빌드 백엔드가 `uv_build>=0.11.0,<0.12`이고, uv는 버전이 맞는 `uv_build`를 내장 백엔드로 직접 빌드하므로 빌드 백엔드를 따로 내려받지 않는다.
- 빌드 단계는 `pyproject.toml`, `uv.lock`, `.python-version`을 먼저 복사해 `uv sync --locked --no-dev --no-install-project`로 의존성만 설치하고, 그다음 `src/`를 복사해 `uv sync --locked --no-dev --no-editable`로 엔진 패키지를 설치한다. 의존성 층을 소스 층과 나눠 소스만 바뀌면 의존성 층을 다시 만들지 않게 하기 위해서다.
  - `--locked`: `uv.lock`이 `pyproject.toml`과 맞지 않으면 빌드가 실패한다. 이미지는 잠금 파일대로만 설치한다.
  - `--no-dev`: 개발 의존성(pytest)을 넣지 않는다.
  - `--no-editable`: 엔진 패키지를 가상 환경 안에 복사해 설치한다. 실행 단계에 소스 트리가 없기 때문이다.
  - 가상 환경 위치는 `UV_PROJECT_ENVIRONMENT=/opt/venv`, Python은 기반 이미지의 것을 쓴다(`UV_PYTHON_DOWNLOADS=never`).
- 실행 단계는 같은 기반 이미지에 `/opt/venv`만 복사하고 `PATH` 앞에 `/opt/venv/bin`을 둔다. `PYTHONUNBUFFERED=1`로 로그가 바로 나가게 한다.
- 실행 사용자는 root가 아닌 시스템 사용자 `roboframework`(UID·GID `10001`)다. 홈 디렉터리와 로그인 셸이 없다.
- `ENTRYPOINT`는 `python -m roboframework.services`이고 기본 `CMD`는 없다. 어느 서비스를 돌릴지는 Compose가 인자로 준다(6절).
- `.dockerignore`는 모든 파일을 빼고 `pyproject.toml`, `uv.lock`, `.python-version`, `src/roboframework/`만 넣는다(`__pycache__`는 뺀다). 키 파일, `.venv/`, 데스크톱 앱 소스가 컨텍스트에 들어가지 않게 하기 위해서다.

## 4. Compose 구성

Compose 프로젝트 이름은 `roboframework`이고, 서비스는 `training`(학습)과 `inference`(추론) 둘이다. 두 서비스는 아래 설정을 함께 쓰고(YAML 앵커), `command`만 다르다.

| 설정 | 값 | 이유 |
| --- | --- | --- |
| `build` | 컨텍스트 `..`(저장소 루트), `dockerfile: deploy/Dockerfile` | 3절 |
| `image` | `roboframework-engine:local` | 두 서비스가 같은 이미지를 쓴다. |
| `command` | `run training`, `run inference` | 6절 |
| `restart` | `unless-stopped` | 프로세스가 죽으면(종료 코드와 상관없이) Docker가 다시 띄운다. Docker 데몬이 다시 켜져도 다시 띄운다. 사용자가 `docker compose stop`으로 멈춘 것만 다시 띄우지 않는다. |
| `init` | `true` | Docker의 init 프로세스가 PID 1이 되어 신호를 서비스에 넘기고 좀비 프로세스를 거둔다. 서비스 프로세스가 죽으면 init도 끝나 컨테이너가 끝나고 재시작 정책이 적용된다. |
| `user` | `10001:10001` | root가 아닌 사용자로 돌린다(3절의 사용자와 같다). |
| `read_only` | `true` | 루트 파일 시스템을 읽기 전용으로 둔다. 쓰기는 `tmpfs`의 `/tmp`에만 한다. |
| `tmpfs` | `/tmp` | heartbeat 파일을 쓰는 곳 |
| `cap_drop` | `ALL` | 서비스는 리눅스 권한(capability)이 필요 없다. |
| `security_opt` | `no-new-privileges:true` | 실행 중에 권한이 늘지 않게 한다. |
| `environment` | `ROBOFRAMEWORK_HEARTBEAT_INTERVAL: ${ROBOFRAMEWORK_HEARTBEAT_INTERVAL:-10}` | 5.1절. Compose를 실행하는 셸에서 바꿀 수 있다(통합 테스트가 짧게 줄인다). |
| `healthcheck` | `python -m roboframework.services healthcheck`, `interval: 30s`, `timeout: 5s`, `retries: 3`, `start_period: 30s`, `start_interval: 1s` | heartbeat가 오래되면 컨테이너를 `unhealthy`로 표시한다(5.3절). 처음 30초는 1초마다 확인해 빨리 `healthy`가 된다. |
| `stop_grace_period` | `10s` | 멈춤 신호 뒤 이 시간 안에 끝나지 않으면 강제로 끝낸다. |
| `logging` | `json-file`, `max-size: 10m`, `max-file: 3` | 엔진이 오래 돌아도 로그가 디스크를 채우지 않게 한다. |

- 이 파일의 두 서비스에는 증권사·LLM 키를 넣지 않는다. `env_file`, `secrets`, 키를 담은 볼륨을 두지 않고 `environment`에는 heartbeat 간격만 둔다. 학습과 추론은 키가 필요 없기 때문이다.
- GPU 장치를 요청하지 않는다(`deploy.resources.reservations.devices`가 없다).
- 포트를 열지 않고 볼륨을 붙이지 않는다. 서비스 사이의 통신과 데이터 위치는 아직 정하지 않았다. 네트워크는 Compose가 만드는 기본 네트워크 하나다.
- `unhealthy`가 되어도 Docker Compose는 컨테이너를 다시 띄우지 않는다. 다시 띄우는 것은 프로세스가 끝날 때뿐이다. 학습과 추론은 heartbeat를 쓰지 못하면 예외로 끝나므로(5.2절) 그때 재시작 정책이 적용된다. 수집은 끝나지 않고 `unhealthy`로 남는다.

실행 명령은 저장소 루트에서 다음과 같다.

```sh
docker compose -f deploy/compose.yaml up --build --detach --wait   # 이미지를 만들고 두 서비스를 띄운다
docker compose -f deploy/compose.yaml ps                           # 상태와 health를 본다
docker compose -f deploy/compose.yaml logs -f                      # heartbeat 로그를 본다
docker compose -f deploy/compose.yaml down                         # 컨테이너와 네트워크를 지운다
```

### 4.1 수집 서비스

수집 서비스 `collection`은 파일을 따로 둔다. 키와 데이터 폴더가 필요한 것은 이 서비스뿐이라, 학습과 추론만 띄울 때 그 값을 요구하지 않고 키가 다른 컨테이너에 들어가지 않게 하기 위해서다. `compose.yaml`의 `training`을 `extends`로 이어받고 아래만 다르다.

| 설정 | 값 | 이유 |
| --- | --- | --- |
| `command` | `run collection` | 6절 |
| `user` | `${ROBOFRAMEWORK_COLLECTION_USER:-10001:10001}` | Linux에서는 컨테이너 사용자가 데이터 폴더에 쓸 수 있어야 한다. 폴더 주인의 `<UID>:<GID>`를 준다. Docker Desktop(Mac)은 그대로 두면 된다. |
| `volumes` | `${ROBOFRAMEWORK_DATA_DIR}`을 `/data`에 `bind`로 붙임. 폴더가 없으면 만들지 않고 실패 | 받은 시세는 컨테이너가 사라져도 남아야 한다. |
| `environment` | heartbeat 간격, `ROBOFRAMEWORK_DATA_DIR=/data`, [8.1절](#81-설정)의 나머지 변수 | 데이터 폴더와 한국투자증권 키가 없으면 Compose가 띄우기 전에 오류를 낸다. |
| `stop_grace_period` | `60s` | 보낸 요청의 답(길어야 30초)을 기다리고 쓰던 파일을 끝낸다. |

```sh
docker compose --env-file .env -f deploy/compose.collection.yaml up --build --detach --wait
docker compose --env-file .env -f deploy/compose.collection.yaml exec collection python -m roboframework.services status
docker compose --env-file .env -f deploy/compose.collection.yaml down
```

- 프로젝트 이름은 `roboframework-collection`이다. 학습·추론과 따로 띄우고 내린다.
- 이 구성은 Docker가 없는 컴퓨터에서 만들어 실제로 띄워 보지 못했다. 통합 테스트([7.2절](#72-컨테이너-통합-테스트))도 이 서비스는 띄우지 않고 구성만 검사한다. 띄우면 실제 서버를 부르기 때문이다.

## 5. 서비스 실행기

서비스 실행기는 [roboframework.services.runner](../../../src/roboframework/services/runner.py) 모듈이다. 컨테이너 안에서 서비스 하나를 돌리고, 살아 있음을 알리고, 멈춤 신호를 받으면 끝낸다.

### 5.1 서비스 종류와 설정

- [ServiceRole](../../../src/roboframework/services/runner.py#ServiceRole)은 서비스 종류다. 문자열 열거형(`StrEnum`)이고 값은 `TRAINING = "training"`, `INFERENCE = "inference"`, `COLLECTION = "collection"` 셋이다. 값이 Compose의 `command` 인자와 같다.
- [ServiceSettings](../../../src/roboframework/services/runner.py#ServiceSettings)는 서비스 설정을 담는 변경할 수 없는 데이터 클래스다.
  - `heartbeat_interval: float`: heartbeat 간격(초). 0보다 큰 유한한 수여야 한다.
  - `heartbeat_file: Path`: heartbeat 파일 경로
  - `heartbeat_max_age` 속성: `heartbeat_interval`의 3배(초). healthcheck가 heartbeat를 살아 있다고 보는 가장 긴 나이다. 한두 번 늦어도 `unhealthy`가 되지 않게 3배로 둔다.
  - 만들 때 값을 검사한다. 간격이 0 이하이거나 유한하지 않으면 `ValueError`를 낸다.
- [ServiceSettings.from_env](../../../src/roboframework/services/runner.py#ServiceSettings.from_env)`(environ: Mapping[str, str]) -> ServiceSettings`는 환경 변수에서 설정을 읽는다.

| 환경 변수 | 기본값 | 뜻 |
| --- | --- | --- |
| `ROBOFRAMEWORK_HEARTBEAT_INTERVAL` | `10` | `heartbeat_interval` |
| `ROBOFRAMEWORK_HEARTBEAT_FILE` | `/tmp/roboframework/heartbeat` | `heartbeat_file` |

  - 변수가 없으면 기본값을 쓴다. 간격이 수로 읽히지 않거나 위 검사를 통과하지 못하면, 또는 파일 경로가 빈 문자열이면 변수 이름을 담은 `ValueError`를 낸다. 잘못된 설정을 기본값으로 덮으면 설정 실수를 감추기 때문이다.

### 5.2 서비스 실행

[run_service](../../../src/roboframework/services/runner.py#run_service)`(role: ServiceRole, settings: ServiceSettings, stop: threading.Event, *, clock: Callable[[], datetime] = ..., work: Callable[[], None] | None = None) -> int`는 서비스 하나를 돌린다. `work`는 서비스가 할 일이고, `stop`이 설정되면 스스로 끝나야 한다. 학습과 추론은 아직 할 일이 없어 주지 않는다. `clock`은 시간대가 있는 현재 시각(UTC)을 돌려주는 함수이고, 기본값은 `datetime.now(UTC)`다.

1. 로거 `roboframework.services`에 INFO로 `"<role> service started: idle, pid=<pid>"`를 남긴다. `work`가 있으면 `idle` 대신 `working`이고, 새 스레드에서 `work`를 시작한다.
2. 곧바로 heartbeat를 한 번 쓰고 INFO로 `"<role> service alive"`를 남긴다. `work`가 있으면 이 줄은 DEBUG다. 10초마다 나오는 줄이 할 일의 로그를 덮기 때문이다.
3. `stop`이 설정될 때까지 `heartbeat_interval`초마다 2를 되풀이한다. 기다리는 동안 `stop`이 설정되면 곧바로 깨어난다.
4. `stop`이 설정되면 INFO로 `"<role> service stopping"`을 남기고 `0`을 돌려준다. `work`가 있으면 끝날 때까지 heartbeat를 계속 쓰며 기다린 뒤에 돌려준다.

- `stop`이 처음부터 설정되어 있어도 1, 2는 한 번 한다. 그래서 시작한 서비스는 언제나 heartbeat를 한 번 남긴다.
- `work`를 다른 스레드에서 돌리는 것은 몇 시간 걸리는 수집 중에도 heartbeat가 끊기지 않게 하기 위해서다.
- `work`가 예외를 내거나 `stop` 없이 끝나면 ERROR로 남기고 `1`을 돌려준다. 컨테이너면 Docker가 다시 띄운다. 예외의 글에는 키가 있을 수 있어 종류와 난 곳(파일과 줄)만 남긴다.
- heartbeat를 쓰지 못하면(`OSError`) `work`가 있는지에 따라 다르다.
  - `work`가 없으면 예외를 그대로 낸다. 프로세스가 끝나 Docker가 컨테이너를 다시 띄우게 하기 위해서다.
  - `work`가 있으면 ERROR로 남기고 계속한다. Docker 없이 켠 수집 서비스는 끝나면 아무도 다시 켜지 않는데, heartbeat를 못 쓴다고 수집까지 못 하는 것은 아니기 때문이다. 오래된 heartbeat는 healthcheck가 알아낸다. 로그는 실패가 이어지는 동안 한 번만 남기고, 다시 쓰게 되면 INFO로 알린다.

### 5.3 heartbeat

- [write_heartbeat](../../../src/roboframework/services/runner.py#write_heartbeat)`(path: Path, now: datetime) -> None`은 `now`를 ISO 8601 문자열로 파일에 쓴다. 상위 폴더가 없으면 만든다. 같은 폴더의 임시 파일에 쓴 뒤 `os.replace`로 바꿔, healthcheck가 반쯤 쓴 파일을 읽지 않게 한다. `now`에 시간대가 없으면 `ValueError`를 낸다.
- [is_heartbeat_fresh](../../../src/roboframework/services/runner.py#is_heartbeat_fresh)`(path: Path, max_age: float, now: datetime) -> bool`은 파일의 시각이 `now`보다 늦지 않고 `now`에서 `max_age`초 안이면 `True`다. 파일이 없거나 읽을 수 없거나, 내용이 ISO 8601 시각이 아니거나, 시각에 시간대가 없거나, 너무 오래되었거나, `now`보다 늦으면 `False`다. healthcheck는 확실히 살아 있을 때만 통과해야 하기 때문이다. `now`에 시간대가 없으면 파일과 비교할 수 없으므로 `ValueError`를 낸다.
- 시각은 모두 시간대가 있는 값으로 다룬다. 파일의 수정 시각 대신 내용의 시각을 쓰는 것은 시계를 주입해 테스트할 수 있게 하기 위해서다.

## 6. 명령줄

명령줄 진입점은 [main](../../../src/roboframework/services/cli.py#main)`(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None, stop: threading.Event | None = None) -> int`이다. `python -m roboframework.services`는 [roboframework.services.__main__](../../../src/roboframework/services/__main__.py)이 `main()`의 결과를 종료 코드로 끝낸다. `argv`가 `None`이면 `sys.argv[1:]`을, `environ`이 `None`이면 `os.environ`을 쓴다.

| 명령 | 동작 | 종료 코드 |
| --- | --- | --- |
| `run <training\|inference\|collection>` | 로그를 표준 출력에 INFO로 내보내도록 설정하고(`<시각> <수준> <로거> <메시지>`), 환경 변수에서 설정을 읽어 [run_service](../../../src/roboframework/services/runner.py#run_service)를 돌린다. `stop`이 `None`이면 새 이벤트를 만들고 [install_stop_handlers](../../../src/roboframework/services/cli.py#install_stop_handlers)로 신호 처리기를 단다. | `run_service`의 결과(`0`, 할 일이 죽었으면 `1`). 설정이 잘못되면 오류를 로그에 남기고 `2`. 수집에서 같은 데이터 폴더를 다른 서비스가 쓰고 있으면 `3` |
| `healthcheck` | 환경 변수에서 설정을 읽어 [is_heartbeat_fresh](../../../src/roboframework/services/runner.py#is_heartbeat_fresh)로 heartbeat 파일을 `heartbeat_max_age`로 확인한다. | 살아 있으면 `0`, 아니면 `1`. 설정이 잘못되면 `2` |
| `status` | 수집의 상태를 표준 출력에 적는다([8.6절](#86-상태-보기)). 키가 필요 없고 공급원을 부르지 않으며, 서비스가 도는 중에도 된다. | `0`. 설정이 잘못되면 `2` |

- 수집에 쓰는 모듈은 `run collection`과 `status`에서만 가져온다. 다른 서비스와 30초마다 도는 `healthcheck`가 Parquet 라이브러리를 올리지 않게 하기 위해서다.
- 명령이 없거나 모르는 명령·서비스 이름이면 `argparse`가 사용법을 출력하고 `SystemExit(2)`를 낸다.
- [install_stop_handlers](../../../src/roboframework/services/cli.py#install_stop_handlers)`(stop: threading.Event) -> None`은 `SIGTERM`과 `SIGINT`를 받으면 `stop`을 설정하는 처리기를 단다. `docker compose stop`과 `down`이 보내는 `SIGTERM`에 서비스가 정상 종료(`0`)하게 하기 위해서다. 주 스레드에서만 부를 수 있다(`signal.signal`의 제약).
- 테스트는 `environ`과 `stop`을 넘겨 실제 환경 변수와 신호 처리기를 건드리지 않는다.

## 7. 테스트

### 7.1 단위 테스트

단위 테스트는 `tests/unit/roboframework/services/` 아래에 있다. 시계와 `stop`을 주입하고 heartbeat 파일은 pytest의 임시 폴더에 쓴다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [test_runner](../../../tests/unit/roboframework/services/test_runner.py) | 5.1 설정 읽기(기본값·환경 변수 값, 잘못된 간격·빈 경로는 `ValueError`), 5.2 서비스 실행(로그와 heartbeat를 남기고 `0`, heartbeat를 쓰지 못하면 `OSError`이지만 할 일이 있으면 계속함, 할 일이 끝나기를 기다림, 할 일이 죽으면 `1`), 5.3 heartbeat(쓰고 읽기, 없는 파일·깨진 내용·시간대 없음·오래됨·미래는 `False`, 두 함수 모두 시간대 없는 `now`는 `ValueError`) |
| [test_cli](../../../tests/unit/roboframework/services/test_cli.py) | 6절 `run`(정상 `0`, 잘못된 설정 `2`), `healthcheck`(살아 있음 `0`, 없음 `1`, 잘못된 설정 `2`), 모르는 명령·서비스는 `SystemExit(2)`, 신호 처리기가 `stop`을 설정함, `run collection`의 설정 오류와 겹쳐 켜기, `status` |
| [test_collection_settings](../../../tests/unit/roboframework/services/test_collection_settings.py) | 8.1 설정(기본값, 켤 수집, 없는 키와 폴더, 글에 키가 없음) |
| [test_collection_loop](../../../tests/unit/roboframework/services/test_collection_loop.py) | 8.2~8.4 때와 차례(날이 바뀌는 때, 주말, 밀린 실행, 다시 켜기, 실패와 다시 시도, 급한 수집에 자리 내주기, 종료) |
| [test_collection_jobs](../../../tests/unit/roboframework/services/test_collection_jobs.py) | 8.3 수집 셋을 실제 수집기와 가짜 공급원으로 돌림(휴장일, 늦게 올라온 원주가, 자정을 넘겨 온 테마·업종 파일을 버림, 종목 목록을 받지 못함, 종료하면 요청을 보내지 않음, 키가 로그와 파일에 없음) |
| [test_collection_state](../../../tests/unit/roboframework/services/test_collection_state.py) | 8.5 상태 파일과 잠금 |
| [test_collection_status](../../../tests/unit/roboframework/services/test_collection_status.py) | 8.6 상태 보기(마지막 성공, 멈춤, 빠진 날, 깨진 파일) |

### 7.2 컨테이너 통합 테스트

통합 테스트는 `tests/integration/`에 있고 실제 Docker로 이미지를 만들고 Compose 구성을 띄운다.

- 환경 변수 `ROBOFRAMEWORK_DOCKER_TESTS`가 `1`일 때만 돈다. 아니면 [conftest](../../../tests/integration/conftest.py)가 `tests/integration/` 아래의 테스트를 모두 건너뛴다(skip). 그래서 `uv run pytest`는 Docker 없이 통과한다. `1`인데 `docker` 명령이 없으면 건너뛰지 않고 실패한다. 사용자가 컨테이너 테스트를 요청했기 때문이다.
- 실행마다 다른 Compose 프로젝트 이름(`roboframework-it-<임의 문자열>`)을 써서 사용자가 띄운 `roboframework` 프로젝트와 부딪치지 않는다. heartbeat 간격은 `1`초로 줄인다.
- 띄우기는 `docker compose up --build --detach --wait`이고, 끝나면 성공·실패와 상관없이 `docker compose down --remove-orphans`로 컨테이너와 네트워크를 지운다. 이미지는 다음 빌드의 캐시로 남긴다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [test_compose](../../../tests/integration/test_compose.py) | 4절 구성이 `docker compose config`를 통과하고 키 변수·GPU·포트가 없음, 두 서비스가 root가 아닌 사용자로 `healthy`가 되고 시작 로그를 남김, 학습 서비스의 프로세스를 `SIGKILL`로 죽이면 그 컨테이너만 재시작 횟수가 늘고 다시 `healthy`가 됨, 4.1절 구성이 `docker compose config`를 통과함 |

- 프로세스 죽이기는 `docker compose exec`로 컨테이너 안에서 init(PID 1)의 자식인 서비스 프로세스에 `kill -KILL`을 보낸다. `docker kill`은 사용자가 멈춘 것으로 다루어질 수 있어, 프로세스가 스스로 죽는 경우를 흉내 내지 못한다.

## 8. 수집 서비스

수집 서비스는 [시세 저장과 수집 설계](Data.md)의 수집기 셋을 날마다 알맞은 때에 부른다. 무엇을 받고 실패를 어떻게 처리하는지는 수집기가 정하고, 서비스는 언제 부르는지와 하나가 다른 것을 막지 않게 하는 일만 한다. 시세 조회만 하고 주문과 계좌 API는 쓰지 않는다.

Docker 없이 켜는 명령은 저장소 루트에서 다음과 같다. `.env`에는 [8.1절](#81-설정)의 변수를 적는다.

```sh
uv run --env-file .env python -m roboframework.services run collection   # 켠다. Ctrl+C로 끈다
uv run --env-file .env python -m roboframework.services status           # 상태를 본다
```

- 컴퓨터가 잠들면 서비스도 멈춘다. 깨어나면 1분 안에 때가 지난 것을 받는다. 테마·업종 파일은 그날 12시부터 자정 사이에 한 번은 켜져 있어야 받는다. 아니면 그날은 빠지고 되살릴 수 없다.
- 컴퓨터를 켤 때 저절로 켜지게 하는 일은 하지 않는다.

### 8.1 설정

[CollectionSettings](../../../src/roboframework/services/collection_settings.py#CollectionSettings)는 바꿀 수 없는 데이터 클래스이고 [CollectionSettings.from_env](../../../src/roboframework/services/collection_settings.py#CollectionSettings.from_env)`(environ)`가 환경 변수에서 읽는다.

| 환경 변수 | 기본값 | 뜻 |
| --- | --- | --- |
| `ROBOFRAMEWORK_DATA_DIR` | 없음(꼭 필요) | 데이터 폴더. 이미 있는 폴더의 절대 경로이고 `~`를 쓸 수 있다. |
| `ROBOFRAMEWORK_COLLECT` | `master_files,daily_bars` | 켤 수집. `master_files`(테마·업종 파일), `daily_bars`(일봉), `minute_bars`(1분봉)를 쉼표로 잇는다. |
| `KIS_APP_KEY`, `KIS_APP_SECRET` | 없음(꼭 필요) | 한국투자증권 실전 키. 모의투자 키로는 이 시세를 받을 수 없다. |
| `DATA_GO_KR_API_KEY` | 없음(일봉을 켜면 필요) | 공공데이터포털 인증키 |
| `ROBOFRAMEWORK_KIS_CALL_INTERVAL` | `0.06` | 한국투자증권 호출 간격(초). 0.05 이상이다. 새로 만든 실전 앱키는 처음 3영업일 동안 `0.4`로 둔다. |

- 데이터 폴더가 없으면 만들지 않고 오류를 낸다. 경로를 잘못 적으면 빈 폴더에 7년치를 처음부터 다시 받게 되기 때문이다. 전에 받은 시세가 있으면 그 폴더를 준다. 그러면 빠진 날만 받는다.
- 테마·업종 파일은 기본으로 켜고 날마다 받는다(사용자 결정 E459). 테마 파일은 자주 바뀌지 않지만, 시장 참여자가 인식하는 묶음이 언제 바뀌는지 알아내는 것도 목적이므로 주기를 줄이지 않는다.
- 1분봉은 기본으로 끈다. 처음 1년치는 350종목에 5.8시간쯤 걸린다.
- 잘못된 값은 변수 이름을 담은 `ValueError`다. 키의 값은 오류와 `repr`에 넣지 않는다.
- `status`는 키가 필요 없으므로 데이터 폴더와 켤 수집만 읽는다([data_dir_from_env](../../../src/roboframework/services/collection_settings.py#data_dir_from_env), [jobs_from_env](../../../src/roboframework/services/collection_settings.py#jobs_from_env)).
- [CollectionJob](../../../src/roboframework/services/collection_settings.py#CollectionJob)은 수집의 종류다. 적힌 순서가 먼저 하는 차례다.

### 8.2 때

[latest_slot](../../../src/roboframework/services/collection.py#latest_slot)`(job, now) -> datetime | None`은 `now`까지 온 가장 늦은 예정 시각이다. 모두 한국 시각이다. 테마·업종 파일은 오늘 것만 받을 수 있으므로 오늘의 예정 시각 전이면 `None`이고, 할 때가 아니다.

| 수집 | 예정 시각 | 이유 |
| --- | --- | --- |
| 테마·업종 파일 | 날마다 12시(주말도) | 저장소는 그날 처음 받은 것을 남긴다. 너무 일찍 받으면 전날 것이 오늘 것으로 남는다. 아래 근거를 본다. |
| 일봉 | 평일 13시 | 공공데이터포털이 앞 영업일의 원주가를 올리는 때다. 지수와 수정주가는 앞 거래일 것까지 함께 받는다. |
| 1분봉 | 평일 20시 30분 | 그날의 장이 끝나 하루치가 다 모이는 때다. |

- 12시의 근거: 2026-12-17에 실제 서버에서 받은 종목 파일 둘은 안의 날짜가 그날 07:35이고 서버의 마지막 수정 시각은 10:55였다. 하루만 본 값이라 여유를 1시간쯤 두었다. 바꾸기 쉽게 `MASTER_FILES_TIME` 상수 하나로 둔다. 12시 전에 손으로 받은 파일이 있으면 수집기가 그대로 둔다.
- 테마·업종 파일을 받다가 자정이 지나면 요청을 더 보내지 않고 끊는다. 자정 전에 보낸 요청의 응답이 자정 뒤에 오면 그 파일도 저장하지 않고 버린다. 새 날의 파일을 12시 전에 받아 그날 것으로 남기지 않기 위해서다.
- 예정 시각의 일을 끝까지 마치면 그 예정 시각을 상태 파일에 적는다. 가장 늦은 예정 시각이 적혀 있지 않으면 할 때가 된 것이다. 그래서 꺼져 있는 동안 지난 것은 켜자마자 한 번에 받고(수집기가 빠진 날을 모두 찾는다), 이미 마친 것은 다시 켜도 부르지 않는다.
- 상태 파일의 예정 시각이 지금보다 늦으면 믿지 않는다. 컴퓨터 시계가 잠깐 틀렸다가 돌아온 경우다.
- 평일 휴장일에도 부른다. 휴장일을 미리 알 수 없고, 수집기가 거래일을 확인해 받을 것이 없다고 알려 준다.
- 할 일이 없으면 길어야 60초씩 기다리며 시계를 다시 본다. 기다리는 동안 컴퓨터가 잠들면 남은 시간이 줄지 않기 때문이다.

### 8.3 수집 하나의 실행

[build_jobs](../../../src/roboframework/services/collection_jobs.py#build_jobs)`(settings, break_point, state, *, http=None, clock=None) -> dict[CollectionJob, Callable[[], str | None]]`이 켠 수집마다 부를 함수를 만든다. 함수는 끝까지 마쳤으면 `None`, 아직 올라오지 않은 자료가 있으면 그 설명을 돌려준다.

- 한국투자증권 시세 객체는 하나만 만들어 모든 수집이 함께 쓰고, 수집은 스레드 하나에서 하나씩 한다. 그래서 호출 간격과 토큰을 나눠 쓰는 일이 없다. 토큰은 데이터 폴더의 파일에 두어, 다시 켜도 새로 발급받지 않는다.
- 수집기는 부를 때마다 새로 만든다. 중간에 끊긴 실행의 실패 횟수가 다음 실행에 남지 않게 하기 위해서다.
- 일봉: `DailyBarCollector.collect`([시세 저장과 수집 설계 9.1절](Data.md#91-만들기))를 부른다. 공공데이터포털의 하루 호출 수는 수집기가 세고 지킨다. 마친 뒤 최근 7일에 KOSPI 종가는 있는데 원주가가 비어 온 날이 있으면 늦게 올라오는 것으로 보고 다시 부른다. 종가도 없으면 휴장일로 본다. 더 오래된 날은 다음 예정 시각에만 다시 묻는다.
- 1분봉: 코스피200과 코스닥150의 지금 구성 종목을 최근 365일에 대해 받는다. 새로 들어온 종목의 지난 1년도 함께 채워진다. 거래일은 삼성전자(005930)와 KODEX 200(069500)으로 알아낸다. 최근 7일 안의 거래일을 공급원이 아직 주지 않으면 다시 부른다.
  - 구성 종목은 테마·업종과 같은 파일 서버에서 온다. 실패는 수집 단계 이름 `index_members`로 [실패 처리](Data.md#8-실패-처리)를 따른다. 그래도 받지 못하면 마지막으로 받은 목록(상태 파일)으로 계속하고, 그것도 없으면 멈춘다.
- 멈춤(`CollectionStopped`)은 수집기가 기록과 로그에 남긴다. 서비스는 `on_stop`으로 받은 멈춤마다 무엇이 왜 멈췄고 사용자가 무엇을 해야 하는지를 [describe_stop](../../../src/roboframework/services/collection_jobs.py#describe_stop)`(record) -> str`의 한국어 한 줄로 로그에 더한다.

### 8.4 순서와 실패

[CollectionLoop](../../../src/roboframework/services/collection.py#CollectionLoop)`(jobs, state, break_point, *, clock=None)`의 `run()`이 `stop`이 설정될 때까지 돈다.

- 할 때가 된 것 가운데 [8.1절](#81-설정)의 차례가 앞선 것 하나를 한다. 테마·업종 파일이 늘 먼저다.
- 멈추거나, 예외가 나거나, 아직 올라오지 않은 자료가 있으면 2시간 뒤에 그것만 다시 한다. 기다리는 동안 다른 수집은 제 차례대로 한다. 이미 받은 것은 수집기가 건너뛴다.
  - 테마·업종 파일은 그날이 끝날 때까지 되풀이한다. 다음 시도가 23시 30분을 넘게 되면 23시 30분으로 당겨, 저녁에 네트워크를 바꾼 경우에도 자정 전에 한 번 더 해 본다. 막힌 네트워크에서도 자정 전에 끝나는 시각이다.
  - 그 사이에 새 예정 시각이 오면 기다리지 않고 바로 한다. 새로 받을 것이 생겼기 때문이다.
  - 사용자가 고쳐야 하는 멈춤과 하루 한도도 같다. 하루 한도면 수집기가 풀리는 시각까지 공급원을 부르지 않는다.
  - 서비스를 다시 켜면 기다리지 않고 바로 다시 해 본다. 사용자가 고치고 켰을 수 있기 때문이다.
- 어떤 예외도 다른 수집과 서비스를 멈추지 않는다. 예상하지 못한 예외는 종류와 난 곳만 로그에 남긴다.
- 파일 서버를 막는 네트워크가 있다(연결은 되고 응답이 없다. 2026-12-17에 확인). 거기서는 한 번 시도하는 데 8분쯤 걸리고 그동안 다른 수집이 밀린다. 밀려도 된다. 일봉과 1분봉은 몇 시간 늦게 받아도 잃는 것이 없고, 길어야 하루에 일곱 번, 모두 한 시간쯤이기 때문이다. 동시에 부르지 않는 것은 시세 객체 하나를 한 번에 하나만 쓰기 위해서다.
  - 파일 서버에서 받는 단계가 `TRANSIENT`로 멈추면, 로그와 상태의 할 일에 다른 네트워크(예: 휴대전화 핫스팟)에서 해 보라는 말을 더한다. 네트워크를 바꾸고 서비스를 다시 켜면 바로 해 본다.
- 자리 내주기: 일봉이나 1분봉은 몇 시간 걸릴 수 있다. 그 사이에 테마·업종 파일을 받을 때가 되면 하던 것을 요청과 요청 사이에서 끊고, 테마·업종 파일을 먼저 받은 뒤 끊은 것을 이어서 한다.

끊는 곳은 [BreakPoint](../../../src/roboframework/services/collection.py#BreakPoint)`(stop)`다. 공급원이 요청을 보내기 직전(`check()`)과 다시 시도하기 전에 기다릴 때(`sleep(seconds)`)만 [CollectionInterrupted](../../../src/roboframework/services/collection.py#CollectionInterrupted)를 낸다. 파일을 쓰는 중에는 끊지 않으므로 쓰던 파일은 늘 끝난다.

- `CollectionInterrupted`는 `Exception`이 아니라 `BaseException`의 하위다. 공급원과 수집기가 모르는 `Exception`을 실패로 바꾸어 세거나 다시 시도하지 않게 하기 위해서다.
- 1분봉은 아직 저장하지 않은 종목(100개 미만, 1분쯤의 호출)을 다음에 다시 받는다. 일봉은 받은 종목까지 저장한다.
- 종료 신호를 받으면 같은 곳에서 멈춘다. 보낸 요청이 있으면 답을 기다리므로 길면 30초쯤 걸린다.

### 8.5 상태 파일과 잠금

[roboframework.services.collection_state](../../../src/roboframework/services/collection_state.py)에 있다. 파일은 모두 데이터 폴더의 `services/collection/` 아래에 둔다.

| 파일 | 내용 |
| --- | --- |
| `state.json` | 수집마다 [JobState](../../../src/roboframework/services/collection_state.py#JobState), 마지막으로 받은 구성 종목 |
| `service.lock` | 잠금. 내용은 없다. |
| `kis_token.json` | 한국투자증권 접근 토큰. 시세 구현이 주인만 읽을 수 있게 쓴다. 하루면 만료되지만 비밀 값이므로 이 폴더를 남에게 줄 때는 지운다. |

- `JobState`: `first_attempt_at`, `last_attempt_at`, `last_success_at`, `completed_slot`, `problem`(마지막 시도가 끝나지 못한 이유. 종류와 코드만), `retry_at`. 없으면 `None`이다. 시각은 UTC로 적는다.
- [CollectionState](../../../src/roboframework/services/collection_state.py#CollectionState)`(data_dir)`: 만들 때 파일을 읽고, `job(job)`, `put(job, state)`, `members`, `put_members(symbols)`를 준다. 파일이 깨졌으면 경고를 남기고 빈 상태로 시작한다. 잃어도 수집기가 빠진 것을 다시 찾으므로 받은 시세에는 영향이 없다. 쓰지 못하면 로그에 남기고 기억한 값으로 계속한다.
- [DataFolderLock](../../../src/roboframework/services/collection_state.py#DataFolderLock)`(data_dir)`: `with`로 쓰는 잠금(`flock`)이다. 다른 서비스가 쥐고 있으면 [DataFolderInUseError](../../../src/roboframework/services/collection_state.py#DataFolderInUseError)를 낸다. 프로세스가 어떻게 끝나든 운영체제가 풀어 주므로 남은 잠금을 지울 일이 없다. [is_service_running](../../../src/roboframework/services/collection_state.py#is_service_running)`(data_dir)`은 쥐고 있는 서비스가 있는지 본다. `status`가 확인하는 순간과 겹쳐 켜기가 거부되지 않게, 잠금은 1초 동안 몇 번 다시 시도한다.
- 잠금은 한 운영체제 안에서만 통한다. Mac에서 컨테이너와 컨테이너 밖의 서비스를 같은 폴더로 함께 켜면 서로 알아보지 못하므로 하나만 켠다.
- `flock`이 없는 Windows는 지원하지 않는다.

### 8.6 상태 보기

[describe_status](../../../src/roboframework/services/collection_status.py#describe_status)`(data_dir, enabled, now) -> str`가 `status` 명령의 글을 만든다. 저장된 파일만 읽는다. 서비스가 켜져 있는지, 그리고 수집마다 다음을 적는다.

- 켜짐이나 꺼짐, 마지막 성공, 마지막 시도가 끝나지 못한 이유와 다시 할 시각
- 테마·업종 파일은 네 파일을 모두 받은 마지막 날과, 테마 파일의 내용이 마지막으로 바뀐 날. 바뀐 날은 받은 날 가운데 내용이 앞서 받은 것과 달라진 첫날이고, 앞서 받은 날을 함께 적는다. 체크섬이 같으면 같은 것으로 보고, 다르면 압축을 풀어 안의 내용을 견준다. 내용은 그대로인데 압축만 새로 한 것을 바뀐 것으로 보지 않기 위해서다. 압축 파일에 적힌 만든 날짜도 함께 적는다.
- 풀리지 않은 멈춤: 단계, 종류와 코드, 멈춘 날과 종목, 사용자가 할 일
- 빠진 날: 수와 가장 최근의 열 날

| 수집 | 빠진 날 |
| --- | --- |
| 테마·업종 파일 | 처음 시도한 날(더 일찍 받은 파일이 있으면 그날)부터 어제까지 네 파일 가운데 하나라도 없는 날. 되살릴 수 없다. 오늘 아직 받지 않은 파일은 따로 적는다. |
| 일봉 | 2020-01-02부터 원주가가 올라와 있을 날 가운데 원주가가 없는 날 |
| 1분봉 | 최근 365일의 장이 끝난 날 가운데, 마지막으로 받은 구성 종목에서 하나라도 받지 못한 날. 종목 목록을 받은 적이 없으면 셀 수 없다고 적는다. |

- 평일만 세고, 저장된 KOSPI 종가로 휴장일임을 알 수 있는 날은 뺀다. 마지막 종가보다 뒤의 평일은 휴장일인지 알 수 없으므로 넣고, 그 사실을 글에 적는다.
- 한 수집의 파일을 읽을 수 없으면 그 사실과 경로를 적고 나머지를 계속 적는다.
