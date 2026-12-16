# 컨테이너 배치 설계

이 문서는 엔진의 학습과 추론을 서로 다른 컨테이너로 띄우는 Docker Compose 구성과, 각 컨테이너가 돌리는 서비스 실행기 `roboframework.services`의 상세 설계다. 이미지 빌드, Compose 서비스, 서비스 실행기의 동작, 테스트를 정한다. 엔진 패키지 전체의 구조는 [엔진 설계](Engine.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 범위

- 학습 서비스와 추론 서비스를 각자의 컨테이너로 띄운다. 두 컨테이너는 같은 이미지를 쓰고 실행 인자만 다르다.
- 컨테이너의 프로세스가 죽으면 Docker의 재시작 정책이 컨테이너를 다시 띄운다. 엔진은 화면과 따로 계속 돌아야 하기 때문이다.
- 지금 두 서비스는 실제 학습·추론을 하지 않는다. 살아 있음을 로그와 heartbeat 파일로 알리며 멈추라는 신호를 기다리기만 한다.
- 만들지 않는 것: 컨테이너 사이의 통신과 작업 대기열(아직 정하지 않았다), GPU, 다른 구성 요소(API, 데이터 수집, 주문 등)의 컨테이너.

## 2. 파일 구성

| 파일 | 내용 |
| --- | --- |
| [deploy/Dockerfile](../../../deploy/Dockerfile) | 엔진 이미지. 3절 |
| [deploy/compose.yaml](../../../deploy/compose.yaml) | 학습·추론 서비스의 Compose 구성. 4절 |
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

- 증권사·LLM 키를 넣지 않는다. `env_file`, `secrets`, 키를 담은 볼륨을 두지 않고 `environment`에는 heartbeat 간격만 둔다. 학습과 추론은 키가 필요 없기 때문이다.
- GPU 장치를 요청하지 않는다(`deploy.resources.reservations.devices`가 없다).
- 포트를 열지 않고 볼륨을 붙이지 않는다. 서비스 사이의 통신과 데이터 위치는 아직 정하지 않았다. 네트워크는 Compose가 만드는 기본 네트워크 하나다.
- `unhealthy`가 되어도 Docker Compose는 컨테이너를 다시 띄우지 않는다. 다시 띄우는 것은 프로세스가 끝날 때뿐이다. 서비스는 heartbeat를 쓰지 못하면 예외로 끝나므로(5.2절) 그때 재시작 정책이 적용된다.

실행 명령은 저장소 루트에서 다음과 같다.

```sh
docker compose -f deploy/compose.yaml up --build --detach --wait   # 이미지를 만들고 두 서비스를 띄운다
docker compose -f deploy/compose.yaml ps                           # 상태와 health를 본다
docker compose -f deploy/compose.yaml logs -f                      # heartbeat 로그를 본다
docker compose -f deploy/compose.yaml down                         # 컨테이너와 네트워크를 지운다
```

## 5. 서비스 실행기

서비스 실행기는 [roboframework.services.runner](../../../src/roboframework/services/runner.py) 모듈이다. 컨테이너 안에서 서비스 하나를 돌리고, 살아 있음을 알리고, 멈춤 신호를 받으면 끝낸다.

### 5.1 서비스 종류와 설정

- [ServiceRole](../../../src/roboframework/services/runner.py#ServiceRole)은 서비스 종류다. 문자열 열거형(`StrEnum`)이고 값은 `TRAINING = "training"`, `INFERENCE = "inference"` 둘이다. 값이 Compose의 `command` 인자와 같다.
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

[run_service](../../../src/roboframework/services/runner.py#run_service)`(role: ServiceRole, settings: ServiceSettings, stop: threading.Event, *, clock: Callable[[], datetime] = ...) -> int`는 서비스 하나를 돌린다. `clock`은 시간대가 있는 현재 시각(UTC)을 돌려주는 함수이고, 기본값은 `datetime.now(UTC)`다.

1. 로거 `roboframework.services`에 INFO로 `"<role> service started: idle, pid=<pid>"`를 남긴다.
2. 곧바로 heartbeat를 한 번 쓰고 INFO로 `"<role> service alive"`를 남긴다.
3. `stop`이 설정될 때까지 `heartbeat_interval`초마다 2를 되풀이한다. 기다리는 동안 `stop`이 설정되면 곧바로 깨어난다.
4. `stop`이 설정되면 INFO로 `"<role> service stopping"`을 남기고 `0`을 돌려준다.

- `stop`이 처음부터 설정되어 있어도 1, 2는 한 번 한다. 그래서 시작한 서비스는 언제나 heartbeat를 한 번 남긴다.
- heartbeat를 쓰지 못하면(`OSError`) 예외를 잡지 않고 그대로 낸다. 프로세스가 끝나 Docker가 컨테이너를 다시 띄우게 하기 위해서다.

### 5.3 heartbeat

- [write_heartbeat](../../../src/roboframework/services/runner.py#write_heartbeat)`(path: Path, now: datetime) -> None`은 `now`를 ISO 8601 문자열로 파일에 쓴다. 상위 폴더가 없으면 만든다. 같은 폴더의 임시 파일에 쓴 뒤 `os.replace`로 바꿔, healthcheck가 반쯤 쓴 파일을 읽지 않게 한다. `now`에 시간대가 없으면 `ValueError`를 낸다.
- [is_heartbeat_fresh](../../../src/roboframework/services/runner.py#is_heartbeat_fresh)`(path: Path, max_age: float, now: datetime) -> bool`은 파일의 시각이 `now`보다 늦지 않고 `now`에서 `max_age`초 안이면 `True`다. 파일이 없거나 읽을 수 없거나, 내용이 ISO 8601 시각이 아니거나, 시각에 시간대가 없거나, 너무 오래되었거나, `now`보다 늦으면 `False`다. healthcheck는 확실히 살아 있을 때만 통과해야 하기 때문이다. `now`에 시간대가 없으면 파일과 비교할 수 없으므로 `ValueError`를 낸다.
- 시각은 모두 시간대가 있는 값으로 다룬다. 파일의 수정 시각 대신 내용의 시각을 쓰는 것은 시계를 주입해 테스트할 수 있게 하기 위해서다.

## 6. 명령줄

명령줄 진입점은 [main](../../../src/roboframework/services/cli.py#main)`(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None, stop: threading.Event | None = None) -> int`이다. `python -m roboframework.services`는 [roboframework.services.__main__](../../../src/roboframework/services/__main__.py)이 `main()`의 결과를 종료 코드로 끝낸다. `argv`가 `None`이면 `sys.argv[1:]`을, `environ`이 `None`이면 `os.environ`을 쓴다.

| 명령 | 동작 | 종료 코드 |
| --- | --- | --- |
| `run <training\|inference>` | 로그를 표준 출력에 INFO로 내보내도록 설정하고(`<시각> <수준> <로거> <메시지>`), 환경 변수에서 설정을 읽어 [run_service](../../../src/roboframework/services/runner.py#run_service)를 돌린다. `stop`이 `None`이면 새 이벤트를 만들고 [install_stop_handlers](../../../src/roboframework/services/cli.py#install_stop_handlers)로 신호 처리기를 단다. | `run_service`의 결과(`0`). 설정이 잘못되면 오류를 로그에 남기고 `2` |
| `healthcheck` | 환경 변수에서 설정을 읽어 [is_heartbeat_fresh](../../../src/roboframework/services/runner.py#is_heartbeat_fresh)로 heartbeat 파일을 `heartbeat_max_age`로 확인한다. | 살아 있으면 `0`, 아니면 `1`. 설정이 잘못되면 `2` |

- 명령이 없거나 모르는 명령·서비스 이름이면 `argparse`가 사용법을 출력하고 `SystemExit(2)`를 낸다.
- [install_stop_handlers](../../../src/roboframework/services/cli.py#install_stop_handlers)`(stop: threading.Event) -> None`은 `SIGTERM`과 `SIGINT`를 받으면 `stop`을 설정하는 처리기를 단다. `docker compose stop`과 `down`이 보내는 `SIGTERM`에 서비스가 정상 종료(`0`)하게 하기 위해서다. 주 스레드에서만 부를 수 있다(`signal.signal`의 제약).
- 테스트는 `environ`과 `stop`을 넘겨 실제 환경 변수와 신호 처리기를 건드리지 않는다.

## 7. 테스트

### 7.1 단위 테스트

단위 테스트는 `tests/unit/roboframework/services/` 아래에 있다. 시계와 `stop`을 주입하고 heartbeat 파일은 pytest의 임시 폴더에 쓴다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [test_runner](../../../tests/unit/roboframework/services/test_runner.py) | 5.1 설정 읽기(기본값·환경 변수 값, 잘못된 간격·빈 경로는 `ValueError`), 5.2 서비스 실행(로그와 heartbeat를 남기고 `0`, heartbeat를 쓰지 못하면 `OSError`), 5.3 heartbeat(쓰고 읽기, 없는 파일·깨진 내용·시간대 없음·오래됨·미래는 `False`, 두 함수 모두 시간대 없는 `now`는 `ValueError`) |
| [test_cli](../../../tests/unit/roboframework/services/test_cli.py) | 6절 `run`(정상 `0`, 잘못된 설정 `2`), `healthcheck`(살아 있음 `0`, 없음 `1`, 잘못된 설정 `2`), 모르는 명령·서비스는 `SystemExit(2)`, 신호 처리기가 `stop`을 설정함 |

### 7.2 컨테이너 통합 테스트

통합 테스트는 `tests/integration/`에 있고 실제 Docker로 이미지를 만들고 Compose 구성을 띄운다.

- 환경 변수 `ROBOFRAMEWORK_DOCKER_TESTS`가 `1`일 때만 돈다. 아니면 [conftest](../../../tests/integration/conftest.py)가 `tests/integration/` 아래의 테스트를 모두 건너뛴다(skip). 그래서 `uv run pytest`는 Docker 없이 통과한다. `1`인데 `docker` 명령이 없으면 건너뛰지 않고 실패한다. 사용자가 컨테이너 테스트를 요청했기 때문이다.
- 실행마다 다른 Compose 프로젝트 이름(`roboframework-it-<임의 문자열>`)을 써서 사용자가 띄운 `roboframework` 프로젝트와 부딪치지 않는다. heartbeat 간격은 `1`초로 줄인다.
- 띄우기는 `docker compose up --build --detach --wait`이고, 끝나면 성공·실패와 상관없이 `docker compose down --remove-orphans`로 컨테이너와 네트워크를 지운다. 이미지는 다음 빌드의 캐시로 남긴다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [test_compose](../../../tests/integration/test_compose.py) | 4절 구성이 `docker compose config`를 통과하고 키 변수·GPU·포트가 없음, 두 서비스가 root가 아닌 사용자로 `healthy`가 되고 시작 로그를 남김, 학습 서비스의 프로세스를 `SIGKILL`로 죽이면 그 컨테이너만 재시작 횟수가 늘고 다시 `healthy`가 됨 |

- 프로세스 죽이기는 `docker compose exec`로 컨테이너 안에서 init(PID 1)의 자식인 서비스 프로세스에 `kill -KILL`을 보낸다. `docker kill`은 사용자가 멈춘 것으로 다루어질 수 있어, 프로세스가 스스로 죽는 경우를 흉내 내지 못한다.
