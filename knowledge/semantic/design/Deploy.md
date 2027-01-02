# 컨테이너 배치 설계

이 문서는 엔진의 학습, 추론, 수집, 실험을 서로 다른 컨테이너로 띄우는 Docker Compose 구성과, 각 컨테이너가 돌리는 서비스 실행기 `roboframework.services`의 상세 설계다. 이미지 빌드, Compose 서비스, 서비스 실행기의 동작, 컨테이너의 [GPU 확인](#61-gpu-확인), 시세를 날마다 받는 [수집 서비스](#8-수집-서비스), 새 컴퓨터를 확인하고 설치하는 [환경 확인](#9-환경-확인), [다른 컴퓨터로 옮기는 절차](#10-다른-컴퓨터로-옮기기), [확인하지 못한 것](#11-확인하지-못한-것과-ubuntu에서-확인하는-순서), 테스트를 정한다. 엔진 패키지 전체의 구조는 [엔진 설계](Engine.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 범위

- 설치, 실행, 개발을 모두 두 환경에서 한다(사용자 결정 E502): NVIDIA GPU가 있는 Ubuntu와 Mac. 개발과 모델 실험은 두 환경에서 모두 컨테이너 없이 된다. 컨테이너로는 수집을 두 환경에서, 학습·추론·실험을 NVIDIA GPU가 있는 Ubuntu에서 한다. Mac의 Docker는 NVIDIA GPU를 줄 수 없으므로 Mac에서 학습과 실험은 컨테이너 없이 한다.
- 이미지는 둘이다([3절](#3-이미지)). 수집 이미지는 GPU와 학습 라이브러리가 없어 작고 GPU가 없는 컴퓨터에서도 뜬다. GPU 이미지는 `cnn`과 `trees` 묶음(CUDA판 PyTorch와 XGBoost)을 담고, 학습·추론·실험이 쓴다.
- 학습 서비스와 추론 서비스를 각자의 컨테이너로 띄운다. 두 컨테이너는 GPU 이미지를 쓰고 실행 인자만 다르다. GPU를 요청하고, GPU를 쓸 수 없으면 CPU로 가지 않고 알린다.
- 컨테이너의 프로세스가 죽으면 Docker의 재시작 정책이 컨테이너를 다시 띄운다. 엔진은 화면과 따로 계속 돌아야 하기 때문이다.
- 수집 서비스는 테마·업종 파일, ETF 구성, 일봉, 1분봉을 날마다 받는다([8절](#8-수집-서비스)). 컨테이너로도, Docker 없이도 같은 명령으로 돈다.
- 지금 학습과 추론 서비스는 실제 학습·추론을 하지 않는다. 살아 있음을 로그와 heartbeat 파일로 알리며 멈추라는 신호를 기다리기만 한다.
- 목표 서비스가 거래일 아침에 그날의 목표 파일을 만들고, 매매 서비스는 그 파일로 모의투자 계좌에 하루 한 회 주문하며([13절](#13-매매-서비스)), 텔레그램 봇 서비스가 알림·확인 요청·명령을 맡는다([14절](#14-텔레그램-봇-서비스)). 셋은 각자의 컨테이너에서 돌고 파일 폴더로만 주고받는다. 서로를 부르지 않으므로 Docker 소켓을 붙이지 않는다.
- 만들지 않는 것: 그 밖의 컨테이너 사이의 통신과 작업 대기열(아직 정하지 않았다), API 서버의 컨테이너, 실전 주문, Mac의 GPU를 쓰는 컨테이너.

## 2. 파일 구성

| 파일 | 내용 |
| --- | --- |
| [deploy/Dockerfile](../../../deploy/Dockerfile) | 수집 이미지와 GPU 이미지. 3절 |
| [deploy/sandbox.Dockerfile](../../../deploy/sandbox.Dockerfile), [deploy/sandbox-requirements.txt](../../../deploy/sandbox-requirements.txt) | 에이전트 코드를 돌리는 격리 실행 이미지. 서비스가 쓰지 않는다. [격리 실행 설계 3.7](Isolation.md#37-샌드박스-이미지) |
| [deploy/compose.yaml](../../../deploy/compose.yaml) | 학습·추론 서비스의 Compose 구성. 4절 |
| [deploy/compose.collection.yaml](../../../deploy/compose.collection.yaml) | 수집 서비스의 Compose 구성. 4.1절 |
| [deploy/compose.collection.secrets.yaml](../../../deploy/compose.collection.secrets.yaml) | 수집 서비스에 수집용 키 저장소를 붙이는 덧붙임 구성. 4.1.1절 |
| [deploy/compose.collection.telegram.yaml](../../../deploy/compose.collection.telegram.yaml) | 수집 서비스에 텔레그램 폴더를 붙여 디스크 알림을 보내게 하는 덧붙임 구성. 8.7절 |
| [deploy/compose.experiments.yaml](../../../deploy/compose.experiments.yaml) | 실험 명령의 Compose 구성. 4.2절 |
| [deploy/compose.homework.yaml](../../../deploy/compose.homework.yaml) | 숙제 서비스의 Compose 구성. 12.5절 |
| [deploy/compose.trading.yaml](../../../deploy/compose.trading.yaml) | 목표·매매·텔레그램 봇 서비스의 Compose 구성. 13.6절 |
| [deploy/compose.trading.feedback.yaml](../../../deploy/compose.trading.feedback.yaml) | 매매 구성에 피드백 서비스 컨테이너(F7)를 더하는 덧붙임 구성. 처음은 주지 않음(끔). 13.12절 |
| [deploy/compose.trading.agents.yaml](../../../deploy/compose.trading.agents.yaml) | 봇에 에이전트 창구를 켜는 덧붙임 구성. 처음은 주지 않음(끔). 14.7절 |
| [deploy/compose.trading.confirmations.yaml](../../../deploy/compose.trading.confirmations.yaml) | 창구를 켠 봇에 1층 확인 장부의 폴더를 읽기 전용으로 붙이는 덧붙임 구성. 처음은 주지 않음. 14.7.1절 |
| [deploy/compose.trading.full-history.yaml](../../../deploy/compose.trading.full-history.yaml) | 목표 컨테이너가 합격한 1층을 모든 날로 다시 배우게 하는 덧붙임 구성. 처음은 주지 않음(끔). 13.7.4절 |
| [deploy/compose.trading.policy-pointer.yaml](../../../deploy/compose.trading.policy-pointer.yaml) | 목표 컨테이너가 가리키는 파일의 1층과 다시 배운 정책으로 목표를 만들게 하는 덧붙임 구성. 처음은 주지 않음(끔). 13.7.5절 |
| [deploy/compose.trading.bundle.yaml](../../../deploy/compose.trading.bundle.yaml) | 매매 서비스가 지난달의 묶음을 저절로 굳히고 알리게 하는 덧붙임 구성. 처음은 주지 않음(끔). 13.13절 |
| [deploy/compose.trading.live-ledger.yaml](../../../deploy/compose.trading.live-ledger.yaml) | 지난달의 묶음을 굳히는 매매(모의) 컨테이너가 실전 장부를 읽게 하는 덧붙임 구성. 처음은 주지 않음. 13.13.1절 |
| [deploy/compose.trading-live.yaml](../../../deploy/compose.trading-live.yaml) | **실제 돈의 계좌**의 목표·매매 서비스의 Compose 구성. 모의의 구성과 함께 주지 않는다. 사용자의 동의 앞에는 띄우지 않는다. 13.15.1절 |
| [deploy/practice/](../../../deploy/practice/box.py) | 실전 연습의 상자. 이미지에 들지 않는 도구와 그 덧붙임 구성. 13.16절 |
| [deploy/compose.trading.secrets.yaml](../../../deploy/compose.trading.secrets.yaml) | 매매와 봇에 서비스마다 나눈 키 저장소를 붙이는 덧붙임 구성. 4.1.2절, 13.6절 |
| [deploy/compose.realtime.yaml](../../../deploy/compose.realtime.yaml) | 실시간 호가 서비스의 Compose 구성. 15.6절 |
| [deploy/compose.realtime.secrets.yaml](../../../deploy/compose.realtime.secrets.yaml) | 실시간 호가 서비스에 실시간용 키 저장소를 붙이는 덧붙임 구성. 4.1.2절, 15.6절 |
| [deploy/market-days-kr.json](../../../deploy/market-days-kr.json) | 잠정 휴장일 파일. 13.2절 |
| [deploy/setup.sh](../../../deploy/setup.sh) | 새 컴퓨터의 환경 확인과 설치. 9절 |
| [.dockerignore](../../../.dockerignore) | 빌드 컨텍스트에 넣을 파일 목록. 3절 |
| [roboframework.services](../../../src/roboframework/services/__init__.py) | 서비스 실행기 패키지. 5절 |
| [roboframework.services.gpu_check](../../../src/roboframework/services/gpu_check.py) | GPU 확인. 6.1절 |
| [roboframework.services.homework](../../../src/roboframework/services/homework.py) | 숙제 서비스. 12절 |
| [roboframework.services.targets](../../../src/roboframework/services/targets.py) | 목표 서비스. 13.7절 |
| [roboframework.services.trading](../../../src/roboframework/services/trading.py) | 매매 서비스. 13절 |
| [roboframework.services.realtime](../../../src/roboframework/services/realtime.py) | 실시간 호가 서비스. 15절 |
| [roboframework.services.disk_watch](../../../src/roboframework/services/disk_watch.py) | 남은 디스크 알림. 8.7절 |
| [roboframework.services.secret_split](../../../src/roboframework/services/secret_split.py) | 키 저장소를 서비스마다 나누기. 4.1.2절 |
| [roboframework.services.market_days](../../../src/roboframework/services/market_days.py) | 거래일과 휴장일 파일. 13.2절 |
| [roboframework.services.bundle_settle](../../../src/roboframework/services/bundle_settle.py) | 지난달의 묶음 굳히기와 알림(켤 때만). 13.13절 |
| [roboframework.services.commands](../../../src/roboframework/services/commands.py) | 다른 구성 요소의 명령을 새 프로세스로 부름. 13.3절 |
| [roboframework.services.telegram_service](../../../src/roboframework/services/telegram_service.py) | 텔레그램 봇 서비스. 14절 |
| [roboframework.services.telegram_folder](../../../src/roboframework/services/telegram_folder.py) | 두 서비스가 주고받는 폴더. 14.3절 |
| [roboframework.services.telegram_agents](../../../src/roboframework/services/telegram_agents.py) | 봇의 에이전트 창구(켤 때만)와 그 자식 프로세스의 명령. 14.7절 |
| [roboframework.services.telegram_agents_bot](../../../src/roboframework/services/telegram_agents_bot.py) | 에이전트 창구를 켠 봇의 받기(연결의 공개 자리만 씀). 14.7.4절 |
| [roboframework.services.session_check](../../../src/roboframework/services/session_check.py) | 매매 서비스의 회원 로그인 확인. 13.9절 |
| [roboframework.services.mount_reach](../../../src/roboframework/services/mount_reach.py) | 긴급 정지 파일이 매매 컨테이너에 정말 닿는지 보기(읽기만). 17.5절 |
| [roboframework.services.engine_api](../../../src/roboframework/services/engine_api.py) | 엔진 API를 매매 컨테이너와 같은 폴더로 띄우기(호스트 명령). 17절 |
| [roboframework.services.engine_service](../../../src/roboframework/services/engine_service.py) | 엔진 API를 따로 켜 두는 systemd 서비스를 깔고 바꾸고 지우기(호스트 명령). 19절 |
| [roboframework.services.docker_cleanup](../../../src/roboframework/services/docker_cleanup.py) | 쓰지 않는 Docker 이미지와 빌드 캐시 정리(호스트 명령). 16절 |
| [roboframework.services.agent_schedule](../../../src/roboframework/services/agent_schedule.py) | 에이전트를 정한 때 돌리는 사용자 systemd timer(호스트 명령). 18절 |

빌드 컨텍스트는 저장소 루트다. 그래서 `.dockerignore`는 저장소 루트에 둔다.

## 3. 이미지

서비스의 이미지는 둘이고 한 Dockerfile의 다른 단계(`--target`)다. 모두 다단계 빌드로 만든다. 빌드 단계에서 uv로 가상 환경을 만들고, 실행 단계에는 그 가상 환경만 복사한다. 실행 이미지에 uv와 소스 트리가 남지 않게 하기 위해서다.

| 단계(`--target`) | 이미지 이름(Compose의 기본값) | 설치 묶음 | 쓰는 곳 | 크기(2026-12-20, x86_64) |
| --- | --- | --- | --- | --- |
| `collection` | `roboframework-collection:local` | `--extra native` | 수집(4.1절) | 약 0.3GB |
| `gpu` | `roboframework-gpu:local` | `--extra native --extra cnn --extra trees` | 학습·추론(4절), 실험(4.2절) | 약 6.2GB |

- `--target` 없이 만들면 마지막 단계인 수집 이미지가 된다. 큰 이미지를 잘못 만들지 않게 하기 위해서다.
- **두 이미지 모두 Rust 확장 모듈(`roboframework-native`, [Rust 확장 모듈 설계](Native.md))을 빌드해 넣는다**(E611). 이미지는 `--no-dev`로 설치하므로 `dev` 그룹에 든 확장 모듈이 저절로 들어가지 않아 `--extra native`를 준다. 빠지면 엔진이 경고만 하고 느린 Python 구현으로 돌기 때문이다.
  - 빌드 단계의 공통 바탕(`build-base`)에 C 링커(`gcc`, `libc6-dev`, Debian의 apt)와 Rust를 둔다. Rust는 [공식 rustup](https://rustup.rs) 설치 스크립트로 `--profile minimal`과 `--default-toolchain stable`로 깔고, `RUSTUP_HOME=/opt/rustup`, `CARGO_HOME=/opt/cargo`, `PATH` 앞에 `/opt/cargo/bin`을 둔다. 확장 모듈은 rustc 1.85 이상을 요구한다. 판은 빌드 인자 `RUST_TOOLCHAIN`으로 바꿀 수 있다.
  - 확장 모듈은 uv가 `uv.lock`대로 빌드 백엔드(maturin)를 받아 빌드한다. 그래서 빌드 단계는 `pyproject.toml`, `uv.lock`, `.python-version`과 함께 `rust/`를 의존성 층보다 먼저 복사한다.
  - 실행 단계에는 Rust와 C 링커가 없다. `/opt/venv`만 복사하므로 확장 모듈은 빌드된 파일(`.so`)로만 들어간다.
  - `.dockerignore`는 `rust/`를 넣고 빌드 결과 폴더 `rust/target/`을 뺀다.
- 두 이미지의 이름은 환경 변수 `ROBOFRAMEWORK_COLLECTION_IMAGE`, `ROBOFRAMEWORK_GPU_IMAGE`로 바꿀 수 있다. 통합 테스트가 사용자의 이미지를 덮어쓰지 않게 시험용 이름을 주려고 둔다([7.2절](#72-컨테이너-통합-테스트)).
- **우리 이미지의 이름을 밖에 묻지 않는다**: 두 이미지는 이 컴퓨터에서만 만들고 어느 저장소에도 올리지 않는다. 그런데 Compose는 `build`가 있어도 이미지가 없으면 만들기 앞에 그 이름을 Docker Hub에서 먼저 찾는다(`up`, `run`, `create`, `--no-build`여도). 이름이 밖으로 나가고, 남이 같은 이름으로 올린 이미지를 받아 돌릴 수도 있다. 그래서 `image`를 적은 모든 서비스에 `pull_policy: never`를 둔다.
  - 이미지가 없으면 `up`, `run`, `create`는 묻지 않고 바로 만들고, `--no-build`면 `No such image`로 실패한다. 이미지가 있으면 앞과 같다. `build`(늘 다시 만듦)는 `run`마다 다시 만들어 쓰지 않는다.
  - Compose가 컨테이너를 다시 만들지 정하는 해시(`docker compose config --hash '*'`)에는 이 값이 들지 않는다. 그래서 이 줄을 더해도 도는 서비스는 다시 만들어지지 않는다(2026-12-27, Compose v5.1.3에서 모든 구성과 덧댐의 묶음을 지어낸 값으로 비교).
  - `docker run`과 `docker create`에는 구성이 듣지 않으므로 우리 이미지로 부를 때 `--pull never`를 준다. 기반 이미지(`python:3.12-slim` 등)와 9절의 시험용 공개 이미지는 밖에서 받아야 하므로 그대로다.
  - 시험: [test_compose_files](../../../tests/unit/roboframework/services/test_compose_files.py)가 구성 파일과 명령의 글을, [통합 시험](../../../tests/integration/test_compose.py#test_a_missing_image_is_not_looked_for_outside)이 가짜 저장소로 진짜 Compose가 묻지 않는 것을 본다.
- GPU 이미지의 기반도 `python:3.12-slim`이다. CUDA판 PyTorch가 CUDA 실행 라이브러리를 pip 패키지(`nvidia-*`)로 함께 설치하므로 `nvidia/cuda` 기반 이미지가 필요 없다. 드라이버의 라이브러리(`libcuda`)와 `nvidia-smi`는 NVIDIA Container Toolkit이 컨테이너를 띄울 때 넣는다. 그러려고 `NVIDIA_DRIVER_CAPABILITIES=compute,utility`를 둔다. 루트 파일 시스템이 읽기 전용이라 CUDA의 커널 캐시는 `CUDA_CACHE_PATH=/tmp/cuda-cache`(tmpfs)에 둔다.
- GPU 이미지에 드라이버를 넣지 않으므로 컴퓨터의 드라이버가 CUDA 13을 지원해야 한다(580 이상, [9.2절](#92-드라이버)).

- 기반 이미지는 `python:3.12-slim`이다. `.python-version`의 개발 버전 `3.12`와 같다.
- uv는 Astral이 Docker Hub에 내는 `astral/uv` 이미지에서 실행 파일 `/uv`만 복사한다. 버전은 `0.11.32`로 고정한다. `pyproject.toml`의 빌드 백엔드가 `uv_build>=0.11.0,<0.12`이고, uv는 버전이 맞는 `uv_build`를 내장 백엔드로 직접 빌드하므로 빌드 백엔드를 따로 내려받지 않는다.
- 빌드 단계는 이미지마다 둘이다. 의존성 단계(`collection-deps`, `gpu-deps`)는 `pyproject.toml`, `uv.lock`, `.python-version`, `rust/`를 먼저 복사해 `uv sync --locked --no-dev --no-install-project --extra native`로 의존성(확장 모듈 포함)만 설치한다. 패키지 단계(`collection-build`, `gpu-build`)는 그 위에 `src/`를 복사해 `uv sync --locked --no-dev --no-editable --extra native`로 엔진 패키지를 설치하고, 설치된 엔진 패키지(`site-packages`의 `roboframework/`와 `roboframework-<판>.dist-info/`)만 같은 경로로 `/opt/project` 아래에 옮겨 둔다(빌드 단계의 `/build/project-files.sh`). GPU 이미지는 두 `uv sync`에 `--extra cnn --extra trees`를 더한다.
  - **의존성 층과 우리 코드 층을 나눈다**(I81): 실행 단계는 의존성 단계의 `/opt/venv`를 한 층으로, 패키지 단계의 `/opt/project/`를 `/`에 다른 층으로 복사한다. 그래서 `src/`만 바꿔 다시 만들면 의존성 단계와 그 복사 층(GPU 약 6GB)은 빌드 캐시의 것을 그대로 쓰고, 새로 쌓이는 것은 엔진 패키지 층(수 MB)뿐이다. 전에는 패키지 단계의 `/opt/venv` 전체를 한 층으로 복사해, 코드만 바뀌어도 GPU 이미지마다 6.07GB 층이 새로 생겼다(E1520). 두 번째 `uv sync`가 바꾸는 것은 엔진 패키지의 두 폴더뿐이므로(재어 확인함, 아래) 설치된 파일은 전과 같다.
  - **uv의 캐시는 층에 남기지 않는다**: 두 `uv sync`는 uv의 캐시(`/root/.cache/uv`, 내려받은 휠과 푼 파일, GPU 묶음이면 약 12GB)를 빌드 캐시 마운트(`--mount=type=cache,id=roboframework-uv`)에 둔다. 전에는 캐시가 의존성 층 안에 남아 빌드마다 12.11GB 층이 쌓였다. 마운트는 두 이미지가 함께 쓰는 한 벌이고, 의존성이 바뀌어 다시 설치할 때 내려받기를 줄인다. 마운트는 빌드 캐시에 들므로 `docker builder prune`이나 정리 도구의 빌드 캐시 지우기(16절)가 지운다. 지우면 다음 의존성 설치가 다시 내려받을 뿐이다.
  - 측정(2026-12-25, 빌드 캐시를 모두 지운 뒤): 첫 빌드(두 이미지, 5분)는 이미지 6.28GB와 빌드 캐시 19.52GB(uv 캐시 마운트 5.94GB 한 벌, GPU 의존성 설치 층 6.07GB, 그 복사 층 6.07GB 등)를 쌓았다. `src/`의 한 줄만 바꾼 둘째 빌드(두 이미지, 5초)는 의존성 단계와 `/opt/venv` 복사 층을 모두 캐시에서 쓰고(`CACHED`), 이미지마다 다른 층은 엔진 패키지 층 하나(7.57MB)였다. `docker system df`로 늘어난 것은 이미지 약 10MB와 빌드 캐시 약 60MB, 합쳐 약 70MB다(전에는 GPU 이미지 하나에 6.07GB 층과 12.11GB 설치 층). 설치된 파일: 실행 이미지의 `/opt/venv`가 옛 방식 그대로 설치한 패키지 단계의 `/opt/venv`와 경로, 종류, 권한, 소유자, 크기, sha256이 모두 같았다(수집 3,510줄 같음, GPU 62,174줄에서 다른 것은 폴더 하나의 디렉터리 크기 값뿐). 두 이미지에서 `roboframework._native.NATIVE`가 참이고 GPU 이미지에서 `torch.cuda.is_available()`이 참이었다.
  - 시험: [test_dockerfile](../../../tests/unit/roboframework/services/test_dockerfile.py)이 두 이미지 모두 의존성 층과 우리 코드 층이 따로이고, 의존성 단계가 `src/`를 복사하지 않으며, `uv sync`가 모두 캐시 마운트를 쓰는지 본다.
  - `--locked`: `uv.lock`이 `pyproject.toml`과 맞지 않으면 빌드가 실패한다. 이미지는 잠금 파일대로만 설치한다.
  - `--no-dev`: 개발 의존성(pytest)을 넣지 않는다.
  - `--no-editable`: 엔진 패키지를 가상 환경 안에 복사해 설치한다. 실행 단계에 소스 트리가 없기 때문이다.
  - 가상 환경 위치는 `UV_PROJECT_ENVIRONMENT=/opt/venv`, Python은 기반 이미지의 것을 쓴다(`UV_PYTHON_DOWNLOADS=never`).
- 실행 단계는 같은 기반 이미지에 `/opt/venv`(의존성 층과 엔진 패키지 층)만 복사하고 `PATH` 앞에 `/opt/venv/bin`을 둔다. `PYTHONUNBUFFERED=1`로 로그가 바로 나가게 한다.
- 실행 단계에 라벨 `org.roboframework.project=roboframework`를 단다. 다시 빌드해 이름을 잃은 옛 이미지를 정리 도구가 이 프로젝트의 것으로 알아보게 하기 위해서다(16절).
- 실행 사용자는 root가 아닌 시스템 사용자 `roboframework`(UID·GID `10001`)다. 홈 디렉터리와 로그인 셸이 없다.
- `ENTRYPOINT`는 `python -m roboframework.services`이고 기본 `CMD`는 없다. 어느 서비스를 돌릴지는 Compose가 인자로 준다(6절).
- `.dockerignore`는 모든 파일을 빼고 `pyproject.toml`, `uv.lock`, `.python-version`, `src/roboframework/`, `rust/`만 넣는다(`__pycache__`와 `rust/target/`은 뺀다). 키 파일, `.venv/`, 데스크톱 앱 소스가 컨텍스트에 들어가지 않게 하기 위해서다.

## 4. Compose 구성

Compose 프로젝트 이름은 `roboframework`이고, 서비스는 `training`(학습)과 `inference`(추론) 둘이다. 두 서비스는 아래 설정을 함께 쓰고(YAML 앵커), `command`만 다르다. NVIDIA GPU와 NVIDIA Container Toolkit이 있는 컴퓨터에서만 뜬다. 없으면 Docker가 띄우기 전에 GPU를 줄 수 없다는 오류를 낸다.

| 설정 | 값 | 이유 |
| --- | --- | --- |
| `build` | 컨텍스트 `..`(저장소 루트), `dockerfile: deploy/Dockerfile`, `target: gpu` | 3절 |
| `image` | `${ROBOFRAMEWORK_GPU_IMAGE:-roboframework-gpu:local}` | 두 서비스와 실험이 같은 이미지를 쓴다. |
| `pull_policy` | `never` | 우리 이미지의 이름을 밖에 묻지 않는다(3절). `image`를 적은 다른 구성도 모두 같다. |
| `command` | `run training`, `run inference` | 6절 |
| `restart` | `unless-stopped` | 프로세스가 죽으면(종료 코드와 상관없이) Docker가 다시 띄운다. Docker 데몬이 다시 켜져도 다시 띄운다. 사용자가 `docker compose stop`으로 멈춘 것만 다시 띄우지 않는다. |
| `init` | `true` | Docker의 init 프로세스가 PID 1이 되어 신호를 서비스에 넘기고 좀비 프로세스를 거둔다. 서비스 프로세스가 죽으면 init도 끝나 컨테이너가 끝나고 재시작 정책이 적용된다. |
| `user` | `10001:10001` | root가 아닌 사용자로 돌린다(3절의 사용자와 같다). |
| `read_only` | `true` | 루트 파일 시스템을 읽기 전용으로 둔다. 쓰기는 `tmpfs`의 `/tmp`에만 한다. |
| `tmpfs` | `/tmp` | heartbeat 파일을 쓰는 곳 |
| `cap_drop` | `ALL` | 서비스는 리눅스 권한(capability)이 필요 없다. |
| `security_opt` | `no-new-privileges:true` | 실행 중에 권한이 늘지 않게 한다. |
| `environment` | `ROBOFRAMEWORK_HEARTBEAT_INTERVAL: ${ROBOFRAMEWORK_HEARTBEAT_INTERVAL:-10}`, `ROBOFRAMEWORK_DEVICE: cuda` | 간격은 5.1절. Compose를 실행하는 셸에서 바꿀 수 있다(통합 테스트가 짧게 줄인다). 장치를 `cuda`로 정해, GPU를 쓸 수 없으면 [장치 선택기](Models.md#128-장치-선택)가 CPU로 가지 않고 `DeviceError`를 낸다. |
| `deploy.resources.reservations.devices` | `driver: nvidia`, `count: all`, `capabilities: [gpu]` | 컴퓨터의 NVIDIA GPU를 모두 준다. |
| `healthcheck` | `python -m roboframework.services healthcheck`, `interval: 30s`, `timeout: 5s`, `retries: 3`, `start_period: 30s`, `start_interval: 1s` | heartbeat가 오래되면 컨테이너를 `unhealthy`로 표시한다(5.3절). 처음 30초는 1초마다 확인해 빨리 `healthy`가 된다. |
| `stop_grace_period` | `10s` | 멈춤 신호 뒤 이 시간 안에 끝나지 않으면 강제로 끝낸다. |
| `logging` | `json-file`, `max-size: 10m`, `max-file: 3` | 엔진이 오래 돌아도 로그가 디스크를 채우지 않게 한다. |

- 이 파일의 두 서비스에는 증권사·LLM 키를 넣지 않는다. `env_file`, `secrets`, 키를 담은 볼륨을 두지 않고 `environment`에는 heartbeat 간격과 장치만 둔다. 학습과 추론은 키가 필요 없기 때문이다.
- 포트를 열지 않고 볼륨을 붙이지 않는다. 서비스 사이의 통신과 데이터 위치는 아직 정하지 않았다. 네트워크는 Compose가 만드는 기본 네트워크 하나다.
- `unhealthy`가 되어도 Docker Compose는 컨테이너를 다시 띄우지 않는다. 다시 띄우는 것은 프로세스가 끝날 때뿐이다. 학습과 추론은 heartbeat를 쓰지 못하면 예외로 끝나므로(5.2절) 그때 재시작 정책이 적용된다. 수집은 끝나지 않고 `unhealthy`로 남는다.

실행 명령은 저장소 루트에서 다음과 같다.

```sh
docker compose -f deploy/compose.yaml up --build --detach --wait   # 이미지를 만들고 두 서비스를 띄운다
docker compose -f deploy/compose.yaml run --rm training gpu-check  # 컨테이너 안에서 GPU를 쓰는지 본다(6.1절)
docker compose -f deploy/compose.yaml ps                           # 상태와 health를 본다
docker compose -f deploy/compose.yaml logs -f                      # heartbeat 로그를 본다
docker compose -f deploy/compose.yaml down                         # 컨테이너와 네트워크를 지운다
```

### 4.1 수집 서비스

수집 서비스 `collection`은 파일을 따로 둔다. 키와 데이터 폴더가 필요한 것은 이 서비스뿐이라, 학습과 추론만 띄울 때 그 값을 요구하지 않고 키가 다른 컨테이너에 들어가지 않게 하기 위해서다. 학습 서비스를 이어받지(`extends`) 않고 설정을 모두 스스로 적는다. 이어받으면 GPU 요청과 GPU 이미지도 따라오기 때문이다. `restart`, `init`, `read_only`, `tmpfs`, `cap_drop`, `security_opt`, `healthcheck`, `logging`은 4절과 같고 아래가 다르다.

| 설정 | 값 | 이유 |
| --- | --- | --- |
| `build`, `image` | `target: collection`, `${ROBOFRAMEWORK_COLLECTION_IMAGE:-roboframework-collection:local}` | 작은 수집 이미지(3절). GPU를 요청하지 않아 GPU가 없는 컴퓨터와 Mac에서도 뜬다. |
| `command` | `run collection` | 6절 |
| `user` | `${ROBOFRAMEWORK_COLLECTION_USER:-10001:10001}` | Linux에서는 컨테이너 사용자가 데이터 폴더에 쓸 수 있어야 한다. 폴더 주인의 `<UID>:<GID>`를 준다. Docker Desktop(Mac)은 그대로 두면 된다. |
| `volumes` | `${ROBOFRAMEWORK_DATA_DIR}`을 `/data`에 `bind`로 붙임. 폴더가 없으면 만들지 않고 실패 | 받은 시세는 컨테이너가 사라져도 남아야 한다. |
| `environment` | heartbeat 간격, `ROBOFRAMEWORK_DATA_DIR=/data`, [8.1절](#81-설정)의 나머지 변수 | 데이터 폴더와 한국투자증권 키가 없으면 Compose가 띄우기 전에 오류를 낸다. 장치 변수는 없다. `ROBOFRAMEWORK_COLLECT`는 `.env`에 없으면 비워 넘겨 기본값을 서비스가 정한다. 기본값을 구성에 적으면 서비스가 사용자가 직접 적은 것과 구별하지 못해 DART 키가 없을 때 공시만 끄지 못하기 때문이다(8.1절). |
| `stop_grace_period` | `60s` | 받던 답은 바로 끊고(8.4) 쓰던 파일을 끝낸다. 보통 몇 초다. |

```sh
docker compose --env-file .env -f deploy/compose.collection.yaml up --build --detach --wait
docker compose --env-file .env -f deploy/compose.collection.yaml exec collection python -m roboframework.services status
docker compose --env-file .env -f deploy/compose.collection.yaml down
```

- 프로젝트 이름은 `roboframework-collection`이다. 학습·추론과 따로 띄우고 내린다.
- **컴퓨터를 다시 켜도 이어진다.** `restart: unless-stopped`라 Docker가 켜질 때 컨테이너를 다시 띄운다. 그러려면 Docker가 컴퓨터를 켤 때 켜져야 한다(`setup.sh`의 `docker_boot`, Ubuntu에서 `systemctl enable docker`). `docker compose stop`이나 `down`으로 멈춘 것은 다시 띄우지 않는다. 다시 띄우면 [8.2절](#82-때)대로 꺼져 있는 동안 지난 것을 바로 받는다.
- **Ubuntu에서 데이터 폴더의 주인**: 컨테이너 사용자가 폴더 주인과 같아야 쓸 수 있고, 새로 쓴 파일도 사용자의 것이 된다. `.env`에 `ROBOFRAMEWORK_COLLECTION_USER=<id -u>:<id -g>`(예: `1000:1000`)를 적는다. `setup.sh`가 다르면 경고한다([9.1절](#91-확인하는-것)). 폴더의 권한은 주인이 쓸 수 있으면 되고 다른 사용자에게 열 필요가 없다. 토큰 파일은 시세 구현이 주인만 읽게 쓴다([8.5절](#85-상태-파일과-잠금)). Mac의 Docker Desktop은 주인을 맞춰 주므로 적지 않아도 된다.
- 2026-12-20에 Ubuntu 24.04에서 이 구성을 `ROBOFRAMEWORK_COLLECTION_USER=1000:1000`으로 띄워 healthy와 수집을 확인했다(E530. 이미지를 둘로 나누기 전의 `roboframework-engine:local`). 나눈 뒤의 수집 이미지로는 `status`까지만 띄워 보았다. 통합 테스트([7.2절](#72-컨테이너-통합-테스트))도 수집 서비스는 계속 돌리지 않는다. 돌리면 실제 서버를 부르기 때문이다.

#### 4.1.1 키 저장소 붙이기

키를 `.env`에서 [키 저장소](EngineSecrets.md)로 옮기고(S45) 수집용 저장소를 나눈 뒤([4.1.2절](#412-서비스마다-나눈-키-저장소))에는 덧붙임 구성 [deploy/compose.collection.secrets.yaml](../../../deploy/compose.collection.secrets.yaml)을 함께 준다. 이 파일은 `collection` 서비스에 열쇠 파일과 **수집용 저장 파일**을 붙이는 것만 더한다. 서비스는 키를 [get_secret](EngineSecrets.md#5-키를-읽는-한-곳)으로 읽어 저장 파일의 값을 먼저 쓰고, 없으면 같은 이름의 환경 변수를 쓴다([8.1절](#81-설정)).

```sh
docker compose --env-file .env -f deploy/compose.collection.yaml -f deploy/compose.collection.secrets.yaml up --build --detach --wait
```

| 호스트 파일 | 호스트 경로(바꾸는 변수, 기본값) | 컨테이너 경로 | 붙이는 방법 |
| --- | --- | --- | --- |
| 열쇠 파일 | `ROBOFRAMEWORK_SECRETS_KEY_FILE`, 없으면 `${XDG_CONFIG_HOME:-$HOME/.config}/roboframework/secrets.key` | `/run/roboframework/secrets.key` | `bind`, **읽기 전용**, 없으면 만들지 않고 실패 |
| 수집용 저장 파일 | `ROBOFRAMEWORK_COLLECTION_SECRETS_FILE`, 없으면 `${XDG_DATA_HOME:-$HOME/.local/share}/roboframework/secrets-collection.json` | `/run/roboframework/secrets.json` | 같음 |

- **나눈 까닭**: Compose는 없는 파일을 붙이지 않는 선택이 없다. 기본 구성에 붙이면 키 저장소가 없는 컴퓨터(아직 옮기지 않았거나 `.env`로만 돌리는 컴퓨터)에서 수집이 뜨지 않는다. 그래서 기본 구성은 붙이지 않고 환경 변수만 읽으며, 옮긴 컴퓨터만 덧붙임 구성을 준다. `setup.sh`가 키 저장소를 찾으면 이 명령을 알린다([9.1절](#91-확인하는-것)).
- **경로 변수의 뜻**: `.env`나 셸의 `ROBOFRAMEWORK_SECRETS_KEY_FILE`, `ROBOFRAMEWORK_COLLECTION_SECRETS_FILE`은 Compose가 호스트 경로를 셈할 때만 쓴다. 컨테이너에는 4.1절대로 컨테이너 경로(`ROBOFRAMEWORK_SECRETS_KEY_FILE`, `ROBOFRAMEWORK_SECRETS_FILE`)가 들어간다. 열쇠 파일의 변수 이름은 키 보관의 경로 변수([키 보관 설계 3.1절](EngineSecrets.md#31-경로))와 같아 컨테이너 없이 돌 때와 같은 열쇠를 가리킨다. 저장 파일은 서비스마다 다른 파일이라 변수 이름이 다르다(4.1.2). 값은 절대 경로로 적는다(`~`는 Compose가 풀지 않을 수 있다).
- **사용자**: 열쇠 파일은 주인만 읽을 수 있어야 한다(권한 `600`. 넓으면 키 보관이 거부한다). 그래서 컨테이너는 열쇠 파일의 주인과 같은 UID로 돌아야 한다. 수집 컨테이너의 사용자 `ROBOFRAMEWORK_COLLECTION_USER`(4.1절)를 데이터 폴더와 열쇠 파일의 주인인 `<id -u>:<id -g>`로 적는다. Ubuntu에서 다르면 `setup.sh`가 경고한다. Mac의 Docker Desktop은 주인을 맞춰 준다(확인하지 못함).
- **이미지에 넣지 않는다.** 두 파일은 실행할 때 붙이기만 하고, `.dockerignore`가 저장소 밖의 파일과 `.env`를 빌드 컨텍스트에 넣지 않는다(3절).
- 읽기 전용이라 컨테이너는 키를 바꾸지 못한다. 키를 넣고 지우는 것은 컨테이너 밖에서 `python -m roboframework.secrets`로 한다. 저장소는 읽을 때마다 파일을 새로 읽지만, 수집 설정은 켤 때 한 번 읽으므로 키를 바꾸면 컨테이너를 다시 띄운다.
- 저장 파일은 붙였는데 열쇠 파일이 맞지 않거나 읽을 수 없으면 서비스가 설정 오류(`2`)로 끝나고 재시작 정책으로 다시 뜨기를 되풀이한다. 로그에는 키 이름과 경로만 나온다.
- **숙제와 실험, 학습·추론, 목표 서비스에는 붙이지 않는다.** 이 서비스들은 키를 읽지 않기 때문이다(4절, 4.2절, 12.5절, 13.7절). 키가 필요한 서비스가 생기면 그 서비스의 덧붙임 구성과 저장 파일을 같은 방법으로 둔다.
- 확인하지 못한 것: 실제 키 저장소를 붙여 수집을 띄우는 것(통합 테스트는 구성만 검사한다, 7.2절), Mac Docker Desktop의 파일 권한.

#### 4.1.2 서비스마다 나눈 키 저장소

컨테이너마다 그 서비스가 쓰는 키만 든 저장 파일을 붙인다(사용자 결정 E901, 반려 E902). 컨테이너 하나가 뚫려도 다른 서비스의 키는 그 안에 없게 하기 위해서다. 열쇠 파일은 하나를 함께 쓴다. 열쇠로 풀 수 있는 것은 붙인 저장 파일에 든 값뿐이기 때문이다.

| 서비스 | 저장 파일에 드는 이름 | 호스트 경로(바꾸는 변수, 기본값) | 덧붙임 구성 |
| --- | --- | --- | --- |
| 수집(`collection`) | `KIS_APP_KEY`, `KIS_APP_SECRET`, `DATA_GO_KR_API_KEY`, `DART_API_KEY`(공시 수집. 없으면 기본값으로 켠 공시만 꺼진다, 8.1절) | `ROBOFRAMEWORK_COLLECTION_SECRETS_FILE`, 없으면 `${XDG_DATA_HOME:-$HOME/.local/share}/roboframework/secrets-collection.json` | [compose.collection.secrets.yaml](../../../deploy/compose.collection.secrets.yaml) |
| 매매(`trading`) | `KIS_PAPER_APP_KEY`, `KIS_PAPER_APP_SECRET`, `KIS_PAPER_ACCOUNT_NO`, `SUPABASE_PUBLISHABLE_KEY`(투자 이력 올리기, 13.8. 없으면 올리기만 실패한다), `SUPABASE_EMAIL`, `SUPABASE_PASSWORD`(저절로 다시 로그인하기, 13.9. 없으면 로그인이 풀렸을 때 `check-session`이 `needs_password`를 내고 텔레그램으로 사람이 할 일을 알린다. 매매는 그대로다) | `ROBOFRAMEWORK_TRADING_SECRETS_FILE`, 없으면 같은 폴더의 `secrets-trading.json` | [compose.trading.secrets.yaml](../../../deploy/compose.trading.secrets.yaml) |
| 실시간 호가(`realtime`) | `KIS_APP_KEY`, `KIS_APP_SECRET`(실전 키, 시세만 받는다. S79), 모의 세션을 켜면 `KIS_PAPER_APP_KEY`, `KIS_PAPER_APP_SECRET` | `ROBOFRAMEWORK_REALTIME_SECRETS_FILE`, 없으면 같은 폴더의 `secrets-realtime.json` | [compose.realtime.secrets.yaml](../../../deploy/compose.realtime.secrets.yaml) |
| 텔레그램 봇(`telegram`) | `TELEGRAM_BOT_TOKEN` | `ROBOFRAMEWORK_TELEGRAM_SECRETS_FILE`, 없으면 같은 폴더의 `secrets-telegram.json` | 같음 |
| 피드백(`feedback`, 켤 때만) | `GEMINI_API_KEY`(유료 LLM 키 하나. 증권사 키와 텔레그램 토큰은 넣지 않는다) | `ROBOFRAMEWORK_FEEDBACK_SECRETS_FILE`, 없으면 같은 폴더의 `secrets-feedback.json` | [compose.trading.feedback.yaml](../../../deploy/compose.trading.feedback.yaml)(13.12) |
| 목표(`targets`) | 없음(붙이지 않음) | | |
| 실전 매매(**켜지 않음**) | `KIS_LIVE_ORDER_APP_KEY`, `KIS_LIVE_ORDER_APP_SECRET`, `KIS_LIVE_ORDER_ACCOUNT_NO`([LIVE_ORDER_NAMES](../../../src/roboframework/services/secret_split.py#LIVE_ORDER_NAMES)). 이 셋만 든다 | 실전의 환경 변수 파일의 `ROBOFRAMEWORK_SECRETS_FILE`(기본값 없음). 이름은 `secrets-trading-live.json` | [compose.trading-live.yaml](../../../deploy/compose.trading-live.yaml)(13.15.1). 다른 구성은 쓰지 않는다 |

나눈 저장 파일은 `import-env`로 키를 옮겨 둔 기존 저장소(`ROBOFRAMEWORK_SECRETS_FILE`, 없으면 `secrets.json`)에서 [split_secrets](../../../src/roboframework/services/secret_split.py#split_secrets)로 만든다. 저장소 루트에서 리드가 돌린다.

```sh
uv run python -m roboframework.services split-secrets --to "$HOME/.local/share/roboframework/secrets-collection.json" KIS_APP_KEY KIS_APP_SECRET DATA_GO_KR_API_KEY DART_API_KEY
uv run python -m roboframework.services split-secrets --to "$HOME/.local/share/roboframework/secrets-trading.json" KIS_PAPER_APP_KEY KIS_PAPER_APP_SECRET KIS_PAPER_ACCOUNT_NO SUPABASE_PUBLISHABLE_KEY SUPABASE_EMAIL SUPABASE_PASSWORD
uv run python -m roboframework.services split-secrets --to "$HOME/.local/share/roboframework/secrets-telegram.json" TELEGRAM_BOT_TOKEN
uv run python -m roboframework.services split-secrets --to "$HOME/.local/share/roboframework/secrets-feedback.json" GEMINI_API_KEY   # 피드백을 켤 때만(13.12)
uv run python -m roboframework.services split-secrets --to "$HOME/.local/share/roboframework/secrets-realtime.json" KIS_APP_KEY KIS_APP_SECRET KIS_PAPER_APP_KEY KIS_PAPER_APP_SECRET
```

- 값을 화면에 내지 않는다. 이름마다 `copied <이름>`, 기존 저장소에 없으면 `not stored <이름>`(그 키는 환경 변수로 넘겨야 한다)을 출력한다. 나눈 저장소에 있던 이름 가운데 적지 않은 이름과, 적었지만 기존 저장소에 없는 이름(`not stored`)은 지우고 `removed <이름>`을 출력한다. 기존 저장소에서 지운 키의 옛 값이 나눈 저장소에 남지 않게 하기 위해서다. 그래서 다시 돌리면 나눈 저장소가 기존 저장소에 있는, 적은 이름들과 같아진다.
- 매매용 파일의 `SUPABASE_EMAIL`, `SUPABASE_PASSWORD`가 `not stored`이면 세션이 살아 있는 동안은 그대로 올리고, 세션이 풀리면 저절로 다시 로그인하지 못해 `check-session`이 `needs_password`를 낸다([주문 구성 요소 설계 9.7.8](EngineTrading.md#978-저절로-다시-로그인하기), 13.9). 키 보관소에 넣는 명령은 13.9에 있다.
- 같은 열쇠 파일(`ROBOFRAMEWORK_SECRETS_KEY_FILE`, 없으면 XDG 기본 경로)로 암호화한다. 나눈 파일은 주인만 읽고 쓴다(`600`).
- `--to`가 기존 저장소와 같은 파일이면, 열쇠나 저장소를 쓸 수 없으면 `2`로 끝난다. 출력에는 이름과 경로만 있다.
- **실전 주문용 키**(M7-T4의 4단계, [실전 절차 설계 4.5](EngineLive.md#45-키))는 이름이 `secrets-trading-live.json`([LIVE_STORE_NAME](../../../src/roboframework/services/secret_split.py#LIVE_STORE_NAME))인 파일에만 나눈다. 명령을 잘못 쳐 수집이나 모의 매매의 컨테이너에 실전 키가 들어가는 길을 막기 위해서다.
  - `KIS_LIVE_ORDER_`로 시작하는 이름을 다른 파일로 나누려 하거나, 실전 파일에 셋이 아닌 이름을 적으면(모자라도, 다른 키가 섞여도) 아무것도 쓰지 않고 `2`로 끝난다. 링크로 이어진 파일도 거절한다.
  - 셋 가운데 하나라도 기존 저장소에 없으면 파일을 만들지 않는다. 이미 있던 파일이면 든 셋을 모두 지운다. 짝이 맞지 않는 키로 도는 일이 없게 하기 위해서다. 셋을 쓰거나 지울 때는 [SecretStore.replace_all](../../../src/roboframework/secrets/store.py#SecretStore.replace_all)로 파일을 한 번만 바꾼다. 그래서 새 키로 바꾸다 끊겨도 파일에는 옛 셋이나 새 셋만 있거나 아무것도 없다. 같은 이름의 환경 변수는 보지 않는다.
  - 명령은 `split-secrets --to "$HOME/.local/share/roboframework/secrets-trading-live.json" KIS_LIVE_ORDER_APP_KEY KIS_LIVE_ORDER_APP_SECRET KIS_LIVE_ORDER_ACCOUNT_NO`다. **지금은 돌리지 않는다.** 실전 키를 넣는 때는 [켜는 차례](EngineLive.md#5-켜는-차례)가 정한다.
  - 기존 저장소에 실전 키를 넣은 뒤에는 기존 저장소를 컨테이너에 붙이지 않는다. 아래의 "되돌리기"가 그렇게 하므로 그 뒤로는 쓰지 않는다.
- 기존 저장소는 바꾸지 않는다. 엔진을 컨테이너 없이 돌릴 때 계속 쓴다. 키를 바꾸면 기존 저장소를 고친 뒤 이 명령을 다시 돌리고 컨테이너를 다시 띄운다.

**이미 `secrets.json`을 붙여 돌던 수집을 옮기는 차례**(반려 E907). 덧붙임 구성의 수집용 저장 파일 기본값이 `secrets.json`에서 `secrets-collection.json`으로 바뀌었으므로, 그 파일 없이 다시 띄우면 Compose가 없는 파일을 붙이지 못해 수집이 뜨지 않는다. 다시 띄우기(`up`, 새 버전으로 바꾸기, 컴퓨터를 다시 켠 뒤 `up`) 전에 아래를 한다. `setup.sh`는 `secrets.json`은 있는데 수집용 저장 파일이 없으면 이 차례를 알린다([9.6절](#96-키-저장소로-옮기기)).

1. 수집용 저장 파일을 만든다. 위의 첫 명령(`--to …/secrets-collection.json KIS_APP_KEY KIS_APP_SECRET DATA_GO_KR_API_KEY DART_API_KEY`)이다.
2. 출력에서 `copied` 줄의 이름을 본다. `KIS_APP_KEY`, `KIS_APP_SECRET`과 일봉·저녁 일봉을 켰으면 `DATA_GO_KR_API_KEY`가 `copied`여야 한다. 그중 `not stored`가 있으면 그 키는 `.env`에 있어야 수집이 뜬다. 공시를 받으려면 `DART_API_KEY`도 `copied`여야 한다. `not stored`이고 `.env`에도 없으면 수집은 뜨고 기본값으로 켠 공시만 꺼진다(8.1절).
3. 다시 띄우고 `healthy`인지 본다.
   ```sh
   docker compose --env-file .env -f deploy/compose.collection.yaml -f deploy/compose.collection.secrets.yaml up --build --detach --wait
   docker compose --env-file .env -f deploy/compose.collection.yaml logs --tail 50 collection
   ```
4. **되돌리기**: 3이 실패하면(뜨지 않거나, 로그에 키 이름을 담은 설정 오류가 나며 다시 뜨기를 되풀이함) `.env`에 `ROBOFRAMEWORK_COLLECTION_SECRETS_FILE=<옛 secrets.json의 절대 경로>`를 적고 3의 명령으로 다시 띄운다. 그러면 전처럼 모든 키가 든 저장소를 붙인다(실전 주문용 키를 넣은 저장소면 하지 않는다). 까닭을 고치고 1~3을 다시 한 뒤 그 줄을 지운다.

### 4.2 실험

[실험 명령](Engine.md#2-패키지-구조) `python -m roboframework.experiments`를 GPU 이미지에서 한 번 돌리는 구성이다. [deploy/compose.experiments.yaml](../../../deploy/compose.experiments.yaml)에 서비스 `experiments` 하나를 둔다. 실험은 끝나면 끝나는 명령이라 `up`이 아니라 `run --rm`으로 돌린다.

| 설정 | 값 | 이유 |
| --- | --- | --- |
| `build`, `image` | `target: gpu`, `${ROBOFRAMEWORK_GPU_IMAGE:-roboframework-gpu:local}` | 학습·추론과 같은 이미지(3절) |
| `entrypoint` | `python -m roboframework.experiments` | 명령 뒤의 인자가 실험 명령의 인자다. |
| `restart` | `no` | 끝나면 다시 띄우지 않는다. |
| `user` | `${ROBOFRAMEWORK_COLLECTION_USER:-10001:10001}` | 시도 기록에 쓴 파일이 사용자의 것이 되도록 수집과 같은 값(폴더 주인)을 쓴다. |
| `read_only`, `tmpfs`, `cap_drop`, `security_opt`, `init`, `logging` | 4절과 같음 | |
| `volumes` | `${ROBOFRAMEWORK_DATA_DIR}` → `/data` **읽기 전용**, `${ROBOFRAMEWORK_EXPERIMENTS_DIR}` → `/experiments` **읽기 전용**, `${ROBOFRAMEWORK_JOURNAL_DIR}` → `/journal` 쓰기. 모두 `bind`이고 폴더가 없으면 만들지 않고 실패 | 실험은 시세를 읽기만 한다. 실험 파일과 연구 설정 파일도 읽기만 한다. 시도 기록만 쓴다. 셋 중 하나라도 정하지 않으면 Compose가 띄우기 전에 오류를 낸다. |
| `environment` | `ROBOFRAMEWORK_DEVICE: ${ROBOFRAMEWORK_DEVICE:-cuda}` | GPU를 쓸 수 없으면 CPU로 가지 않고 `DeviceError`로 끝난다(종료 코드 `2`). CPU로 돌리려면 사람이 `ROBOFRAMEWORK_DEVICE=cpu`를 준다. 키는 넣지 않는다. |
| `deploy.resources.reservations.devices` | 4절과 같음 | GPU를 요청한다. |

```sh
# 저장소 루트에서. 컨테이너 안의 경로(/data, /experiments, /journal)를 인자로 준다.
E="docker compose --env-file .env -f deploy/compose.experiments.yaml run --rm experiments"
$E ranking --journal-dir /journal --settings /experiments/<설정 파일>
$E run --journal-dir /journal --settings /experiments/<설정 파일> --data-dir /data \
  --reason '<까닭>' /experiments/<실험 파일>
```

- `.env`에 `ROBOFRAMEWORK_EXPERIMENTS_DIR`(실험 파일과 연구 설정 파일이 있는 폴더)과 `ROBOFRAMEWORK_JOURNAL_DIR`(시도 기록 폴더, 보통 `<저장소>/private/experiments/journal`)을 절대 경로로 적는다. 시도 기록 폴더가 실험 폴더 안에 있어도 된다. 컨테이너에서는 `/journal`로 따로 붙으므로 그 안에만 쓸 수 있다.
- 시도 기록은 한 벌만 쓴다([10.3절](#103-옮긴-뒤)). 같은 시도 기록을 컨테이너와 컨테이너 밖에서 함께 쓰지 않는다.
- 2026-12-20에 이 컴퓨터(RTX 5070 Ti)에서 빈 시도 기록으로 `ranking`을 돌리고, `/data`와 `/experiments`에 쓰지 못하고 `/journal`에 쓴 파일의 주인이 `1000:1000`인 것을 확인했다. 실제 시세로 `run`을 돌려 보지는 않았다([11절](#11-확인하지-못한-것과-ubuntu에서-확인하는-순서)).

## 5. 서비스 실행기

서비스 실행기는 [roboframework.services.runner](../../../src/roboframework/services/runner.py) 모듈이다. 컨테이너 안에서 서비스 하나를 돌리고, 살아 있음을 알리고, 멈춤 신호를 받으면 끝낸다.

### 5.1 서비스 종류와 설정

- [ServiceRole](../../../src/roboframework/services/runner.py#ServiceRole)은 서비스 종류다. 문자열 열거형(`StrEnum`)이고 값은 `TRAINING = "training"`, `INFERENCE = "inference"`, `COLLECTION = "collection"`, `HOMEWORK = "homework"`([12절](#12-숙제-서비스)), `TARGETS = "targets"`([13.7절](#137-목표-서비스)), `TRADING = "trading"`([13절](#13-매매-서비스)), `TELEGRAM = "telegram"`([14절](#14-텔레그램-봇-서비스)), `REALTIME = "realtime"`([15절](#15-실시간-호가-서비스)) 여덟이다. 값이 Compose의 `command` 인자와 같다.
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
- `work`를 다른 스레드에서 돌리는 것은 몇 시간 걸리는 수집과 숙제 중에도 heartbeat가 끊기지 않게 하기 위해서다.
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
| `run <training\|inference\|collection\|homework\|targets\|trading\|telegram\|realtime>` | 로그를 표준 출력에 INFO로 내보내도록 설정하고(`<시각> <수준> <로거> <메시지>`), 환경 변수에서 설정을 읽어 [run_service](../../../src/roboframework/services/runner.py#run_service)를 돌린다. `stop`이 `None`이면 새 이벤트를 만들고 [install_stop_handlers](../../../src/roboframework/services/cli.py#install_stop_handlers)로 신호 처리기를 단다. | `run_service`의 결과(`0`, 할 일이 죽었으면 `1`). 설정이 잘못되면 오류를 로그에 남기고 `2`. 수집에서 같은 데이터 폴더를, 숙제에서 같은 숙제 폴더를, 봇에서 같은 텔레그램 폴더를, 실시간 호가에서 같은 데이터 폴더의 실시간 잠금을 다른 서비스가 쓰고 있으면 `3` |
| `healthcheck` | 환경 변수에서 설정을 읽어 [is_heartbeat_fresh](../../../src/roboframework/services/runner.py#is_heartbeat_fresh)로 heartbeat 파일을 `heartbeat_max_age`로 확인한다. | 살아 있으면 `0`, 아니면 `1`. 설정이 잘못되면 `2` |
| `status` | 수집의 상태를 표준 출력에 적고, 시도 기록 폴더가 정해져 있으면 숙제의 상태를 더한다([8.6절](#86-상태-보기), [12.4절](#124-상태-파일-잠금-상태-보기)). 키가 필요 없고 공급원을 부르지 않으며, 서비스가 도는 중에도 된다. | `0`. 설정이 잘못되면 `2` |
| `paper-check --day <날짜> --phase <order\|close> --trading-dir <폴더>` | 모의 계좌의 저장 기록으로 주문이나 정산의 결과를 읽는다([13.8.1절](#1381-모의매매-결과-확인)). | 통과 `0`, 확인된 실패 `1`, 잘못된 인자 `2`, 확인 대기 `3`, 주문 건너뜀 `4` |
| `book homework (--at "YYYY-MM-DD HH:MM" \| --cancel <이름>)` | 숙제를 한 번 돌릴 때를 한국 시각으로 예약하고 회차 이름을 표준 출력에 내거나, 예약을 지운다([12.6절](#126-일회성-예약)). 키가 필요 없고, 숙제 서비스가 도는 중에도 된다. | `0`(같은 시각의 예약이 있어도 `0`). 시각이나 설정이 틀리거나, 예약 파일이 깨졌거나, 지울 이름이 없으면 `2` |
| `split-secrets --to <파일> <이름>…` | 기존 키 저장소에서 적은 이름만 골라 서비스용 저장 파일을 만든다([4.1.2절](#412-서비스마다-나눈-키-저장소)). 값은 출력하지 않는다. | `0`(없는 이름이 있어도). 같은 파일이거나, 열쇠·저장소를 쓸 수 없거나, 실전 주문용 키의 자리가 틀리면 `2` |
| `engine-api <check\|run> [--env-file <파일>] [--port <번호>] [--json]` | 엔진 API를 띄울 수 있는지 매매 컨테이너와 견주어 보거나(`check`), 확인한 뒤 띄운다(`run`). 데스크톱 앱이 부른다(17절). | 17.3절 |
| `engine-api <install\|update\|status\|uninstall>` | 엔진 API를 앱과 따로 켜 두는 사용자 systemd 서비스를 깔고, 새 판으로 바꾸고, 보고, 지운다(19절). 저장소에서 부른다. | 19.3절 |
| `live-check [--paper-env-file <파일>] [--live-env-file <파일>]` | 모의와 실전의 설정을 나란히 놓고 폴더, 저장 파일, 구성의 이름이 겹치지 않는지 본다. 아무것도 쓰거나 만들지 않는다(13.14절). | 통과 `0`, 문제 `1`, 인자가 틀림 `2`, 모름 `3`, 준비되지 않음 `4` |
| `docker-cleanup <preview\|run\|status\|enable\|disable\|apply> [--json]` | 호스트에서 쓰지 않는 Docker 이미지와 빌드 캐시를 정리하거나 그 예약과 상태를 다룬다(16절). | 됨 `0`, docker나 systemctl이 없거나 실패 `1`, 설정이 틀림 `2` |
| `agents <install [--dry-run]\|status\|stop\|uninstall\|run <이름>\|quiet> [--json]` | 에이전트의 사용자 systemd timer를 설치하거나(미리 보기 포함) 보고, 멈추고, 지운다. `run`과 `quiet`는 단위가 부른다(18절). | 됨 `0`, systemctl이 없거나 실패 `1`, 환경이 틀림 `2`. `run`은 에이전트의 종료 코드 |
| `gpu-check [--json]` | PyTorch와 XGBoost가 NVIDIA GPU에서 정말 계산하는지 확인해 표준 출력에 적는다([6.1절](#61-gpu-확인)). `--json`이면 JSON 하나를 쓴다. | 둘 다 GPU를 쓰면 `0`, 하나라도 못 쓰면 `1` |

- 수집에 쓰는 모듈은 `run collection`과 `status`에서만, 학습 라이브러리는 `gpu-check`에서만 가져온다. 다른 서비스와 30초마다 도는 `healthcheck`가 Parquet 라이브러리나 PyTorch를 올리지 않게 하기 위해서다. 그래서 수집 이미지에서도 `gpu-check` 밖의 명령은 모두 된다.
- 명령이 없거나 모르는 명령·서비스 이름이면 `argparse`가 사용법을 출력하고 `SystemExit(2)`를 낸다.
- [install_stop_handlers](../../../src/roboframework/services/cli.py#install_stop_handlers)`(stop: threading.Event) -> None`은 `SIGTERM`과 `SIGINT`를 받으면 `stop`을 설정하는 처리기를 단다. `docker compose stop`과 `down`이 보내는 `SIGTERM`에 서비스가 정상 종료(`0`)하게 하기 위해서다. 주 스레드에서만 부를 수 있다(`signal.signal`의 제약).
- 테스트는 `environ`과 `stop`을 넘겨 실제 환경 변수와 신호 처리기를 건드리지 않는다.

### 6.1 GPU 확인

[roboframework.services.gpu_check](../../../src/roboframework/services/gpu_check.py)가 컨테이너(또는 컨테이너 밖의 이 컴퓨터) 안에서 학습 라이브러리가 GPU로 계산하는지 확인한다. 드라이버에 GPU가 보이는 것만으로는 모자라다. 라이브러리의 CUDA 판이 드라이버와 맞지 않거나, 라이브러리에 그 GPU 세대의 커널이 없으면 계산할 때에야 실패하거나 조용히 CPU로 가기 때문이다.

```sh
docker compose -f deploy/compose.yaml run --rm training gpu-check          # 컨테이너 안에서
uv run --extra cnn --extra trees python -m roboframework.services gpu-check   # 컨테이너 밖에서
```

- [GpuResult](../../../src/roboframework/services/gpu_check.py#GpuResult)는 라이브러리 이름(`library`), GPU를 쓰는지(`usable`), 쓰는 GPU나 쓸 수 없는 까닭(`detail`)을 담는 바꿀 수 없는 데이터 클래스다.
- [check_torch](../../../src/roboframework/services/gpu_check.py#check_torch)`() -> GpuResult`: [장치 선택기](Models.md#128-장치-선택)에 `cuda`를 요청한 뒤, 작은 텐서를 GPU에 만들어 내적을 계산하고 결과가 GPU에 있으며 값이 맞는지 본다. 되면 PyTorch와 CUDA의 판, GPU 이름과 compute capability를 적는다.
- [check_xgboost](../../../src/roboframework/services/gpu_check.py#check_xgboost)`() -> GpuResult`: 장치 선택기에 `cuda`를 요청한다. 장치 선택기가 새 프로세스에서 GPU에 작은 학습을 시키고, XGBoost가 경고만 하고 CPU로 바꾸었으면 쓸 수 없다고 답한다.
- 쓸 수 없으면 예외(`DeviceError`, 라이브러리가 없으면 `ImportError`, PyTorch의 CUDA 오류 `RuntimeError`)의 첫 줄을 `detail`에 담는다. 키가 들어갈 일이 없는 명령이다.
- [run_checks](../../../src/roboframework/services/gpu_check.py#run_checks)`(checks=None) -> list[GpuResult]`는 `CHECKS`(PyTorch, XGBoost의 차례)를 모두 한다. 하나가 실패해도 나머지를 한다. PyTorch를 먼저 보는 것은 XGBoost로 계산한 프로세스에서 PyTorch가 계산하면 프로그램이 죽을 수 있기 때문이다([엔진 설계 1.3절](Engine.md#13-xgboost와-pytorch를-한-프로세스에서-쓰지-않는다)). XGBoost의 학습은 새 프로세스에서 하므로 이 프로세스에서는 둘 다 가져오기만 한다.
- [describe](../../../src/roboframework/services/gpu_check.py#describe)`(results, *, as_json=False) -> str`: 라이브러리마다 `<이름>: GPU를 쓴다. <detail>`이나 `<이름>: GPU를 쓸 수 없다. <detail>` 한 줄, 끝에 `모두 GPU를 쓴다.`나 `GPU를 쓸 수 없는 것이 있다. CPU로 바꾸지 않았다.`를 쓴다. JSON은 `{"usable": <bool>, "checks": [{"library", "usable", "detail"}]}`이다.
- 2026-12-20에 이 컴퓨터(Ubuntu 24.04, RTX 5070 Ti, 드라이버 595.99)의 GPU 이미지 안에서 `PyTorch 2.15.0+cu132, CUDA 13.2, compute capability 12.0`과 `XGBoost 3.4.1`이 모두 GPU를 썼다. GPU를 주지 않은 컨테이너에서는 둘 다 쓸 수 없다고 적고 `1`로 끝났다.

## 7. 테스트

### 7.1 단위 테스트

단위 테스트는 `tests/unit/roboframework/services/` 아래에 있다. 시계와 `stop`을 주입하고 heartbeat 파일은 pytest의 임시 폴더에 쓴다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [test_runner](../../../tests/unit/roboframework/services/test_runner.py) | 5.1 설정 읽기(기본값·환경 변수 값, 잘못된 간격·빈 경로는 `ValueError`), 5.2 서비스 실행(로그와 heartbeat를 남기고 `0`, heartbeat를 쓰지 못하면 `OSError`이지만 할 일이 있으면 계속함, 할 일이 끝나기를 기다림, 할 일이 죽으면 `1`), 5.3 heartbeat(쓰고 읽기, 없는 파일·깨진 내용·시간대 없음·오래됨·미래는 `False`, 두 함수 모두 시간대 없는 `now`는 `ValueError`) |
| [test_cli](../../../tests/unit/roboframework/services/test_cli.py) | 6절 `run`(정상 `0`, 잘못된 설정 `2`), `healthcheck`(살아 있음 `0`, 없음 `1`, 잘못된 설정 `2`), 모르는 명령·서비스는 `SystemExit(2)`, 신호 처리기가 `stop`을 설정함, `run collection`의 설정 오류와 겹쳐 켜기, 기본값에서 DART 키가 없으면 공시만 끄고 뜨며 로그를 남김, 직접 켠 공시의 키가 없으면 `2`, `status`(키 없이 꺼진 공시 표시) |
| [test_compose_files](../../../tests/unit/roboframework/services/test_compose_files.py) | 3절: 이미지를 쓰는 모든 구성에 `pull_policy: never`가 있고(블록 꼴과 한 줄 꼴 모두), 구성·설치 스크립트·이 문서의 `docker run`과 `docker create`가 우리 이미지에 `--pull never`를 준다 |
| [test_live_check](../../../tests/unit/roboframework/services/test_live_check.py) | 13.14 두 계좌의 설정 확인(지어낸 설정과 임시 폴더): 통과, 같은 폴더·안에 든 폴더·링크·하드 링크·다른 자리에 붙인 폴더, 빠짐·없음·상대 경로·느슨한 권한, 모름의 종료 코드, 준비되지 않음, 키의 값과 틀린 값이 출력에 없음, 아무것도 바꾸지 않음, 구성의 경로 변수를 모두 앎, 붙인 자리의 목록(`/proc`)이 없으면 모름으로 막음. 통과를 보는 시험 12개와 틀린 바이트의 파일 이름은 Linux에서만 돈다. Mac에서는 이 확인이 늘 모름이기 때문이다 |
| [test_docker_cleanup](../../../tests/unit/roboframework/services/test_docker_cleanup.py) | 16절 Docker 정리(가짜 docker와 systemctl): 쓰는 이미지(도는 것과 멈춘 것), 이름 있는 이미지, 라벨 없는 이미지, 다른 라벨의 이미지를 필터가 틀려도 지우지 않음, `--force`와 prune·볼륨 명령을 쓰지 않음, 끔이면 docker를 부르지 않고 `disabled`를 적음, 미리 보기는 지우지 않고 기록하지 않음, 빌드 캐시는 켰을 때만 날수로 지움, docker가 없거나 컨테이너 목록이 실패하면 지우지 않고 `1`, 지우기 거절과 캐시 실패는 `partial`, 틀린 설정은 `2`이고 아무것도 부르지 않음, 켜기·끄기·맞추기가 이 도구의 단위 두 개만 쓰고 지움(같은 폴더의 다른 단위는 그대로), 켜기 실패는 설정을 켜지 않음, Mac은 `1`, 설정이 깨져도 끄기는 예약만 지우고 파일은 그대로, 설정을 읽거나 쓰지 못하면 `2`(쓰지 못하면 예약도 지움), 꺼져 있으면 미리 보기가 지우지 않는다고 밝힘, Dockerfile의 라벨. 가짜는 [env](../../../tests/unit/roboframework/services/test_docker_cleanup.py#env)(임시 홈 폴더)와 [docker](../../../tests/unit/roboframework/services/test_docker_cleanup.py#docker) 픽스처다. |
| [test_agent_schedule](../../../tests/unit/roboframework/services/test_agent_schedule.py) | 18절 에이전트 예약(임시 홈 폴더와 가짜 systemctl, 진짜 systemd에 설치하지 않음): 단위 파일의 형식(절과 키, `KillMode=control-group`, `Persistent=false`, 시간대, `systemd-analyze calendar`가 있으면 읽힘), 예약표의 때와 `OnCalendar`가 같음, 07:00~09:10과 장중에는 어떤 때도 없음, 늦은 부르기와 막는 때는 건너뜀, 환경에 허락한 이름만 들고 금지한 변수·원래 키 저장소는 빠짐, 틀린 값과 없는 변수는 `2`, 숙제 폴더가 다르면 `2`, 미리 보기는 쓰지도 부르지도 않음, 설치 실패는 되돌림, 멈추기·지우기는 이 도구의 단위만, 부르기는 어느 요일에도 계산 잠금을 쥐지도 만들지도 않음, 모델 회차는 개장일 20:30·휴장일 09:30에만 돎, 운용 회차는 월요일 18:25에 한 번이고 한도까지 돌아도 다른 회차와 저녁 일봉에 걸리지 않으며 매매 관문·확인 장부의 폴더를 받지 않고 진짜 회차가 꺼짐·`lists_missing`에서 `0`으로 끝남, 운용 회차의 단위가 없는 컴퓨터의 멈춤·`quiet`·지우기는 앞과 같고 다시 설치하다 실패하면 새 타이머만 끔, 늦은 `quiet`는 멈추지 않음, 실행기가 숙제 때문에 이어서 쉰 까닭을 상태에 보임, 실행기만 죽어도 묶음 전체가 끝나는 단위 설정, 신호 넘기기, 1층 확인 장부의 폴더(없으면 권한 700의 빈 폴더로 만들고 회차의 점검이 `empty`로 읽음, 있으면 내용·권한을 바꾸지 않고 넓은 권한과 읽지 못함을 알림, 미리 보기는 만들지 않음, 회차가 받는 폴더와 겹침(링크 포함)·폴더 아님·위 폴더 없음은 `2`, 변수가 없으면 출력이 같음, 변수는 `model` 단위에만), 문서의 점검 명령이 금지한 변수를 모두 뺌. |
| [test_engine_service](../../../tests/unit/roboframework/services/test_engine_service.py) | 19절 까는 도구(가짜 systemd·프로세스·시계, 임시 폴더, 진짜 git): 19.6의 목록. 단계마다 죽인 뒤의 `update`, `--recover`, `install`. 가짜는 [Machine](../../../tests/unit/roboframework/services/test_engine_service.py#Machine), [machine](../../../tests/unit/roboframework/services/test_engine_service.py#machine), [Killed](../../../tests/unit/roboframework/services/test_engine_service.py#Killed)다 |
| [test_engine_api](../../../tests/unit/roboframework/services/test_engine_api.py) | 17절 엔진 API 띄우기(가짜 docker, 실제로 띄우지 않음): 폴더가 같으면 띄우고 키는 넘기지 않음, 계좌·위험 관리·목표 폴더나 위험 관리 파일 이름이 다르면 `5`, 링크를 거친 같은 폴더는 같음, 데이터 폴더가 다르면 경고, 셸과 환경 변수 파일이 다르면 `5`, 셸에만 있는 값을 씀, 컨테이너가 없거나 docker가 없거나 꺼졌으면 띄움, 권한 없음은 `5`, 이미 떠 있음(check `0`, run `3`)과 잠금 파일, 포트 `4`, 설정 오류 `2`, 위험 관리 폴더 없음은 경고, 환경 변수 파일 읽기 규칙, 명령줄, 멈췄거나 만들어지기만 한 컨테이너의 폴더가 다르면 `5`(같으면 `stopped`), 매매 컨테이너를 모두 견줌, Docker가 꺼지면 견주지 못했다는 경고, 이미 떠 있어도 폴더가 다르면 `5`가 먼저. 17.5의 여섯 때와 링크·`tmpfs`·덮어 붙임은 `no`, 볼 수 없거나 바뀌는 중이거나 다른 데몬이면 `unknown`(가짜 `/proc`), 넘기는 `.env`의 경로와 `current` 링크 풀기. 시도 기록·운용 시도 기록·시험 구간 폴더와 운용 시도 번호를 있을 때만 넘기고 시도 기록 폴더가 없으면 경고. 모델 화면만 쓰는 값이 틀리거나 셸과 다르거나 폴더가 없으면 막지 않고 빼고 경고. 나눈 키 파일 경로 넷을 넘김(아직 없어도, 틀리면 빼고 경고). 가짜는 [FakeDocker](../../../tests/unit/roboframework/services/test_engine_api.py#FakeDocker), [World](../../../tests/unit/roboframework/services/test_engine_api.py#World), [world](../../../tests/unit/roboframework/services/test_engine_api.py#world) 픽스처다. |
| [test_bundle_settle](../../../tests/unit/roboframework/services/test_bundle_settle.py) | 13.13 지난달의 묶음 굳히기(가짜 명령과 가짜 시계): 부르는 때와 수, 세는 달이 없으면 알리지 않음, 글마다의 때, 수치와 자리를 싣지 않음, 실패·예외·멈춤·쓰지 못함과 열 번의 한도, 같은 글은 한 번, 빈 폴더를 하나씩 붙인 달은 진짜 명령으로도 굳지 않음, 끄면 앞과 같음 |
| [test_telegram_retrain](../../../tests/unit/roboframework/services/test_telegram_retrain.py) | 14.8 다시 학습의 알림과 버튼(가짜 HTTP, 다시 학습의 코드가 쓴 파일과 읽은 요청으로 두 쪽의 약속을 봄) |
| [test_live_start](../../../tests/unit/roboframework/services/test_live_start.py) | 13.15.1 실전의 구성이 붙이는 것과 뜨기 앞의 거절 하나씩, 봇의 표시, 13.7.6 실전 목표의 인자와 받는 목표 |
| [test_practice_box](../../../tests/unit/roboframework/services/test_practice_box.py) | 13.16 실전 연습의 상자(Docker를 부르지 않음): 막 하나씩, 구성과 만들어진 컨테이너에서 어긋난 것 하나씩, 셸의 값을 넘기지 않음, 새 바퀴와 이어서 하기, 시계, 줄의 날과 사람의 차례, 06:55에 그만두고 지움, 지운 것이 없으면 말함, 번호를 읽은 이미지가 도는 것과 다르면 거절, 가짜 서버가 뜨지 못한 까닭, 단추는 그날의 것만 누름, 13.16.2의 표와 도구의 줄이 같음 |
| [test_live_requests](../../../tests/unit/roboframework/services/test_live_requests.py) | 14.12 실전의 단추와 13.15의 처리(가짜 HTTP, 진짜 장부와 엔진): 두 걸음, 듣지 않는 누름, 걸음마다 끊김, 같은 까닭은 한 번, 실전과 함께 도는 달의 글 |
| [test_session_check](../../../tests/unit/roboframework/services/test_session_check.py) | 13.9 회원 로그인 확인(가짜 check-session): 상태마다의 상태 글과 사람이 할 일만 알림, 같은 까닭은 하루 한 번(다시 켜도), 닿지 않음·시간 초과는 둘째 날에 알림, 결과 읽기(시간 초과, 명령이 없는 옛 판, 읽을 수 없는 출력), 옛 판은 알리지 않음, 예외를 밖으로 내지 않음, 상태 파일, 로그에 표준 오류와 예외의 글을 남기지 않음, 상태 파일을 쓰지 못해도 되풀이하지 않음(메모리), 멈춤 신호에 끊긴 확인은 세지 않음, 사람의 일 알림의 `다음 거래일에 함께 올린다`. 가짜는 [Checker](../../../tests/unit/roboframework/services/test_session_check.py#Checker)와 [checker](../../../tests/unit/roboframework/services/test_session_check.py#checker) 픽스처다. 매매 고리 쪽(07:40 하루 한 번·휴장일에도, 올리기가 꺼지면 하지 않음, 올리기 앞의 첫 시도에서만, 사람이 할 일이면 올리기를 건너뛰고 알림을 겹치지 않음, 느린 확인이 주문을 늦추지 않음, 확인 실패에도 매매, 아침 확인이 도는 동안 장 마감 뒤 단계를 미룸, 스레드를 못 띄워도 고리가 그대로, 끊긴 확인을 다시 함)은 test_trading_service, `/status`와 `status`의 상태 글은 test_telegram_service와 test_cli가 본다. |
| [test_session_check_command](../../../tests/unit/roboframework/services/test_session_check_command.py) | 13.9를 진짜 `python -m roboframework.trading check-session --json`과 이어 본다. 매매 서비스처럼 새 프로세스로 부르고, 서버는 127.0.0.1에서만 듣는 가짜 Supabase([FakeSupabase](../../../tests/unit/roboframework/services/test_session_check_command.py#FakeSupabase), [supabase](../../../tests/unit/roboframework/services/test_session_check_command.py#supabase) 픽스처)다. 키 보관소와 홈 폴더는 임시 폴더다([Account](../../../tests/unit/roboframework/services/test_session_check_command.py#Account), [account](../../../tests/unit/roboframework/services/test_session_check_command.py#account) 픽스처). 상태 아홉 가지마다 `{"status", "detail"}` 한 줄과 종료 코드(쓸 수 있으면 0, 그 밖은 1)를 읽고, 사람의 일만 알리며, 출력·알림·상태 파일에 이메일, 비밀번호, 토큰이 없음을 본다. |
| [test_gpu_check](../../../tests/unit/roboframework/services/test_gpu_check.py) | 6.1 GPU 확인(하나가 실패해도 모두 함, PyTorch를 먼저 봄, 글과 JSON이 쓸 수 없는 까닭을 알림, `gpu-check`는 모두 GPU를 쓸 때만 `0`). 이 컴퓨터에 NVIDIA 드라이버와 `cnn`·`trees` 묶음이 있으면 진짜 GPU로 둘 다 계산하는지 보고, 없으면 그 테스트만 건너뛴다. |
| [test_setup_script](../../../tests/unit/roboframework/services/test_setup_script.py) | 9절 환경 확인(빈 Ubuntu, 다 된 Ubuntu, 낮은 드라이버와 옛 GPU, Secure Boot, GPU 없음, 막힌 서버, 키가 출력에 없음, Mac), 9.4 데이터 폴더 채우기(비었음, 옛 경로, `.env` 없음, 있는 폴더는 묻지 않음, 동의 안 함, 터미널 아님, `--json`, 다른 줄 보존, 권한 600), Rust와 C 링커(없으면 엔진보다 먼저 공식 방법으로 깖, `~/.cargo/bin`의 Rust를 찾음, 낮은 판은 rustup으로만 올림), 9.6 키 저장소(없으면 옮기는 방법, 저장소의 키는 `.env`에 없어도 채워짐, `.env`에도 남은 키는 경고, 열쇠 파일 없음과 넓은 권한, 열쇠 주인과 컨테이너 사용자가 다름, 수집용 저장 파일이 없으면 옮기는 차례와 되돌리기를 경고, 선택 키 `DART_API_KEY`가 없으면 `env_file` 경고, 경로 변수, 값이 출력에 없음, `.env`를 바꾸지 않음), 9.5 설치(동의하면 차례로 하고 적음, Mac은 Xcode Command Line Tools 뒤에 멈춤, 동의 안 하면 아무것도 안 함, 실패하면 멈추고 다음에 지난 일을 보임, docker 그룹 뒤 다시 로그인, 드라이버 뒤 다시 켜기, 터미널 아님과 `--json`은 `2`, 준비된 컴퓨터는 묻지 않음), M4-T7(동의의 대소문자 I53, JSON `fill`의 따로 된 필드와 `replace`(새로 만들 파일이면 `.env.example`을 따름)·키 값을 내보내지 않음 I54, 실험·시도 기록 폴더와 수집 컨테이너 사용자는 비었을 때만 채우고 값이 있는 줄은 그대로·줄의 차례와 권한 600 I55, 줄이 여럿이거나 `이름 = 값`·`이름: 값`인 이름은 제안하지 않음(네 모양, 데이터 폴더 포함)·심볼릭 링크는 제안하지 않음, `engine_api`의 상태마다, 엔진이 없으면 건너뜀, `electron_sandbox`의 막힘과 `manual_steps`·이름공간·AppArmor 프로필·setuid 도우미·Mac). 명령과 시스템 파일을 가짜로 만들고, 터미널은 의사 터미널(pty)로 만든다. 사용자 번호는 데이터 폴더의 주인이 같을 때만 제안함. `stat`는 돌리는 컴퓨터의 것이므로(Ubuntu를 흉내 낸 시험을 Mac에서 돌리면 BSD의 것) `-c`를 모르는 `stat`로도 주인을 읽는지 가짜로 본다. 스크립트 한 번에 60초의 끝을 두어 물음이 늘면 멈추지 않고 실패함. |
| [test_collection_settings](../../../tests/unit/roboframework/services/test_collection_settings.py) | 8.1 설정(기본값, 빈 `ROBOFRAMEWORK_COLLECT`는 기본값, 기본값에서 DART 키가 없으면 공시만 끔, 직접 켠 공시는 키가 없으면 오류, 켤 수집, 없는 키와 폴더, 글에 키가 없음, 키 저장소의 값이 환경 변수보다 먼저, 저장소에 없으면 환경 변수, 환경 변수 없이 저장소만으로 됨, 맞지 않는 열쇠는 이름만 담은 `ValueError`. 가짜 값을 경로와 오류의 글에 나오지 않는 글자로만 만들어, 값의 일부만 새도 떨어진다). 키 저장소는 임시 폴더의 가짜이고, [conftest](../../../tests/unit/roboframework/services/conftest.py)가 홈 폴더를 임시 폴더로 바꿔 진짜 키 저장소를 읽지 않게 한다. |
| [test_collection_loop](../../../tests/unit/roboframework/services/test_collection_loop.py) | 8.2~8.4 때와 차례(날이 바뀌는 때, 주말, 밀린 실행, 다시 켜기, 실패와 다시 시도, 묻지 않은 것이 남은 멈춤은 5분 뒤, 급한 수집에 자리 내주기, 종료, 공시는 날마다 6시에 하루 한 번이고 다른 수집이 할 때가 되면 끊고 뒤에 이음) 저녁 일봉의 아침 다시 하기(밤새 2시간, 평일 06:30~08:30에는 10분), 08:30 뒤는 당기지 않음, 사람이 고칠 멈춤과 주말은 당기지 않음, CD 금리만 멈춘 것은 당기지 않음(수정주가가 멈추면 당김)과 저녁 일봉이 그것을 가림. |
| [test_collection_flows](../../../tests/unit/roboframework/services/test_collection_flows.py) | 8.8 시세 밖 자료의 날마다 갱신(가짜 시계와 가짜 수집): 켜는 값의 읽기(비면 꺼짐, 모르는 이름), **끄면 부르는 차례와 `state.json`이 앞과 바이트까지 같고 `flows.json`이 없음**, 저녁 일봉을 마친 뒤 예정 시각마다 한 번(주말 없음, 다시 켜도 한 번), 저녁 일봉이 아침에야 끝나면 06:30~09:00을 비켜 09:00에, 06:30이 오면 끊고 09:00 뒤에 다시, 다른 수집이 할 때가 되면 끊고 그것을 먼저, 끝나지 못하면 2시간 뒤에 다시 하고 이어서 두 번째부터 하루에 한 번 알림, 실패한 종목이 5% 이하면 마침과 `status`의 줄, 넘으면 끝나지 못함, 새벽의 알림은 07시까지 미룸(그사이 마치면 보내지 않음), `status`의 저녁 일봉을 기다림, 깨진 `flows.json`과 쓰지 못함. `test_cli`: 켜도 수집이 뜨고 `status`에 줄이 붙음, 모르는 이름이면 수집은 뜨고 이 기능만 끄고 알리며 `status`에 적음 |
| [test_collection_financials](../../../tests/unit/roboframework/services/test_collection_financials.py) | 8.10 분기 재무의 날마다 수집(가짜 시계와 가짜 공급원, 진짜 채우기 수집기): 켜는 값(공시 수집이 있어야 함), **끄면 부르는 차례와 `state.json`이 앞과 바이트까지 같고 `financials.json`이 없음**, 저녁 일봉·시세 밖 자료·분기 재무의 차례로 한 번, 막힘·끊김·오류·하루 몫을 다 쓴 날은 다시 켜도 그날 더 부르지 않고 일봉과 시세 밖 자료의 성공은 그대로, 다른 수집에 끊긴 것은 다시 함, 끝내지 못한 까닭(호출 한도, 거절과 호출 한도, 모름)을 가려 적음, 거절만 남은 날은 실패가 아니고 다 본 날이 사흘 넘게 그대로일 때만 실패, 거절만 남은 날은 실패 수를 그대로 두어 금요일에 멈춘 묶음을 화요일에 알림, XBRL만 날마다 거절되면 마지막 성공에서 이레를 넘긴 날과 그 뒤 이레마다 알림(성공한 적이 없으면 처음 거절된 날부터, 새로 멈춘 날은 곧바로, 새벽이면 07시에, 보내지 못했으면 다음 실행에), 진짜 연결에 302를 주면 같은 요청을 되풀이하지 않고 하나면 거절, 잇따라 셋이면 멈춤, DART의 어느 단계든 쉬는 중이면 부르지 않음, 채우기의 단계마다 남은 것의 이름, 채우기를 확인한 뒤 멈춰도 덜 채운 것으로 보지 않음, 마친 적이 있어도 지우고 다시 채우는 중이면 하지 않음, 도중에 죽은 뒤 되풀이해 켜도 예정 시각마다 세 번까지만 시작하고 자리를 내주거나 종료 신호로 끊긴 것은 세지 않음, 시작한 수를 적지 못하면 부르지 않음, 끝없이 도는 고장은 호출과 시계 읽기의 한도로 바로 떨어짐, 접수번호를 종목으로 적지 않음, DART 키를 말하는 compose 파일은 수집의 것뿐. `test_cli`: 켜도 수집이 뜨고 `status`에 줄이 붙음, 글이 틀리거나 DART 키가 없으면 이 기능만 끄고 알림 |
| [test_collection_stop](../../../tests/unit/roboframework/services/test_collection_stop.py) | 8.4 종료 신호: 진짜 수집 서비스 프로세스가 이 컴퓨터의 느린 가짜 서버(공공데이터포털, 한국투자증권 파일 서버, DART)에서 받는 중에 `SIGTERM`을 받고 곧 `0`으로 끝나며 실패를 남기지 않음, 연결마다 종료 신호를 넘기고 끊긴 요청을 다시 하지 않음, 자리를 내줄 때는 받던 답을 끊지 않음, `stoppable_http`를 쓰는 곳이 수집뿐 |
| [test_collection_jobs](../../../tests/unit/roboframework/services/test_collection_jobs.py) | 8.3 수집 넷을 실제 수집기와 가짜 공급원으로 돌림(휴장일, 막힌 파일 서버와 ETF 목록, 자정을 넘긴 ETF 목록, 늦게 올라온 원주가, 자정을 넘겨 온 테마·업종 파일을 버림, 종목 목록을 받지 못함, 묻지 않은 ETF가 남은 멈춤은 곧 다시 하고 사용자가 고칠 멈춤은 아님, 종료하면 요청을 보내지 않음, 키가 로그와 파일에 없음, 저녁 일봉 뒤에 장이 끝난 날까지 시세를 읽음, 저녁 원주가가 멈추면 지수 종가를 받지 않음, 공시를 가짜 DART 공급원으로 받고 한도 멈춤 뒤 그날은 부르지 않으며 다음 날 이어 받음, 공시 첫 실행이 다른 수집에 자리를 내주고 끊긴 구간부터 이음) |
| [test_collection_state](../../../tests/unit/roboframework/services/test_collection_state.py) | 8.5 상태 파일과 잠금 |
| [test_homework](../../../tests/unit/roboframework/services/test_homework.py) | 12절 숙제 서비스를 가짜 시계와 가짜 `run_week`, 진짜 숙제 폴더로 돌림(창, 12시의 쉼, 돌던 할 일은 끊지 않음, 끝 시각 앞 6시간의 어림, 꺼진 뒤 이어 하기, 종료 신호, 지난 주 닫기, 계획 없음, 설정, 잠금이 데이터 폴더에 없음, 상태 보기, 예약 적기·같은 시각·지우기·틀린 시각은 `2`, 지난 예약을 바로 돌림, 예약이 주 회차보다 먼저, 창 밖에서도 돌고 12시에는 쉼, 끝난 예약을 다시 돌리지 않음, 끝이 지나면 건너뜀, 계산 잠금 파일은 없을 때만 만듦, 할 일이 남으면 점심에도 쥐고 창이 끝나면 풂, 금 23:30의 예약이 토 00:05에도 쥠, 돌 수 있을 때만 `compute.wanted`를 새로 고치고 얻으면 지움, 휴장일 10:00에 `plan`이 한 번 실패한 예약은 다음 `plan`의 성공 뒤 실행기를 비키게 하고 곧 시작함, `run`이 늘 실패하면 `plan`이 다시 성공해도 비키게 하지 않음, 실행기와 겹치지 않음, 열 수 없는 잠금 파일은 한 번만 알리고 상태에 보임) |
| [test_trading_service](../../../tests/unit/roboframework/services/test_trading_service.py) | 13절 매매 서비스를 목표 서비스와 함께 가짜 시계와 가짜 명령으로 돌림(13.5.3: 목표가 바뀌면 앞의 답을 쓰지 않고 다시 물음, 늦음·보내지 못한 목록이면 주문하지 않음, 기록이 없는 앞 판의 날은 그대로 이어 감. 목표·확인 요청·주문의 차례와 인자, 목표 결과 파일을 기다림, 개장 30분 뒤까지 오지 않은 목표, 깨졌거나 다른 날이거나 파일 이름이 아닌 `file`(`..`, `/`, `\`, 절대 경로)을 담은 결과 파일, 거절·만료·답 없음은 주문하지 않음, 지난 승인 수로 묻는 날을 셈, 승인 수 0, 목표 실패와 미리 보기 실패는 그날 멈춤, 미리 보기 파일이 없거나 깨졌거나 지난 회차의 것만 있으면 주문 목록도 확인 요청도 보내지 않음, 주문 목록 뒤에 요약 확인 요청, 계좌 종류의 머리말(모의·실계좌)과 모르면 승인 요청 없음, 계좌 폴더의 권한 600 사본으로 미리 보기와 주문을 하고 원본이 바뀌어도 승인한 사본으로 주문, 사본이 미리 보기 전에 바뀌면 미리 보기를 부르지 않고 미리 보기 중에 바뀌면 확인 요청 없음, 주문 전에 바뀌면 주문 없음(승인이 필요 없는 날 포함), 사본이 없는 옛 상태 파일은 미리 보기도 주문도 부르지 않고 까닭을 알림, 주문 기록의 전날 회차로 전날 대비를 적음, 휴장일과 주말, 휴장일 파일에 해가 없음, 늦게 켜짐, 단계 사이에 켜짐, 늦게 여는 날의 만료·주문·건너뛰기 시각, 시작만 적힌 주문을 다시 부름, 결과 파일 없는 실패의 알림, 깨진 상태 파일, 설정, 13.8 장 마감 뒤 체결 적기와 올리기(성공, 통신 실패 뒤 다시 함, 체결 적기만 실패, 로그인 풀림 알림과 다시 로그인 명령, 설정 오류, 하루 한 번만 알림, 22:00 뒤 시작 안 함, 별칭 없음, 올리기 실패에도 주문·결과 알림·다음 날 매매는 그대로, 주문이 없던 날, 장중에는 시작 안 함)) I75: 거부 뒤 종가가 오면 한 번 묻고 한 번 주문(기다림 알림은 다시 켜도 한 번), 끝내 안 옴, 승인 시한 가까이 옴, 다른 까닭의 실패, 마지막 시각을 읽을 수 없는 기다림. 13.10: 시험 회차 4는 묻지 않고 끝냄, 진짜 회차 4(낸 주문 없음·있음), 도중에 다시 켜도 주문 안 함, 알림은 끈 첫날과 7일마다(목표 실패한 날은 건너뜀), 켜진 날 뒤 다시 꺼지면 알림, 텔레그램 요청의 끄기·이미 꺼짐·켜기, 깨진 요청, 늦은 끄기는 회차 앞에 적용(회차가 꺼진 스위치를 봄), 앱에서 끈 뒤 닿은 옛 켜기, 봇이 꺼진 동안의 켜기와 미래 시각의 켜기, 옮긴 뒤 죽음, 쓰지 못한 끄기는 남겨 다시 함, 끄기를 쓰지 못하는 동안 확인 요청과 주문을 부르지 않고 개장 30분 뒤에 건너뜀(승인이 필요한 날과 아닌 날), 풀리면 이어 감, 요청을 가져오지 못한 tick, 실전 계좌에서 켜기 거부, 수정주가 기다림 알림. 13.5.2 아침 목록: 승인이 필요 없는 날 08:00에 버튼 없는 목록과 그대로 주문, 다시 켜도 한 번, 보낸 표시가 없거나 만들지 못하면(시험 회차, 미리 보기, 계좌 종류) 그래도 주문하고 결과 알림 첫 줄에 적음, 자동 투자 꺼짐은 목록 없음, 늦게 여는 날, 개장 뒤엔 보내지 않음, 승인하는 날은 그대로. 시간이 흐르는 가짜 시험 회차로: 멈춘 회차는 5분(개장 2분 전이면 2분)에 끊고 그 tick에서는 주문하지 않음, 개장을 넘겨 끝나면 보내지 않고 다음 tick에 주문, 회차 동안 보낸 `/auto off`가 주문 회차보다 먼저 스위치에 닿음, 늦게 여는 날의 한도와 10:01 주문. 낸 주문이 없는 날의 첫 줄, `approval_needed`가 `null`이거나 읽을 수 없으면 승인하는 날, 시험 회차를 부르지 않고 늦음만 적은 tick은 같은 tick에서 주문(개장 29분 30초 뒤에 켜짐), 목록 날의 꺼짐 알림의 둘째 줄(시험 회차 `4`, 주문 회차 `4`로 낸 주문 없음, 일부만 주문하고 꺼짐. 승인하는 날은 붙이지 않음). |
| [test_order_preview](../../../tests/unit/roboframework/services/test_order_preview.py) | 13.5.1 승인 요청 메시지(1층이 없는 날과 규칙만 쓰는 목표, 모든 날로 배운 목표의 줄(13.7.4, 문제는 갈래와 예외의 이름만), 다시 배운 정책과 그 달(13.7.5), 막힌 매도로 덜 들어오는 돈, 매수만 있는 첫날, 매도가 섞인 날의 차례, 못 사는 종목과 남은 돈, 이름 없는 종목과 데이터 폴더·마스터 파일이 없거나 깨짐, 위험 관리가 막은 주문과 경고, 막힌 주문이 수십 건이어도 경고·기준가·방법 줄이 남음, 줄여도 너무 긴 요약은 자르지 않고 거부, 큰 주문의 비중과 전후 수량, 앞서 보낸 목록 수, 전날 대비 평가금액과 입출금 빼기, 새로 사는 종목과 모두 파는 종목, 전날 회차가 없거나 읽을 수 없거나 깨졌으면(깨진 시각, 시간대 없는 시각, NaN) 넣지 않음, 그대로 둔 보유가 목표보다 많거나 적은 만큼을 따로 적고 남는 돈의 줄들의 합이 주문 뒤 현금과 같음, 텔레그램 한도를 넘는 긴 목록 나누기, 주문 없음, 틀린 미리 보기 거부, 목표 파일의 `allocation`으로 정한 방법 한 줄) 13.5.2 아침 목록의 요약(같은 몸통, 다른 머리와 끝, 길이 한도). |
| [test_targets_service](../../../tests/unit/roboframework/services/test_targets_service.py) | 13.7 목표 서비스(13.7.4: `none`이면 현금 목표를 부르고 운용 번호를 뺌, 깨진 파일을 "없음"으로 받지 않음, 현금을 고르지 않은 서비스가 현금 목표를 만나거나 모든 날로 배우기를 끈 번호가 그 길로 만든 목표를 만나면 `failed`, 모든 날로 배우기의 인자와 거절. 07:30에 한 번, 3층 운용 번호가 있으면 운용 인자를 넘기고 없으면 넘기지 않음, 거부(종료 코드 4)는 `failed`로 남고 번호 없이 다시 부르지 않음, 번호·폴더·첫날의 설정 오류, 13.7.3: 1층 번호를 넘김, 진짜 목표 명령에서 같은 분기에 더 나은 실험이 나오거나 새 분기의 첫 실험이 1위가 되어도 굳힌 시도 그대로, 굳힌 시도가 없음·실패·다른 연구 설정이면 `failed`, 다른 시도로 만든 목표 파일은 쓰지 않음, 번호와 운용 정책이 배운 시도와의 차이가 로그에 보임, 띄울 때 그날 목표가 이미 다른 번호의 것이면 경고, 시간 한도는 개장 30분 뒤까지, 결과 파일과 권한, 실패의 까닭과 다시 하지 않음, 멈춤 신호는 결과를 남기지 않고 다시 켜면 다시 함, 휴장일·주말·늦게 켜짐·모르는 해는 부르지 않음, 설정과 `run targets`의 `2`) 13.7.2: 묵은 종가로 거부되면 기다렸다가 새 종가를 본 뒤에만 다시 만듦, 마지막 시각(개장 30분 전)에 실패로 바꿈, 마지막 시각 바로 전에 옴, 다른 까닭은 다시 하지 않음, 다시 켜짐과 멈춤 신호, 명령이 도는 동안 온 종가, 휴장일 목록이 틀린 꼴은 바로 실패(처음, 기다리는 중), 그 꼴을 가리는 규칙, `stale_adjusted`는 수정주가 파일이 바뀌면 다시 만듦과 끝내 안 옴, 옛 판의 기다림은 종가만 견줌. 13.7.5: 가리키는 파일의 인자와 함께 줄 수 없는 설정, 켜고 끈 것과 다른 정책으로 만든 목표는 `failed`, 넘어가는 날과 되돌리는 날에 진짜 목표 명령과 매매 서비스로 목표와 주문이 하루 한 번뿐임. |
| [test_disk_watch](../../../tests/unit/roboframework/services/test_disk_watch.py) | 8.7 남은 디스크 알림(한국 시각 하루 한 번, 다시 켜도 그날은 한 번, 넉넉함·읽지 못함은 알리지 않음, 텔레그램 폴더가 없으면 로그만, 설정) |
| [test_secret_split](../../../tests/unit/roboframework/services/test_secret_split.py) | 4.1.2 키 저장소 나누기(적은 이름만 같은 열쇠로, 없는 이름은 알림, 적지 않은 이름과 원래 저장소에 없는 이름의 옛 값은 지움, 값이 출력에 없음, 원래 저장소는 그대로, 권한 600, 같은 파일·상대 경로·틀린 이름·맞지 않는 열쇠는 `2`, 실전 주문용 키는 실전 파일에만 들고 셋이 모두 있을 때만 만듦, 구성 파일은 그 파일을 쓰지 않음) |
| [test_realtime_service](../../../tests/unit/roboframework/services/test_realtime_service.py) | 15절 실시간 호가 서비스를 가짜 세션과 가짜 수집기로 돌림(거래일만, 늦게 여는 날의 시작, 15:40 뒤에는 하지 않음, 끝난 날은 다시 하지 않음, 끝나지 않은 날은 다시 부름, 멈춤 신호는 시계를 넘기고 그날을 끝내지 않음, 실패하면 1분 뒤 다시·알림은 하루 한 번, 목표 종목을 넘기고 읽지 못한 보유 기록은 비움, 설정과 키 이름 확인, 잠금은 `3`) |
| [test_intraday_alerts](../../../tests/unit/roboframework/services/test_intraday_alerts.py) | 15.7 장중 감시 알림(사건 종류마다의 글과 모르는 값, 하한가가 받은 값인지 어림인지 밝힘, 보낼 함의 글과 폴더를 fsync한 뒤 번호를 적음, 같은 `event_id`는 다시 켜도 한 번만 넣음, 보낼 함에 넣기 실패 뒤 감시기가 다시 내면 넣음, 개장 1분 뒤부터 10분마다 보유 종목만 거래정지·하한가 조회, 조회 실패는 그 종목만 건너뛰고 하루 한 번 알림, 보유 종목 없음과 장중에 생긴 보유, 전날 값 없음, 하루 조회 한도, 감시를 켠 날 수집기에 감시기와 알림 넣기를 넘김, 감시 끔·텔레그램 폴더 없음은 옛 동작, 감시를 만들다 실패해도 수집, 설정) |
| [test_market_days](../../../tests/unit/roboframework/services/test_market_days.py) | 13.2 거래일(평일과 목록, 모르는 해, 틀린 파일, 없는 파일, 늦게 여는 날의 개장 시각과 틀린 개장, 저장소의 잠정 파일) |
| [test_commands](../../../tests/unit/roboframework/services/test_commands.py) | 새 프로세스로 부르기(출력과 종료 코드, 시간 한도, 멈춤 신호는 끊을 수 있는 명령만, 표준 오류의 마지막 줄). 표준 라이브러리 모듈만 부른다. |
| [test_telegram_service](../../../tests/unit/roboframework/services/test_telegram_service.py) | 14절 봇 서비스를 가짜 연결과 가짜 명령으로 돌림(보낼 함의 차례와 지우기, 보낼 수 없는 것은 failed/, 연결 실패의 기다림, 409, 답 파일은 처음 답만, 명령 넷과 도움말, 실패한 명령의 종료 코드, 폴더 잠금, 설정, `run trading`·`run telegram`의 `2`와 `3`) `/auto`: 상태는 읽기만 함, 끄기·켜기는 요청 파일만 둠, 틀린 까닭과 말, 도움말의 긴급 정지와의 차이, 다른 대화의 명령은 듣지 않음(진짜 연결과 가짜 HTTP), 요청 시각은 메시지의 보낸 시각, 처리되지 않은 끄기를 켜기가 덮지 않음. 13.5.2 아침 목록 보내기(버튼 없이 차례로, 다 보낸 뒤 보낸 표시, 만료 뒤엔 failed/, 끊기면 표시 없이 다시, 폴더 밖 이름 거부, 보낸 표시가 있으면 다시 켜도 또 보내지 않음). 14.5 명령이 아닌 글(1:1의 글과 사진에 안내, 그룹·전달·고친 글은 답 없음, 같은 글에 한 번, 10분에 3번까지, 답을 못 보내도 버튼과 명령은 그대로, 글이 로그와 파일에 없음). 14.2 기다리지 않는 보내기(한 묶음의 명령을 모두 실행한 뒤 답, 안내 답은 맨 뒤에 5초 한도로 한 번, 안내 답의 429는 `retry_after` 동안 보내기를 멈추고 명령의 답은 보낼 함에 둠, 보낼 함의 429는 `retry_after` 뒤에·시간 초과는 5초 뒤에 다시 보냄, 보낼 함의 시간 몫, 진짜 `TelegramBot`과 가짜 HTTP로 429·시간 초과·끊김에서 잠들지 않고 같은 바퀴의 `/halt`를 실행). 드문 통신 장애: 잇달아 3번 실패한 파일은 뒤로 돌리고 뒤의 파일이 감, 받기가 되는 동안의 보냈는지 모르는 실패 10번이면 한 시간마다로 늦추고 그날이 지나면 failed/, 끊김 32분·55분·3시간과 보내기만 503인 32분에도 승인 요청과 급락 알림이 감(진짜 연결, 늦은 알림에 만든 때), 다시 이어져도 늦춘 파일의 기다림은 그대로, 다시 이어진 고리에서는 기다림만 지우고 다음 고리에 보냄, 늦춘 알림은 둔 날의 끝과 둔 뒤 12시간 가운데 늦은 때에 failed/, 받지 않은 실패는 한도 없음, 다시 시도는 25초 한도, 429의 긴 `retry_after`도 5분 뒤 다시, 받기의 429는 `retry_after`만큼, 긴 글의 조각 사이에서 시간 몫, 보낼 함에 남은 승인 요청의 `expired` 버튼은 쓰지 않고 둘째 메시지의 승인이 남음(진짜 연결), 정말 만료된 답은 씀, 평가의 두 재현(429 한 번에 3600초, 답이 늘 12초)에서 승인 요청이 개장 전에 적힘, 버튼 알림이 걸려도 3초 한도로 `/halt`를 같은 바퀴에 실행(진짜 연결). |
| [test_telegram_feedback](../../../tests/unit/roboframework/services/test_telegram_feedback.py) | 14.6 글 받기(켤 때만): 끈 때 받기의 인자·안내 답·답 파일이 앞과 같고 피드백 폴더를 만들지 않음, 켜는 설정의 값, 2.6의 차례마다의 답과 `held`·`inbox`(막는 길 포함, 목록 날의 차례 8은 버튼으로 답하라고 하지 않음, 답이 시각보다 먼저), `held` 뒤의 `closed`는 겹침, 사진은 받지 않고 `held`, 글이 로그에 없음, 처리 중 `trade`·`-r`의 승인은 `-k`로 다시 묻고(표시를 쓴 뒤 `RETRY`, 그 뒤 받기 위치) 거절과 `-k`의 승인은 바로 씀, `done` 뒤의 승인은 씀, 대체된 버튼, 읽지 못한 상태의 버튼, `/halt`와 `/paper_halt`가 버튼보다 먼저, `resolve`의 저장 실패는 받기 전에 다시, 답·`held`·`sent` 표시를 쓰지 못할 때(승인으로 적지 않음, 알리고 다시 씀), `-k`의 429, 보내기 직전에 답이 있으면 보내지 않음, 보낸 뒤 그날의 다른 버튼을 닫음, 보내지 못하면 앞 요청이 유효함, 켤 때 메우기와 켜지 않음(그날 한 번 알림), **죽을 수 있는 곳마다와 무작위 씨앗 40개에서 죽이고 다시 켜도** 처리 중의 승인이 승인으로 적히지 않고 사용자가 누른 `-k`로만 주문하며 목록 날의 글은 `held`가 남음, 진짜 `TelegramBot`과 가짜 HTTP로 아침 요청을 보내고 글과 곧 누른 승인을 한 묶음으로 받아 글을 남기고 `-k`로 다시 물은 뒤 그 승인을 씀, 진짜 연결로 새 버튼 메시지를 보내면 앞 요청의 버튼을 닫고 그 늦은 승인(`withdrawn`)은 쓰지 않음, 켤 때 디스크가 가득 차도 꺼지지 않고 `/halt`를 들으며 표시를 쓰지 못한 버튼은 `UNAVAILABLE`로 남기고 메운 뒤 앞 버튼을 닫음, 켤 때 메운 뒤 앞 버튼을 닫음, `close_confirmation`은 켠 봇만 닫고 끈 봇은 모르는 종류로 옮김 |
| [test_agent_failures](../../../tests/unit/roboframework/services/test_agent_failures.py) | 18.8 실패로 끝난 단위의 기록(갈래, 쉼과 멈춤은 적지 않음, 틀린 폴더와 링크, 깨진 기록, 진짜 자식에 보낸 신호)과 14.7.6의 알림(하루 한 통, 다시 켬, 보내지 못함, 틀린 답, 진짜 자식) |
| [test_telegram_agents](../../../tests/unit/roboframework/services/test_telegram_agents.py) | 14.7 에이전트 창구(켤 때만). 다루는 것은 [14.7.5](#1475-시험)에 적었다 |
| [test_trading_feedback](../../../tests/unit/roboframework/services/test_trading_feedback.py) | 13.11 피드백 반영(켤 때만). 다루는 것은 [13.11.5](#13115-시험)에 적었다 |
| [test_collection_status](../../../tests/unit/roboframework/services/test_collection_status.py) | 8.6 상태 보기(마지막 성공, 멈춤, 일봉의 코스피200 종가 단계의 멈춤, 빠진 날, 깨진 파일) |

### 7.2 컨테이너 통합 테스트

통합 테스트는 `tests/integration/`에 있고 실제 Docker로 이미지를 만들고 Compose 구성을 띄운다.

```sh
ROBOFRAMEWORK_DOCKER_TESTS=1 uv run pytest tests/integration
```

- 환경 변수 `ROBOFRAMEWORK_DOCKER_TESTS`가 `1`일 때만 돈다. 아니면 [conftest](../../../tests/integration/conftest.py)가 `tests/integration/` 아래의 테스트를 모두 건너뛴다(skip). 그래서 `uv run pytest`는 Docker 없이 통과한다. `1`인데 `docker` 명령이 없으면 건너뛰지 않고 실패한다. 사용자가 컨테이너 테스트를 요청했기 때문이다.
- `gpu` 표시가 있는 테스트는 `1`이어도 이 컴퓨터에 `nvidia-smi`가 없으면 건너뛴다. GPU가 없는 컴퓨터와 Mac에서는 구성 검사와 수집 이미지만 시험한다.
- 이미지는 시험용 이름(`roboframework-gpu:it`, `roboframework-collection:it`)으로 만들고, 실행마다 다른 Compose 프로젝트 이름(`roboframework-it-<임의 문자열>`)을 쓴다. 사용자가 띄운 프로젝트와 그 이미지를 덮어쓰거나 다시 만들지 않기 위해서다. heartbeat 간격은 `1`초로 줄인다.
- 테스트 모듈은 [test_compose](../../../tests/integration/test_compose.py)다. [run_docker](../../../tests/integration/test_compose.py#run_docker)가 시험용 이미지 이름을 넣어 `docker`를 부르고, [compose_config](../../../tests/integration/test_compose.py#compose_config)가 `docker compose config`의 해석 결과를 주며, [ComposeProject](../../../tests/integration/test_compose.py#ComposeProject)가 시험용 이름의 프로젝트 하나를 다루고, 모듈 fixture [compose_project](../../../tests/integration/test_compose.py#compose_project)가 학습·추론을 띄우고 지운다.
- 띄우기는 `docker compose up --build --detach --wait`이고, 끝나면 성공·실패와 상관없이 `docker compose down --remove-orphans`로 컨테이너와 네트워크를 지운다. 이미지는 다음 빌드의 캐시로 남긴다. GPU 이미지는 처음 만들 때 6GB쯤 내려받는다.

| 테스트 | GPU | 검증하는 동작 |
| --- | --- | --- |
| [test_engine_config_requests_the_gpu_without_keys_or_ports](../../../tests/integration/test_compose.py#test_engine_config_requests_the_gpu_without_keys_or_ports) | 필요 없음 | 4절 구성이 `docker compose config`를 통과하고, GPU 이미지와 GPU 요청, `ROBOFRAMEWORK_DEVICE=cuda`가 있으며 키·포트·볼륨이 없음 |
| [test_a_missing_image_is_not_looked_for_outside](../../../tests/integration/test_compose.py#test_a_missing_image_is_not_looked_for_outside) | 필요 없음 | 3절: 없는 이미지로 모든 구성의 `create`와 `up`을 `--no-build`로 불러도 이 컴퓨터의 가짜 저장소에 요청이 오지 않는다. `--pull missing`을 주면 요청이 온다(가짜 저장소가 듣는다는 확인) |
| [test_collection_config_uses_the_small_image_without_gpu](../../../tests/integration/test_compose.py#test_collection_config_uses_the_small_image_without_gpu) | 필요 없음 | 4.1절 구성이 수집 이미지를 쓰고 GPU를 요청하지 않으며, 켤 수집을 비워 넘겨 기본값(공시 포함)을 서비스가 정하게 하고 DART 키 자리를 두며, 데이터 폴더와 키를 받고 다시 켜는 정책과 사용자를 바꿀 수 있음. 키 저장소의 경로는 컨테이너 경로이고 붙이지는 않음 |
| [test_experiments_config_mounts_data_read_only_and_journal_writable](../../../tests/integration/test_compose.py#test_experiments_config_mounts_data_read_only_and_journal_writable) | 필요 없음 | 4.2절 구성이 GPU를 요청하고 데이터와 실험 파일은 읽기 전용, 시도 기록은 쓰기로 붙임 |
| [test_homework_config_writes_only_the_records](../../../tests/integration/test_compose.py#test_homework_config_writes_only_the_records) | 필요 없음 | 12.5절 구성이 GPU 이미지로 다시 켜도 이어지고, 데이터·연구 설정·실험 폴더는 읽기 전용, 시도 기록·검사 기록·숙제 폴더만 쓰기이며 키가 없음 |
| [test_collection_secrets_overlay_mounts_the_store_read_only](../../../tests/integration/test_compose.py#test_collection_secrets_overlay_mounts_the_store_read_only) | 필요 없음 | 4.1.1절 덧붙임 구성이 열쇠 파일과 수집용 저장 파일을 읽기 전용으로 붙이고, 경로 변수로 호스트 경로를 바꾸며(기존 저장소의 변수는 영향이 없음), 덧붙임 없이도 키 없이 구성이 해석됨 |
| [test_collection_telegram_overlay_lets_the_disk_notice_reach_the_bot](../../../tests/integration/test_compose.py#test_collection_telegram_overlay_lets_the_disk_notice_reach_the_bot) | 필요 없음 | 8.7절 덧붙임 구성이 텔레그램 폴더를 쓰기로 붙이고 한도를 넘기며, 기본 구성에는 텔레그램 폴더가 없음 |
| [test_trading_config_connects_the_account_risk_and_telegram_folders](../../../tests/integration/test_compose.py#test_trading_config_connects_the_account_risk_and_telegram_folders) | 필요 없음 | 13.6절 구성의 세 서비스가 정한 이미지·사용자·명령으로 GPU와 Docker 소켓 없이 돌고, 목표는 목표 폴더에만 쓰며 위험 관리·계좌·텔레그램·키가 없고, 매매는 데이터 폴더(`ROBOFRAMEWORK_DATA_DIR=/data`)와 목표 폴더를 읽기만 하며, 위험 관리 설정은 읽기 전용, 긴급 정지 폴더는 봇만 쓰고, 키 저장소는 덧붙임 구성으로 매매와 봇에 서로 다른 저장 파일을 붙임. 올리기의 별칭·Supabase 주소·공개 키는 매매에만 넘김(13.8) |
| [test_trading_allocation_overlay_mounts_the_allocation_and_model_folders](../../../tests/integration/test_compose.py#test_trading_allocation_overlay_mounts_the_allocation_and_model_folders) | 필요 없음 | 13.6절·13.7.1절·13.7.4절: 모든 날로 배우는 덧붙임 구성은 목표 컨테이너에만 두 장부를 읽기 전용으로 붙이고, 주지 않으면 그대로임. 기본 구성은 운용 번호와 첫날만 넘기고(비면 빈 값) 목표 컨테이너의 메모리 한도가 있으며, 덧붙임 구성이 목표 컨테이너에만 운용 시도 기록 폴더(기본 `<기록 폴더>/../allocations`, 바꿀 수 있음)를 읽기 전용으로, 모델 폴더를 쓰기로 붙이고 위험 관리·계좌·키는 붙이지 않음 |
| [test_policy_pointer_overlay_mounts_only_the_live_folder](../../../tests/integration/test_compose.py#test_policy_pointer_overlay_mounts_only_the_live_folder) | 필요 없음 | 13.7.5절: 덧붙임 구성은 목표 컨테이너에만 `live` 폴더를 폴더째 읽기 전용으로 붙이고 그 변수만 `/policy`로 바꿈. `.env`에 폴더를 적고 이 구성, 운용 시도 구성, 또는 둘 다를 빼먹으면 목표 서비스의 시작 검사가 까닭과 함께 거절함 |
| [test_bundle_overlay_gives_the_records_to_the_trading_service_read_only](../../../tests/integration/test_compose.py#test_bundle_overlay_gives_the_records_to_the_trading_service_read_only) | 필요 없음 | 13.13 기본 구성에는 `.env`에 값이 있어도 켜지지 않고, 덧붙임 구성은 매매 컨테이너에만 여덟을 읽기 전용으로 붙이며 다른 컨테이너는 그대로다 |
| [test_live_ledger_overlay_mounts_three_folders_read_only](../../../tests/integration/test_compose.py#test_live_ledger_overlay_mounts_three_folders_read_only) | 필요 없음 | 13.13.1 기본 구성과 굳히기 구성에는 `.env`에 실전의 폴더가 있어도 넘어가지 않고, 덧붙임 구성은 매매 컨테이너에만 셋을 읽기 전용으로 붙이고 변수 셋만 더하며, 변수가 비면 그 이름을 말하고 실패한다 |
| [test_the_trading_container_reads_the_live_ledger_read_only](../../../tests/integration/test_compose.py#test_the_trading_container_reads_the_live_ledger_read_only) | 필요 없음 | 13.13.1 진짜 매매 컨테이너가 지어낸 장부(권한 600)를 읽기 전용으로 붙인 채 잠그고 읽는다. 호스트가 쓰려고 잠근 동안에는 잠그지 못하고, 어느 폴더에도 쓰지 못하며, 주인이 다르면 읽지 못한 것이 되고, 폴더가 없으면 그 자리를 말하고 뜨지 않는다. 이미지를 만들지 않고 있는 시험용 이미지에 지금 코드를 붙인다. 이미지가 없으면 건너뛴다 |
| [test_agents_overlay_mounts_the_agents_folder_on_the_bot_only](../../../tests/integration/test_compose.py#test_agents_overlay_mounts_the_agents_folder_on_the_bot_only) | 필요 없음 | 14.7.1 기본 구성의 봇에는 `.env`에 값이 있어도 에이전트 폴더와 켜는 값이 없고, 덧붙임 구성이 봇에만 에이전트 폴더를 읽기 전용으로, 그 안의 `control/`만 쓰기로 붙이고(없는 폴더를 Docker가 만들지 않음) 켜는 값을 넘기며, 목표·매매 컨테이너와 봇의 다른 붙임과 변수는 그대로임. 확인 장부의 덧붙임 구성은 봇에만 그 폴더를 읽기 전용으로 붙이고 다른 것은 그대로임 |
| [test_feedback_overlay_mounts_only_the_feedback_folders_and_its_key](../../../tests/integration/test_compose.py#test_feedback_overlay_mounts_only_the_feedback_folders_and_its_key) | 13.12(F7) 피드백 컨테이너는 덧붙임 구성을 줄 때만 있고, `context`·`inbox`는 읽기 전용, `interpreted`와 LLM 폴더만 쓰기, 키는 피드백용 저장 파일뿐이며, 텔레그램 폴더 전체·계좌·위험 관리·목표·데이터 폴더와 증권사·텔레그램 변수가 없다. 다른 세 서비스는 덧붙여도 그대로 |
| [test_feedback_container_sees_only_its_folders_and_no_broker_or_bot_keys](../../../tests/integration/test_compose.py#test_feedback_container_sees_only_its_folders_and_no_broker_or_bot_keys) | 13.12(F7) 시험용 이미지의 진짜 컨테이너 안에서 `/feedback`에 세 폴더만 보이고 보낼 함·답 파일·계좌·위험 관리·목표 폴더가 없으며, `context`·`inbox`에는 쓸 수 없고 `interpreted`에만 쓰고, 환경에 `KIS_`·`TELEGRAM_` 변수가 없다(셸에 가짜 토큰과 키를 두어도). LLM은 부르지 않는다 |
| [test_realtime_config_writes_only_the_data_folder_with_its_own_keys](../../../tests/integration/test_compose.py#test_realtime_config_writes_only_the_data_folder_with_its_own_keys) | 필요 없음 | 15.6절 구성이 수집 이미지로 GPU 없이 돌고, 데이터 폴더와 텔레그램 폴더만 쓰기, 목표·계좌·휴장일은 읽기 전용, 위험 관리 폴더가 없으며, 덧붙임 구성이 실시간용 저장 파일을 붙임. 장중 감시 설정은 기본 `on`이고 끌 수 있으며 계좌 키·Supabase 값이 없음(15.7) |
| [test_collection_image_runs_without_gpu_or_training_libraries](../../../tests/integration/test_compose.py#test_collection_image_runs_without_gpu_or_training_libraries) | 필요 없음 | 수집 이미지가 GPU 없이 떠서 `status`를 보이고, PyTorch와 XGBoost가 없음. 서버는 부르지 않는다. |
| [test_images_carry_the_built_rust_extension_without_rust](../../../tests/integration/test_compose.py#test_images_carry_the_built_rust_extension_without_rust) | 필요 없음 | 수집 이미지와 GPU 이미지 모두 `roboframework._native.NATIVE`가 참이고(경고 없이), 실행 단계에 `cargo`, `rustc`, `cc`, `gcc`가 없음 |
| [test_services_run_healthy_as_non_root](../../../tests/integration/test_compose.py#test_services_run_healthy_as_non_root) | 필요 | 두 서비스가 root가 아닌 사용자로 `healthy`가 되고 시작 로그를 남김 |
| [test_libraries_use_the_gpu_in_the_container](../../../tests/integration/test_compose.py#test_libraries_use_the_gpu_in_the_container), [test_gpu_check_fails_loudly_without_a_gpu](../../../tests/integration/test_compose.py#test_gpu_check_fails_loudly_without_a_gpu) | 필요 | 학습 컨테이너 안의 `gpu-check`가 둘 다 GPU를 씀. GPU를 주지 않은 컨테이너의 `gpu-check`는 `1`과 까닭을 냄 |
| [test_experiments_container_reads_data_and_writes_only_the_journal](../../../tests/integration/test_compose.py#test_experiments_container_reads_data_and_writes_only_the_journal) | 필요 | `/data`와 `/experiments`에 쓰지 못하고 `/journal`에 쓴 파일의 주인이 이 사용자이며 실험 명령이 뜸 |
| [test_killed_service_process_is_restarted](../../../tests/integration/test_compose.py#test_killed_service_process_is_restarted) | 필요 | 학습 서비스의 프로세스를 `SIGKILL`로 죽이면 그 컨테이너만 재시작 횟수가 늘고 다시 `healthy`가 됨 |

- 프로세스 죽이기는 `docker compose exec`로 컨테이너 안에서 init(PID 1)의 자식인 서비스 프로세스에 `kill -KILL`을 보낸다. `docker kill`은 사용자가 멈춘 것으로 다루어질 수 있어, 프로세스가 스스로 죽는 경우를 흉내 내지 못한다.
- **실전 연습의 상자**(13.16)는 [test_practice_box](../../../tests/integration/test_practice_box.py)가 지어낸 시세, 목표, 받아들인 계좌로 본다. 막을 하나씩 꺼도 다음 막이 멈추고 그때마다 가짜 증권사의 장부가 비었는지, 같은 디스크의 폴더를 붙인 것을 아는지, 줄 넷이 돌아 `practice judge`의 코드가 읽는지 본다. 늦은 승인과 모르는 체결은 [test_each_repaired_row_passes_with_fake_services](../../../tests/integration/test_practice_box.py#test_each_repaired_row_passes_with_fake_services)에서 새 상자 하나씩으로 따로 확인한다. `RF_IT_FAKETIME`이 있어야 돌고, 줄 넷은 6분쯤 걸린다.
- **실전 매매 서비스의 구성**(13.15.1)은 [test_live_trading](../../../tests/integration/test_live_trading.py)이 지어낸 폴더와 키로 본다. 이미지를 만들지 않고 시험용 이미지에 지금 코드를 붙인다. 밖으로 나가는 길이 없는 네트워크와 무작위 이름([Live](../../../tests/integration/test_live_trading.py#Live))만 쓰고, 시험마다 컨테이너, 네트워크, 볼륨이 남지 않았는지 본다.
  - **배포 후보 자체**는 [동일 이미지 시험](../../../tests/integration/test_live_trading.py#test_trading_candidate_in_both_account_modes)으로 본다. 이미지 ID와 OCI 소스 리비전을 주면 네트워크를 끄고 그 이미지에 설치된 코드로 모의·실전 매매를 각각 띄운다. 호스트 소스를 붙이거나 주문 잠금을 풀지 않는다. 두 값 중 하나가 빠지거나 이미지가 없고, 실제 ID나 리비전이 다르면 실패한다. 실행 방법은 [13.15.3](#13153-모의-검증-이미지의-실전-반영-준비)에 있다.
  - 빈 변수마다 `config`가 실패함, 두 컨테이너가 `healthy`가 되고 정한 곳에만 쓰며 `0`으로 멈춤, 틀린 자리마다 `2`와 할 일.
  - 가짜 시계(13.15.2)의 하루: 가리키는 것이 없을 때, 스위치가 꺼졌을 때, 켜졌어도 허가가 없을 때 정한 글을 남기고 주문 없이 저녁까지 간다. `RF_IT_FAKETIME`이 없으면 건너뛴다.
- **AI가 쓴 계산 코드로 열 만들기**([에이전트 설계 19.7](EngineAgents.md#197-합격한-부품으로-실제-계산하기))는 [test_tool_column](../../../tests/integration/test_tool_column.py)이 만들어 둔 샌드박스 이미지로 본다. 이미지를 만들지 않고, 없으면 건너뛴다. 시세는 [make_market](../../../tests/integration/test_tool_column.py#make_market)이 지어내고, 폴더와 시험의 컨테이너 앞말은 [Bench](../../../tests/integration/test_tool_column.py#Bench)가 맡는다. 나쁜 부품은 시험 안의 글로만 있고 상자 밖이면 첫 줄에서 멈춘다.
  - 검사에 합격한 부품의 열이 두 번 만들어도 바이트까지 같다(수 하나와 흐름).
  - 검사를 속인 부품을 흉내 내, 열 만들기만으로도 네트워크, 비밀 값, 저장소, 다른 툴의 파일에 하나도 닿지 못하고, 끝나지 않음·메모리·출력·죽음이 정한 까닭의 `failed`로, 부를 때마다 다른 답이 `unstable`로 끝나는지 본다.
  - 시험마다 컨테이너, 타이머, 볼륨, 임시 파일이 남지 않았는지 본다.

## 8. 수집 서비스

수집 서비스는 [시세 저장과 수집 설계](Data.md)의 수집기 넷을 날마다 알맞은 때에 부른다. 무엇을 받고 실패를 어떻게 처리하는지는 수집기가 정하고, 서비스는 언제 부르는지와 하나가 다른 것을 막지 않게 하는 일만 한다. 시세 조회만 하고 주문과 계좌 API는 쓰지 않는다.

Docker 없이 켜는 명령은 저장소 루트에서 다음과 같다. `.env`에는 [8.1절](#81-설정)의 변수를 적는다.

```sh
uv run --env-file .env python -m roboframework.services run collection   # 켠다. Ctrl+C로 끈다
uv run --env-file .env python -m roboframework.services status           # 상태를 본다
```

- 컴퓨터가 잠들면 서비스도 멈춘다. 깨어나면 1분 안에 때가 지난 것을 받는다. 테마·업종 파일과 ETF 구성은 그날 12시부터 자정 사이에 한 번은 켜져 있어야 받는다. 아니면 그날은 빠지고 되살릴 수 없다.
- 컨테이너 없이 켠 것은 컴퓨터를 켤 때 저절로 켜지지 않는다. 저절로 이어지게 하려면 컨테이너로 켠다([4.1절](#41-수집-서비스)).

### 8.1 설정

[CollectionSettings](../../../src/roboframework/services/collection_settings.py#CollectionSettings)는 바꿀 수 없는 데이터 클래스이고 [CollectionSettings.from_env](../../../src/roboframework/services/collection_settings.py#CollectionSettings.from_env)`(environ)`가 환경 변수에서 읽는다.

| 환경 변수 | 기본값 | 뜻 |
| --- | --- | --- |
| `ROBOFRAMEWORK_DATA_DIR` | 없음(꼭 필요) | 데이터 폴더. 이미 있는 폴더의 절대 경로이고 `~`를 쓸 수 있다. |
| `ROBOFRAMEWORK_COLLECT` | `master_files,etf_components,daily_bars,daily_raw_kis,disclosures` | 켤 수집. `master_files`(테마·업종 파일), `etf_components`(국내 상장 ETF의 구성), `daily_bars`(일봉), `daily_raw_kis`(저녁 일봉, 8.3절), `minute_bars`(1분봉), `disclosures`(DART 공시, 8.3절)를 쉼표로 잇는다. 없거나 비었으면 기본값이다(컨테이너는 이 변수를 비워 넘긴다, 4.1절). |
| `KIS_APP_KEY`, `KIS_APP_SECRET` | 없음(꼭 필요) | 한국투자증권 실전 키. 모의투자 키로는 이 시세를 받을 수 없다. 키 저장소에 있으면 환경 변수가 없어도 된다. |
| `DATA_GO_KR_API_KEY` | 없음(일봉이나 저녁 일봉을 켜면 필요) | 공공데이터포털 인증키. 키 저장소에 있으면 환경 변수가 없어도 된다. |
| `DART_API_KEY` | 없음(공시를 직접 켜면 필요) | DART 오픈API 인증키. 수집용 키 저장 파일에 있다(4.1.2, S51). 기본값으로 켠 공시는 키가 없으면 그 수집만 끄고, 시작 로그와 `status`에 `공시: 키 없음, 꺼짐`을 남긴다(E941). `ROBOFRAMEWORK_COLLECT`에 `disclosures`를 직접 적었으면 키가 없을 때 설정 오류 `2`다. |
| `ROBOFRAMEWORK_KIS_CALL_INTERVAL` | `0.06` | 한국투자증권 호출 간격(초). 0.05 이상이다. 새로 만든 실전 앱키는 처음 3영업일 동안 `0.4`로 둔다. |
| `ROBOFRAMEWORK_DAILY_FLOWS` | 없음(꺼짐) | 시세 밖의 자료 넷을 날마다 더 받는다(8.8). 글의 뜻은 [시세 저장과 수집 설계 19.7절](Data.md#197-날마다의-수집)의 켜는 값과 같다(`investor,credit`, `all` 등). 비었으면 그 코드를 가져오지도 않고 지금과 같다. 모르는 이름이면 시세 수집은 그대로 뜨고 이 기능만 끄고 알린다(8.8). |
| `ROBOFRAMEWORK_DAILY_FINANCIALS` | 없음(꺼짐) | 새로 접수된 분기 재무를 날마다 받는다(8.10). `on`, `1`, `true`, `yes`는 켬, `off`, `0`, `false`, `no`는 끔이다. 채우기를 마친 뒤에 켠다. 글이 틀리거나 공시 수집(과 `DART_API_KEY`)이 없으면 시세 수집은 그대로 뜨고 이 기능만 끄고 알린다. |

- 데이터 폴더가 없으면 만들지 않고 오류를 낸다. 경로를 잘못 적으면 빈 폴더에 7년치를 처음부터 다시 받게 되기 때문이다. 전에 받은 시세가 있으면 그 폴더를 준다. 그러면 빠진 날만 받는다.
- 테마·업종 파일은 기본으로 켜고 날마다 받는다(사용자 결정 E459). 테마 파일은 자주 바뀌지 않지만, 시장 참여자가 인식하는 묶음이 언제 바뀌는지 알아내는 것도 목적이므로 주기를 줄이지 않는다.
- ETF 구성도 기본으로 켠다. 지나간 날을 되살릴 수 없기 때문이다(E483).
- 1분봉은 기본으로 끈다. 처음 1년치는 350종목에 5.8시간쯤 걸린다.
- 공시는 기본으로 켠다(E910, E931). 공시 수집을 M3에서 시작하기로 했고, 하루치는 HTTP 열 번 안팎이며, 지나간 날도 되살릴 수 있지만 늦게 시작할수록 첫 실행이 길어지기 때문이다. 기본값에서 `DART_API_KEY`가 저장소에도 환경 변수에도 없으면 공시만 끄고 나머지 수집으로 뜬다(사용자 결정 E941). DART 키가 없는 컴퓨터도 설정을 바꾸지 않고 수집을 돌리게 하기 위해서다. 꺼진 수집은 [CollectionSettings](../../../src/roboframework/services/collection_settings.py#CollectionSettings)의 `keyless`에 남고, 시작 로그(경고)와 `status`에 `공시: 키 없음, 꺼짐`이 나온다. 사용자가 `ROBOFRAMEWORK_COLLECT`에 `disclosures`를 직접 적었으면 켜라는 뜻이 분명하므로 키가 없을 때 전처럼 설정 오류 `2`로 끝낸다. 저장소를 쓸 수 없는 것(아래)은 기본값이어도 오류다.
- **키 셋은 `get_secret(name, environ=environ)`으로 읽는다**(S45, [키 보관 설계 5절](EngineSecrets.md#5-키를-읽는-한-곳)). 키 저장소의 저장 파일에 그 이름이 있으면 그 값이고, 없으면 같은 이름의 환경 변수다. 그래서 `.env`에만 키가 있어도 전과 같이 돌고, 저장소로 옮긴 뒤에는 `.env`의 키 줄을 지워도 된다. 저장소의 경로는 `environ`의 `ROBOFRAMEWORK_SECRETS_KEY_FILE`, `ROBOFRAMEWORK_SECRETS_FILE`(없으면 XDG 기본 경로)이다. 컨테이너에서는 4.1절이 정한다.
- 키가 저장소에도 환경 변수에도 없거나, 앞뒤에 공백이 있거나, 저장소를 쓸 수 없으면(열쇠 파일이 없거나 권한이 넓거나 저장 파일과 맞지 않음, 저장 파일이 깨짐) 키 이름을 담은 `ValueError`다. 기본값으로 켠 공시의 키가 없기만 한 것은 예외다(위). 그래서 `run collection`은 설정 오류 `2`로 끝난다(6절).
- 잘못된 값은 변수 이름을 담은 `ValueError`다. 키의 값은 오류와 `repr`에 넣지 않는다.
- `status`는 키의 값이 필요 없으므로 데이터 폴더와 켤 수집만 읽는다([data_dir_from_env](../../../src/roboframework/services/collection_settings.py#data_dir_from_env), [jobs_from_env](../../../src/roboframework/services/collection_settings.py#jobs_from_env)). 기본값으로 켠 공시의 키가 있는지만 [keyless_jobs](../../../src/roboframework/services/collection_settings.py#keyless_jobs)로 보고, 없으면 그 수집을 끔으로 적는다.
- [CollectionJob](../../../src/roboframework/services/collection_settings.py#CollectionJob)은 수집의 종류다. 적힌 순서가 먼저 하는 차례다.

### 8.2 때

[latest_slot](../../../src/roboframework/services/collection.py#latest_slot)`(job, now) -> datetime | None`은 `now`까지 온 가장 늦은 예정 시각이다. 모두 한국 시각이다. 테마·업종 파일과 ETF 구성은 오늘 것만 받을 수 있으므로 오늘의 예정 시각 전이면 `None`이고, 할 때가 아니다. 아래에서는 이 둘을 **그날만 받는 수집**이라 한다.

| 수집 | 예정 시각 | 이유 |
| --- | --- | --- |
| 테마·업종 파일 | 날마다 12시(주말도) | 저장소는 그날 처음 받은 것을 남긴다. 너무 일찍 받으면 전날 것이 오늘 것으로 남는다. 아래 근거를 본다. |
| ETF 구성 | 날마다 12시(주말도), 테마·업종 파일 다음 | 아래 근거를 본다. |
| 일봉 | 평일 13시 | 공공데이터포털이 앞 영업일의 원주가를 올리는 때다. 지수와 수정주가는 앞 거래일 것까지 함께 받는다. |
| 저녁 일봉(`daily_raw_kis`) | 평일 20시 30분, 1분봉보다 먼저 | 장이 끝난 날([시세 저장과 수집 설계 9.6절](Data.md#96-저녁의-임시-원주가)의 20시 30분)의 원주가·지수·수정주가를 다음 날 장 시작 전에 갖추려고 한다. 꺼져 있었으면 켜자마자(예: 다음 날 아침) 받는다. |
| 1분봉 | 평일 20시 30분 | 그날의 장이 끝나 하루치가 다 모이는 때다. |
| 공시(`disclosures`) | 날마다 6시(주말도) | 전날까지의 공시를 받는다. 7시 30분의 목표 만들기([13.7절](#137-목표-서비스)) 전에 끝나게 새벽에 둔다([시세 저장과 수집 설계 14.6절](Data.md#146-수집-서비스가-부를-함수)). 주말과 휴일에도 돌아 공시가 없는 날을 받은 기록에 남긴다. 늦게 켜졌으면 켜자마자 받는다. |

- 12시의 근거: 2026-12-17에 실제 서버에서 받은 종목 파일 둘은 안의 날짜가 그날 07:35이고 서버의 마지막 수정 시각은 10:55였다. 하루만 본 값이라 여유를 1시간쯤 두었다. 바꾸기 쉽게 `MASTER_FILES_TIME` 상수 하나로 둔다. 12시 전에 손으로 받은 파일이 있으면 수집기가 그대로 둔다.
- ETF 구성을 12시에 받는 근거: 공급원이 구성을 언제 그날 값으로 바꾸는지는 모른다. 저장소는 ETF마다 받은 순간을 적고 어떤 시각의 판단에는 그때까지 받은 것만 쓰므로([시세 저장과 수집 설계 12.2절](Data.md#122-저장)), 전날 값을 받아도 미래를 미리 아는 일은 없고 하루 늦게 알 뿐이다. 그래서 세 가지로 정했다.
  - ETF의 목록이 종목 마스터 파일에서 오므로, 그날의 마스터 파일이 바뀐 뒤(12시)에 받아야 그날 상장된 ETF가 들어온다.
  - 되살릴 수 없으므로 실패해도 그날 안에 여러 번 다시 할 시간을 남긴다.
  - 날마다 같은 시각이어야 바뀐 날을 견줄 수 있다. 바뀌는 때를 알게 되면 `ETF_COMPONENTS_TIME` 상수 하나를 고친다.
  - 주말에도 받는다. 금요일에 바뀐 것이나 금요일에 빠진 것을 월요일 전에 알 수 있고, 몇 분이면 끝난다.
- ETF 구성을 받다가 자정이 지나면 수집기가 그때까지 받은 것을 저장하고 끝낸다. 자정 뒤에 온 것은 버린다. 서비스가 자정에 끊으면 아직 저장하지 않은 것(100개 미만)을 잃으므로 끊지 않는다. 다만 ETF 목록의 응답이 자정을 넘겨 오면 새 날의 목록으로 남지 않게 버린다.
- 테마·업종 파일을 받다가 자정이 지나면 요청을 더 보내지 않고 끊는다. 자정 전에 보낸 요청의 응답이 자정 뒤에 오면 그 파일도 저장하지 않고 버린다. 새 날의 파일을 12시 전에 받아 그날 것으로 남기지 않기 위해서다.
- 예정 시각의 일을 끝까지 마치면 그 예정 시각을 상태 파일에 적는다. 가장 늦은 예정 시각이 적혀 있지 않으면 할 때가 된 것이다. 그래서 꺼져 있는 동안 지난 것은 켜자마자 한 번에 받고(수집기가 빠진 날을 모두 찾는다), 이미 마친 것은 다시 켜도 부르지 않는다.
- 상태 파일의 예정 시각이 지금보다 늦으면 믿지 않는다. 컴퓨터 시계가 잠깐 틀렸다가 돌아온 경우다.
- 평일 휴장일에도 부른다. 휴장일을 미리 알 수 없고, 수집기가 거래일을 확인해 받을 것이 없다고 알려 준다.
- 할 일이 없으면 길어야 60초씩 기다리며 시계를 다시 본다. 기다리는 동안 컴퓨터가 잠들면 남은 시간이 줄지 않기 때문이다.

### 8.3 수집 하나의 실행

[build_jobs](../../../src/roboframework/services/collection_jobs.py#build_jobs)`(settings, break_point, state, *, http=None, clock=None) -> dict[CollectionJob, Callable[[], str | None]]`이 켠 수집마다 부를 함수를 만든다. 함수는 끝까지 마쳤으면 `None`, 아직 올라오지 않은 자료가 있으면 그 설명을 돌려준다.

- 한국투자증권 시세 객체는 하나만 만들어 모든 수집이 함께 쓰고, 수집은 스레드 하나에서 하나씩 한다. 그래서 호출 간격과 토큰을 나눠 쓰는 일이 없다. 토큰은 데이터 폴더의 파일에 두어, 다시 켜도 새로 발급받지 않는다.
- 수집기는 부를 때마다 새로 만든다. 중간에 끊긴 실행의 실패 횟수가 다음 실행에 남지 않게 하기 위해서다.
- ETF 구성: `EtfComponentCollector.collect`([시세 저장과 수집 설계 12.3절](Data.md#123-수집))를 부른다. 그날 못 받은 ETF가 남으면 그 수를 돌려주고 다시 부른다.
  - ETF 둘 이상이 실패하면 수집기는 나머지를 남기고 멈춘다. 다음 실행은 실패한 것을 뒤로 미루고 남은 것부터 받으므로, 멈춰도 같은 날 안에 다시 부른다([8.4절](#84-순서와-실패)). 마지막 시도까지 남은 것의 수는 `status`에 나온다.
  - 멈췄을 때 그날 받기로 한 ETF 가운데 **아직 한 번도 묻지 않은 것**이 남았으면 [RetrySoon](../../../src/roboframework/services/collection.py#RetrySoon)을 내어 몇 분 뒤에 다시 부르게 한다(사용자 요청 E519). 12시부터 잠깐만 켜 두는 날에도 그날 것을 다 받게 하기 위해서다. 실패로 적힌 것만 남았으면 지금처럼 멈춤을 그대로 낸다(2시간 뒤). 묻지 않은 것은 그날의 ETF 목록(`read_etfs`)에 있는데 물어본 것(`read_day`)에 없는 것이다. 기록을 읽지 못하면 묻지 않은 것이 없다고 본다.
  - 사용자가 고치거나 한도가 풀려야 하는 멈춤(`AUTH`, `DAILY_LIMIT`, `STORAGE`)은 묻지 않은 것이 남아도 곧 다시 하지 않는다. 몇 분마다 같은 오류를 내고 토큰 발급과 호출 한도를 쓰기 때문이다.
  - ETF 목록은 테마·업종과 같은 파일 서버에서 오고, 구성은 한국투자증권 API에서 온다. 파일 서버가 막혀도 구성은 받을 수 있다. 목록의 실패는 수집 단계 이름 `etf_list`로 [실패 처리](Data.md#8-실패-처리)를 따르고, 그래도 받지 못하면 가장 최근에 받은 날의 목록으로 계속하며 그 날짜를 경고로 남긴다. 그날 새로 상장된 ETF는 빠진다. 받은 목록이 하나도 없으면 멈춘다.
- 일봉: `DailyBarCollector.collect`([시세 저장과 수집 설계 9.1절](Data.md#91-만들기))를 부른다. 공공데이터포털의 하루 호출 수는 수집기가 세고 지킨다. 마친 뒤 최근 7일에 KOSPI 종가는 있는데 원주가가 비어 온 날이 있으면 늦게 올라오는 것으로 보고 다시 부른다. 종가도 없으면 휴장일로 본다. 더 오래된 날은 다음 예정 시각에만 다시 묻는다.
- 저녁 일봉(`daily_raw_kis`, S48, E858): 다음 날 아침의 목표 만들기([13절](#13-매매-서비스))가 어제 종가까지의 시세로 `MissingMarketDataError` 없이 돌게 한다. [collect_evening](../../../src/roboframework/services/collection_jobs.py#collect_evening)`(collector)`이 `DailyBarCollector`([시세 저장과 수집 설계 9절](Data.md#9-일봉-수집기))의 단계를 이 차례로 부른다.
  1. `collect_provisional_raw()`: 장이 끝난 날의 전종목 원주가를 한국투자증권에서 받아 임시로 쓴다(Data.md 9.6).
  2. `collect_index_closes()`, `collect_kospi200_closes()`: 같은 날의 KOSPI·코스피200 종가.
  3. `collect_adjusted()`: 수정주가. 받을 마지막 날이 지수 종가의 마지막 날이므로 2 뒤에 둔다(Data.md 9.4).
  4. `collect_interest_rates()`: CD 91일 금리. 다른 API라 혼자 실패할 수 있어 마지막에 둔다.
  - 1이 멈추면 뒤를 하지 않고 멈춤을 낸다. 원주가 없이 그날의 지수 종가만 쓰면 원주가와 지수의 날이 어긋나 시세 읽기가 거부하기 때문이다. 2~4의 멈춤은 일봉과 같이 앞의 것을 마친 뒤 처음 멈춤을 낸다. 다음 날 13시의 일봉(`collect()`)이 확정 원주가로 덮고 빠진 것을 채운다.
  - 시세 공급원은 일봉과 같은 것(공공데이터포털 객체를 만들지만 부르지 않음, 한국투자증권 객체 하나)이라 공공데이터포털 키가 필요하다.
  - 멈춤의 단계 이름은 `daily_raw_kis`(저녁 원주가)이고 나머지는 일봉과 같다. `status`에는 `저녁 일봉`으로 나온다.
- 공시(`disclosures`, E910, E931): [collect_disclosures_today](../../../src/roboframework/services/collection_jobs.py#collect_disclosures_today)`(source, data_dir, day, **options)`가 `DisclosureCollector(...).collect(day)`를 한국 시각의 오늘로 부른다. [collect_disclosures](Data.md#146-수집-서비스가-부를-함수)와 같고, 시계·기다리기·`on_stop`을 다른 수집처럼 서비스 것으로 준다. 받은 기록의 다음 날부터 어제까지를 90일 구간으로 나눠 받고, 일주일에 한 번 고유번호 목록을 받는다(Data.md 14.5). 공급원은 `DART_API_KEY`로 만든 DART 연결이고, 요청마다 끊는 곳([BreakPoint](../../../src/roboframework/services/collection.py#BreakPoint)`.check()`)을 거친다.
  - **첫 실행**: 받은 기록이 없으면 2020-01-02부터 받는다. 약 1만 3천 번 요청이라(Data.md 14.7) 몇 시간이 걸릴 수 있다. 그동안 다른 수집이 할 때가 되면 요청과 요청 사이에서 끊고 그것을 먼저 한다(8.4의 자리 내주기). 수집기는 구간마다 저장하고 받은 기록을 적으므로, 끊으면 하던 구간만 버리고 다음에 그 구간부터 잇는다.
  - **한도**: DART 하루 한도(`DAILY_LIMIT`)에 걸리면 수집기가 멈춤(`CollectionStopped`)을 내고, 다음 날 0시까지는 DART를 부르지 않고 바로 멈춘다(Data.md 14.5). 서비스의 2시간 뒤 다시 하기는 그날 안에는 요청 없이 멈춤만 되풀이하고, 다음 날 6시(또는 0시 뒤 다시 하기)부터 이어 받는다. 첫 실행은 한도(일반 2만 번) 안이라 하루나 이틀이면 끝난다.
  - `NOT_READY`로 끝난 실행(받는 동안 건수가 바뀜)은 끝까지 마친 것으로 보고, 다음 날 그 구간부터 잇는다.
  - 멈춤의 단계 이름은 `dart_disclosure`(공시 목록), `dart_corp_code`(고유번호 목록)다. `status`에는 `공시`로 나오고, 받은 기록의 마지막 날을 적는다.
- 1분봉: 코스피200과 코스닥150의 지금 구성 종목을 최근 365일에 대해 받는다. 새로 들어온 종목의 지난 1년도 함께 채워진다. 거래일은 삼성전자(005930)와 KODEX 200(069500)으로 알아낸다. 최근 7일 안의 거래일을 공급원이 아직 주지 않으면 다시 부른다.
  - 구성 종목은 테마·업종과 같은 파일 서버에서 온다. 실패는 수집 단계 이름 `index_members`로 [실패 처리](Data.md#8-실패-처리)를 따른다. 그래도 받지 못하면 마지막으로 받은 목록(상태 파일)으로 계속하고, 그것도 없으면 멈춘다.
- 멈춤(`CollectionStopped`)은 수집기가 기록과 로그에 남긴다. 서비스는 `on_stop`으로 받은 멈춤마다 무엇이 왜 멈췄고 사용자가 무엇을 해야 하는지를 [describe_stop](../../../src/roboframework/services/collection_jobs.py#describe_stop)`(record) -> str`의 한국어 한 줄로 로그에 더한다.

### 8.4 순서와 실패

[CollectionLoop](../../../src/roboframework/services/collection.py#CollectionLoop)`(jobs, state, break_point, *, clock=None)`의 `run()`이 `stop`이 설정될 때까지 돈다.

- 할 때가 된 것 가운데 [8.1절](#81-설정)의 차례가 앞선 것 하나를 한다. 테마·업종 파일, ETF 구성, 일봉, 저녁 일봉, 1분봉, 공시의 차례다. 공시를 마지막에 두는 것은 첫 실행이 길어 끊긴 뒤 다른 수집을 먼저 하게 하기 위해서다.
- 멈추거나, 예외가 나거나, 아직 올라오지 않은 자료가 있으면 2시간(`RETRY_INTERVAL`) 뒤에 그것만 다시 한다. 기다리는 동안 다른 수집은 제 차례대로 한다. 이미 받은 것은 수집기가 건너뛴다.
  - 수집이 `RetrySoon(problem)`을 내면 5분(`SOON_RETRY_INTERVAL`) 뒤에 다시 한다. 아직 묻지 않은 것이 남은 채 멈췄다는 뜻이다([8.3절](#83-수집-하나의-실행)의 ETF 구성). 상태 파일의 `problem`에는 그 `problem`을, `retry_at`에는 5분 뒤를 적는다. 다시 해서 묻지 않은 것이 없어지면 다음 멈춤부터는 2시간이다.
  - 그날만 받는 수집은 그날이 끝날 때까지 되풀이한다. 다음 시도가 23시 30분을 넘게 되면 23시 30분으로 당겨, 저녁에 네트워크를 바꾼 경우에도 자정 전에 한 번 더 해 본다. 막힌 네트워크에서도 자정 전에 끝나는 시각이다.
  - 그 사이에 새 예정 시각이 오면 기다리지 않고 바로 한다. 새로 받을 것이 생겼기 때문이다.
  - **저녁 일봉의 아침 다시 하기**(I75): 저녁 일봉은 그날만 받는 수집이 아니어서 실패하면 밤새 2시간마다 다시 하고, 다음 예정 시각(다음 평일 20시 30분)까지 같은 예정 시각(직전 평일 20시 30분)을 받는다. 자정 뒤에 받아도 수집기의 마지막 날은 장이 끝난 직전 거래일이므로([시세 저장과 수집 설계 9.6절](Data.md#96-저녁의-임시-원주가)) 그날의 종가를 받는다(코드로 확인한 지금의 동작). 다만 2시간 간격이라 새벽에 네트워크가 돌아와도 07:30의 목표 만들기와 08:30의 마지막 다시 만들기를 놓칠 수 있다. 그래서 평일 06시 30분(`MORNING_RETRY_START`)부터 08시 30분(`MORNING_RETRY_END`)까지는 다음 시도를 10분(`MORNING_RETRY_INTERVAL`) 뒤로 당긴다. 06시 30분 전의 실패는 다음 시도를 06시 30분으로 당긴다. 08시 30분을 넘는 시도는 당기지 않는다. 08시 30분은 목표 서비스가 다시 만드는 보통의 마지막 시각(13.7.2)이다.
    - **목표에 필요한 것이 빠졌을 때만 당긴다**: 임시 원주가, 지수 종가(KOSPI, KOSPI200), 수정주가가 멈췄을 때 당긴다. 마지막 날의 수정주가가 빠지면 목표 명령이 거부하거나(`stale_adjusted`, 13.7.2) 일부 종목으로만 목표가 만들어지기 때문이다. **CD 금리만** 멈췄으면 당기지 않고 2시간 간격 그대로다. [collect_evening](../../../src/roboframework/services/collection_jobs.py#collect_evening)이 그때 [EveningRatesStopped](../../../src/roboframework/services/collection.py#EveningRatesStopped)로 멈춤을 감싸 알린다(멈춤의 글과 종류는 그대로). 인증, 하루 한도, 저장의 멈춤은 앞과 같이 당기지 않는다.
    - 인증 오류(`AUTH`), 하루 한도(`DAILY_LIMIT`), 저장 오류(`STORAGE`)로 멈췄으면 당기지 않고 2시간 그대로다. 사람이 고쳐야 하거나 한도가 풀리지 않은 채 10분마다 공급원을 부르지 않기 위해서다. 멈춤과 다시 시도의 규칙([시세 저장과 수집 설계 8.1절](Data.md#81-처리표))은 수집기가 그대로 지킨다.
    - 그날의 저녁 일봉을 이미 마쳤으면 아무것도 하지 않는다(예정 시각을 마친 것으로 적었다). 평일 휴장일 아침에도 같은 규칙이고, 받을 것이 없으면 수집기가 그렇게 알려 끝난다. `collector/`는 바꾸지 않는다.
  - 사용자가 고쳐야 하는 멈춤과 하루 한도도 같다. 하루 한도면 수집기가 풀리는 시각까지 공급원을 부르지 않는다.
  - 서비스를 다시 켜면 기다리지 않고 바로 다시 해 본다. 사용자가 고치고 켰을 수 있기 때문이다.
- 어떤 예외도 다른 수집과 서비스를 멈추지 않는다. 예상하지 못한 예외는 종류와 난 곳만 로그에 남긴다.
- 파일 서버를 막는 네트워크가 있다(연결은 되고 응답이 없다. 2026-12-17에 확인). 거기서는 한 번 시도하는 데 8분쯤 걸리고 그동안 다른 수집이 밀린다. 밀려도 된다. 일봉과 1분봉은 몇 시간 늦게 받아도 잃는 것이 없고, 길어야 하루에 일곱 번, 모두 한 시간쯤이기 때문이다. 동시에 부르지 않는 것은 시세 객체 하나를 한 번에 하나만 쓰기 위해서다.
  - 파일 서버에서 받는 단계가 `TRANSIENT`로 멈추면, 로그와 상태의 할 일에 다른 네트워크(예: 휴대전화 핫스팟)에서 해 보라는 말을 더한다. 네트워크를 바꾸고 서비스를 다시 켜면 바로 해 본다.
- 자리 내주기: 일봉이나 1분봉은 몇 시간 걸릴 수 있다. 그 사이에 그날만 받는 수집을 할 때가 되면 하던 것을 요청과 요청 사이에서 끊고, 그것을 먼저 한 뒤 끊은 것을 이어서 한다. 그날만 받는 수집끼리는 끊지 않는다. 몇 분이면 끝나기 때문이다.
  - 공시는 다른 어느 수집이든 할 때가 되면 끊는다. 첫 실행이 몇 시간 걸려도 일봉, 저녁 일봉, 1분봉을 막지 않게 하기 위해서다. 끊긴 공시는 그 수집들을 마친 뒤 이어서 한다(차례가 마지막이다).

끊는 곳은 [BreakPoint](../../../src/roboframework/services/collection.py#BreakPoint)`(stop)`다. 공급원이 요청을 보내기 직전(`check()`)과 다시 시도하기 전에 기다릴 때(`sleep(seconds)`)만 [CollectionInterrupted](../../../src/roboframework/services/collection.py#CollectionInterrupted)를 낸다. 파일을 쓰는 중에는 끊지 않으므로 쓰던 파일은 늘 끝난다.

- `CollectionInterrupted`는 `Exception`이 아니라 `BaseException`의 하위다. 공급원과 수집기가 모르는 `Exception`을 실패로 바꾸어 세거나 다시 시도하지 않게 하기 위해서다.
- ETF 구성과 1분봉은 아직 저장하지 않은 종목(100개 미만, 1분쯤의 호출)을 다음에 다시 받는다. 일봉은 받은 종목까지 저장한다.
- **종료 신호(I82)**: 같은 곳에서 멈추고, 답을 받는 중이면 받던 연결도 끊는다. 큰 답은 받는 데 300초까지 허락하므로 끝까지 기다리면 유예 60초를 넘겨 강제로 끝난다.
  - 수집 서비스의 모든 연결(한국투자증권, 공공데이터포털, DART)은 `collection_jobs.py`의 한 함수(`_guarded_http`)를 거친다. 그 함수가 `stoppable_http`에 종료 신호를 넘기고([데이터와 외부 연결 설계 6.1.2절](Connectors.md#612-http와-호출-간격)), `code`가 `stopped`인 오류를 `CollectionInterrupted`로 바꾼다. 그래서 끊긴 요청은 실패로 세지 않고, 쉬었다 다시 하지 않으며, 멈춤 기록과 상태 파일의 `problem`에 남지 않는다. 다시 켜면 그 요청부터 다시 받는다.
  - 다른 수집에 자리를 내줄 때는 받던 답을 끝까지 받는다. 끊으면 같은 답을 처음부터 다시 받아야 한다.
  - 주문과 텔레그램의 연결에는 종료 신호를 넘기지 않는다. 주문을 받는 중에 끊으면 결과를 모르게 된다. `stoppable_http`를 쓰는 곳은 수집뿐이고 시험이 지킨다.
  - 사람이 부르는 채우기 명령(`roboframework.collector.*`)에는 신호 처리기가 없다. 종료 신호를 받으면 파이썬의 처음 동작대로 바로 끝나므로 이 방법이 필요 없다.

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

[describe_status](../../../src/roboframework/services/collection_status.py#describe_status)`(data_dir, enabled, now, keyless=()) -> str`가 `status` 명령의 글을 만든다. 저장된 파일만 읽는다. 서비스가 켜져 있는지, 키가 없어 꺼진 수집(`공시: 키 없음, 꺼짐`, 8.1절), 그리고 수집마다 다음을 적는다.

- 켜짐이나 꺼짐, 마지막 성공, 마지막 시도가 끝나지 못한 이유와 다시 할 시각
- 테마·업종 파일은 네 파일을 모두 받은 마지막 날과, 테마 파일의 내용이 마지막으로 바뀐 날. 바뀐 날은 받은 날 가운데 내용이 앞서 받은 것과 달라진 첫날이고, 앞서 받은 날을 함께 적는다. 체크섬이 같으면 같은 것으로 보고, 다르면 압축을 풀어 안의 내용을 견준다. 내용은 그대로인데 압축만 새로 한 것을 바뀐 것으로 보지 않기 위해서다. 압축 파일에 적힌 만든 날짜도 함께 적는다.
- 풀리지 않은 멈춤: 단계, 종류와 코드, 멈춘 날과 종목, 사용자가 할 일. 단계는 `STAGE_LABELS`의 이름으로 적는다. 일봉은 원주가, KOSPI 종가, 코스피200 종가(`kospi200_close`), 증권그룹, 수정주가, CD 91일 금리 단계다.
- 빠진 날: 수와 가장 최근의 열 날

| 수집 | 빠진 날 |
| --- | --- |
| 테마·업종 파일 | 처음 시도한 날(더 일찍 받은 파일이 있으면 그날)부터 어제까지 네 파일 가운데 하나라도 없는 날. 되살릴 수 없다. 오늘 아직 받지 않은 파일은 따로 적는다. |
| ETF 구성 | 처음 시도한 날(더 일찍 받은 날이 있으면 그날)부터 어제까지 받기를 시작하지 못한 날. 되살릴 수 없다. 최근 14일에 일부 ETF만 받은 날은 못 받은 수와 함께, 오늘은 받음·목록이 안 옴·남음의 수를 따로 적는다. |
| 일봉 | 2020-01-02부터 원주가가 올라와 있을 날 가운데 원주가가 없는 날 |
| 1분봉 | 최근 365일의 장이 끝난 날 가운데, 마지막으로 받은 구성 종목에서 하나라도 받지 못한 날. 종목 목록을 받은 적이 없으면 셀 수 없다고 적는다. |

- 평일만 세고, 저장된 KOSPI 종가로 휴장일임을 알 수 있는 날은 뺀다. 마지막 종가보다 뒤의 평일은 휴장일인지 알 수 없으므로 넣고, 그 사실을 글에 적는다.
- 한 수집의 파일을 읽을 수 없으면 그 사실과 경로를 적고 나머지를 계속 적는다.

### 8.7 남은 디스크 알림

시세가 쌓여 디스크가 차기 전에 사람이 알게 한다(E898). 수집 서비스가 수집과 따로 도는 스레드에서 [DiskWatch](../../../src/roboframework/services/disk_watch.py#DiskWatch)로 10분마다 데이터 폴더가 있는 디스크의 남은 공간을 본다.

- 남은 공간이 한도보다 적으면 텔레그램 폴더의 보낼 함([14.3절](#143-텔레그램-폴더))에 `[수집] 남은 디스크가 <n>GB로 <한도>GB보다 적다 (<데이터 폴더>)`를 둔다. 봇 서비스가 보낸다.
- **하루(한국 시각)에 한 번**만 알린다. 알린 날을 데이터 폴더의 `services/collection/disk_alert.json`(`{"alerted_on": "<날짜>"}`)에 적어, 다시 켜도 그날 또 알리지 않는다. 공간이 다시 늘어도 그 파일은 그대로 둔다.
- 한도는 `ROBOFRAMEWORK_DISK_ALERT_GB`(기본 `30`, 0보다 큰 수)다. 틀리면 `run collection`이 `2`로 끝난다.
- 텔레그램 폴더는 `ROBOFRAMEWORK_TELEGRAM_DIR`(이미 있는 폴더)다. 정하지 않으면 알리지 않고, 공간이 적을 때 로그에 경고만 남긴다. 컨테이너는 덧붙임 구성 [deploy/compose.collection.telegram.yaml](../../../deploy/compose.collection.telegram.yaml)이 호스트의 `ROBOFRAMEWORK_TELEGRAM_DIR`을 `/telegram`에 붙인다. 기본 구성에 넣지 않은 것은 텔레그램을 쓰지 않는 컴퓨터에서도 수집이 뜨게 하기 위해서다(4.1.1의 나눈 까닭과 같다).
- 공간을 읽지 못하거나 보낼 함에 쓰지 못하면 로그에 남기고 수집은 계속한다.

```sh
docker compose --env-file .env -f deploy/compose.collection.yaml -f deploy/compose.collection.secrets.yaml -f deploy/compose.collection.telegram.yaml up --build --detach --wait
```

### 8.8 시세 밖 자료의 날마다 갱신

`ROBOFRAMEWORK_DAILY_FLOWS`(8.1)가 있으면 수집 서비스가 날마다 시세 밖의 자료 넷(투자자별 매매, 공매도, 신용 잔고, 대차 거래)을 `roboframework.collector.flows`의 `run_daily_flows`([시세 저장과 수집 설계 19.7절](Data.md#197-날마다의-수집))로 더 받는다(M10-T3). 이 일은 [DailyFlows](../../../src/roboframework/services/collection_flows.py#DailyFlows)가 하고, [CollectionLoop](../../../src/roboframework/services/collection.py#CollectionLoop)는 할 때가 된 수집이 하나도 없을 때만 그것을 부른다. 수집의 종류([CollectionJob](../../../src/roboframework/services/collection_settings.py#CollectionJob))에 넣지 않는다.

- **끈 때는 지금과 같다**: 비었으면 `DailyFlows`를 만들지도 `roboframework.collector.flows`를 가져오지도 않는다. `state.json`, `status`의 글, 부르는 차례와 시세 호출이 이 기능 전과 바이트까지 같다. 자료의 상태는 `state.json`이 아니라 따로 `services/collection/flows.json`에 둔다.
- **때**: 저녁 일봉과 같은 예정 시각(평일 20시 30분, [latest_slot](../../../src/roboframework/services/collection.py#latest_slot)의 `daily_raw_kis`)마다 한 번이다. 그 예정 시각의 저녁 일봉(켰으면)을 마친 뒤에만 한다. 저녁 일봉을 켜지 않았으면 예정 시각이 지난 뒤면 된다.
- **목표 만들기와 겹치지 않음**: 평일 06시 30분부터 09시(`FLOWS_QUIET_START`, `FLOWS_QUIET_END`)에는 시작하지 않고, 하던 것도 요청 사이에서 끊는다. 저녁 일봉의 아침 다시 하기(8.4)와 07:30의 목표 만들기, 08:30의 마지막 다시 만들기(13.7.2)가 그 사이에 있기 때문이다. 저녁 일봉이 아침에야 끝난 날은 09시 뒤에 받는다. 이 자료는 목표 만들기가 읽지 않으므로, 늦거나 실패해도 목표는 그대로다.
- **자리 내주기**: 다른 수집이 할 때가 되면 요청 사이에서 끊고 그것을 먼저 한다(공시와 같다, 8.4). 끊긴 날은 다음에 처음부터 다시 받는다. 지난 14일을 다시 받는 일이라 같은 값은 판을 더하지 않는다(Data.md 19.3).
- **한도를 나눠 씀**: 다른 수집과 같은 한국투자증권 시세 객체 하나(같은 앱키, 토큰 파일, 호출 간격 `ROBOFRAMEWORK_KIS_CALL_INTERVAL`)를 같은 스레드에서 차례로 쓴다. 그래서 수집 서비스 안에서는 호출이 겹치지 않고, 초당 한도는 8.3과 같다. 하루치는 약 1만 1천 번, 0.06초 간격으로 약 12분이다(Data.md 19.7).
- **결과**: 끝나면 `flows.json`에 `completed_slot`(마친 예정 시각), `last_attempt_at`, `last_success_at`, 자료마다의 결과(`added` 받아 더한 판, `confirmed`, `failed` 실패한 종목, `stopped` 멈춘 까닭, `finished`), `problem`, `retry_at`, `failures`(이어서 실패한 수), `alerted_on`을 적는다. 결과에 `error`가 있거나 어느 자료가 `stopped`면 끝나지 못한 것이다. 2시간(`RETRY_INTERVAL`) 뒤에 다시 하고, 그사이 새 예정 시각이 오면 그것을 한다. 실패한 종목이 자료마다 5%(`FAILED_SHARE_LIMIT`, 실패 ÷ (적은 종목 + 실패)) 이하면 마친 것으로 보고 수를 남긴다(다음 날 14일을 다시 받을 때 다시 묻는다). 넘으면 `<자료> 실패한 종목 <n>/<m>`으로 끝나지 못한 것이다(공급원이나 키가 넓게 막힌 것을 마쳤다고 하지 않게).
- **알림**: 이어서 두 번 이상 끝나지 못하면 텔레그램 폴더(8.7의 `ROBOFRAMEWORK_TELEGRAM_DIR`)의 보낼 함에 `[수집] 시세 밖 자료를 <n>번 이어서 받지 못했다: <까닭>`을 **하루(한국 시각)에 한 번**만 둔다. 알린 날은 `alerted_on`에 적는다. 07시(`ALERT_NOT_BEFORE`) 앞이면 바로 두지 않고 `pending_alert`에 마지막 글을 두었다가 07시가 지나면 둔다(사람이 자는 새벽에 알림이 울리지 않게). 그사이 마치면 보내지 않는다. 알리면(07시 뒤의 실패가 먼저 알린 때도) 미뤄 둔 글을 비우고, 그날 이미 알렸으면 미뤄 둔 글을 보내지 않고 비운다. 그래서 하루에 두 번 알리지 않는다. 텔레그램 폴더가 없으면 로그에 경고만 남긴다. **컨테이너로 켰으면 수집 컨테이너에는 텔레그램 폴더가 붙어 있지 않으므로**, 텔레그램으로 받으려면 [deploy/compose.collection.telegram.yaml](../../../deploy/compose.collection.telegram.yaml)을 함께 준다(8.7과 같은 덧붙임 구성, 8.7의 명령처럼 `-f deploy/compose.collection.telegram.yaml`을 더한다). 덧붙이지 않으면 알림은 수집 컨테이너의 로그에만 남는다.
- `flows.json`을 읽지 못하면 경고를 남기고 빈 상태로 시작한다(그날 한 번 더 받을 뿐이다). 쓰지 못하면 로그에 남기고 기억한 값으로 계속한다.
- **설정이 틀리면**: 모르는 이름이면 시세 수집은 그대로 뜨고 이 기능만 끈다. 시작할 때 로그(오류)와 텔레그램 보낼 함에 `[수집] 시세 밖 자료의 설정이 틀려 그것만 껐다. 시세 수집은 그대로 돈다: <까닭>`을 남기고, `status`에 `[시세 밖 자료] 설정이 틀려 꺼짐: <까닭>`을 적는다. 설정 오류 `2`로 끝내지 않는 것은 이 기능 때문에 시세 수집이 멈추지 않게 하기 위해서다.
- `status`는 켰을 때만 `[시세 밖 자료] 켬 (<자료들>)`과 마지막 성공, 받을 때가 왔는데 그 저녁 일봉을 아직 마치지 않았으면 `저녁 일봉을 기다림(<예정 시각> 예정분)`, 끝나지 못한 이유와 다시 할 시각, 자료마다의 결과 한 줄을 끝에 더한다([flows_status_lines](../../../src/roboframework/services/collection_flows.py#flows_status_lines)).
- 컨테이너는 [deploy/compose.collection.yaml](../../../deploy/compose.collection.yaml)이 `ROBOFRAMEWORK_DAILY_FLOWS`를 비워 넘긴다(꺼짐).
- 코드의 자리: 켜는 값은 [flows_from_env](../../../src/roboframework/services/collection_flows.py#flows_from_env)(비었으면 수집 코드를 가져오지 않음), 상태는 [FlowsState](../../../src/roboframework/services/collection_flows.py#FlowsState)와 [flows_state_file](../../../src/roboframework/services/collection_flows.py#flows_state_file), [read_flows_state](../../../src/roboframework/services/collection_flows.py#read_flows_state)다. 시세 객체는 [kis_source](../../../src/roboframework/services/collection_jobs.py#kis_source)가 만들어 `build_jobs`와 [build_daily_flows](../../../src/roboframework/services/collection_jobs.py#build_daily_flows)에 함께 준다. 고리는 [DailyFlowsLike](../../../src/roboframework/services/collection.py#DailyFlowsLike)의 `due`, `quiet`, `run`만 부른다.

### 8.9 채우기를 뒤에서 돌리기

2016년부터의 채우기(Data.md 19.6, 약 80만 번, 간격 0.1초로 약 22시간)는 수집 서비스가 하지 않고 `roboframework.collector.flows`의 `backfill` 명령([시세 저장과 수집 설계 19.8절](Data.md#198-명령))으로 사용자의 컴퓨터에서 돌린다. 실제 실행은 리드가 한다.

- **수집 컨테이너는 켜 둔다.** 컨테이너를 멈추면 그동안의 그날만 받는 수집(예: 일요일 12:00의 테마·업종 파일과 ETF 구성, 8.2)을 잃고 되살릴 수 없다. 채우기는 Data.md 19.8의 기본값 그대로 돌린다: 창 `23:00-06:30`(평일 밤), 주말과 휴장일에도 돌되 그날 수집이 도는 쉬는 때(11:50~15:00, 평일 휴장일의 20:20~23:00)는 늘 비켜 가고, 호출 간격 `0.1`초(초당 많아야 10건)다. 수집 서비스와 겹쳐도 같은 앱키의 초당 한도를 넘지 않게 정한 값이다(Data.md 19.6의 한도 나눔). 그래서 간격과 창을 줄이거나 넓히지 않는다.
- **창이 닫히면 끝난다.** 창 밖이면 기다리지 않고 종료 코드 `3`으로 끝나므로(받은 것은 적고 끝남), 창이 열릴 때 다시 부른다. 평일에는 23:00 조금 뒤, 주말과 휴장일에는 쉬는 때가 끝난 뒤가 알맞다.
- **몇 분마다 부르지 않는다.** 다 채운 자료도 부를 때마다 마지막 14일을 다시 물어(자료마다 8~11분) 같은 호출을 되풀이한다. 창이 열릴 때 한 번씩만 부른다.
- **멈추고 잇기**: 채우기는 50종목마다 적고 받은 기간을 남기므로, 창이 끝나거나 컴퓨터가 잠들거나 죽어도 다음 실행이 받은 기간 밖부터 잇는다(Data.md 19.6). 같은 명령을 다시 부르면 된다. 자료는 투자자별부터 차례로 마친다. 투자자별만 먼저 하려면 `--dataset investor`.
- **평일 휴장일**은 `--holiday YYYY-MM-DD`로 준다(휴장일 파일의 날, 13.2). 주지 않으면 그날은 평일 밤의 창만 돈다.
- **토큰**: 수집 서비스의 토큰 파일과 따로 둔다(Data.md 19.6). 같은 앱키라 6시간 안에는 같은 토큰이 온다.
- **명령**(컨테이너로 돌린 수집과 같은 이미지·키·데이터 폴더를 쓰고, 도는 수집 컨테이너는 건드리지 않는다). 이미지의 `ENTRYPOINT`가 `python -m roboframework.services`이므로 `--entrypoint python`으로 바꾸고 나머지를 인자로 준다(바꾸지 않으면 서비스 명령이 모르는 인자로 보고 `2`로 끝난다):

```sh
docker compose --env-file .env -f deploy/compose.collection.yaml -f deploy/compose.collection.secrets.yaml \
  run --rm --no-deps --entrypoint python collection \
  -m roboframework.collector.flows backfill --data-dir /data \
  --token-path /data/services/flows_backfill/kis_token.json --dataset investor --holiday 2027-01-01
```

  - `run`은 같은 서비스의 새 컨테이너를 하나 더 띄우고 끝나면 지운다(`--rm`). 도는 수집 컨테이너(`up`으로 띄운 것)는 그대로다. 키 저장소는 `compose.collection.secrets.yaml`이 같은 자리에 붙인다.

- 종료 코드가 `3`이면 다음 창에 같은 명령을 부른다. `0`이면 그 자료를 마쳤다. `1`(멈춤이나 실패한 종목)이나 `2`(키나 함수가 없음)면 다음 실행 전에 결과 줄을 본다. 수집 서비스를 컨테이너 없이 켰으면 `uv run --env-file .env python -m roboframework.collector.flows backfill --data-dir <데이터 폴더> …`로 같은 값을 준다.
- 되풀이하려면 사용자의 타이머(systemd 사용자 타이머, cron, launchd)로 창이 열릴 때(평일 23:05, 주말·휴장일은 쉬는 때가 끝난 뒤) 위 명령을 부르게 한다. 타이머를 만드는 것은 사용자가 한다.

### 8.10 분기 재무의 날마다 수집

`ROBOFRAMEWORK_DAILY_FINANCIALS`(8.1)를 켜면 수집 서비스가 새로 접수된 정기보고서의 분기 재무를 `roboframework.collector.financials`의 `run_daily_financials`([시세 저장과 수집 설계 20.7절](Data.md#207-채우기와-날마다의-수집))로 받는다(I82). 처음 값은 꺼짐이다. [DailyFinancials](../../../src/roboframework/services/collection_financials.py#DailyFinancials)가 8.8의 `DailyFlows`를 이어받아 하며, 예정 시각, 목표 만들기와 겹치지 않음, 자리 내주기, 알림, 상태를 읽지 못하거나 쓰지 못할 때는 8.8과 같다. 아래는 다른 것이다.

- **끈 때는 지금과 같다**: 비었으면 그 코드를 가져오지도 않는다. 상태는 따로 `services/collection/financials.json`에 둔다.
- **때**: 저녁 일봉을 마친 뒤, 켰으면 시세 밖 자료(8.8)도 할 것이 없을 때 한다. 평일 20시 30분의 예정 시각마다 한 번이다. 아침 06시의 공시 수집이 받은 목록에서 새 보고서를 찾는다.
- **막히면 다음 예정 시각으로 넘긴다**: 멈춤(하루 한도, 연결 끊김, 서로 다른 요청이 잇따라 거절됨), 오류, 하루에 부를 만큼(5,000번) 부른 때는 그 예정 시각을 다시 하지 않는다(8.8의 2시간 뒤 다시 하기와 다르다). 하루 한도는 그날 풀리지 않고, 거절된 요청은 곧바로 다시 보내도 같은 답이었으며([데이터와 외부 연결 설계 6.5.4](Connectors.md#654-오류와-한도)), 못 본 날은 `daily_through`에서 이어 받아 잃는 것이 없기 때문이다. `completed_slot`에 적으므로 서비스를 다시 켜도 그날은 하지 않는다. 금요일에 멈추면 월요일 저녁에 한다. 연결 끊김은 한 번의 실행 안에서 수집기가 정한 만큼(세 번) 해 본 뒤 멈춘다. 다른 수집에 자리를 내주려고 끊은 것은 실패가 아니므로 다시 한다.
- **끝내지 못한 까닭을 섞지 않는다**: 수집기의 결과([20.7절](Data.md#207-채우기와-날마다의-수집))에서 읽는다. 호출 한도(`out_of_budget`)가 참일 때만 `하루에 부를 만큼 불러 남음`이라고 적는다. DART가 거절한 요청의 수(`refused`)는 따로 적는다. 거절 한두 건은 멈춤이 아니라서 수집기가 알리지 않으므로 이 결과로만 알 수 있다. 서로 다른 요청이 잇따라 거절되면 수집기가 멈추고 글은 `DART 멈춤 UNKNOWN error1.html`이다. 거절은 요청의 모양 때문일 수 있다는 것만 알고, 많이 불러 막힌 것이라고 적지 않는다.
- **거절된 요청만 남은 날은 실패로 세지 않는다**: 늘 거절되는 묶음 하나 때문에 정상인 수집의 알림이 날마다 가지 않게 한다. 로그와 `status`의 받은 것에 거절된 수를 남기고, 다 받은 것은 아니므로 `마지막 성공`은 그대로 둔다. 다음 실행이 다시 묻는다. 거절 탓에 다 본 날(`daily_through`)이 [STALL_LIMIT](../../../src/roboframework/services/collection_financials.py#STALL_LIMIT)(사흘)보다 오래 그대로면 그때부터 실패로 세고 까닭과 거절된 수를 적는다. 그날에 처음 머문 날을 `financials.json`의 `results.stalled`(`through`, `since`)에 적어 센다. 금요일에 거절되면 월요일은 아직 사흘이라 주말만으로는 실패가 되지 않는다. 거절이 있어도 호출 한도까지 닿았거나 수집기가 멈춘 날은 앞과 같이 실패다. 잇따른 거절(`error1.html`)로 멈춘 날도 처음 머문 날로 센다.
- **거절만 남은 날은 실패 수를 그대로 둔다**: `failures`는 다 받은 날에만 0이 된다. 거절만 남은 날을 성공처럼 0으로 되돌리면, 하루 멈춘 뒤 이미 거절된 묶음만 남는 날이 이어질 때 두 번 실패하기까지 열흘이 걸린다.
- **거절이 이어지면 알린다**: 거절만 남은 날에 `마지막 성공`이 달력으로 [REFUSAL_ALERT_DAYS](../../../src/roboframework/services/collection_financials.py#REFUSAL_ALERT_DAYS)(이레)를 넘게 그대로면(성공한 적이 없으면 처음 거절된 날부터 센다) 어느 단계의 거절이든 알린다. XBRL이나 기업개황의 거절은 `daily_through`를 막지 않아 위의 사흘로는 드러나지 않기 때문이다. 다 본 날이 사흘 넘게 그대로라 실패가 두 번이 되면 이레를 기다리지 않고 알린다. 글은 `[수집] 분기 재무: DART가 요청 <n>개를 거절해 다 받지 못하고 있다(<단계 수>, …). <처음 거절된 날>부터 이어졌고 마지막 성공은 <날>이다. …`다. 이어지면 이레에 한 번만 다시 알린다. 다만 앞의 알림 뒤에 새로 다 본 날이 멈추면 그것은 기다리지 않고 알린다. 처음 거절된 날과 알린 날은 `financials.json`의 `results.refusal`(`since`, `alerted_on`, `stalled_since`)에 적고 다 받으면 지운다. 07시 앞이면 8.8처럼 07시까지 미루고, 보낼 함에 두지 못하면 알린 것으로 적지 않아 다음 실행이 다시 알린다. 호출 한도, 멈춤, 오류의 알림은 8.8과 같다.
- **거절이 영영 풀리지 않으면**(사람이 할 일): `financials.json`의 `results.dart.refused_requests`에서 무엇인지 본다. 새 보고서의 묶음(`accounts …`)이면 아래 3의 명령에서 `all`을 `accounts`로 바꿔 한 번 돌린다. 아직 묻지 않은 회사를 다르게 묶어 물으므로 자료가 받아질 수 있다. 그래도 날마다의 수집은 거절된 그 묶음을 다시 물어 `daily_through`가 나아가지 않을 수 있으므로, 알림이 이어지면 요청의 이름을 개발자(에이전트)에게 주어 묶음을 나누도록 수집기를 고친다. `daily_through`를 손으로 고치지 않는다. 그 사이에 접수된 보고서를 놓친다. XBRL이나 기업개황 하나면 다른 자료는 모두 받고 있으므로 급하지 않다.
- **도중에 죽어도 되풀이해 부르지 않는다**: 시작한 수를 저장소를 보거나 DART를 부르기 **앞에** `financials.json`의 `results.tries`(`slot`, `started`, `yielded`)에 적는다. 예정 시각마다 [TRIES_PER_SLOT](../../../src/roboframework/services/collection_financials.py#TRIES_PER_SLOT)(3)번 시작하고도 끝내지 못하면(서비스가 죽음) 부르지 않고 까닭을 남긴 뒤 다음 예정 시각으로 넘긴다. 다른 수집이나 목표 만들기에 자리를 내준 것과 종료 신호로 끊긴 것(8.4)은 고장이 아니므로 `yielded`에 따로 세어 한도에서 뺀다. 새 예정 시각이면 0부터 센다. 시작한 수를 파일에 적지 못하면(디스크가 가득 참) 부르지 않는다. 적지 못한 채 되풀이해 켜면 끝없이 부르게 되기 때문이다.
- **종료 신호로 끊긴 것에는 한도가 없다**: 켤 때마다 요청이 한 번 나간다. 사람이 끄고 켜는 만큼만 되풀이되고, 다시 켜면 못 받은 것부터 잇는다.
- **같은 키의 다른 단계가 쉬는 중이면 부르지 않는다**: 공시, 고유번호, 분기 재무, 기업개황, XBRL([DART_STAGES](../../../src/roboframework/services/collection_financials.py#DART_STAGES)) 가운데 하나라도 다시 할 때가 정해진 멈춤이 남아 있으면 [dart_rest](../../../src/roboframework/services/collection_financials.py#dart_rest)가 까닭을 돌려주고 다음 예정 시각으로 넘긴다.
- **다른 수집을 막지 않는다**: 결과를 `state.json`에 적지 않으므로 일봉과 시세 밖 자료의 성공 기록은 그대로다.
- **채우기를 마친 저장소에서만 한다**: [fill_gap](../../../src/roboframework/services/collection_financials.py#fill_gap)이 2020년 앞의 정기공시 목록, 주요계정, 기업개황, 정정 보고서의 앞 판(XBRL)을 차례로 본다. 남은 것이 있으면 DART를 부르지 않고 `채우기가 끝나지 않아 하지 않음(<남은 것>이 남음)`을 남긴다. 읽기만 한다. 주요계정은 첫 기간(2015년 1분기)에 물은 회사들이, 채우기를 처음 돈 날보다 앞서 끝난 모든 기간에도 물었는지를 본다. 채운 뒤 새로 상장된 회사는 덜 채운 것으로 보지 않는다. 한 번 다 채운 것을 확인하면 `financials.json`의 `results.filled`에 그 채우기의 처음 돈 날(`accounts_asked_since`)을 적고, 그 뒤로는 채우기의 표시만 본다. 날마다의 수집이 정정판을 받고 앞 판을 받기 전에 멈추면 저장소가 덜 채운 것처럼 보여, 그대로 두면 다시는 하지 않게 되기 때문이다. 표시에 남은 것이 보이면 `filled`를 지우고, 표시의 처음 돈 날이 `filled`와 다르면(지우고 다시 채우는 중) 처음부터 다 본다. 전에 성공한 적이 있는지(`last_success_at`)는 여기서 보지 않는다.
- **DART 키**: 공시 수집과 같은 키를 쓴다. 수집용 키 저장 파일(`secrets-collection.json`, [4.1.2절](#412-서비스마다-나눈-키-저장소))에만 두고 `.env`에는 적지 않는다. 다른 서비스의 저장 파일과 compose 파일에는 넣지 않는다. 키의 새 통로를 만들지 않으며, 기본 구성의 `DART_API_KEY`는 키 저장 파일을 쓰지 않는 컴퓨터의 공시 수집을 위해 있던 줄이다.
- **설정이 틀리면**: 모르는 글이거나, 켰는데 공시 수집이 꺼져 있거나 DART 키가 없으면 이 기능만 끄고 로그와 텔레그램 보낼 함에 `[수집] 분기 재무의 설정이 틀려 그것만 껐다. …`를, `status`에 `[분기 재무] 설정이 틀려 꺼짐: <까닭>`을 남긴다.
- `status`는 켰을 때만 `[분기 재무] 켬`과 마지막 성공, 저녁 일봉을 기다림, 끝나지 못한 이유, 받은 것 한 줄을 끝에 더한다([financials_status_lines](../../../src/roboframework/services/collection_financials.py#financials_status_lines)).
- 코드의 자리: 켜는 값은 [financials_from_env](../../../src/roboframework/services/collection_financials.py#financials_from_env), 진짜 연결로 만드는 것은 [build_daily_financials](../../../src/roboframework/services/collection_jobs.py#build_daily_financials)다. 상태를 읽는 것과 `status`의 글은 8.8의 `read_flows_state`, [waiting_for_evening](../../../src/roboframework/services/collection_flows.py#waiting_for_evening), [moment_text](../../../src/roboframework/services/collection_flows.py#moment_text)를 함께 쓴다.

거절 알림을 미룬 동안은 보낼 글과 그 글에 포함한 정체 시작일을 `results.refusal.pending`에 남긴다. 보낼 함에 글을 둔 날부터 이레를 세며, 재시작하거나 보낼 함 쓰기에 실패해도 발송일은 바뀌지 않는다.

**켜는 차례**(사람이 한다). DART의 거절(302 `error1.html`)은 요청 하나의 것일 수 있어 기다릴 까닭이 아니다. 거절된 요청만 남으면 아래 표의 `4`다.

1. 수집용 키 저장 파일에 `DART_API_KEY`가 있는지 4.1.2의 `split-secrets` 출력(`copied`)으로 본다. `status`에 `공시: 키 없음, 꺼짐`이 없어야 한다.
2. 이 기능이 든 코드로 **새 이미지를 먼저 만든다**. `run`은 이미 있는 이미지를 그대로 쓰므로, 만들지 않으면 옛 코드가 채운다(명령이 없거나, 고치기 전의 방법으로 채운다). 만들기만 하는 것이라 도는 수집 컨테이너는 옛 이미지로 그대로 돈다.

```sh
docker compose --env-file .env -f deploy/compose.collection.yaml -f deploy/compose.collection.secrets.yaml build collection
```

3. 채운다. 도는 수집 컨테이너는 켜 둔다. 공시 수집이 도는 아침 06시 무렵은 피한다. 종료 코드가 `0`이 될 때까지 아래 표대로 되풀이한다. 도중에 코드를 새로 받았으면 2부터 한다.

```sh
docker compose --env-file .env -f deploy/compose.collection.yaml -f deploy/compose.collection.secrets.yaml \
  run --rm --no-deps --entrypoint python collection \
  -m roboframework.collector.financials all --data-dir /data
```

| 종료 코드 | 뜻 | 할 일 |
| --- | --- | --- |
| `0` | 다 채웠다 | 4로 간다 |
| `3` | 이번 실행의 호출 한도에 닿았다 | 같은 명령을 이어서 부른다 |
| `1` | 멈췄다. 까닭은 마지막 줄 JSON의 `stopped` | `DAILY_LIMIT`(하루 한도)일 때만 다음 날로 넘긴다. 그 밖은 기다린다고 풀리지 않을 수 있으므로 로그의 `action`을 보고 고친 뒤 다시 부른다: `AUTH`는 키, `STORAGE`는 디스크와 권한, `TRANSIENT`는 네트워크(이어지면 바로), `UNKNOWN error1.html`은 서로 다른 요청이 잇따라 거절된 것, 나머지는 까닭을 찾는다 |
| `4` | 거절된 요청만 남았다. 다른 것은 모두 받았다 | 단계의 `refused_requests`에서 무엇인지 본다. 곧바로 되풀이하지 않고 나중에 같은 명령을 다시 부르면 그것을 묻는다. 그래도 남으면 까닭을 찾는다 |
| `2` | 키나 고유번호 목록(공시 수집이 받는다)이 없다 | 갖춘 뒤 다시 부른다 |

4. 같은 명령에서 `all`을 `check`로 바꿔 점검한다([Data.md 20.8절](Data.md#208-명령)). `amended_without_first`가 비어 있어야 한다. 날을 바꿔도 늘 막히는 접수번호가 남아 있을 수는 있고, `fill_gap`도 그것은 물은 것으로 본다.
5. `.env`에 `ROBOFRAMEWORK_DAILY_FINANCIALS=on`을 적고, 2의 이미지로 수집 컨테이너를 다시 띄운다(8.7의 명령). 텔레그램 덧붙임 구성을 함께 주어야 알림이 온다.
6. `status`에서 `[분기 재무] 켬`을 본다. 다음 평일 저녁 뒤에 `마지막 성공`과 `받은 것`을 본다. `채우기가 끝나지 않아 하지 않음`이면 3으로 돌아간다. 다음 예정 시각에 다시 본다.

끄려면 `.env`의 그 줄을 지우고 수집 컨테이너를 다시 띄운다. 받은 자료는 그대로다.

## 9. 환경 확인

[deploy/setup.sh](../../../deploy/setup.sh)는 새 컴퓨터가 준비되었는지 확인하고, 빠진 것을 설치하는 명령을 차례대로 보여 준다(사용자 요청 E499). **확인(기본)은 아무것도 설치하거나 바꾸지 않는다.** 보여 준 명령은 사용자가 직접 하거나, `install`로 동의하면 이 스크립트가 차례로 한다([9.5](#95-설치)). 확인이 바꾸는 것은 하나, 환경 변수 파일의 데이터 폴더 채우기뿐이고, 사람이 터미널에서 동의할 때만 한다([9.4](#94-데이터-폴더-채우기), 사용자 결정 E528). Ubuntu와 Mac에서 같은 명령이다. Python과 uv가 없는 컴퓨터에서 시작해야 하므로 bash로 쓰고, Mac에 들어 있는 bash 3.2에서도 돈다.

```sh
bash deploy/setup.sh          # 확인한다
bash deploy/setup.sh --json   # 데스크톱 앱의 첫 실행 화면(M4-T7)이 읽을 출력
bash deploy/setup.sh install  # 확인한 뒤 설치할 명령을 보여 주고, 동의하면 차례로 한다
```

| 선택 | 뜻 |
| --- | --- |
| `--env-file <경로>` | 확인할 환경 변수 파일. 기본은 저장소 루트의 `.env` |
| `--json` | 사람이 읽는 글 대신 JSON 하나를 쓴다. |
| `--with-docker` | Mac에서 Docker Desktop도 필요한 것으로 본다. Mac에서 Docker는 수집을 컨테이너로 돌릴 때만 쓴다. |
| `--offline` | 시세 서버와 테마 파일 서버를 확인하지 않는다. |

종료 코드는 준비되었으면 `0`, 빠지거나 사용자가 할 일이 있거나 설치가 멈췄으면 `1`, 명령이 틀리면(터미널이 아닌 `install`도) `2`, 다시 로그인하거나 다시 켜야 하면 `3`이다. 저장소가 없어도 이 파일 하나만 옮겨 돌려 볼 수 있다. 그때 저장소가 있어야 아는 것은 건너뛴다.

### 9.1 확인하는 것

| 이름 | Ubuntu | Mac | 보여 주는 설치 방법 |
| --- | --- | --- | --- |
| `os` | 22.04, 24.04, 26.04(x86_64) | 14 이상(Apple Silicon) | 없음 |
| `curl` | 있는지 | 있는지 | 배포판의 apt |
| `gpu` | NVIDIA GPU가 있고 compute capability가 7.5(Turing) 이상인지 | 애플 GPU | 없음 |
| `driver` | `nvidia-smi`가 되고 드라이버가 580 이상인지 | 건너뜀 | [9.2](#92-드라이버) |
| `docker` | Docker Engine 25 이상과 Compose | 깔려 있거나 `--with-docker`일 때만 | [공식 apt 저장소](https://docs.docker.com/engine/install/ubuntu/), Mac은 [Docker Desktop](https://docs.docker.com/desktop/setup/install/mac-install/) |
| `docker_access` | `sudo` 없이 `docker`를 쓸 수 있는지 | Docker Desktop이 켜져 있는지 | 사용자를 [`docker` 그룹에 넣음](https://docs.docker.com/engine/install/linux-postinstall/) |
| `docker_boot` | 컴퓨터를 켤 때 Docker가 켜지는지 | 건너뜀 | `systemctl enable` |
| `toolkit` | NVIDIA Container Toolkit이 있고 Docker에 연결되었는지 | 건너뜀 | [공식 apt 저장소](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)와 `nvidia-ctk` |
| `gpu_container` | 컨테이너 안에서 `nvidia-smi`가 되는지 | 건너뜀 | 시험 이미지(`ubuntu:24.04`)를 받아 돌려 봄 |
| `linker` | C 링커(`cc`)가 있는지 | Xcode Command Line Tools가 있는지(`xcode-select -p`) | 배포판의 apt(`build-essential`), Mac은 `xcode-select --install` |
| `rust` | `rustc` 1.85 이상과 `cargo`가 있는지(`~/.cargo/bin`도 본다) | 같음 | [공식 rustup](https://rustup.rs) 설치 스크립트. 낮은 판을 rustup으로 깔았으면 `rustup update stable` |
| `uv` | 있는지 | 있는지 | [공식 설치 스크립트](https://docs.astral.sh/uv/getting-started/installation/) |
| `libomp` | 건너뜀. 필요한 것이 XGBoost에 들어 있다. | 있는지([엔진 설계 1.1절](Engine.md#11-xgboost)) | Homebrew |
| `engine` | 아래의 묶음과 Rust 확장 모듈이 `.venv`에 깔려 있는지 | 같음 | `uv sync`. `rust`나 `linker`가 되지 않았으면 그것을 먼저 하라고 적는다. |
| `disk` | 남은 공간 40GB(GPU가 없으면 10GB). 어림이다. | 10GB | 없음 |
| `env_file` | 필요한 변수의 이름이 채워졌는지(키는 `secrets`의 저장 파일에 있어도 채워진 것으로 본다). 다른 사용자가 읽을 수 있거나 선택 키 `DART_API_KEY`가 `.env`에도 저장 파일에도 없으면 경고(없으면 공시만 꺼진다, 8.1절) | 같음 | 없으면 `.env.example`을 복사하기([9.4](#94-데이터-폴더-채우기)) |
| `data_dir` | 데이터 폴더가 절대 경로이고 있으며 쓸 수 있는지. 수집 컨테이너의 사용자가 주인과 다르면 경고 | 있고 쓸 수 있는지 | 저장소의 `private/data`로 채우기([9.4](#94-데이터-폴더-채우기)) |
| `secrets` | 키 저장소(9.6)가 있으면 열쇠 파일이 있고 주인만 읽는지, 수집 컨테이너의 사용자가 열쇠 파일의 주인과 다르면 경고, 저장소로 옮긴 키가 아직 `.env`에도 있으면 경고. 없으면 옮기는 방법을 알림 | 같음(주인 비교는 건너뜀) | 없음. 옮기기는 사람이 한다(9.6) |
| `engine_api` | 엔진 API를 띄울 수 있는지, 이미 떠 있는지(`.venv`의 python으로 `engine-api check`를 부른다. 17절). 띄울 수 있거나 떠 있으면 `ok`, 설정 오류·포트·매매 컨테이너와 다름은 `action`, 긴급 정지가 닿는지 끝까지 보지 못했거나(17.5) 확인하지 못하면 `warning`. 엔진이나 환경 변수 파일이 없으면 건너뜀 | 같음 | 없음 |
| `electron_sandbox` | 개발용 Electron(`node_modules/electron`)이 격리(sandbox)를 켠 채 뜰 수 있는지(9.7). 없으면 건너뜀 | 따로 할 일 없음(`ok`) | 관리자 권한이 필요해 설치 단계에 넣지 않고 `manual_steps`로만 준다(9.7) |
| `server_kis`, `server_portal`, `server_master` | 한국투자증권, 공공데이터포털, 테마 파일 서버에 닿는지 | 같음 | 없음 |

- **Rust는 개발에 꼭 필요하다**(E611). `dev` 그룹에 Rust 확장 모듈이 있어 `uv sync`가 빌드하기 때문이다([엔진 설계 1절](Engine.md#1-프로젝트-구성)). 그래서 `rust`와 `linker`는 `engine`보다 먼저 설치하는 단계이고, 둘 중 하나라도 되지 않았으면 `engine`의 설명에 그것부터 하라고 적는다. 스크립트는 `~/.cargo/bin`을 `PATH`에 더해, 방금 rustup으로 깐 Rust도 찾는다.
- rustup 설치 명령은 공식 문서의 기본 그대로(`curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh`)다. 설치 중에 기본 설치를 고르라고 묻는다. `--no-modify-path`를 쓰지 않으므로 rustup이 셸 설정 파일에 `PATH`를 더하고, 새로 연 터미널에서 `cargo`가 보인다. 배포판 apt로 깐 낮은 `rustc`만 있으면 설치 명령을 주지 않고 rustup으로 바꾸라고 할 일을 적는다. 둘이 함께 있으면 어느 것이 쓰이는지 헷갈리기 때문이다.
- Mac의 `xcode-select --install`은 설치 창을 띄우고 바로 끝난다. 창에서 설치를 마친 뒤에 다음 단계가 되므로, `install`은 이 단계 뒤에 멈추고 창을 마친 뒤 다시 하라고 알린다([9.5](#95-설치)).
- 엔진의 설치 묶음은 환경에 맞게 고른다. 쓸 수 있는 NVIDIA GPU가 있는 Ubuntu와 Mac은 `--extra cnn --extra trees`, 그런 GPU가 없는 Ubuntu는 `--extra cnn-cpu --extra trees`다([엔진 설계 1.2절](Engine.md#12-pytorch)).
- 컨테이너 없이 개발만 할 때는 Docker와 NVIDIA Container Toolkit이 없어도 된다. 이때도 둘은 없다고 나오고 종료 코드는 `1`이다.
- 키의 값은 비었는지만 보고 어디에도 출력하지 않는다. 서버에는 키를 보내지 않고 머리 정보만 묻는다(`HEAD`). 테마 파일 서버가 막혔으면 다른 네트워크를 권한다.
- Docker가 이미 있는데 모자라거나(낮은 판, Compose 없음) snap으로 깔려 있으면 설치 명령을 주지 않고 할 일만 알린다. 공식 판과 함께 쓸 수 없고, 지우면 돌던 컨테이너에 영향이 있기 때문이다. `docker` 명령은 없고 부딪치는 패키지(`containerd`, `runc` 등)만 있으면 설치 명령 앞에 먼저 지우라고 적는다.
- `engine`을 확인할 때 uv가 Python을 내려받지 않게 한다(`UV_PYTHON_DOWNLOADS=never`).
- 상태는 `ok`, `missing`(설치 명령이 있음), `action`(사용자가 할 일), `waiting`(다시 로그인하면 됨), `warning`(돌 수는 있음), `skipped`다. `missing`, `action`, `waiting`이 하나도 없으면 준비된 것이다.
- `ROBOFRAMEWORK_SETUP_ROOT`는 테스트가 시스템 파일을 가짜로 바꿀 때만 쓴다.

### 9.2 드라이버

드라이버를 잘못 바꾸면 화면이 나오지 않을 수 있어, 쓸 수 있는 드라이버가 있으면 건드리지 않는다.

| 지금 상태 | 알려 주는 것 |
| --- | --- |
| `nvidia-smi`가 되고 580 이상 | 됨 |
| `nvidia-smi`가 되지만 580보다 낮음 | 설치 명령을 주지 않는다. `ubuntu-drivers list`에서 580 이상을 골라 올리라고 알린다. |
| 깔려 있는데 `nvidia-smi`가 안 됨 | 설치 명령을 주지 않는다. 다시 켜거나 Secure Boot를 확인하라고 알린다. `nvidia-smi` 명령이 있거나, 서버용(headless)을 포함한 드라이버 패키지가 하나라도 있으면(판을 묶어 둔 `hold`도) 깔린 것으로 본다. |
| 없음 | Ubuntu가 권하는 판을 깔 명령(`ubuntu-drivers install`, [Ubuntu 문서](https://ubuntu.com/server/docs/how-to/graphics/install-nvidia-drivers/)). 권하는 판이 580보다 낮거나 알 수 없으면 명령을 주지 않는다. |

- 580은 CUDA 13.x의 가장 낮은 드라이버다([CUDA 호환](https://docs.nvidia.com/deploy/cuda-compatibility/minor-version-compatibility.html)). 잠금 파일의 CUDA는 13.2라, 595보다 낮으면 호환 방식으로 돌고 일부 기능이 없을 수 있다.
- Secure Boot가 켜져 있거나 알 수 없으면 명령 앞에 주의를 적는다. 설치 중에 비밀번호를 정하라고 하면, 다시 켤 때 나오는 파란 화면(MOK)에서 `Enroll MOK`를 고르고 그 비밀번호를 넣어야 드라이버가 켜진다([Ubuntu의 Secure Boot](https://documentation.ubuntu.com/security/docs/security-features/platform-protections/secure-boot/)). 컴퓨터 앞에 앉아 있어야 한다. Ubuntu가 서명한 드라이버면 묻지 않기도 한다.
- 설치 뒤 화면이 나오지 않으면: 켤 때 `Esc`나 `Shift`를 눌러 복구 모드로 들어가 `sudo apt-get remove --purge '^nvidia-driver-.*'`를 하고 다시 켠다. 다른 컴퓨터에서 SSH로 들어갈 수 있게 해 두면 안전하다.
- **CUDA 13을 쓸 수 없는 GPU**(compute capability 7.5 미만. Maxwell, Pascal, Volta)면 드라이버를 올려도 GPU로 학습할 수 없다([CUDA 13.0 출시 노트](https://docs.nvidia.com/cuda/archive/13.0.0/cuda-toolkit-release-notes/index.html)). 수집은 되고 개발과 실험은 CPU로 된다. 이 GPU로 학습하려면 PyTorch와 XGBoost를 CUDA 12판으로 바꿔야 하며, 그때 리드가 정한다.

### 9.3 JSON 출력

```json
{"version": 1, "platform": "ubuntu", "ready": false, "restart": "none",
 "checks": [{"id": "uv", "status": "missing", "title": "uv", "detail": "설치되지 않음", "action": ""}],
 "steps": [{"id": "uv", "title": "uv 설치", "warning": "설치한 뒤 터미널을 새로 연다.",
            "commands": ["curl -LsSf https://astral.sh/uv/install.sh | sh"], "needs_admin": false}],
 "manual_steps": [{"id": "electron_sandbox", "title": "Electron 격리 켜기", "warning": "…",
                   "commands": ["sudo chown root:root /repo/node_modules/electron/dist/chrome-sandbox", "…"], "needs_admin": true}],
 "fill": {"env_file": "/repo/.env", "create_file": false,
          "lines": [{"name": "ROBOFRAMEWORK_DATA_DIR", "value": "/repo/private/data",
                     "line": "ROBOFRAMEWORK_DATA_DIR=/repo/private/data", "now": "비었음", "make_dir": true,
                     "replace": true}],
          "blocked": [], "refused": ""}}
```

- `platform`은 `ubuntu`, `mac`, `other`이고 `restart`는 `none`, `login`, `reboot`이다. `reboot`는 이 스크립트로 드라이버를 깔고 아직 다시 켜지 않았을 때다([9.5](#95-설치)). `steps`는 설치할 차례다. `manual_steps`는 사람이 직접 할 명령(관리자 권한)이고 `install`은 하지 않는다(9.7). `fill`은 9.4의 제안을 따로 된 필드로 준 것이다. 줄마다 `name`(변수 이름), `value`(적을 값), `line`(적을 한 줄), `now`(지금 상태의 글), `make_dir`(그 폴더를 만들어야 하는지), `replace`(파일에 그 이름의 줄이 있어 그 줄을 바꾸는지. 거짓이면 끝에 더한다)다. `replace`는 I55에서 더했고 다른 필드의 이름과 뜻은 그대로다. `fill.blocked`는 줄이 여럿이거나 읽지 못하는 모양이라 제안하지 않은 이름의 목록, `fill.refused`는 아무것도 제안하지 않은 까닭(지금은 심볼릭 링크, 아니면 빈 글)이다(9.4). `lines`가 비면 제안이 없다(`env_file`은 저장소가 없으면 빈 글). 데스크톱 앱은 이 값을 보여 주고 사람의 동의를 받아 9.4의 채우는 차례대로 한다.
- 환경 변수의 값은 넣지 않는다. 데이터 폴더와 키 저장소(열쇠 파일, 저장 파일)의 경로와 주인, 저장소에 든 키의 이름만 넣는다.

### 9.4 데이터 폴더 채우기

저장소를 어느 폴더에 받아도 `bash deploy/setup.sh` 하나로 `.env`의 `ROBOFRAMEWORK_DATA_DIR`과 아래 표의 폴더·사용자를 채워 바로 돌릴 수 있게 한다(사용자 결정 E528, I55). 코드와 Compose는 여전히 절대 경로만 받고, 수집은 데이터 폴더가 없으면 만들지 않고 실패한다([8.1](#81-설정)). 채우는 일은 이 스크립트가 사람에게 묻고 한다.

`env_file`과 `data_dir`을 확인한 뒤, 저장소가 있으면(`<저장소>`는 `setup.sh`의 위 폴더) 아래처럼 제안할 것을 정한다.

| 지금 상태 | 제안 |
| --- | --- |
| 환경 변수 파일이 없음 | `.env.example`을 복사해 만들고(없으면 빈 파일), 아래 "비었음"과 같이 채운다. |
| `ROBOFRAMEWORK_DATA_DIR`이 비었거나 줄이 없음 | `<저장소>/private/data`의 절대 경로로 채운다. 그 폴더가 없으면 만들기도 함께 제안한다. |
| 값이 있는데 가리키는 폴더가 없음(클론 위치를 옮김. 절대 경로가 아닌 값도 같다)이고 `<저장소>/private/data`가 있음 | `<저장소>/private/data`로 바꾼다. |
| 값이 가리키는 폴더가 있음 | 건드리지 않는다. |
| 그 밖(저장소 없음, 파일을 읽을 수 없음, 옛 경로인데 `<저장소>/private/data`도 없음) | 제안하지 않는다. `data_dir`의 할 일은 전과 같다. |

다른 이름은 **비었거나 줄이 없을 때만** 채운다(I55). 비었으면 아래 값을 제안하고, 그 폴더가 없으면 만들기도 함께 제안한다. 값이 있는 줄은 가리키는 폴더가 없어도 바꾸지 않는다. 데이터 폴더와 달리 실험·시도 기록 폴더는 사람이 다른 자리(다른 디스크, 앞의 시도 기록)를 일부러 적었을 수 있고, 옮겨 적으면 매매와 실험이 다른 시도 기록을 보게 되기 때문이다. 그런 값의 잘못은 그 폴더를 쓰는 명령이 알린다.

| 이름 | 제안하는 값 |
| --- | --- |
| `ROBOFRAMEWORK_DATA_DIR` | `<저장소>/private/data` |
| `ROBOFRAMEWORK_EXPERIMENTS_DIR` | `<저장소>/private/experiments`(4.2절) |
| `ROBOFRAMEWORK_JOURNAL_DIR` | `<저장소>/private/experiments/journal`(4.2절) |
| `ROBOFRAMEWORK_COLLECTION_USER` | Ubuntu에서 비었고 **데이터 폴더의 주인이 지금 사용자일 때만**(폴더 주인의 번호가 `id -u`와 같음. 주인은 9.1의 확인과 같이 Linux의 `stat -c`로, 안 되면 BSD의 `stat -f`로 읽는다, 또는 이 제안으로 데이터 폴더를 새로 만들 때) `id -u`와 `id -g`를 `:`로 이은 값(예: `1000:1000`). 컨테이너 사용자는 데이터 폴더의 주인이어야 하므로, 주인이 다르거나 데이터 폴더를 알 수 없으면 제안하지 않는다(4.1의 경고가 남는다). 폴더가 아니므로 만들 것이 없고, 값이 있으면 건드리지 않는다. Mac은 제안하지 않는다. |

- **제안하지 않는 이름**: 채울 이름(데이터 폴더 포함)의 줄이 **둘 이상**이거나(값이 있는 줄 뒤의 빈 줄, 빈 줄 둘도 같다) `이름 = 값`, `이름: 값`처럼 `이름=값`이 아닌 모양으로 있으면 그 이름은 제안하지 않는다. `uv run --env-file`은 같은 이름의 **첫 줄**을, Docker Compose는 **마지막 줄**을 읽어 둘이 다른 값을 보고, 스크립트도 어느 값이 쓰일지 알 수 없기 때문이다. `env_file`이 `action`이 되어 그 이름들을 적고(값은 보이지 않는다) `그 이름의 줄을 '이름=값' 한 줄로 고친다. 고칠 때까지 그 이름은 채우기를 제안하지 않는다.`를 할 일로 준다. JSON의 `fill.blocked`가 그 이름의 목록이다. 데이터 폴더의 줄이 그렇면 주인을 견줄 수 없어 `ROBOFRAMEWORK_COLLECTION_USER`도 제안하지 않는다.
- **심볼릭 링크**: 환경 변수 파일이 심볼릭 링크면 아무것도 제안하지 않는다. 같은 폴더의 임시 파일에 써서 옮기면 링크가 보통 파일로 바뀌어 가리키던 파일은 그대로 남기 때문이다. `env_file`의 글에 `환경 변수 파일이 심볼릭 링크라 채우기를 제안하지 않음`을 적고(다른 문제가 없으면 `warning`, 할 일은 가리키는 파일을 직접 고침), JSON의 `fill.refused`가 그 글이다(아니면 빈 글).
- **묻는 때**: 제안할 것이 있고, 표준 입력과 표준 출력이 모두 터미널이며 `--json`이 아닐 때만 확인 목록을 쓰기 전에 한 번 묻는다. 바꿀 것(파일 만들기, 바꿀 줄의 지금 상태와 새 값, 폴더 만들기)을 보이고 `이대로 할까? [y/N]`으로 묻는다. 대소문자를 가리지 않고 `y`나 `yes`(`Y`, `Yes`, `YES` 등)만 동의이고 기본은 하지 않는다(I53). 묻지 않고 바꾸는 선택(`--yes` 같은 것)은 두지 않는다.
- **묻지 않을 때**(터미널이 아니거나 `--json`): 아무것도 바꾸지 않고, JSON의 `fill`(9.3)에 적을 줄마다 이름, 값, 줄, 지금 상태, 폴더 만들기, 있는 줄을 바꾸는지를 따로 된 필드로 준다(I54). 경로와 사용자 번호만 내보내고 `.env`의 다른 값(키)은 넣지 않는다. 글과 `data_dir`의 할 일(`action`)에도 적을 줄(`ROBOFRAMEWORK_DATA_DIR=<경로>`)과, 폴더가 없으면 만든다는 것과, 터미널에서 돌리면 묻고 대신 한다는 것을 적는다. 데스크톱 앱(M4-T7)은 이 값을 보여 주고 사람의 동의를 받아 같은 일을 한다.
- **채우는 차례**: (1) 파일이 없으면 `.env.example`을 복사한다. (2) 폴더가 없으면 만든다(`mkdir -p`). (3) 제안한 이름마다 그 줄 하나만 새 값으로 바꾸고, 줄이 없으면 끝에 더한다. 다른 줄(키 값, 주석)은 그대로 둔다. 같은 폴더의 임시 파일(권한 600)에 쓰고 옮긴다. (4) 파일의 권한을 `600`으로 둔다. 값에 영문자, 숫자, `/._~+-:` 밖의 글자가 있으면 값을 작은따옴표로 감싼다. 저장소 경로에 작은따옴표가 있으면 제안하지 않는다.
- **출력**: 동의하면 `바꾸었다.`, 새로 만든 빈 폴더면 `<경로> 는 새로 만든 빈 폴더다. 전에 받은 시세가 있으면 이 폴더로 옮긴다.`를 쓰고, 동의하지 않으면 `바꾸지 않았다.`를 쓴다. 바꾸다 실패하면 `바꾸지 못했다.`다. 그다음 `env_file`과 `data_dir`을 다시 확인해 같은 자리의 결과를 바꾼 뒤 확인 목록을 쓴다. 바꾸었으면 `data_dir`은 `ok`다(Ubuntu에서 `ROBOFRAMEWORK_COLLECTION_USER`가 주인과 다르면 지금처럼 `warning`). 새 폴더면 `data_dir`의 할 일에도 옮기라는 말을 남긴다.
- 키의 값은 묻는 글에도 출력에도 넣지 않는다. 경로만 보인다.

### 9.5 설치

`bash deploy/setup.sh install`은 확인과 같은 일을 한 뒤, `[없음]`을 설치하는 단계(9.1절의 "보여 주는 설치 방법", 확인의 `steps`와 같다)를 차례로 한다(사용자 요청 E499의 8, 10). 설치 명령은 확인이 보여 주는 공식 저장소의 공식 방법뿐이다. 이 스크립트가 따로 아는 설치 방법은 없다.

1. **터미널에서만 한다.** 표준 입력과 출력이 모두 터미널이 아니거나 `--json`이면 아무것도 하지 않고 표준 오류에 까닭을 쓰고 `2`로 끝난다. 묻지 않고 설치하는 선택(`--yes` 같은 것)은 두지 않는다. 데스크톱 앱(M4-T7)은 `--json`의 `steps`를 보여 주고 사람의 동의를 받아 같은 명령을 한다.
2. 지난 설치에서 한 일이 있으면 먼저 보인다(최근 10줄).
3. 확인 목록을 쓴다. 설치할 단계가 없으면 확인과 같이 끝낸다(묻지 않는다).
4. 단계마다 이름, 주의, 명령을 보이고, `sudo`가 든 단계에는 `[관리자 권한: sudo가 비밀번호를 물을 수 있다]`를 붙인다. 그다음 `이대로 할까? [y/N]`으로 한 번 묻는다. 대소문자를 가리지 않고 `y`나 `yes`만 동의이고, 아니면 `설치하지 않았다.`를 쓰고 `1`로 끝난다.
5. 동의하면 단계를 차례로 한다. 한 줄이 명령 하나이고, 저장소 루트(저장소가 없으면 홈 폴더)에서 `bash -c`로 하며 줄마다 `$ <명령>`을 먼저 쓴다. `sudo`는 터미널에서 비밀번호를 묻는다.
6. 명령 하나가 실패하면 `실패: <명령>`과 `여기서 멈췄다. ...`를 쓰고 그 뒤 단계를 하지 않으며 `1`로 끝난다.
7. 모두 마치면 `설치를 마쳤다. 다시 확인한다.`를 쓰고 처음부터 다시 확인해 목록을 쓴다. 다시 로그인(docker 그룹)이나 다시 켜기(드라이버)가 남으면 그 뒤에 `install`을 다시 하면 남은 것부터 한다고 쓰고 `3`으로 끝난다.

- **이미 된 것은 건너뛴다.** 단계는 확인에서 `missing`인 것만이므로, 다시 하면 남은 것만 한다. 차례는 curl, Docker, docker 그룹, Docker 켜기, Toolkit, C 링커, Rust, uv, libomp, 엔진, 컨테이너의 GPU 시험이고 드라이버는 늘 마지막 단계다.
- Mac에서 C 링커(Xcode Command Line Tools) 단계를 하면 설치 창을 마칠 때까지 기다려야 하므로 그 뒤 단계를 하지 않고, 창을 마친 뒤 `install`을 다시 하라고 쓰고 `1`로 끝난다. 컨테이너의 GPU 시험은 드라이버, docker 그룹, Toolkit이 된 뒤에야 단계에 들어오므로 다시 켜거나 다시 로그인한 뒤의 `install`이 한다.
- **한 일을 적는다.** 단계마다 `<시각> <단계> <done|failed> <부팅 번호>` 한 줄을 `${XDG_STATE_HOME:-~/.local/state}/roboframework/setup-install.log`에 더한다. 부팅 번호는 Linux의 `/proc/sys/kernel/random/boot_id`다. 적지 못해도 설치는 계속한다.
- **다시 켜기를 안다.** 이 기록에 이번 부팅에서 마친 `driver`가 있으면, 확인이 드라이버를 `waiting`("이 스크립트로 설치했고 아직 다시 켜지 않음")으로 두고 `restart`를 `reboot`로 한다. 다시 켜면 부팅 번호가 바뀌어 9.2절대로 다시 본다.
- 키의 값은 설치에서도 출력하지 않는다.

### 9.6 키 저장소로 옮기기

키를 `.env`에 평문으로 두지 않고 [키 저장소](EngineSecrets.md)에 암호화해 두는 차례다(S45). **`setup.sh`는 키를 옮기거나 `.env`를 바꾸지 않는다.** `.env`에서 지울 줄을 알리기만 하고, 옮기기와 지우기는 사람이 한다. 엔진이 저장소로 도는 것을 확인하기 전에 키를 잃지 않게 하기 위해서다.

1. 저장소 루트에서 `.env`의 키를 옮긴다. `uv run python -m roboframework.secrets import-env .env`. 처음이면 열쇠 파일을 만들고, 옮긴 이름과 지울 줄을 출력한다. `.env`는 바꾸지 않는다.
2. `bash deploy/setup.sh`로 `secrets`가 저장소를 찾았는지, 열쇠 파일의 주인이 수집 컨테이너의 사용자와 같은지 본다.
3. 엔진이 저장소로 도는지 본다. 컨테이너로 돌리면 서비스마다 저장소를 나누고([4.1.2절](#412-서비스마다-나눈-키-저장소)) 덧붙임 구성을 함께 주어 다시 띄운다([4.1.1절](#411-키-저장소-붙이기)).
4. 돌면 `.env`에서 옮긴 키의 줄(`secrets`가 알리는 이름들)을 사람이 지운다. 지운 뒤 `setup.sh`의 `env_file`은 저장소의 키를 채워진 것으로 본다.

`secrets`의 판정은 아래와 같다. 경로는 `.env`의 `ROBOFRAMEWORK_SECRETS_KEY_FILE`, `ROBOFRAMEWORK_SECRETS_FILE`(`~`로 시작하면 홈 폴더), 없으면 셸의 같은 변수, 없으면 XDG 기본 경로다([4.1.1절](#411-키-저장소-붙이기)의 표).

| 지금 상태 | 상태 | 알리는 것 |
| --- | --- | --- |
| 저장 파일이 없음 | `ok` | `.env`로 키를 읽는다는 것과 1~4의 차례 |
| 저장 파일을 읽을 수 없음 | `action` | 주인과 권한을 고친다. |
| 저장 파일은 있는데 열쇠 파일이 없음 | `action` | 열쇠 파일을 옮겨 온다(없으면 저장 파일을 풀 수 없다). |
| 열쇠 파일을 다른 사용자가 읽을 수 있음 | `action` | `chmod 600`. 키 보관이 그 열쇠를 거부한다. |
| Ubuntu에서 열쇠 파일 주인의 UID가 `ROBOFRAMEWORK_COLLECTION_USER`의 UID와 다름 | `warning` | 컨테이너가 열쇠를 읽으려면 `ROBOFRAMEWORK_COLLECTION_USER`를 열쇠 주인으로 적는다. |
| 저장소에 있는 키가 `.env`에도 채워져 있음 | `warning` | 엔진이 저장소로 도는 것을 확인한 뒤 `.env`에서 지울 이름 |
| 저장 파일은 있는데 수집용 저장 파일(`.env`나 셸의 `ROBOFRAMEWORK_COLLECTION_SECRETS_FILE`, 없으면 `secrets-collection.json`)이 없음 | `warning` | 수집을 다시 띄우기 전에 할 차례([4.1.2절](#412-서비스마다-나눈-키-저장소)): `split-secrets` 명령, `copied` 확인(`KIS_APP_KEY`, `KIS_APP_SECRET`, 일봉을 켰으면 `DATA_GO_KR_API_KEY`, 공시를 받으려면 `DART_API_KEY`), `compose up`, 실패하면 `ROBOFRAMEWORK_COLLECTION_SECRETS_FILE`로 옛 저장 파일을 가리켜 되돌림 |
| 그 밖 | `ok` | 저장소에 있는 키 이름과 덧붙임 구성 명령 |

- 저장소에 어떤 이름이 있는지는 저장 파일(JSON)의 항목 이름만 보고 판단한다. 열쇠로 풀지 않으며 키의 값은 읽지도 출력하지도 않는다. 이름은 비밀이 아니다.
- 여럿에 걸리면 위의 표에서 먼저 나오는 것 하나만 알린다.
- `DART_API_KEY`는 선택 키다. 없어도 수집은 뜨고 공시만 꺼지므로(8.1절, E941) `secrets`가 아니라 `env_file`이 `warning`으로 알린다(9.1절). 키 셋(`KIS_APP_KEY`, `KIS_APP_SECRET`, `DATA_GO_KR_API_KEY`)이 비면 `action`이다.

### 9.7 Electron의 격리

Electron은 Chromium의 격리(sandbox)로 화면 프로세스를 가둔다. Linux에서 격리는 사용자 이름공간(user namespace)이나 setuid 도우미(`chrome-sandbox`)로 켜진다. Ubuntu 23.10부터는 AppArmor가 프로필 없는 프로그램의 사용자 이름공간을 막으므로(`kernel.apparmor_restrict_unprivileged_userns=1`), 저장소의 개발용 Electron은 `--no-sandbox` 없이는 켜지지 않는다. **격리를 끄지 않는다**(`--no-sandbox`, `ELECTRON_DISABLE_SANDBOX`, 이 커널 설정을 0으로 바꾸기는 권하지 않는다).

`electron_sandbox`는 Linux에서 `<저장소>/node_modules/electron/dist/electron`이 있을 때 아래 차례로 본다.

| 지금 상태 | 상태 |
| --- | --- |
| `chrome-sandbox`의 주인이 root이고 권한이 `4755` | `ok`(setuid 도우미로 켜진다) |
| `apparmor_restrict_unprivileged_userns`가 `1`이 아니고 `unprivileged_userns_clone`이 `0`이 아님 | `ok`(사용자 이름공간으로 켜진다) |
| `/etc/apparmor.d/`에 이 Electron의 경로와 `userns,`가 든 프로필이 있음 | `ok`(AppArmor 프로필이 허락한다) |
| 그 밖 | `action`. `manual_steps`에 사람이 할 명령을 준다. |

사람이 할 명령은 둘 중 하나다. 관리자 권한(`sudo`)이 필요하므로 `install`은 하지 않고 보여 주기만 한다.

1. **setuid 도우미(권함).** Chromium 문서가 가장 안전하다고 한 방법이다. Ubuntu의 보안 기능을 끄지 않는다. `npm ci`로 Electron을 다시 깔면 권한이 풀리므로 다시 한다.

   ```sh
   sudo chown root:root <저장소>/node_modules/electron/dist/chrome-sandbox
   sudo chmod 4755 <저장소>/node_modules/electron/dist/chrome-sandbox
   ```

2. **이 Electron만 허락하는 AppArmor 프로필.** 저장소를 옮기면 경로를 고쳐 다시 한다. 그 경로에 `electron`이라는 실행 파일을 만들 수 있는 사람은 이 허락을 쓸 수 있다.

   ```sh
   printf 'abi <abi/4.0>,\ninclude <tunables/global>\n\nprofile roboframework-electron <저장소>/node_modules/electron/dist/electron flags=(unconfined) {\n  userns,\n  include if exists <local/roboframework-electron>\n}\n' | sudo tee /etc/apparmor.d/roboframework-electron
   sudo apparmor_parser -r /etc/apparmor.d/roboframework-electron
   ```

- 근거: [AppArmor User Namespace Restrictions vs. Chromium Developer Builds](https://chromium.googlesource.com/chromium/src/+/main/docs/security/apparmor-userns-restrictions.md)(사용자 이름공간 제한, 프로필의 모양, setuid가 가장 안전함), [Linux SUID Sandbox Development](https://chromium.googlesource.com/chromium/src/+/main/docs/linux/suid_sandbox_development.md)(도우미는 root 소유에 `4755`).
- 배포용 앱(나중의 설치 파일)은 설치할 때 같은 일을 한다. 이 절은 저장소에서 돌리는 개발용 Electron이다.
- 경로에 작은따옴표가 있으면 명령을 주지 않고 할 일만 적는다.

## 10. 다른 컴퓨터로 옮기기

쓰던 컴퓨터의 작업을 새 컴퓨터에서 이어가는 차례다. 명령은 Mac에서 Ubuntu로 옮기는 것을 적었고, 반대로도 같다. 이 차례는 Mac에서 만들었고 Ubuntu에서 돌려 보지 못했다.

### 10.1 받기와 환경 맞추기

새 컴퓨터에서 한다.

1. 저장소를 받는다. GitHub에 이 컴퓨터의 SSH 키를 먼저 등록한다. `<작업 브랜치>`는 쓰던 컴퓨터에서 쓰던 브랜치다. 이미 받아 둔 저장소면 새로 받지 않고 당겨 온다.
   ```sh
   sudo apt-get update && sudo apt-get install -y git openssh-server rsync
   git clone -b <작업 브랜치> git@github.com:qazcdek/RoboFramework.git
   cd RoboFramework
   git config core.hooksPath .githooks
   ```
2. 환경을 확인하고, 보여 주는 명령을 위에서부터 한다. `install`로 동의하면 스크립트가 차례로 한다([9.5](#95-설치)). 개발만 먼저 시작하려면 드라이버, `uv`, `engine`만 하면 된다. 끝나면 다시 확인한다.
   ```sh
   bash deploy/setup.sh           # 확인만
   bash deploy/setup.sh install   # 보여 주고 동의하면 설치. 다시 켜거나 로그인한 뒤 또 하면 이어서 한다
   ```
3. 라이브러리를 설치한다. `setup.sh`가 이 컴퓨터에 맞는 명령을 보여 준다.

   | 컴퓨터 | 명령 |
   | --- | --- |
   | Ubuntu와 NVIDIA GPU(드라이버 580 이상) | `uv sync --locked --extra cnn --extra trees` |
   | 쓸 수 있는 GPU가 없는 Ubuntu | `uv sync --locked --extra cnn-cpu --extra trees` |
   | Mac | `uv sync --locked --extra cnn --extra trees` |

   묶음 없이 `uv sync`를 부르면 Ubuntu에서는 PyTorch가 지워진다. 그때는 위 명령을 다시 한다. `uv run`은 빠진 것만 더하고 지우지 않는다.
4. 되는지 본다. Docker는 필요 없다.
   ```sh
   uv run pytest
   uv run python -c "from roboframework.models import Library, choose_device; print(choose_device(Library.TORCH, 'cuda'))"
   uv run python -c "from roboframework.models import Library, choose_device; print(choose_device(Library.XGBOOST, 'cuda'))"
   ```
   뒤의 둘은 GPU를 쓸 수 없으면 `DeviceError`와 그 까닭을 낸다. XGBoost는 GPU에 작은 학습을 시켜 보고, PyTorch는 드라이버가 맞는지까지만 묻는다. Mac에서는 `TORCH`에 `'mps'`를 준다. XGBoost는 애플 GPU를 쓰지 못한다. NVIDIA GPU에서 둘 다 정말 계산하는지는 `uv run --extra cnn --extra trees python -m roboframework.services gpu-check`로 한 번에 본다([6.1절](#61-gpu-확인)).
5. 컨테이너로 학습·실험을 하려면(NVIDIA GPU가 있는 Ubuntu) GPU 이미지를 만들고 컨테이너 안에서 GPU를 확인한다. 처음에는 6GB쯤 내려받는다.
   ```sh
   docker compose -f deploy/compose.yaml build
   docker compose -f deploy/compose.yaml run --rm training gpu-check
   ```

### 10.2 저장소에 없는 것 옮기기

`.env`와 `private/`는 커밋되지 않으므로 따로 옮긴다.

1. **쓰던 컴퓨터에서 수집과 실험을 끈다.** 도는 중에 복사하면 쓰다 만 파일이 섞인다. 수집은 `status`가 `꺼져 있음`인지 본다.
   ```sh
   uv run --env-file .env python -m roboframework.services status
   ```
2. 쓰던 컴퓨터의 저장소 루트에서 보낸다. `TO`만 바꾼다. 새 컴퓨터의 저장소가 홈 폴더의 `RoboFramework`에 있다고 보고 적었다. 토큰과 잠금 파일은 보내지 않는다.
   ```sh
   TO='<사용자>@<새 컴퓨터>'
   ssh "$TO" 'mkdir -p RoboFramework/private'
   rsync -a --exclude kis_token.json --exclude service.lock private/ "$TO":RoboFramework/private/
   scp -p .env "$TO":RoboFramework/.env
   ssh "$TO" 'chmod 600 RoboFramework/.env'
   ```
   - 키를 키 저장소로 옮겼으면([9.6](#96-키-저장소로-옮기기)) 열쇠 파일과 저장 파일도 보낸다. 둘은 저장소 밖(홈 폴더)에 있다. 경로를 바꾸었으면 그 경로로 보낸다.
     ```sh
     ssh "$TO" 'mkdir -p -m 700 .config/roboframework .local/share/roboframework'
     scp -p ~/.config/roboframework/secrets.key "$TO":.config/roboframework/secrets.key
     scp -p ~/.local/share/roboframework/secrets.json "$TO":.local/share/roboframework/secrets.json
     ssh "$TO" 'chmod 600 .config/roboframework/secrets.key .local/share/roboframework/secrets.json'
     ```
   - 서비스마다 나눈 저장 파일([4.1.2](#412-서비스마다-나눈-키-저장소))은 보내지 않고 새 컴퓨터에서 `split-secrets`로 다시 만든다. 옮기는 키 파일의 수를 줄이기 위해서다.
   - `private/`를 통째로 보낸다. 바로 아래의 파일에도 다시 받을 수 없는 것이 있다.
   - SSH로 이을 수 없으면 USB 저장 장치를 쓴다. 키가 든 `.env`도 들어가므로 쓰고 나서 지운다.
     ```sh
     COPYFILE_DISABLE=1 tar czf <USB>/private.tgz --exclude kis_token.json --exclude service.lock .env private   # 쓰던 컴퓨터
     tar xzf <USB>/private.tgz && chmod 600 .env                                                                 # 새 컴퓨터의 저장소 루트
     ```
     `COPYFILE_DISABLE=1`이 없으면 Mac의 `tar`가 파일마다 `._`로 시작하는 파일을 넣을 수 있고, 그것이 시도 기록에 세어질 수 있다.
3. 같은지 본다. 아무 파일도 나오지 않으면 같다.
   ```sh
   rsync -anc --itemize-changes --exclude kis_token.json --exclude service.lock private/ "$TO":RoboFramework/private/
   ```
4. 새 컴퓨터의 저장소 루트에서 터미널로 `bash deploy/setup.sh`를 돌린다. `.env`의 `ROBOFRAMEWORK_DATA_DIR`이 쓰던 컴퓨터의 경로라 폴더가 없고 옮겨 온 `private/data`가 있으면, 이 컴퓨터의 절대 경로(예: `/home/<사용자>/RoboFramework/private/data`)로 바꾸기를 제안한다([9.4](#94-데이터-폴더-채우기)). `y`로 동의한다. 데이터 폴더를 다른 곳에 두었으면 동의하지 않고 손으로 적는다. 수집을 컨테이너로 돌리려면 `ROBOFRAMEWORK_COLLECTION_USER`에 `id -u`와 `id -g`를 `:`로 이어 적는다(예: `1000:1000`). `private/experiments/`의 개인 스크립트에 쓰던 컴퓨터의 경로가 적혀 있으면 그것도 고친다.
5. `bash deploy/setup.sh`를 다시 돌려 환경 변수 파일과 데이터 폴더가 되었는지 본다.

### 10.3 옮긴 뒤

- **수집은 한 번에 한 컴퓨터에서만 켠다.** 두 곳에서 켜면 토큰을 서로 새로 발급받고 호출 한도를 함께 쓴다. 잠금은 컴퓨터 사이에서 통하지 않는다. 켜는 방법은 [8절](#8-수집-서비스)(컨테이너 없이)이나 [4.1절](#41-수집-서비스)(컨테이너)이다.
- 테마·업종 파일과 ETF 구성은 지나간 날을 되살릴 수 없다. 수집을 옮기는 일은 하루 안에 끝내고, 새 컴퓨터에서 그날 자정 전에 켠다.
- 컨테이너로 수집하면 컴퓨터를 다시 켜도 이어진다. 컨테이너 없이 켠 것은 다시 켜야 한다. 데스크톱판 Ubuntu와 Mac은 쓰지 않으면 잠드므로, 수집하는 컴퓨터는 설정의 전원에서 자동 잠자기를 끈다.
- **시도 기록(`private/experiments/journal`)은 한 벌만 쓴다.** 시도 번호를 차례로 세고, 시도한 횟수로 우연의 기준을 정하기 때문이다. 두 컴퓨터에서 따로 적으면 번호가 겹치고 횟수가 적게 세어진다. 옮긴 뒤에는 새 컴퓨터에서만 실험하고, 되돌아올 때 같은 방법으로 다시 옮긴다.
- 시세만 다시 가져오려면(받는 컴퓨터의 저장소 루트에서, 수집이 쉬는 때에) `rsync -a <사용자>@<수집하는 컴퓨터>:RoboFramework/private/data/marketdata/ private/data/marketdata/`를 한다. 가져온 폴더로 수집을 켜지 않는다. Mac이 Ubuntu에서 수집한 시세를 가져올 때도 이 명령이다. 수집하는 컴퓨터의 `status`에서 마지막 시도가 모두 끝난 때(예: 0시부터 12시 사이)에 하면 쓰다 만 파일을 가져오지 않는다.

### 10.4 새 버전으로 바꾸기

저장소를 새 버전으로 당긴 뒤 컨테이너를 그 버전으로 바꾸는 차례다. 저장소 루트에서 한다.

```sh
git pull
uv sync --locked --extra cnn --extra trees                      # 컨테이너 밖(Ubuntu와 NVIDIA GPU. 9.1절의 묶음)
docker compose --env-file .env -f deploy/compose.collection.yaml up --build --detach --wait   # 수집
docker compose --env-file .env -f deploy/compose.collection.yaml exec collection python -m roboframework.services status
docker compose -f deploy/compose.yaml build                     # 학습·추론·실험의 GPU 이미지
docker compose -f deploy/compose.yaml run --rm training gpu-check
```

- `up --build`는 이미지를 새로 만들고, 이미지나 설정이 바뀐 컨테이너만 다시 만든다. 수집은 다시 만들 때 멈춤 신호를 받아 쓰던 파일을 끝내고(길어야 60초), 새 컨테이너가 [8.2절](#82-때)대로 이어서 받는다.
- 그날만 받는 수집(12시부터 자정)이 도는 중에 바꾸면 ETF 100개 미만을 다시 묻는 것 말고는 잃는 것이 없다. 그래도 0시부터 12시 사이에 바꾸는 것이 가장 조용하다.
- **이미지를 둘로 나누기 전(`roboframework-engine:local`)에서 바꿀 때**: 위의 수집 명령이 새 이미지 `roboframework-collection:local`을 만들고 같은 프로젝트(`roboframework-collection`)의 컨테이너를 그 이미지로 다시 만든다. 새 컨테이너가 healthy이고 `status`의 첫 줄이 `수집 서비스: 켜져 있음`이면, 옛 이미지는 `docker image rm roboframework-engine:local`로 지운다.
- 옛 이미지와 빌드 캐시는 `docker image prune`과 `docker builder prune`으로 지운다. GPU 이미지는 판마다 6GB쯤이다.

## 11. 확인하지 못한 것과 Ubuntu에서 확인하는 순서

2026-12-20에 이 저장소의 Ubuntu 컴퓨터(Ubuntu 24.04, RTX 5070 Ti, 드라이버 595.99, Docker 29, Compose 5.1.3, Toolkit 1.19.1)에서 확인한 것은 각 절에 적었다. 아래는 아직 확인하지 못한 것이다.

| 확인하지 못한 것 | 까닭 | 확인하는 방법 |
| --- | --- | --- |
| 컴퓨터를 다시 켠 뒤 수집이 저절로 이어지는지 | 수집이 도는 컴퓨터를 다시 켜지 않았다. | 아래 순서의 8 |
| 수집을 새 수집 이미지로 오래 돌리는 것 | 진짜 수집 컨테이너가 옛 이미지로 돌고 있어 바꾸지 않았다. 새 이미지로는 `status`만 띄웠다. | 10.4절로 바꾼 뒤 하루를 지켜본다. |
| 실제 시세와 실험 파일로 실험을 컨테이너에서 끝까지 돌리는 것 | 진짜 데이터와 `private/`를 이 작업에서 읽지 않았다. | 아래 순서의 7 |
| 컨테이너에서 실험이 시도 기록에 적는 실험 파일의 경로 | 컨테이너 안의 경로(`/experiments/...`)가 그대로 적힐 수 있다. 컨테이너 밖에서 같은 시도를 다시 찾을 때 경로가 다르다. | 7에서 돌린 시도의 기록을 본다. |
| `setup.sh install`을 빈 Ubuntu에서 처음부터 끝까지 | 이 컴퓨터는 이미 모두 되어 있어 설치할 것이 없었다. 단계는 가짜 명령으로만 시험했다. | 새로 설치한 Ubuntu나 가상 머신 |
| `setup.sh install`의 Mac 단계(Docker Desktop, libomp, uv) | Mac에서 돌려 보지 않았다. | Mac에서 `bash deploy/setup.sh install` |
| GPU 이미지의 arm64 판, CUDA 13을 못 쓰는 옛 GPU | 그런 컴퓨터가 없다. | 9.2절의 마지막 항목대로 리드가 정한다. |
| Linux에서 XGBoost와 PyTorch를 한 프로세스에서 계산하는 것 | [엔진 설계 1.3절](Engine.md#13-xgboost와-pytorch를-한-프로세스에서-쓰지-않는다)대로 피했다. | 하지 않는다. |

Ubuntu에서 확인하는 순서다. 저장소 루트에서 차례로 하고, 앞의 것이 되지 않으면 멈춘다. 진짜 수집이 도는 컴퓨터에서는 1~7이 수집을 건드리지 않는다(시험용 이미지 이름과 프로젝트 이름을 쓴다).

1. 환경: `bash deploy/setup.sh`가 `모두 준비되었다`를 쓴다.
2. 단위 테스트: `uv run --extra cnn --extra trees pytest`가 통과한다. GPU를 쓰는 테스트도 돈다.
3. 컨테이너 밖의 GPU: `uv run --extra cnn --extra trees python -m roboframework.services gpu-check`가 `모두 GPU를 쓴다.`를 쓰고 `0`으로 끝난다.
4. 컨테이너 통합 테스트: `ROBOFRAMEWORK_DOCKER_TESTS=1 uv run pytest tests/integration`이 건너뛰는 것 없이 통과한다(GPU 이미지를 시험용 이름 `roboframework-gpu:it`로 만든다).
5. 컨테이너 안의 GPU: `docker compose -f deploy/compose.yaml run --rm training gpu-check`가 `0`으로 끝난다.
6. GPU를 주지 않으면 알리는지: `docker run --rm --pull never roboframework-gpu:local gpu-check`가 `CPU로 바꾸지 않았다`를 쓰고 `1`로 끝난다.
7. 실험: `.env`에 `ROBOFRAMEWORK_EXPERIMENTS_DIR`과 `ROBOFRAMEWORK_JOURNAL_DIR`을 적고 4.2절의 `run`으로 작은 실험 하나를 돌린다. 시도 기록에 새 시도가 생기고 그 파일의 주인이 사용자이며, 데이터 폴더의 파일이 바뀌지 않았는지 본다.
8. 수집과 다시 켜기: 10.4절로 수집을 새 이미지로 바꾸고, `sudo reboot` 뒤 로그인하지 않고 몇 분 기다렸다가 `docker compose --env-file .env -f deploy/compose.collection.yaml ps`가 `healthy`이고 `exec collection python -m roboframework.services status`의 첫 줄이 `수집 서비스: 켜져 있음`인지 본다. 데이터 폴더에 새로 생긴 파일의 주인이 사용자인지 `ls -ln`으로 본다.

## 12. 숙제 서비스

숙제 서비스는 자기개선 순환(E692, E699)의 [숙제](ExperimentsHomework.md)를 주말마다 저절로 돌린다([숙제 설계 10절](ExperimentsHomework.md#10-실행)과 [11절](ExperimentsHomework.md#11-역할-나누기)의 infra 몫). 무엇을 하고 어떻게 적는지는 `roboframework.experiments.homework`([숙제 설계 11절](ExperimentsHomework.md#11-역할-나누기))가 정하고, 서비스는 언제 부르고 언제 멈추는지만 한다. 시세를 읽기만 하고 키가 필요 없다.

```sh
uv run --env-file .env python -m roboframework.services run homework   # 켠다. Ctrl+C로 끈다
uv run --env-file .env python -m roboframework.services status         # 수집과 숙제의 상태를 본다
```

```sh
uv run --env-file .env python -m roboframework.services book homework --at "2026-12-23 13:30"   # 한 번 돌릴 때를 예약한다
uv run --env-file .env python -m roboframework.services book homework --cancel 2026-W52-B1     # 예약을 지운다
```

- 켜기 전에 계획 파일을 넣어 둔다: `python -m roboframework.experiments homework plan --plan-file <계획 파일> …`. 계획이 없으면 서비스는 경고를 남기고 기다린다.
- 진짜 숙제 서비스를 켜는 일은 리드가 한다.

### 12.1 설정

[HomeworkSettings](../../../src/roboframework/services/homework.py#HomeworkSettings)는 바꿀 수 없는 데이터 클래스이고 [HomeworkSettings.from_env](../../../src/roboframework/services/homework.py#HomeworkSettings.from_env)`(environ)`가 환경 변수에서 읽는다.

| 환경 변수 | 기본값 | 뜻 |
| --- | --- | --- |
| `ROBOFRAMEWORK_DATA_DIR` | 없음(꼭 필요) | 데이터 폴더. 읽기만 한다. [8.1절](#81-설정)과 같은 검사 |
| `ROBOFRAMEWORK_JOURNAL_DIR` | 없음(꼭 필요) | 시도 기록 폴더 |
| `ROBOFRAMEWORK_RESEARCH_SETTINGS` | 없음(꼭 필요) | 연구 설정 파일([실험 설계](Experiments.md)의 `--settings`) |
| `ROBOFRAMEWORK_SCREENING_DIR` | 시도 기록 폴더 옆의 `screenings` | 검사 기록 폴더 |
| `ROBOFRAMEWORK_HOMEWORK_DIR` | 시도 기록 폴더 옆의 `homework` | 숙제 폴더 |

- 경로는 모두 절대 경로이고(`~`를 쓸 수 있다) 이미 있어야 한다. 없거나 틀리면 변수 이름을 담은 `ValueError`이고 `run homework`는 `2`로 끝난다. 기본값은 실험 명령의 `homework`와 같다.

### 12.2 때

시각은 모두 한국 시각이고, 창은 지금 쓰는 계획의 `schedule`(기본 토 01:00 ~ 일 22:00)이다. [homework_window](../../../src/roboframework/services/homework.py#homework_window)`(schedule, now) -> tuple[datetime, datetime]`가 `now`를 담은 창을, 창 밖이면 다음 창을 돌려준다.

- **창 안에서만 새 할 일을 시작한다.** 끝 시각이 지나면 새 할 일을 시작하지 않고, 돌던 할 일은 끝까지 하게 둔다.
- **끝 시각 앞 6시간**(`LATE_HOURS`)부터는 다음 할 일의 시간 어림이 남은 시간보다 길면 시작하지 않는다. 어림([estimate_seconds](../../../src/roboframework/services/homework.py#estimate_seconds))은 지난 주들과 이번 주에 같은 종류(`screening`, `variant` 등 할 일의 `kind`)의 할 일이 마친 시간(`seconds`) 가운데 가장 긴 것이다. 마친 것이 없으면 6시간으로 보아, 마지막 6시간에는 시작하지 않는다. 숙제 설계에 할 일마다의 어림이 없어 이렇게 정했다.
- **12시의 수집과 겹치지 않게** 창 안의 날마다 11:30~12:30(`NOON_BREAK`)에는 새 할 일을 시작하지 않는다(기본 계획이면 토·일). 그날만 받는 수집([8.2절](#82-때))이 12시에 돌기 때문이다.
- 이 셋은 `run_week`의 `should_stop`으로 넘긴다. `run_week`는 할 일마다 시작하기 전에 묻고, 참이면 거기서 멈춘다. 그래서 돌던 할 일은 끊지 않는다.
- 할 일이 없으면 길어야 60초씩 기다리며 시계를 다시 본다([8.2절](#82-때)과 같은 까닭).

- **예약 회차(12.6)는 창과 끝 시각 앞 6시간을 보지 않는다.** 11:30~12:30에는 새 할 일을 시작하지 않고, 예약의 끝(예약 시각 + 계획의 `max_hours`)이 지나면 새 할 일을 시작하지 않는다.

### 12.3 차례와 이어 하기

[HomeworkLoop](../../../src/roboframework/services/homework.py#HomeworkLoop)`(work, stop, *, clock=None)`의 `run()`이 `stop`이 설정될 때까지 돈다. `work`는 [HomeworkWork](../../../src/roboframework/services/homework.py#HomeworkWork)의 모양(`book`, `plan(name)`, `run(name, should_stop, *, ends_at=None)`, `name`은 회차 이름)이고, 진짜는 [ExperimentHomework](../../../src/roboframework/services/homework.py#ExperimentHomework)`(settings, *, clock)`가 실험 명령의 `homework run`과 같은 실행기로 `plan_week`, `begin_week`, `run_week`를 부른다. 테스트는 가짜를 넘긴다.

1. 계획이 없으면 경고를 한 번 남기고 기다린다.
2. 지난 주 회차 가운데 끝나지 않은 할 일이 남은 주가 있으면 `run(그 주)`를 한 번 부른다. 주가 바뀌었으므로 `run_week`가 남은 할 일을 `skipped`로 두고 요약을 쓴다. 지난 주의 숙제를 다음 주에 이어서 하지 않는다.
3. 예약 시각이 지났고 끝나지 않은 예약이 있으면 주 회차보다 먼저 이른 예약부터 한다(12.6). 예약이 11:30~12:30에 걸려 멈추면 주 회차도 시작하지 않고 기다린다.
4. 지금이 창 밖이거나 새로 시작하지 않는 때(12.2)면 기다린다.
5. 이번 주를 아직 정하지 않았으면 `plan(이번 주)`로 정해 적는다. 그다음 `run(이번 주, should_stop)`을 부른다. 주 회차를 도는 중에 예약 시각이 되면 `should_stop`이 참이 되어, 돌던 할 일을 마친 뒤 예약을 먼저 한다.
6. 할 일이 모두 `done`, `failed`, `skipped`이면 상태 파일에 그 주를 마친 주로 적고, 다음 창까지 기다린다.
7. 할 일이 남았는데 멈출 까닭(12.2, 종료 신호)이 없으면 60초 기다린 뒤 다시 부른다. 같은 할 일을 쉬지 않고 되풀이하지 않기 위해서다.

- **한 번에 하나.** 할 일을 한 스레드에서 차례로 부른다. 한 주의 시간 한도(`max_hours`)는 `run_week`가 지킨다.
- **멈춤(Ctrl+C, `SIGTERM`).** 다음 할 일을 시작하지 않는다. 돌던 할 일은 끝날 때까지 기다린다. 컨테이너는 `stop_grace_period`가 지나면 Docker가 프로세스를 끝내고, 그 할 일은 `running`으로 남아 다시 켜면 숙제 설계 10절대로 이어 한다(성공했으면 `done`, 아니면 한 번만 다시).
- 예외가 나면 종류와 난 곳만 로그에 남기고 60초 뒤에 다시 한다. 서비스는 끝나지 않는다.
- 메모리 한도(`max_memory_gb`)로 실험을 거르는 일은 하지 않는다. 실험마다의 메모리 어림이 아직 없다.

- **거래일은 시세를 열지 않고 읽는다.** 실험 명령과 같이 `stored_trading_days`를 실행기에 넘긴다. 저장된 날의 목록만 읽고, 시세를 연 때와 같은 날을 준다. 알파 검사가 견줄 열 파일(실험 설계 5.9)을 만났을 때만 쓰므로, 그런 파일이 없는 숙제는 앞과 같다.

### 12.4 상태 파일, 잠금, 상태 보기

- 상태 파일은 숙제 폴더의 `service/state.json`이다. `last_finished_week`(마지막으로 마친 주), `finished_bookings`(끝난 예약 회차의 이름들)와 `updated_at`을 적고, 잠금 파일을 열지 못해 기다리는 동안에만 그 까닭 `compute_problem`을 더한다([18.3절](#183-계산-잠금)). [HomeworkState](../../../src/roboframework/services/homework.py#HomeworkState)가 읽고 쓴다. 깨졌으면 빈 상태로 시작한다.
- 잠금은 숙제 폴더의 `service/service.lock`이다([HomeworkLock](../../../src/roboframework/services/homework.py#HomeworkLock), `flock`). 같은 숙제 폴더로 두 서비스를 켜면 뒤의 것이 `3`으로 끝난다.
- **계산 잠금.** 서비스가 뜰 때 숙제 폴더의 `compute.lock`을 없을 때만 만들고, 할 일이 남은 회차의 시간 안에서는 쉬는 때에도 쥐어 제안 실행기와 겹치지 않는다. 쥐지 못하면 할 일을 시작하지 않고 기다리며, 돌 수 있을 때만 `compute.wanted`로 기다린다고 알린다([18.3절](#183-계산-잠금)). 상태 보기에 `계산 잠금:` 줄([compute_lock_text](../../../src/roboframework/services/homework.py#compute_lock_text))로 비었는지, 쥐어 있는지, 파일이 없거나 열 수 없으면 그 까닭을 보인다.
- **수집과 부딪치지 않는다.** 숙제는 데이터 폴더에 잠금을 잡지도, 쓰지도 않는다. 수집의 잠금(데이터 폴더의 `services/collection/service.lock`, [8.5절](#85-상태-파일과-잠금))은 수집끼리만 다툰다. 그래서 수집과 숙제는 같은 데이터 폴더로 함께 켠다. 숙제가 읽는 시세 파일은 주말에 12시의 두 수집 말고는 바뀌지 않고, 그때는 숙제가 새로 시작하지 않는다.
- `status`는 `ROBOFRAMEWORK_JOURNAL_DIR`이 있으면 수집의 상태 뒤에 [describe_homework](../../../src/roboframework/services/homework.py#describe_homework)`(settings, now) -> str`의 글을 더한다: 서비스가 켜져 있는지(잠금), 계획의 판, 지금 주와 그 할 일마다의 상태(`pending`, `running`, `done`, `failed`, `skipped`)와 수, 마지막으로 마친 주, 다음 시작 시각, 예약마다의 이름·시각·상태(`기다림`, `할 차례`, `끝남`)와 그 회차를 정했으면 할 일의 수. 숙제 폴더를 읽기만 한다. 숙제 설정이 틀리면 그 사실만 적고 수집의 상태는 그대로 보인다.

### 12.5 컨테이너

[deploy/compose.homework.yaml](../../../deploy/compose.homework.yaml), 프로젝트 이름 `roboframework-homework`, 서비스 `homework` 하나다. 4.2절의 실험 구성과 같은 GPU 이미지에 `command: ["run", "homework"]`이다.

| 설정 | 값 | 이유 |
| --- | --- | --- |
| `restart` | `unless-stopped` | 컴퓨터를 다시 켜도 이어진다(4.1절과 같음). |
| `user` | `${ROBOFRAMEWORK_COLLECTION_USER:-10001:10001}` | 쓴 기록이 사용자의 것이 되게 한다(4.2절과 같음). |
| `read_only`, `tmpfs`, `init`, `cap_drop`, `security_opt`, `healthcheck`, `logging`, GPU 요청 | 4절과 같음 | |
| `volumes` | 데이터 폴더 → `/data` **읽기 전용**, 연구 설정 파일 → `/research_settings.json` **읽기 전용**, `${ROBOFRAMEWORK_EXPERIMENTS_DIR}` → **같은 경로** 읽기 전용, 시도 기록 → `/journal`, 검사 기록 → `/screenings`, 숙제 폴더 → `/homework` | 시세와 실험 파일은 읽기만 한다. 실험 폴더를 같은 경로에 붙이는 것은 계획 파일의 `variants.fallback`에 적힌 호스트의 경로가 컨테이너에서도 그대로 열리게 하기 위해서다. **홀드아웃 장부의 폴더는 붙이지 않는다**(E310). 모두 `bind`이고 없으면 만들지 않고 실패한다. |
| `environment` | heartbeat 간격, `ROBOFRAMEWORK_DATA_DIR=/data`, `ROBOFRAMEWORK_JOURNAL_DIR=/journal`, `ROBOFRAMEWORK_SCREENING_DIR=/screenings`, `ROBOFRAMEWORK_HOMEWORK_DIR=/homework`, `ROBOFRAMEWORK_RESEARCH_SETTINGS=/research_settings.json`, `ROBOFRAMEWORK_DEVICE: ${ROBOFRAMEWORK_DEVICE:-cuda}` | 키는 넣지 않는다. |
| `stop_grace_period` | `30s` | 돌던 할 일은 그 안에 끝나지 않으면 끝내고, 다음에 이어 한다(12.3). |

```sh
docker compose --env-file .env -f deploy/compose.homework.yaml up --build --detach --wait
docker compose --env-file .env -f deploy/compose.homework.yaml exec homework python -m roboframework.services status
```

- `.env`에는 4.2절의 변수에 더해 `ROBOFRAMEWORK_RESEARCH_SETTINGS`, `ROBOFRAMEWORK_SCREENING_DIR`, `ROBOFRAMEWORK_HOMEWORK_DIR`을 호스트의 절대 경로로 적는다. Compose는 폴더의 기본값을 셈하지 못하므로 컨테이너로 켤 때는 셋 모두 꼭 필요하다.
- 같은 기록 폴더로 숙제를 컨테이너와 컨테이너 밖에서 함께 켜면 숙제 폴더의 잠금이 하나만 남긴다(같은 운영체제 안). 시도 기록은 한 벌만 쓴다([10.3절](#103-옮긴-뒤)).
- 확인하지 못한 것: 진짜 계획과 시세로 숙제를 한 주 돌리는 것, 읽기 전용 데이터 폴더에서 실험의 `run`과 검사(`screen`)가 쓰려는 파일이 없는지. 통합 테스트는 구성만 검사한다([7.2절](#72-컨테이너-통합-테스트)의 숙제 구성).

### 12.6 일회성 예약

주말 창과 상관없이 숙제를 한 번 더 돌린다(E813, E814). 예약 회차를 어떻게 정하고 적는지는 [숙제 설계 2.1절](ExperimentsHomework.md#21-예약-회차)이 정하고, 서비스는 예약을 적고 때가 되면 부른다.

- **예약 명령.** `python -m roboframework.services book homework --at "YYYY-MM-DD HH:MM"`. 시각은 한국 시각이고 키가 필요 없다. 숙제 폴더만 쓰므로 `ROBOFRAMEWORK_JOURNAL_DIR`과 `ROBOFRAMEWORK_HOMEWORK_DIR`(12.1의 기본값과 검사)만 읽는다. 회차 이름 `<주>-B<n>`을 표준 출력에 한 줄로 낸다. 주는 예약 시각이 든 ISO 주이고, n은 그 주의 예약 파일, 끝난 예약, 숙제 폴더의 `weeks/<주>-B<n>` 가운데 가장 큰 번호의 다음(처음은 1)이다. 그래서 지운 예약의 번호를 다시 쓰지 않는다.
- **같은 시각.** 같은 시각의 예약이 있으면 새로 적지 않고 그 이름을 낸다(종료 코드 `0`).
- **지우기.** `book homework --cancel <이름>`이 예약 파일에서 지운다. 없는 이름이면 `2`다. 도는 중에 지우면 돌던 할 일을 마친 뒤 멈추고, 남은 할 일은 그대로 둔다.
- **틀린 값.** 시각의 모양이 틀리거나 설정이 틀리거나 예약 파일이 깨졌으면 까닭을 표준 오류에 쓰고 `2`로 끝난다. 깨진 예약 파일을 덮어쓰지 않는다.
- **예약 파일**은 숙제 폴더의 `service/bookings.json`이다(`{"bookings": [{"name", "at"}]}`, `at`은 시간대가 든 ISO 8601). [HomeworkBookings](../../../src/roboframework/services/homework.py#HomeworkBookings)가 읽고 쓴다. 쓰는 동안 `service/bookings.lock`을 `flock`으로 쥐고, 임시 파일에 써서 바꾼다. 도는 서비스는 할 일을 고를 때마다 다시 읽으므로 컨테이너를 다시 띄우지 않는다. 컨테이너로 켰으면 `docker compose … exec homework python -m roboframework.services book homework --at …`로 적는다. 고리가 읽을 때 깨졌으면 경고를 남기고 예약이 없는 것으로 본다.
- **돌리기.** 예약 시각이 지났고(지난 예약이면 바로) `finished_bookings`에 없는 예약을 시각 순으로 하나씩 한다. 아직 정하지 않았으면 `plan(이름)`, 그다음 `run(이름, should_stop, ends_at=끝)`이다. 끝은 예약 시각 + 지금 계획의 `max_hours`이다. `should_stop`은 종료 신호, 11:30~12:30, 끝이 지남, 예약이 지워짐에 참이다. 창과 끝 시각 앞 6시간은 보지 않는다.
- **끝.** 할 일이 모두 `done`, `failed`, `skipped`이면 `finished_bookings`에 적는다. 끝이 지났으면 `run(이름, 멈추지 않음, ends_at=끝)`을 한 번 더 불러 `run_week`가 남은 할 일을 `skipped`(`the booking is over`)로 두고 요약을 쓰게 한 뒤 적는다. 끝이 지난 뒤에야 서비스가 켜졌으면 정하지 않은 예약은 정하지 않고 끝난 것으로 적는다. 끝난 예약은 다시 돌리지 않는다.
- **주 회차와 따로 센다.** 지난 주를 닫는 일(12.3의 2)과 `last_finished_week`는 주 회차만 본다. 예약 회차가 주를 넘겨도 끝까지 이어 한다.

## 13. 매매 서비스

매매 서비스는 거래일마다 아침에 목표 서비스가 만든 그날의 목표를 받아, 처음 몇 거래일은 텔레그램으로 사람의 승인을 받은 뒤, 장이 열리면 한국투자증권 **모의투자** 계좌로 하루 한 회 주문한다(S79, S48, S49, S50). 목표를 만드는 일은 **목표 서비스**([13.7절](#137-목표-서비스))가 실험 명령(`python -m roboframework.experiments targets`, [실험 설계 5.6절](Experiments.md#56-그날의-목표-비중))으로, 주문은 매매 서비스가 주문 명령(`python -m roboframework.trading run`, [주문 구성 요소 설계 9절](EngineTrading.md#9-명령))으로 한다. 서비스는 언제 부를지와 알림만 맡고 명령을 **새 프로세스로 부르기만** 한다. 실험의 학습 라이브러리와 증권사 연결을 서비스 프로세스에 올리지 않고, 명령이 죽어도 서비스가 살아 있게 하기 위해서다. 실전 주문 경로는 없다. 주문 명령은 모의투자 연결만 쓴다.

- **목표를 다른 컨테이너에서 만드는 까닭**(사용자 결정 E901, 반려 E902): 연구 설정과 실험 폴더를 읽어 모델을 돌리는 컨테이너에 위험 관리 폴더와 증권사 키를 두지 않기 위해서다. 목표 컨테이너는 시세·연구 설정·실험 폴더·시도 기록을 읽고 목표 폴더에만 쓰며, 매매 컨테이너는 주문에 필요한 것만 갖는다(13.6).
- **두 서비스는 목표 폴더로만 이어진다.** 매매 서비스가 목표 컨테이너를 띄우려면 Docker 소켓을 붙여야 하는데, 그것은 호스트 전체를 다룰 수 있는 더 큰 권한이다. 그래서 목표 서비스가 07:30에 스스로 돌아 결과 파일을 쓰고, 매매 서비스는 그 파일을 기다린다.

```sh
uv run --env-file .env python -m roboframework.services run targets    # 컨테이너 없이 켠다(목표)
uv run --env-file .env python -m roboframework.services run trading    # 컨테이너 없이 켠다(매매)
docker compose --env-file .env -f deploy/compose.trading.yaml -f deploy/compose.trading.secrets.yaml up --build --detach --wait   # 13.6절
docker compose --env-file .env -f deploy/compose.trading.yaml -f deploy/compose.trading.secrets.yaml -f deploy/compose.trading.allocation.yaml up --build --detach --wait   # 강화학습 목표를 켰을 때(13.7.1)
```

### 13.1 설정

[TradingServiceSettings](../../../src/roboframework/services/trading.py#TradingServiceSettings)`.from_env(environ)`가 읽는다. 폴더와 파일은 이미 있는 것의 절대 경로다(`~`를 쓸 수 있다). 틀리면 변수 이름을 담은 `ValueError`이고 `run trading`은 `2`로 끝난다.

| 환경 변수 | 기본값 | 뜻 |
| --- | --- | --- |
| `ROBOFRAMEWORK_TRADING_DIR` | 없음(꼭 필요) | 계좌 폴더([주문 구성 요소 설계 8절](EngineTrading.md#8-계좌-폴더)). 서비스의 상태는 그 안의 `service/`에 둔다(13.4). |
| `ROBOFRAMEWORK_TARGETS_DIR` | 없음(꼭 필요) | 목표 폴더. 목표 서비스의 결과 파일(13.7)과 그날 목표 파일 `<날짜>.json`을 읽기만 한다. |
| `ROBOFRAMEWORK_DATA_DIR` | 없음 | 데이터 폴더. 주문 명령에 환경 변수로 넘기고, 서비스는 승인 요청 메시지의 종목 이름을 그 안의 마스터 파일에서만 읽는다(13.5.1). 없으면 주문 명령이 `2`(`ROBOFRAMEWORK_DATA_DIR is required`)로 끝난다. 컨테이너는 `/data`다. |
| `ROBOFRAMEWORK_RISK_SETTINGS` | 없음(꼭 필요) | 위험 관리 설정 파일. 주문 명령에 그대로 넘긴다. |
| `ROBOFRAMEWORK_TELEGRAM_DIR` | 없음(꼭 필요) | 텔레그램 봇 서비스와 나눠 쓰는 폴더(14.3). 알림과 확인 요청을 여기에 두고 답을 여기서 읽는다. |
| `ROBOFRAMEWORK_MARKET_HOLIDAYS` | 없음(꼭 필요. 컨테이너는 저장소의 잠정 파일) | 휴장일 파일(13.2) |
| `ROBOFRAMEWORK_APPROVAL_DAYS` | `3` | 승인받아야 하는 거래일 수. 0 이상의 정수이고 `0`이면 묻지 않는다. |
| `KIS_PAPER_APP_KEY`, `KIS_PAPER_APP_SECRET`, `KIS_PAPER_ACCOUNT_NO` | 없음 | 주문 명령이 키 저장소나 환경 변수에서 읽는다. 서비스는 읽지 않고 새 프로세스에 환경 변수를 그대로 넘긴다. |
| `ROBOFRAMEWORK_TELEGRAM_FEEDBACK` | 없음(끔) | `on`이면 피드백 반영(13.11)을 켠다. 봇(14.1)과 같은 변수이고 같은 값으로 둔다. 비었거나 `off`면 끈다. 그 밖의 값은 설정 오류다. |
| `ROBOFRAMEWORK_BUNDLE_SETTLE` | 없음(끔) | `on`이면 지난달의 묶음 굳히기와 알림(13.13)을 켠다. 비었거나 `off`면 끈다. 그 밖의 값은 설정 오류다. |
| `ROBOFRAMEWORK_TELEGRAM_AGENTS` | 없음(끔) | `on`이면 에이전트 창구(14.7)를 켠다. 비었거나 `off`면 끈다. 그 밖의 값과 `ROBOFRAMEWORK_AGENTS_DIR`이 이미 있는 절대 경로의 폴더가 아닌 때는 오류 로그를 남기고 끈 채로 뜬다(봇의 승인과 정지가 이 기능의 설정에 걸리지 않게 설정 오류로 끝내지 않는다). |
| `ROBOFRAMEWORK_AGENTS_DIR` | 없음 | 에이전트 폴더. 창구를 켰을 때만 읽는다. |
| `ROBOFRAMEWORK_ACCOUNT` | 없음(모의로 봄) | 이 서비스의 계좌의 이름(13.7.6). `live`는 13.15.1의 거절에 하나도 걸리지 않아야 뜬다. 그 밖의 값은 설정 오류다. 모의의 구성은 이 변수를 넘기지 않는다. 이름을 정했을 때만 그날 상태 파일에 적는다(13.4). 실전의 글과 답은 13.15 |
| `ROBOFRAMEWORK_SYNC_ALIAS` | 없음(올리기 꺼짐) | 투자 이력을 올릴 때 쓰는 계좌 별칭(13.8). 비면 장 마감 뒤에 체결만 적고 올리지 않는다. |
| `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY` | 없음 | 올리기 명령(`trading sync`)이 읽는다. 주소는 환경 변수, 키는 매매용 키 저장소나 환경 변수다(13.8). 서비스는 읽지 않고 새 프로세스에 그대로 넘긴다. |

- **모의 매매 서비스는 계좌 폴더에 `account.json`이 있으면 뜨지 않는다**(종료 코드 `2`). 그 파일은 실전 계좌 폴더에만 있다([실전 절차 설계 4.1](EngineLive.md#41-정한-것)). 폴더를 잘못 이으면 모의가 적은 `done`을 보고 실전의 그날을 건너뛸 수 있다.
- 매매 서비스는 시도 기록과 연구 설정을 읽지 않는다. 그것은 목표 서비스의 설정이다(13.7). 데이터 폴더는 서비스가 종목 이름(13.5.1)만 읽고, 주문 명령이 최근가와 종목을 원주가 일봉에서 읽으므로([주문 구성 요소 설계 9절](EngineTrading.md#9-명령)의 9.2, `read_market`) 아래 `ROBOFRAMEWORK_DATA_DIR`로 받아 그대로 넘긴다(E918). `status`는 읽지 않으므로 봇에는 데이터 폴더가 없다.

### 13.2 거래일과 휴장일

거래일은 평일이면서 휴장일 파일에 없는 날이다. 휴장일 파일은 [MarketCalendar](../../../src/roboframework/services/market_days.py#MarketCalendar)가 읽는 JSON이고, 그날 정규장의 개장 시각([open_time](../../../src/roboframework/services/market_days.py#MarketCalendar.open_time))도 준다(E894, R61).

```json
{"_note": "메모", "2027": {"holidays": ["2027-01-01", "2027-02-08", "2027-12-31"], "late_open": {"2027-01-04": "10:00"}}}
```

- 키는 해(네 자리 문자열)다. 값의 `holidays`는 그해의 평일 휴장일(설날·추석, 공휴일, 대체 공휴일, 선거일, 근로자의 날, 연말 휴장일 등), `late_open`은 늦게 여는 날(새해 첫 개장일, 수능일 등)과 그날의 개장 시각(`HH:MM`, 09:00보다 늦고 15:30보다 이름)이다. 늦게 여는 날이 아니면 09:00에 연다. 값이 날짜 목록 하나이면 `holidays`만 있는 것으로 본다. 밑줄로 시작하는 키(`_note`, `_sources`)는 사람이 읽는 메모라 건너뛴다. 한국거래소가 알리는 날을 사람이 옮겨 적는다. 서버에서 받는 길은 아직 없다.
- **저장소의 휴장일 파일** [deploy/market-days-kr.json](../../../deploy/market-days-kr.json)은 2026년 평일 휴장일 17일을 담는다. [한국거래소 휴장일 조회](https://open.krx.co.kr/contents/MKD/01/0110/01100305/MKD01100305.jsp), [2026년 월력요항](https://astro.kasi.re.kr/kor/life/post/almanac?year=2026), [올빼미공시 일정](https://kind.krx.co.kr/external/dst/notice/11637/%5B%ED%95%9C%EA%B5%AD%EA%B1%B0%EB%9E%98%EC%86%8C%5D%202026%EB%85%84%20%EC%98%AC%EB%B9%BC%EB%AF%B8%EA%B3%B5%EC%8B%9C%20%EC%95%88%EB%82%B4.pdf), [선거일·제헌절 안내](https://www.youtube.com/watch?v=igEIf6B-bjs), [연말 시장운영 안내](https://kind.krx.co.kr/external/2026/12/17/000119/20261216003059/99303.htm)를 근거로 아래 방법에 따라 저장된 시세의 거래일과 대조했다. 2027년의 휴장일(01-01, 02-08, 02-09, 03-01, 05-03, 05-05, 05-13, 07-19, 08-16, 09-14, 09-15, 09-16, 10-04, 10-11, 12-27, 12-31), 늦은 개장 2027-01-04 10:00을 담는다. 2027년 휴장일 목록은 잠정 일정으로 [한국천문연구원의 2027년 월력](https://astro.kasi.re.kr/kor/life/post/calendarData?year=2027)으로 정했고, 확실하지 않은 날은 쉬는 쪽(휴장일)으로 넣었다. 새해 첫 개장일의 10시 개장은 위 한국거래소 연말 시장운영 안내에서 확인했다. 공식 발표가 나오면 고치고, 수능일의 늦은 개장은 발표되면 더한다. 매매 컨테이너는 `ROBOFRAMEWORK_MARKET_HOLIDAYS`를 정하지 않으면 이 파일을 붙인다(13.6). 컨테이너 없이 켤 때는 이 파일의 경로를 적는다.
- **그해가 파일에 없으면 그날을 거래일로 보지 않고 주문하지 않는다.** 그날 한 번 `[매매] <날짜> 휴장일을 알 수 없어 오늘은 주문하지 않는다: <까닭>`을 알린다(서비스가 기억하므로 다시 켜면 한 번 더 알린다). 모르면 주문하지 않는다는 원칙(S79)이다. 해마다 12월에 다음 해를 더한다.
- 파일을 읽을 수 없거나 모양이 틀리면(날짜가 아님, 다른 해의 날짜, 주말 날짜는 받는다) 같은 방식으로 그날 주문하지 않고 알린다. 파일은 회차마다 다시 읽는다. 다만 컨테이너에는 파일 하나로 붙으므로(13.6), 편집기나 git이 새 파일로 바꿔치면 컨테이너는 옛 파일을 계속 볼 수 있다. 고친 뒤 `docker exec <매매 컨테이너> cat /market_holidays.json`으로 새 내용인지 보고, 옛것이면 장이 끝난 뒤 이 파일을 붙인 컨테이너(목표, 매매, 실시간 호가)를 `up --detach --force-recreate`로 다시 띄운다. 컨테이너 없이 돌면 다시 띄우지 않아도 된다.
- **지난 해와 지난 날을 지우지 않는다.** 이 파일은 앞날의 주문만이 아니라 지난달을 다시 세는 데에도 쓴다.
  - 묶음의 한 달을 세는 명령([매매 연동 9.12](EngineTrading.md#912-묶음의-한-달))은 계좌를 처음 받아들인 해부터의 휴장일이 모두 있어야 한다.
  - 두 묶음의 순수익 견줌은 목표 파일의 `roll_start`(모델을 굴리기 시작한 날)부터 견주는 달의 끝까지를 굴린다. 이 파일로 센 거래일과 저장된 시세의 거래일이 하루라도 다르면 자료가 없다고 거절한다. 그래서 **`roll_start` 뒤의 지난 휴장일이 하나라도 빠졌으면 견줌은 언제 불러도 거절된다.** 그해가 통째로 없어도 같다.
  - 지난 휴장일은 짐작하지 않고 저장된 거래일과 맞춘다. 아래 명령은 읽기만 하고, 어긋난 날만 적는다. `DATA_DIR`에는 저장 시세 폴더, `START`에는 `roll_start`와 계좌를 받아들인 날 가운데 이른 쪽, `END`에는 시세가 저장된 마지막 날을 준다.

    ```sh
    uv run python - "$DATA_DIR" deploy/market-days-kr.json "$START" "$END" <<'PY'
    import sys
    from datetime import date, timedelta
    from pathlib import Path
    from roboframework.market import Market
    from roboframework.services.market_days import MarketCalendar
    from roboframework.storage import RawDailyBarStore

    data_dir, calendar_path, first, last = sys.argv[1:]
    start, end = date.fromisoformat(first), date.fromisoformat(last)
    calendar = MarketCalendar(Path(calendar_path))
    stored = RawDailyBarStore(data_dir).stored_days(Market.KR, start, end)
    days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
    differing = [day for day in days if calendar.is_trading_day(day) != (day in stored)]
    for day in differing:
        print(day, "시세만 있음(휴장일에서 뺀다)" if day in stored else "시세가 없음(휴장일이거나 덜 받은 날)")
    print("어긋난 날", len(differing))
    PY
    ```

    `어긋난 날 0`이어야 한다. "시세가 없음"은 휴장일일 수도, 아직 받지 못한 날일 수도 있으니 한국거래소의 휴장일을 확인한 뒤에만 `holidays`에 넣는다. 받지 못한 날이면 시세를 채운다. 그해가 파일에 없으면 `has no year`로 멈추므로 그해를 먼저 더한다.
  - I93에서 빠졌던 2026년 휴장일 15일을 더했다. 이전 파일은 `roll_start`가 2026-10-01이면 10월 5일과 9일을 거래일로 세어 견줌을 거절했다.
- 휴장일에는 아무 명령도 부르지 않고 알리지도 않는다. 올리기가 켜졌으면 아침의 회원 로그인 확인만 한 번 한다(13.9).

### 13.3 하루의 차례

모두 한국 시각이다. [TradingLoop](../../../src/roboframework/services/trading.py#TradingLoop)가 길어야 30초마다 시계를 보고 할 때가 된 단계를 한다. 단계마다 상태 파일(13.4)에 적으므로 다시 켜도 마친 단계는 다시 하지 않는다.

실전 보유 조회 파일은 매매 단계의 시각과 별도로 갱신한다(13.15 및 14.9).

| 시각 | 단계 | 하는 일 |
| --- | --- | --- |
| 07:30부터 | 목표(`targets`) | 목표 서비스(13.7)의 결과 파일 `<목표 폴더>/service/<날짜>.json`을 기다린다. `done`이고 그날 목표 파일이 있으면 됨. `failed`이거나 결과 파일이 깨졌거나 목표 파일이 없으면 **그날은 멈추고** 까닭(결과 파일의 `detail`)을 알린다. 다시 하지 않는다. `waiting`(직전 거래일의 종가나 마지막 날의 수정주가가 없어 목표 서비스가 다시 만들려고 기다림, 13.7.2)이면 그날을 끝내지 않고 `[매매] <날짜> <기다리는 것>을 기다리는 중이다. <시각>까지 오면 목표를 다시 만든다: <까닭>`을(기다리는 것은 결과 파일의 `reason`이 `stale_adjusted`면 `마지막 날의 수정주가`, 그 밖에는 `직전 거래일의 종가`) **한 번만** 알리고(상태 파일의 `notices`에 `waiting_close`) 계속 기다린다. 건너뛰기 기준까지 결과 파일이 오지 않거나 `waiting`인 채면 그날 멈추고 알린다. |
| 08:00 | 확인 요청(`confirm`) 또는 아침 목록(`list`) | 승인이 필요한 날(13.5)은 확인 요청, 그 밖의 거래일은 **아침 목록**(13.5.2)이다. 확인 요청: `python -m roboframework.trading run --targets <목표 파일> --dry-run --preview-out <계좌 폴더>/service/previews/<날짜>-<request_id>.json`(미리 보기 파일은 요청마다 따로, `trade-<날짜>`)을 부르고, 종료 코드가 `0`이나 `3`(거부된 주문이 있음)이면 그 미리 보기 파일로 주문 목록과 요약을 만들어(13.5.1) 확인 요청을 만료 **개장 시각**(보통 09:00)으로 보낸다. 종료 코드가 `4`(`AUTO_OFF`, 자동 투자가 꺼짐)이면 확인 요청을 보내지 않고 그날을 끝낸다(13.10). 그 밖의 종료 코드이거나 미리 보기 파일을 읽지 못하면 확인 요청을 보내지 않고 그날 멈추며 알린다. |
| 개장 1분 뒤(보통 09:01) | 주문(`order`) | **승인한 사본으로 주문한다**(E997). 목표를 받을 때 목표 파일을 한 번 읽어 그 내용을 계좌 폴더의 사본(13.4의 `targets.copy`, 권한 600)에 쓰고 그 내용의 SHA-256을 적는다. 미리 보기와 주문은 모두 사본을 `--targets`로 쓴다. 그래서 목표 폴더의 원본이 승인 뒤에 바뀌어도 승인한 내용으로 주문한다. **해시는 세 번 본다**: 미리 보기를 부르기 전, 미리 보기가 끝난 뒤(메시지를 만들기 전), 주문 바로 전이다. 그때마다 사본의 SHA-256을 다시 재어 `targets.sha256`과 견준다. 미리 보기 전에 다르거나 잴 수 없으면 미리 보기를 부르지 않고 `<머리말> <날짜> 주문 미리 보기를 부르지 않고 오늘은 주문하지 않는다: 목표 파일이 목표를 받은 뒤 바뀜`, 미리 보기 뒤에 다르면 `… 주문 미리 보기를 읽지 못해 오늘은 주문하지 않는다: 목표 파일이 목표를 받은 뒤 바뀜`을 알리고 그날 멈춘다. 주문 전에 다르거나 잴 수 없으면 승인과 관계없이 부르지 않고 `<머리말> <날짜> 목표 파일이 목표를 받은 뒤 바뀌어 오늘은 주문하지 않았다.`를 알린다(승인이 필요 없는 날도 같다, E981). **사본이 없는 옛 상태 파일**(`targets.copy`가 없음)인 날은 해시를 재지 않고 미리 보기도 주문도 부르지 않으며 까닭을 알린다(확인 요청 단계: `… 주문 미리 보기를 부르지 않고 오늘은 주문하지 않는다: 목표의 사본이 없는 옛 상태 파일`, 승인이 필요 없는 날의 주문 단계: `<머리말> <날짜> 목표의 사본이 없는 옛 상태 파일이라 오늘은 주문하지 않았다.`, `order`는 `{"status": "skipped", "detail": "no approved copy"}`). 같으면, 승인이 필요한 날은 승인되었을 때만 `python -m roboframework.trading run --targets <사본>`을 부른다. 거절·만료·답 없음이면 부르지 않고 "승인이 없어 주문하지 않았다"고 알린다. 부른 뒤 결과를 알린다(13.5). |
| 모의 주문 완료 30분 뒤 | 장중 체결 확인 | 접수된 당일 모의 주문을 증권사에서 한 번 읽어 체결을 주문 기록에 적는다(13.8). |
| 개장 7시간 뒤(보통 16:00)부터 | 장 마감 뒤(`after_close`) | 그날 체결을 주문 기록에 적고(`trading fills`) 투자 이력을 올린다(`trading sync`). 주문 단계와 상관없이 거래일마다 한다(주문이 없던 날, 멈춘 날, 자동 투자가 꺼진 날도). 13.8 |
| 18:10부터(켤 때만) | 지난달의 묶음 굳히기 | 다음 달 첫 거래일이 지난 뒤의 저녁에 따로 된 스레드에서 한다(13.13) |

- **늦게 여는 날**: 만료, 주문, 아래의 건너뛰기 기준이 모두 휴장일 파일의 개장 시각을 따라 옮겨진다(예: 10:00에 열면 만료 10:00, 주문 10:01, 건너뛰기 10:30). 목표(07:30)와 확인 요청·아침 목록(08:00)은 그대로다. 아침 목록이 봇에서 나갈 수 있는 마지막 시각도 개장 시각이다.
- **늦게 켜진 날**: 각 단계는 앞 단계를 마쳤을 때만 한다. 개장 30분 뒤(`DEADLINE_AFTER_OPEN`, 보통 09:30)가 지나면 그날은 더 하지 않고(마치지 못한 단계가 있으면 "늦게 켜져 하지 않았다"고 한 번 알림) 다음 거래일을 기다린다. 장중에 늦게 낸 주문이 아침에 정한 목표와 멀어지지 않게 하기 위해서다. 확인 요청을 보낼 때 이미 만료(개장 시각)가 지났으면 보내지 않고, 그날은 승인 없음이다.
- **명령 시간 한도**: 확인 요청(목표 서비스의 목표 명령도)은 건너뛰기 기준(개장 30분 뒤)까지, 주문은 10분이다. 넘으면 그 프로세스를 끝내고(`SIGTERM`, 10초 뒤 `SIGKILL`) 실패로 다룬다.
- **멈춤 신호**: 확인 요청의 프로세스는 끝낸다. 주문 프로세스는 끝내지 않고 기다린다. 주문을 내는 중에 끊지 않기 위해서다(Compose의 `stop_grace_period`가 한도다). 다시 켜면 주문 단계를 다시 부르고, 같은 날 같은 회차가 두 번 나가지 않는 것은 주문 명령이 지킨다(주문 구성 요소 설계의 멱등).
- **자동 투자가 꺼진 날**: 목표는 그대로 만들고, 확인 요청이나 주문 명령의 종료 코드 `4`로 그날을 끝내며, 고장으로 알리지 않는다(13.10).
- **모의 원화 미수금이 확인된 날**: 주문 미리 보기에서 미수금을 확인하면 승인을 묻거나 아침 목록을 보내지 않고 그날 주문을 멈춘다. 주문 회차가 시작된 뒤 처음 확인해도 엔진은 새 매수·매도를 내지 않는다. 같은 회차의 금액과 까닭은 결과에 남기고 보낼 함에 경고를 넣는다. 주문 결과는 해당 회차의 파일을 먼저 보고, 그날의 회차가 시작된 때부터 현재까지의 결과만 쓴다. 결과를 쓴 뒤 매매 서비스가 멈췄으면 그 결과로 경고하고 회차를 다시 부르지 않는다. 장 마감 뒤 체결 적기와 이력 올리기는 평소처럼 진행한다.
- 하루의 단계는 시각 순서대로만 한다. 07:30 전에 켜지면 기다리고, 07:30 뒤에 켜지면 목표 결과 파일부터 본다.

### 13.4 상태 파일

[TradingDayState](../../../src/roboframework/services/trading.py#TradingDayState)를 `<계좌 폴더>/service/days/<날짜>.json` 하나에 둔다(주인만 읽고 씀, 임시 파일에 써서 바꿈).

| 필드 | 뜻 |
| --- | --- |
| `day` | 날짜 |
| `account` | 계좌의 이름(`paper`, `live`). **`ROBOFRAMEWORK_ACCOUNT`를 정한 서비스만 적는다.** 정하지 않은 지금의 모의는 이 칸 없이 앞과 바이트까지 같은 파일을 쓴다. 칸이 없는 파일은 모의의 것으로 읽는다(배포하는 날에 그날을 다시 시작하지 않게). 다른 계좌의 파일이면 깨진 파일과 같이 덮어쓰지 않고 그날 멈춘다. 그래서 이름을 적지 않은 모의의 파일도 실전 서비스가 제 것으로 읽지 않는다 |
| `targets` | 목표 단계: `null`, `{"status": "done", "path", "copy", "at", "sha256"}`(`path`는 매매 컨테이너 안의 목표 파일 경로, `copy`는 계좌 폴더에 둔 그 사본 `<계좌 폴더>/service/targets/<날짜>.json`, `sha256`은 사본에 쓴 내용의 SHA-256), `{"status": "failed", "detail", "at"}` |
| `approval_needed` | 그날 승인이 필요했는지(목표를 마칠 때 정함). `null`이거나 참·거짓이 아니어서 읽을 수 없으면 승인이 필요한 날로 본다(목록만 보내고 주문하는 길로 잘못 가지 않게) |
| `confirmation` | `null`이나 `{"request_id", "sent_at", "expires_at"}`. 보내지 못했으면 `{"status": "failed", "detail"}`, 시험 회차에서 모의 원화 미수금을 확인했으면 `{"status": "failed", "detail": "paper_unpaid"}`, 자동 투자 꺼짐이면 `{"status": "auto_off"}`(13.10) |
| `approval` | `null`, `approved`, `rejected`, `expired`(만료 뒤 답이나 답 없음), `skipped`(피드백을 켠 목록 날에 쉬기로 함, 13.11) |
| `order` | `null`, `{"status": "started", "at"}`, `{"status": "done", "exit_code", "at"}`, `{"status": "skipped", "detail"}`(`detail`은 승인 결과, `targets changed`, `targets_remade`(13.5.3), `no approved copy`, `auto_off`, `auto_off_unwritten`, `auto_request_unreadable`). **그날을 끝낸 까닭**이 자동 투자 꺼짐이면 `detail`이 `auto_off`다(`done`이면 `exit_code`가 `4`, 13.10). 주문 회차에서 모의 원화 미수금을 확인했으면 `done`에 `"detail": "paper_unpaid"`를 더한다 |
| `after_close` | 장 마감 뒤 단계(13.8): `null`이나 `{"status": "pending"\|"done"\|"failed", "attempts", "at", "fills", "sync", "detail"}`. `fills`와 `sync`는 마지막 시도의 종료 코드(시간 초과는 `null`, 별칭이 없어 부르지 않았으면 `sync`가 `"off"`), `detail`은 실패의 까닭, `login`은 로그인이 풀려 멈췄을 때만 `true` |
| `notices` | 그날 보낸 알림의 이름(같은 알림을 두 번 보내지 않으려고). 늦게 켜짐(`late`), 새 종가 기다림(`waiting_close`, 13.7.2), 자동 투자 꺼짐을 알림(`auto_off_told`, 13.10), 피드백(13.11)의 해석 없는 원래 안 확인(`feedback_not_read`, `feedback_no_service`)과 너무 늦은 알림(`feedback_too_late`). 목표가 오지 않은 날은 `targets`가 `failed`가 되므로 따로 적지 않는다. |
| `requests` | 피드백을 켰을 때만(13.11): 매매 서비스가 글 뒤에 만든 버튼 메시지들 `[{"request_id", "kind": "revision"\|"confirm_original", "adjust_sha256"(바뀐 안만), "status": "queued"\|"put"\|"discarded", "seq"(그 안을 만든 해석 결과의 차례, 있으면), "reason"(해석 없이 넣은 원래 안 확인의 `not_read`·`no_service`)}]`. **비었으면 파일에 적지 않는다**(끈 판과 바이트까지 같게). 봇은 읽기만 한다(14.6.3) |

- 확인 요청의 `request_id`는 `trade-<날짜>`, 아침 목록은 `list-<날짜>`다. 목표가 바뀌어 다시 물었으면 새 이름이다(13.5.3). 미리 보기 파일은 요청마다 따로 `<계좌 폴더>/service/previews/<날짜>-<request_id>.json`이다.
- 아침 목록의 날(13.5.2)에 `confirmation`은 보냈으면 `{"kind": "order_list", "request_id": "list-<날짜>", "sent_at", "expires_at"}`, 만들지 못했으면 `{"status": "list_failed", "detail"}`, 개장이 지나 보내지 않았으면 `{"status": "skipped", "detail": "too late"}`다. 이 세 상태는 주문 단계로 이어진다. 미리 보기에서 모의 원화 미수금을 확인해 `failed`와 `paper_unpaid`를 적으면 그날을 끝낸다. `approval`은 `null`로 남는다.
- 사본이 없는 옛 상태 파일의 날은 주문하지 않으므로, 이 판으로 바꾸는 배포는 그날 목표를 받기 전(07:30 전)이나 주문을 마친 뒤에 한다.
- 주문 단계는 부르기 전에 `started`를 적는다. 다시 켰을 때 `started`이면 주문 명령의 멱등을 이용해 다시 부른다. 모의 계좌의 해당 회차에서 새 주문 없이 끝난 미수금 결과를 확인했으면(13.3), 경고를 보낼 함에 넣고 `done`과 `paper_unpaid`를 적어 그날을 끝낸다. `results/<날짜>-daily.json`을 먼저 보고 `last_result.json`은 해당 회차의 결과로 확인될 때 쓴다. 피드백을 켰으면 `started`에 정한 안(`plan`, `reason`, `request_id`, 바뀐 안이면 `adjust_sha256`)도 적어, 다시 켜졌을 때 같은 안으로만 부른다(13.11.3).
- 모의의 장중 체결 확인을 맡기기 직전에만 `order.early_fills_at`에 시도 시각을 적고 디스크에 내린다(13.8). 재시작 때 이 칸이 있으면 같은 날 다시 맡기지 않는다. 이 칸은 체결 확인의 성공이나 주문 결과를 뜻하지 않는다. 재시작으로 주문 단계가 이미 마친 회차임을 확인했으면 `order.early_fills_from`에 주문 기록의 원래 완료 시각을 둔다. 원래 완료 시각을 모르면 주문 단계가 끝난 시각을 쓴다.
- `order.detail`에는 피드백을 켰을 때 `feedback_skip`(쉬기, 3.4)과 `feedback_no_answer`(글을 보낸 날 답 없음), `feedback_unclear`(요청과 답의 상태를 확실히 알 수 없음), `adjust changed`(조정 파일이 바뀜)도 온다(13.11). 피드백을 끈 판은 `feedback_switched_off`(켠 판이 그날의 요청을 다루던 날, 13.11.4)를 쓴다. 켜거나 끈 판이 다른 판의 `started`를 만나면 `order_unconfirmed`(주문이 나갔는지 모름, 13.11.4)를 쓰고, 그때 `order.previous`에 만난 `started`를 그대로 둔다.
- **옛 판과 섞일 때**: 옛 판의 `from_json`은 모르는 키(`requests`, `order`의 `plan` 등)를 넘기고, 다시 쓸 때 `requests`를 버린다(그러면 봇이 바뀐 안의 해시를 잃어 그 안의 승인으로는 주문하지 않는 쪽이다). 옛 판은 `approval: skipped`를 모르는 값으로 보아 그 상태 파일을 깨진 것으로 알리고 그날 멈춘다(주문하지 않음). 그래서 피드백을 켠 판에서 옛 판으로 되돌리는 것은 그날 08:00 전이나 주문 단계가 끝난 뒤에 한다(13.11.4).
- 깨진 상태 파일은 덮어쓰지 않고 그날 멈추며 알린다(서비스가 켜져 있는 동안 한 번). 승인한 날을 셀 때는 깨진 파일을 세지 않고 경고만 남긴다.

### 13.5 승인과 알림

- **승인이 필요한 날**: 지난 거래일의 상태 파일 가운데 `approval`이 `approved`인 날이 `ROBOFRAMEWORK_APPROVAL_DAYS`보다 적으면 필요하다(S50). 승인한 날만 세므로 거절하거나 답하지 않은 날은 세지 않는다. 상태 파일을 지우면 처음부터 다시 센다.
- **답 받기**: 텔레그램 봇 서비스가 버튼 응답을 `<텔레그램 폴더>/answers/<request_id>.json`에 쓴다(14.3). 매매 서비스는 주문 단계에서 그 파일을 읽는다. 만료 뒤의 답과 모르는 요청은 봇이 거절로 적는다.
- **알림**: 텔레그램 폴더의 보낼 함(14.3)에 둔다. 봇 서비스가 꺼져 있으면 켜질 때 보낸다. 알리는 것은 아래와 같다. 표의 `[매매]`는 머리말이고 계좌 종류로 바뀐다(모의 `[모의매매]`, 실계좌 `[매매]`, 모름 `[매매: 계좌 종류 모름]`, 13.5.1).

| 때 | 글 |
| --- | --- |
| 목표 실패 | `[매매] <날짜> 목표를 만들지 못해 오늘은 주문하지 않는다: <까닭>` |
| 목표가 오지 않음 | `[매매] <날짜> 목표가 개장 30분 뒤까지 오지 않아 오늘은 주문하지 않는다. 목표 서비스를 본다.` |
| 확인 요청을 못 만듦 | `[매매] <날짜> 주문 미리 보기가 실패해 오늘은 주문하지 않는다: <까닭>` |
| 확인 요청을 못 만듦(미리 보기 파일, 미리 보기 뒤 목표 파일이 바뀜, 요약이 너무 김) | `[매매] <날짜> 주문 미리 보기를 읽지 못해 오늘은 주문하지 않는다: <까닭>` |
| 미리 보기 전에 사본이 바뀌었거나 없음(옛 상태 파일) | `[매매] <날짜> 주문 미리 보기를 부르지 않고 오늘은 주문하지 않는다: <목표 파일이 목표를 받은 뒤 바뀜\|목표의 사본이 없는 옛 상태 파일>` |
| 승인이 필요 없는 날 사본이 없음(옛 상태 파일) | `[매매] <날짜> 목표의 사본이 없는 옛 상태 파일이라 오늘은 주문하지 않았다.` |
| 계좌 종류를 모름(승인이 필요한 날) | `[매매: 계좌 종류 모름] <날짜> 계좌 종류를 알 수 없어 승인 요청을 보내지 않고 오늘은 주문하지 않는다.` |
| 주문 전 목표 파일이 바뀜 | `[매매] <날짜> 목표 파일이 목표를 받은 뒤 바뀌어 오늘은 주문하지 않았다.` |
| 확인 요청(만료는 그날의 개장 시각) | 주문 목록(보통 글, 길면 여럿)에 이어 요약과 승인·거절 버튼. 13.5.1 |
| 아침 목록(승인이 필요 없는 거래일, 08:00) | 주문 목록에 이어 버튼 없는 요약. 13.5.2 |
| 아침 목록을 보내지 못한 채 주문함 | 주문 결과 알림의 첫 줄이 `[매매] <날짜> 아침 목록을 보내지 못한 채 주문했어요.`(낸 주문이 없으면 `[매매] <날짜> 아침 목록을 보내지 못했어요.`)이고(목록을 만들지 못했으면 다음 줄에 `까닭: <까닭>`, 늦음은 `개장이 지나 만들지 않음`이나 `개장이 지나 보내지 않음`), 그 뒤에 `주문 결과: …`부터 그대로 붙는다. 13.5.2 |
| 승인 없음 | `[매매] <날짜> 승인이 없어(<거절\|만료>) 오늘은 주문하지 않았다.` |
| 모의 원화 미수금 | `[모의매매] <날짜> 원화 미수금 <금액>원이 확인돼 오늘은 매수·매도 주문을 내지 않았다. 증권사 앱에서 D+2 예수금을 확인한다.` |
| 주문 뒤 | `[매매] <날짜> 주문 결과: <status> (종료 코드 <n>)`와 `last_result.json`([주문 구성 요소 설계 9.6절](EngineTrading.md#96-회차-결과-파일))의 낸 주문(체결 상태), 위험 관리가 거부한 주문과 까닭, 맞춰 보기 문제, 메시지. 나눠 판 매도는 조각의 이름(`parent_order_id`)으로 묶어 종목마다 `주문 005930 sell 1300 (주문 13개로 나눔): filled 12, partially_filled 1` 한 줄이고, 그 아래에 `- 낸 기록이 없는 주문 <n>개, <a>주`(도중에 멈춰 내지 않았거나 답을 모름)와 `- 오늘 못 판 <b>주: <까닭>. 다음 거래일에 다시 셈해 이어 판다.`를 적는다. 한 조각도 들지 못한 큰 매도와 나눌 수 없는 매도(13.5.1)는 `오늘 못 판 <종목> sell <수>: …` 한 줄이다. 손실 한도로 막힌 매수가 있으면 주문 줄들 앞에 `하루 손실 한도에 닿아 오늘은 새로 사지 않았다. 매도는 막지 않는다. 오늘의 평가액을 적었으므로 더 잃지 않으면 다음 거래일에 풀린다.`(누적은 13.5.1의 경고와 같은 말)를 한 번 적는다. 긴급 정지나 스위치로 멈춘 날에는 `긴급 정지를 풀면`이나 `자동 투자를 다시 켜면`을 앞에 붙인다. 그 파일이 이번 회차의 것이 아니면(종료 코드 `2`, 멈춤 등으로 쓰지 않음) 표준 오류의 마지막 줄을 붙인다. |
| 휴장일 파일 문제, 상태 파일이 깨짐, 늦게 켜짐 | `[매매] <날짜> …` 한 줄 |
| 체결 적기나 올리기가 끝내 실패함(하루 한 번) | 13.8 |

실전의 미리 보기가 앞 회차 중단(`interrupted`)이나 주문 기록 오류(`journal_error`)로 실패하면 엔진의 표준 출력에 있는 [설명](EngineTrading.md#96-회차-결과-파일) `explain: ` 한 줄을 먼저 쓴다. 해당 상태에 정해진 문장과 회차 이름(`YYYY-MM-DD-daily`) 또는 줄 번호의 형식에 맞을 때만 쓰고, 계좌와 키 꼴을 가리고 길이를 제한한다. 회차가 많아 글이 길어지면 첫 이름과 나머지 개수만 쓰고 다음에 할 일은 그대로 남긴다. 설명이 없거나 정해진 모양과 다르면 기존 방식으로 알린다. 잠금 안내는 지금처럼 잠금 파일을 보고 붙인다.

#### 13.5.1 승인 요청 메시지

사용자가 그날 매매에 문제가 있는지 판단할 수 있게 주문 하나하나와 요약을 보낸다(E960, E963). [order_preview](../../../src/roboframework/services/order_preview.py)가 만든다. 경고는 아래의 정해진 규칙으로만 만들고 LLM은 쓰지 않는다. 의견 기록과 주문 줄이기 명령은 없다(E961).

**미리 보기 파일**은 주문 명령이 `--preview-out`으로 쓰는 `roboframework.order-preview` v1 JSON이다([주문 구성 요소 설계 9.8절](EngineTrading.md#98-주문-미리-보기-파일)). 금액·비중·수량은 문자열이고 비중은 0~1의 몫이다. 계좌번호는 없다.

| 필드 | 뜻 |
| --- | --- |
| `format`, `format_version` | `roboframework.order-preview`, `1` |
| `day`, `price_day`, `attempt` | 주문일, 기준가의 날짜, 목표 파일의 모델 시도 번호 |
| `equity`, `cash_before`, `cash_after`, `target_cash` | 평가금액, 주문 전 현금, 주문 뒤 현금(기준가로 어림, 수수료·세금 포함, 위험 관리를 통과한 주문만 셈), 목표 파일의 현금 비중 |
| `orders[]` | `symbol`, `side`(`buy`·`sell`), `quantity`, `price`, `amount`, `held_before`, `target_weight`, `approved`(위험 관리 통과), `reasons`(막은 까닭). 나눠 판 매도에만 `pieces`(합친 주문의 수), 나눌 수 없는 매도에만 `unsplittable`(`true`) |
| `unfilled[]` | 목표 비중은 있는데 주문이 없는 종목: `symbol`, `target_weight`, `price`, `allotted`(배정 금액), `reason`(`below_skip_threshold`, `below_one_share`, `budget_short`) |
| `issues[]` | 주문 명령이 알린 문제(글이거나 `kind`·`symbol`·`detail`) |

주문 명령은 위험 판단까지 가지 못하면 파일을 쓰지 않고, 판단 뒤에 멈추면 파일이 있어도 종료 코드 `1`이다. 그래서 종료 코드가 `0`·`3`이 아니면 파일이 있어도 쓰지 않는다(미리 보기 실패). 서비스는 부르기 전에 그날의 미리 보기 파일을 지운다. 지난 회차의 파일로 메시지를 만들지 않기 위해서다. 파일이 없거나, JSON이 아니거나, 형식·판이 다르거나, `day`가 그날이 아니거나, 필드가 틀리면 메시지를 만들지 않고 확인 요청도 보내지 않으며 `[매매] <날짜> 주문 미리 보기를 읽지 못해 오늘은 주문하지 않는다: <까닭>`을 알리고 그날 멈춘다. 내용을 모르는 채 승인받지 않게 하기 위해서다.

**종목 이름**은 데이터 폴더의 마스터 파일(`kospi_code.mst`, `kosdaq_code.mst`, [Data.md](Data.md)의 마스터 파일 저장)에서 그날까지 받은 마지막 것을 읽는다. 줄의 앞 9자가 단축 코드, 21번째 글자부터 끝의 고정 길이 꼬리(코스피 227자, 코스닥 221자) 앞까지가 이름이다([커넥터 설계 6.11.3](Connectors.md)의 배치와 같다). 열거나 풀지 못하는 마스터는 건너뛰고 읽힌 마스터의 이름은 사용한다. 이름을 확인할 수 없는 종목은 코드로 적고 승인 요청은 계속한다.

**나눠 파는 매도**([주문 구성 요소 설계 6.4](EngineTrading.md#64-한도를-넘는-매도-나누기))는 글에서 늘 한 종목이다. 미리 보기에는 통과한 몫과 하루 한도에 걸린 나머지가 두 항목(둘 다 `pieces`가 있음)으로 오는데, 읽을 때 `PreviewOrder` 하나로 합친다. 수량과 금액은 오늘 파는 몫이고 나머지는 `rest*`에 둔다.

- 매도의 수, 위험 관리의 건수, 모두 파는 종목에 하나로 세고, 통과한 것으로 센다(오늘 나가는 주문이 있으므로).
- 주문 목록의 줄 끝에 `[주문 13개로 나눔]`과, 남는 것이 있으면 `[남는 1700주 122,400,000원은 오늘 못 팖: 하루 금액 한도]`를 붙인다. 보유의 바뀜은 오늘 파는 몫만 셈한다.
- 요약의 맨 뒤에 `오늘 다 팔지 못하는 종목: <n>종목`과 종목마다 `오늘 <a>주, 남는 <b>주(<까닭>)`를 다섯까지 적는다.
- 까닭은 [LIMIT_NAMES](../../../src/roboframework/services/order_preview.py#LIMIT_NAMES)의 쉬운 이름이다([limit_text](../../../src/roboframework/services/order_preview.py#limit_text)). 나머지는 한 주문으로 묶여 주문 하나의 한도(`order_value`)에도 걸리지만, 다른 까닭이 있으면 그것은 적지 않는다.
- 경고에 이어 판다는 것과 한도를 고치지 않아도 된다는 것을 적는다. 하루 한도에만 걸린 때([goes_on](../../../src/roboframework/services/order_preview.py#goes_on))만이다.
- **한 조각도 들지 못한 큰 매도**([is_put_off](../../../src/roboframework/services/order_preview.py#is_put_off)): 앞의 종목들이 하루 한도를 다 쓰면 나누기 앞의 주문 그대로 오고 까닭에 `order_value`와 하루 한도가 함께 있다. 처음 한도에서 16종목을 1,500만 원씩 모두 팔면 세 종목이 그렇다. 위험 관리의 건수에는 막힌 것으로 세지만, 막힌 주문의 목록에 넣지 않고 `오늘 다 팔지 못하는 종목`에 `오늘 0주`로 적는다. 주문 목록에는 `[오늘 못 팖: 하루 금액 한도. 다음 거래일에 이어 판다]`를 붙인다. 까닭에 `order_value`를 적으면 한도를 풀거나 직접 팔아야 하는 것으로 읽히기 때문이다.
  - 1주짜리 매도는 나눌 수 없으므로 여기 들지 않는다.
- **나눌 수 없는 매도**: 1주 값이 한도를 넘으면 다음 거래일에도 팔리지 않는다. 미리 보기의 `orders[]`와 결과의 `decisions[]`에 `unsplittable: true`가 붙어 온다([6.4](EngineTrading.md#64-한도를-넘는-매도-나누기)). 하루 한도에 함께 걸렸어도 이어 판다고 하지 않는다. 막힌 주문으로 세고, 목록과 요약과 결과 알림에 [UNSPLITTABLE_TEXT](../../../src/roboframework/services/order_preview.py#UNSPLITTABLE_TEXT)(`1주 값이 한도를 넘어 내일도 팔리지 않는다. 증권사 앱에서 직접 판다`)를 적는다. 긴급 정지 같은 다른 까닭이 있으면 그 앞에 함께 적는다. 표시가 없는 옛 파일은 까닭만으로 가르던 앞의 글 그대로다.
- 조각이 모두 다른 까닭(긴급 정지 등)으로 막혔으면 막힌 매도 하나다. 나눈 매도가 없는 날의 글은 이 규칙이 없을 때와 같다.

**첫째 메시지: 주문 목록**(보통 글). 모든 주문을 매도, 매수 차례로, 각각 금액이 큰 것부터 적는다.

```text
[매매] 2026-12-24 주문 목록 (매도 2, 매수 3)
매도
- SK하이닉스(000660) 매도 3주 525,000원
매수
- 삼성전자(005930) 매수 10주 718,000원
- 095570 매수 1주 4,560원 [위험 관리가 막음: max_order_value]
```

텔레그램의 한 메시지 한도(4,096자) 때문에 3,500자를 넘으면 줄 단위로 나눠 여러 메시지로 보내고 머리줄에 `(1/2)`처럼 차례를 붙인다. 주문이 없으면 `주문 없음` 한 줄이다.

**둘째 메시지: 요약과 버튼**(확인 요청, E980·E981). 차례대로 아래를 적는다. 판단에 꼭 필요한 줄(경고, 기준가, 목표 방법)을 막힌 주문 목록보다 앞에 두어 길어도 남게 한다.

1. `<머리말> <날짜> 오늘 주문을 승인할까요? (승인 <n>/<N>번째 날)`
2. `답할 수 있는 마지막 시각: <HH:MM>`(만료, 한국 시각)
3. `앞서 보낸 주문 목록 메시지: <k>개`(첫째 메시지의 수. 다 읽었는지 사용자가 셀 수 있게)
   - 이어서 전날과 달라진 점(전날 회차의 기록이 있을 때만, E997). 아래 **전날 회차**를 본다.
     - `전날(<날짜>) 대비 평가금액: <+/-원> (<+/-%>)`. 입출금이 있었으면 그 합을 빼고 계산하고 `(입출금 <+/-원>은 빼고 계산)`을 붙인다.
     - `새로 사는 종목: <n>종목 (<이름 다섯까지> 외 m)`: 위험 관리를 통과한 매수 가운데 `held_before`가 0인 것
     - `모두 파는 종목: <n>종목 (…)`: 위험 관리를 통과한 매도 가운데 수량이 `held_before`와 같은 것
     - 없으면 `0종목`이라 적는다. 기록이 없으면(첫 회차) 이 줄들을 넣지 않는다.
4. 매수·매도 종목 수와 금액. 주문 뒤 현금처럼 위험 관리를 통과한 주문만 센다(막힌 주문이 있으면 그렇다고 적는다).
5. 주문 뒤 현금(어림)과 평가금액에 대한 몫. 그 아래에 아래 줄들을 나눠 적는다. **줄들을 더하면 주문 뒤 현금과 원 단위까지 같다**(E1043). 각 줄을 원 단위로 반올림한 뒤 그 밖을 나머지로 셈하기 때문이다.
   - `모델이 정한 현금 <x%>`: `equity × target_cash`
   - `못 사서 남은 돈`: `unfilled`의 배정 금액 합
   - `목표보다 많지만 차이가 작아 그대로 둔 보유: -<원>`(적으면 `목표보다 적지만 차이가 작아 그대로 둔 보유: <원>`): 주문 없이 그대로 두는 보유분이 그 목표 금액보다 많은 만큼 현금이 줄어든다. 그대로 두는 보유의 금액은 `equity − cash_before − Σ(주문이 있는 종목의 held_before × price)`, 그 목표 금액은 `equity × (1 − target_cash − Σ 주문의 target_weight − Σ unfilled의 target_weight)`다(목표 비중은 주문, 못 사는 종목, 그대로 두는 보유, 현금으로 나뉘기 때문이다). 그대로 두는 보유가 없거나(첫날) 차이가 0원이면 넣지 않는다.
   - `그 밖(막힌 주문, 주 단위 나머지, 수수료·세금 등)`: 나머지. 위험 관리가 막은 주문의 돈, 주 단위로 사서 남은 돈, 수수료·세금, 평가금액과 배분 기준 금액의 작은 차이가 든다.
   - 막힌 매도(나눠 파는 매도의 남는 몫도)가 있고 `그 밖`이 음수면 `위험 관리가 막아 팔지 못하는 만큼 덜 들어오는 돈: -<원>`을 그 위에 따로 적고, 그 밖은 `그 밖(막힌 매수, 주 단위 나머지, 수수료·세금 등)`이 된다. 음수의 까닭을 알 수 있게 하기 위해서다. 줄들의 합은 그대로다.
6. 못 사는 종목 수와 목표 비중의 합, 이름 다섯까지(비중이 큰 차례, 나머지는 `외 n`), 까닭마다의 수(`below_skip_threshold` 비중이 작아 건너뜀, `below_one_share` 1주 값이 배정 금액보다 큼, `budget_short` 돈이 모자람. 모르는 까닭은 그대로)
7. 큰 주문 다섯(금액 차례). 줄마다 평가금액에 대한 비중(%)을 적고, 이미 든 종목(`held_before` > 0)이면 `(5주 → 7주)`처럼 주문 전후 수량을 적는다. 주문 목록의 줄에도 같은 전후 수량을 붙인다.
8. 경고(아래 규칙에 걸린 것만). `issues`는 다섯까지 적고 나머지는 `외 n건`이다.
9. `기준가 <price_day> 종가, 모델 시도 <attempt>`(목표 파일에 시도 번호가 없으면 `알 수 없음`. 1층이 "없음"인 날은 `예측 모델 없음`, 13.7.4)
10. 목표를 정한 방법 한 줄. 목표 파일(그날 `targets.copy`, 승인받을 사본)에 선택 키 `allocation`이 있으면 `목표: 강화학습 운용 시도 <trial>번으로 정했다(<포트폴리오> <비중>, …, 현금 <비중>).`, 없으면 `목표: 1층 예측과 고정 규칙으로 정했다.`이다. 학습하지 않는 규칙(`rule`이 `grpo`가 아님)이면 `목표: 학습하지 않고 포트폴리오마다 같은 몫을 주는 규칙으로 정했다. 운용 시도 <trial>번(…).`처럼 규칙의 쉬운 이름([RULE_NAMES](../../../src/roboframework/services/order_preview.py#RULE_NAMES))으로 적고, 모르는 이름이면 `규칙`이라고만 적는다. 가리키는 파일의 정책이면 다시 배운 정책인지와 그 달을 적는다(13.7.5). 굳힌 1층 시도가 운용 정책이 배운 시도와 다르면 `주의:` 줄을 더한다(13.7.3). 1층이 "없음"이거나 모든 날로 다시 배운 날의 글은 13.7.4에 있다. 목표 파일을 읽을 수 없으면 메시지 실패로 다룬다.
11. 위험 관리 결과: 통과 수와 막힌 수, 막힌 주문은 다섯까지 까닭과 함께 적고 나머지는 `외 n건`

| 경고 규칙 | 글 |
| --- | --- |
| 하루 손실 한도(`daily_loss`)로 막힌 매수가 있음 | `하루 손실 한도에 닿아 오늘은 새로 사지 않는다. 매도는 막지 않는다.` 뒤에, 승인 요청이면 `나갈 주문이 없어도 승인해야 오늘의 평가액이 남아, 더 잃지 않으면 다음 거래일에 풀린다. 승인하지 않으면 다음 거래일에도 같은 기준으로 막힌다.`, 아침 목록과 바뀐 안이면 `오늘의 주문 회차가 돌면 오늘의 평가액이 남아, 더 잃지 않으면 다음 거래일에 풀린다.` |
| 누적 손실 한도(`total_loss`)로 막힌 매수가 있음 | `누적 손실 한도에 닿아 오늘은 새로 사지 않는다. 매도는 막지 않는다. 평가금액이 한도 위로 되돌아오기 전에는 다음 거래일에도 막힌다.` |
| 나눌 수 없는 매도가 있음 | `기다려도 팔리지 않아 직접 팔아야 하는 종목: <n>종목 (<이름 다섯까지> 외 m). 판 뒤에는 계좌를 다시 받아들여야 다음 주문이 나간다(Deploy.md 13.7.4).` |
| 계좌 금액의 한도(`account_value`)로 막힌 매수가 있음 | `계좌 금액이 정한 한도를 넘어 오늘은 새로 사지 않는다. 매도는 막지 않는다. 금액이 한도 아래로 내려오기 전에는 다음 거래일에도 막힌다.` 주문마다의 까닭은 `계좌 금액의 한도를 넘음`이다. |
| 막힌 주문이 있음 | `위험 관리가 막은 주문 <n>건은 승인해도 나가지 않는다.` |
| 나눠 파는 매도에 남는 몫이 있음 | `오늘 다 팔지 못하는 종목이 <n>개 있다.` 하루 한도에만 걸렸으면 `다음 거래일에 그날의 보유와 목표로 다시 셈해 이어 판다. 한도를 고치지 않아도 된다.`를 더한다. |
| 주문 뒤 현금이 0보다 적음 | `주문 뒤 현금이 모자랄 수 있다(<금액>).` |
| 못 사서 남은 돈이 평가금액의 5% 이상 | `못 사서 남은 돈이 평가금액의 <x>%다.` |
| 기준가 날짜가 주문일보다 5일 넘게 앞섬 | `기준가가 <n>일 전 것이다.` |
| `issues`가 있음 | `주문 명령이 알린 문제: …`(하나씩) |

모의와 실전의 승인 요약에는 [미리 보기](EngineTrading.md#98-주문-미리-보기-파일)의 선택 칸 `cash_check.text`에서 `현금이 기록보다 <금액>원 많음` 또는 `적음` 한 줄을 적는다. 차이가 없어 빈 값인 경우, `cash_check.problem`에 문제가 적힌 경우, 칸이 없는 옛 파일이나 정해진 한 줄 모양이 아닌 값은 무시한다. 실제 잔고와 기록 현금의 값, 차이의 까닭은 붙이지 않는다. 이 줄 때문에만 요약이 길이 한도를 넘으면 원래 요약으로 승인을 묻고, 승인 요청을 보낼 함에 둔 뒤 현금 차이를 별도 글로 알린다. 현금 글만 보내는 데 실패해도 승인 요청은 유지한다.

**손실 한도에 닿은 날**(I95). 하루 손실의 기준은 앞 거래일의 회차가 적은 평가액이다([주문 구성 요소 설계 5.1](EngineTrading.md#51-기준-평가액과-하루-시작-평가액)).

- 막힌 매수의 까닭은 목록, 요약, 결과 알림에서 코드 이름 대신 [LOSS_NAMES](../../../src/roboframework/services/order_preview.py#LOSS_NAMES)의 `하루 손실 한도에 닿음`, `누적 손실 한도에 닿음`으로 적는다. 다른 까닭은 이름 그대로다. `LIMIT_NAMES`에는 넣지 않는다. 그것은 못 판 나머지를 이어 판다는 판단에 쓰이기 때문이다.
- 설명은 종목마다 되풀이하지 않고 경고에 한 번 적는다([loss_notes](../../../src/roboframework/services/order_preview.py#loss_notes)). 이 한도에 걸린 주문이 없는 날의 글은 앞과 같다.
- **나갈 주문이 하나도 없는 날에도 승인을 묻는다.** 매매 서비스는 주문의 수를 보지 않고 확인 요청을 보내고, 승인하면 주문 회차를 돌린다. 그 회차가 오늘의 평가액을 적으므로, 팔 것이 없어도 승인하면 다음 거래일의 기준이 새로 잡힌다.
- 거절, 만료, 꺼진 자동 투자, 긴급 정지로 미리 보기가 실패한 날은 회차가 돌지 않아 평가액이 남지 않는다. 다음 거래일에도 앞의 기준으로 견주므로 막힌 채일 수 있다. 막힌 날을 풀려고 한도를 고칠 필요는 없고, 다음에 묻는 날에 승인하면 된다.

**전날 회차.** 계좌 폴더의 주문 기록(`journal.jsonl`)에서 그날보다 앞선 마지막 `run_started` 줄과 같은 회차의 `account_state` 줄의 `state.equity`(그 회차의 평가금액)를 읽는다. 시험 회차(`--dry-run`)는 주문 기록에 쓰지 않으므로 세지 않는다. 그 `run_started`의 `at`보다 뒤의 `transfer` 줄의 `amount` 합이 입출금이다(입금 +, 출금 −). 달라진 금액은 `오늘 미리 보기의 equity − 전날 equity − 입출금`이고 %는 전날 평가금액에 대한 것이다. 기록을 읽을 수 없거나 깨졌으면(시각이 깨짐, 시간대가 없는 시각, NaN 같은 숫자가 아닌 값, 0 이하의 평가금액) 이 줄들만 빼고 승인 요청은 막지 않는다(계좌 종류를 모르면 위의 머리말 규칙이 막는다).

**요약은 자르지 않는다.** 줄였는데도 3,500자를 넘으면 승인 요청을 보내지 않고 `<머리말> <날짜> 주문 미리 보기를 읽지 못해 오늘은 주문하지 않는다: 요약이 길이 한도(3500자)를 넘음`을 알린 뒤 그날 멈춘다. 잘린 요약으로 승인받지 않게 하기 위해서다.

**머리말**(E980). 매매 서비스가 보내는 모든 글(13.5의 표)의 머리말은 계좌 종류로 정한다. 계좌 폴더의 주문 기록(`journal.jsonl`, [주문 구성 요소 설계 8절](EngineTrading.md#8-계좌-폴더))에서 마지막 `adopted` 줄의 `snapshot.mode`를 읽어, `paper`이면 `[모의매매]`, `live`이면 `[매매]`, 기록이 없거나 읽을 수 없거나 모르는 값이면 `[매매: 계좌 종류 모름]`이다. 글을 보낼 때마다 다시 읽는다. **계좌 종류를 모르면 승인 요청을 보내지 않는다.** 그날은 `[매매: 계좌 종류 모름] <날짜> 계좌 종류를 알 수 없어 승인 요청을 보내지 않고 오늘은 주문하지 않는다.`를 알리고 멈춘다(확인 요청 실패와 같다).

**`allocation`의 키**는 [실험 설계 5.6.1절](Experiments.md#561-3층-운용-정책으로-정하기)의 것을 읽는다: 운용 시도 번호 `trial`, 다음 거래일의 목표에 쓴 포트폴리오마다 맡긴 비중 `weights`(포트폴리오 이름 → 비중 글), 현금 비중 `cash`. 모르는 모양은 읽은 데까지만 적고 메시지를 막지 않는다.

- 미리 보기 파일, 목표 파일, 금액 계산 가운데 하나라도 실패하면 위의 실패와 같이 확인 요청을 보내지 않는다.

#### 13.5.2 아침 목록

승인이 필요 없는 거래일에도 그날 무엇을 주문할지 사용자가 아침에 볼 수 있게 한다(S65, 피드백 설계의 F0). 글로 주문을 바꾸는 기능은 아직 없으므로 버튼도 받는 글도 없다.

- **때와 차례**: 08:00에 확인 요청과 같은 시험 회차(`--preview-out <계좌 폴더>/service/previews/<날짜>-list-<날짜>.json`)를 부르고 같은 첫째 메시지(주문 목록)와 아래의 요약을 만든다. 보낼 함에 새 종류 `order_list` 하나로 둔다(14.3, 만료는 개장 시각). 답을 기다리지 않고 **개장 1분 뒤에 그대로 주문한다**(지금의 승인이 필요 없는 날과 같다).
- **목록의 시험 회차는 짧게 끊는다**: 목록 날의 시험 회차는 5분과 개장까지 남은 시간 가운데 짧은 것을 시간 한도로 준다(`LIST_DRY_RUN_TIMEOUT`). 그래서 시험 회차가 멈춰도 매매 고리를 개장 뒤까지 붙잡지 않는다. 한도를 넘으면 목록을 보내지 않고 `list_failed`(까닭 `시험 회차가 시간 한도 안에 끝나지 않음`)로 적는다. 승인하는 날의 시험 회차는 지금처럼 개장 30분 뒤까지다.
- **목록 단계를 한 tick에서는 주문하지 않는다**: 목록 단계(보냄, 만들지 못함, 늦음)를 마친 tick은 거기서 끝내고, 주문은 다음 tick(30초 뒤)부터 한다. 다음 tick은 처음부터 다시 본다: 텔레그램의 `/auto off`를 스위치에 옮기고(13.10), 개장 30분 뒤가 지났으면 늦었다고 그날을 끝내고, 주문 시각이 되었을 때만 주문한다. 그래서 시험 회차가 도는 동안 보낸 `/auto off`도 주문 회차보다 먼저 스위치에 닿는다. 다만 **시험 회차를 부르지 않은 tick**(개장이 지나 `too late`만 적음, 계좌 종류를 모르거나 사본에 문제가 있어 `list_failed`만 적음)은 시간이 흐르지 않았으므로 같은 tick에서 주문 단계로 간다. 그래서 개장 29분 30초 뒤에 켜져도 다음 tick(개장 30분 뒤)의 늦음에 걸려 빠지지 않는다. 승인하는 날의 차례는 그대로다.
- **자동 투자가 꺼진 날**: 시험 회차가 `4`이면 목록을 보내지 않고 승인하는 날과 같이 그날을 끝낸다(13.10). 목록 날의 꺼짐 알림에는 둘째 줄 `오늘은 다시 켜도 주문하지 않아요.`를 더한다(그날을 끝냈으므로 다시 켜도 진짜 회차를 부르지 않는다). 시험 회차가 `4`인 날의 알림(끈 첫날과 7일마다), 주문 회차가 `4`로 끝나 낸 주문이 없는 날의 알림, 일부만 주문하고 꺼진 날의 알림(`자동 투자가 꺼져 남은 주문을 내지 않았다.` 다음 줄) 모두다. 승인하는 날의 알림은 그대로다.
- **목록을 만들지 못해도 주문한다**: 시험 회차가 실패하거나, 미리 보기 파일을 읽지 못하거나, 계좌 종류를 모르거나, 요약이 길이 한도를 넘거나, 사본이 바뀌었으면 목록을 보내지 않고 `confirmation`에 `list_failed`와 까닭을 적은 뒤 그날을 멈추지 않는다. 사본이 바뀐 것은 주문 단계의 해시 검사가 그대로 막는다(13.3). 개장 시각이 지나 목록 단계에 왔으면 만들지 않고(`too late`), 시험 회차가 개장을 넘겨 끝났으면 보내지 않는다(`too late to send`).
- **목록을 보내지 못한 날**: 봇은 목록을 다 보내면 텔레그램 폴더에 `feedback/sent/list-<날짜>.json`을 쓴다(14.3). 주문 단계에서 그 파일이 없으면(봇이 꺼졌거나 텔레그램이 끊겨 개장까지 보내지 못함, 만들지 못함) **그대로 주문하고** 결과 알림의 첫 줄을 `[매매] <날짜> 아침 목록을 보내지 못한 채 주문했어요.`로 한다(13.5의 표). 주문 회차의 결과에 낸 주문이 없으면(살 것이 없었음, 회차가 결과 없이 끝남) 첫 줄은 `[매매] <날짜> 아침 목록을 보내지 못했어요.`다. 까닭이 있으면 둘째 줄 `까닭: …`에 적고, 늦음은 우리 말로 바꾼다(`too late` → `개장이 지나 만들지 않음`, `too late to send` → `개장이 지나 보내지 않음`). 자동 매매가 텔레그램의 상태에 묶이지 않게 하기 위해서다.
- **같은 날 다시 켜도 두 번 보내지 않는다**: 보낸 뒤 `confirmation`을 적으므로 다시 켜면 목록 단계를 건너뛴다(확인 요청과 같다).
- **승인하는 날은 그대로다**: 메시지, 버튼, 답이 없으면 주문하지 않는 것이 바뀌지 않는다. 바뀐 것은 미리 보기 파일의 이름(요청마다 따로)뿐이다.

**요약**([list_summary_message](../../../src/roboframework/services/order_preview.py#list_summary_message))은 확인 요청의 요약(13.5.1)과 같은 몸통(5~11번)에 머리와 끝만 다르다.

1. `<머리말> <날짜> 오늘은 이렇게 주문해요. 답이 없으면 개장 1분 뒤에 이대로 주문해요.`
2. `주문 시각: <HH:MM>`(개장 1분 뒤, 한국 시각)
3. `앞서 보낸 주문 목록 메시지: <k>개`와 전날 회차의 줄(13.5.1의 3번과 같다)
4. 13.5.1의 4~11번
5. 끝의 두 줄: `아직 글로는 바꿀 수 없어요.`와 `지금 막으려면 /halt(/resume까지 이어져요). 자동 투자를 멈추려면 /auto off(주문 전에 닿으면 오늘 주문도 멈추고, 다시 켤 때까지 이어져요).`

- 피드백(글로 바꾸기)이 없는 판이라 "글로 적어 주세요"와 "계좌번호, 이메일, 금액은 적지 마세요" 줄은 넣지 않는다. 피드백 단계(F1~)에서 두 날 모두에 더한다.
- `/`로 시작하지 않는 글에 봇이 같은 안내로 답하는 것은 텔레그램 연결이 그런 글을 넘겨 주어야 한다. 지금 연결([Connectors 8.3](Connectors.md#83-받기))은 `/`로 시작하지 않는 글을 버리므로 아직 하지 않는다.

#### 13.5.3 목표가 바뀐 날 다시 묻기

그날의 상태 파일(13.4)과 목표를 치우고 다시 만들면(13.7.4의 "그날 되돌리기") 매매 서비스는 새 목표를 받지만, 텔레그램 폴더에는 앞의 답이 그대로 남아 있다. 앞의 승인으로 새 목표를 주문하지 않도록, 사람에게 보인 목표를 상태 파일 밖에 따로 적는다. **사람이 본 주문만 나간다.**

- **기록**: 승인 요청이나 아침 목록을 보낼 함에 두기 **바로 전에** 그 이름과 목표 사본의 SHA-256을 `<계좌 폴더>/service/asked/<날짜>.json`(600)에 차례대로 적는다: `{"day", "requests": [{"request_id", "targets_sha256"}]}`([AskedTargets](../../../src/roboframework/services/asked_targets.py#AskedTargets), [Asked](../../../src/roboframework/services/asked_targets.py#Asked)). 목표가 바뀌지 않은 날은 이 파일이 하나 생길 뿐 상태 파일, 보내는 글, 부르는 명령은 앞 판과 같다.
- **다시 묻기**: 마지막으로 보인 해시가 지금 사본의 해시와 다르면 새 이름으로 묻는다. 승인하는 날은 `trade-<날짜>-c<n>`(원래 안 확인의 꼴)이고, 그 앞에 [REMADE_ASK_TEXT](../../../src/roboframework/services/trading.py#REMADE_ASK_TEXT)의 글을 보낸다. 앞 요청의 단추에 한 답은 이름이 달라 읽지 않는다. 새 요청의 답만 쓰고, 답이 없으면 주문하지 않는다. 해시가 같으면(적은 뒤 죽었거나 상태 파일만 치움) 사람이 본 주문이므로 앞의 이름과 답을 그대로 쓴다.
- **목록 날(S65)**: 새 이름 `relist-<날짜>-<n>`으로 목록을 다시 보내고 그 앞에 [REMADE_LIST_TEXT](../../../src/roboframework/services/trading.py#REMADE_LIST_TEXT)의 글을 보낸다. 답이 없으면 적힌 대로 주문하는 것은 같지만, **새 목록을 봇이 보냈다는 표시(14.3)가 없으면 주문하지 않는다.** 표시를 볼 이름은 상태 파일의 이름이고, 없으면(적은 뒤 보내기 전에 죽음, 보낼 함에 두지 못함, 다시 띄운 뒤 시험 회차가 실패함) 기록의 마지막 이름이다. 바뀌지 않은 날의 "보내지 못해도 주문한다"(13.5.2)와 다르다.
- **다시 보일 수 없으면**(개장이 지남, 미리 보기 실패, 목록을 보냈는지 모름) 그날은 주문하지 않고 `<머리말> <날짜> 목표가 바뀌어 앞의 승인과 목록은 쓰지 않는다. 새 목표로는 오늘 주문하지 않았다: <까닭>`을 알린다. `order`는 `{"status": "skipped", "detail": "targets_remade"}`다([TARGETS_REMADE](../../../src/roboframework/services/trading.py#TARGETS_REMADE)).
- **피드백을 켠 날(13.11)**: 다시 물은 `-c<n>`을 `requests`에 `put`으로 적고 그날의 주문 목록(`context`)을 새 주문으로 덮는다. 앞의 목표에 한 답과, 봇이 앞 요청을 다시 물은 `-k<n>`의 답은 없는 것으로 본다. 확인 요청에 `"again": true`를 적어, 앞 요청에 답이 있어도 봇이 보내게 한다(14.6.5). 앞서 보낸 글 때문에 단추가 있어야 하는 목록 날은 새 목록 뒤에 `-c<n>` 단추를 다시 보낸다.
- **기록이 없는 앞 판의 날**: 상태 파일에 물은 이름이 있으면 앞처럼 그 답으로 이어 간다. 배포했다고 다시 묻지 않는다. 상태 파일을 치웠는데 답이나 보낸 표시가 남아 있으면 앞서 물은 것으로 보고 새 이름으로 묻는다. **앞 판이 묻고 아직 답이 없는 날에 상태 파일을 치우면 알 수 없으므로, 배포한 날에는 물은 뒤에 "그날 되돌리기"를 하지 않는다.** 다시 물은 날에는 앞 판으로 되돌리지도 않는다. 앞 판은 새 이름을 모르고 앞의 답을 읽는다.
- **기록을 쓰지 못하면**(권한, 디스크 자리 부족) 서비스는 죽지 않고 한 번 알린다. 알리는 글에는 경로를 싣지 않는다.
  - 승인하는 날: 묻지 않고 그날을 끝낸다. `[매매] <날짜> 승인 요청에 앞서 남길 기록을 쓰지 못해 승인을 묻지 못했다. 오늘은 주문하지 않는다: <까닭>`이고, 목표가 바뀐 날이면 앞에 그 말을 더한다. `confirmation`은 `{"status": "failed", "detail": "asked targets unwritten"}`([ASKED_UNWRITTEN](../../../src/roboframework/services/trading.py#ASKED_UNWRITTEN))이다.
  - 바뀌지 않은 목록 날: 목록을 만들지 못한 날처럼 `list_failed`로 적고 주문한다(13.5.2). 결과 알림이 까닭을 싣는다.
  - 목표가 바뀐 목록 날: 주문 단계에서 주문하지 않고 알린다.
  - 그날을 끝낼 때 상태 파일까지 쓰지 못하면 주문하지 않고, 서비스가 켜져 있는 동안 그날의 일을 다시 하지 않는다. 다시 띄우면 이어 갈 수 있는 시간(개장 전, 바뀌지 않은 목록 날은 개장 30분 뒤 전)이면 알리는 글 끝에 [RESTART_TEXT](../../../src/roboframework/services/trading.py#RESTART_TEXT)를 붙인다.
  - **보낼 함까지 쓰지 못하면**(디스크가 잠깐 참) 알릴 글을 들고 있다가 tick마다 써 본다([is_writable](../../../src/roboframework/services/asked_targets.py#is_writable)). 다시 쓸 수 있게 되었을 때, 아직 아무것도 묻지 않았고 목표도 바뀌지 않았고 위의 시간 안이면 그 글을 버리고 묻기부터 이어 간다. 기록은 보내기 전에 적으므로 기록에 실패한 날에는 나간 요청이 없고, 주문은 그 뒤의 단계라 두 번 묻거나 두 번 주문하지 않는다. 목표가 바뀐 날이나 시간이 지난 날은 들고 있던 글을 한 번 보내고 그날을 끝낸다. 상태 파일에는 알린 뒤에만 적는다. 그래야 그 사이에 죽어도 말없이 지나가지 않는다.
- 기록을 읽지 못하면 무엇을 보였는지 모르므로 묻지도 주문하지도 않고 알린다([AskedTargetsError](../../../src/roboframework/services/asked_targets.py#AskedTargetsError)).

### 13.6 컨테이너

[deploy/compose.trading.yaml](../../../deploy/compose.trading.yaml), 프로젝트 이름 `roboframework-trading`에 서비스 `targets`(13.7), `trading`(13절), `telegram`(14절) 셋을 둔다. 셋은 목표 폴더와 텔레그램 폴더로 이어지므로 함께 띄운다. 어느 것도 Docker 소켓을 붙이지 않는다. `restart: unless-stopped`, `init`, `read_only`, `tmpfs`, `cap_drop`, `security_opt`, `healthcheck`, `logging`은 4절과 같다. `user`는 `${ROBOFRAMEWORK_COLLECTION_USER:-10001:10001}`(폴더와 열쇠 파일의 주인)이다.

| 서비스 | 이미지 | 붙이는 것 | 환경 변수 |
| --- | --- | --- | --- |
| `targets` | GPU 이미지(목표 명령이 모델 라이브러리를 쓴다). GPU는 요청하지 않는다 | 데이터 폴더 → `/data` 읽기 전용, 연구 설정 → `/research_settings.json` 읽기 전용, 실험 폴더 → 같은 경로 읽기 전용, 시도 기록 → `/journal` **읽기 전용**, 목표 폴더 → `/targets`(유일한 쓰기), 휴장일 파일 → `/market_holidays.json` 읽기 전용. **위험 관리 폴더, 계좌 폴더, 텔레그램 폴더, 키 저장소는 붙이지 않는다.** | 13.7의 변수(컨테이너 경로), `ROBOFRAMEWORK_DEVICE: ${ROBOFRAMEWORK_DEVICE:-cpu}`. 키는 없다. |
| `trading` | 수집 이미지(주문 명령은 모델 라이브러리를 쓰지 않는다) | 데이터 폴더 → `/data` **읽기 전용**(주문 명령의 최근가), 목표 폴더 → `/targets` **읽기 전용**, 계좌 폴더 → `/trading`, 위험 관리 폴더 → `/risk` **읽기 전용**, 텔레그램 폴더 → `/telegram`, 휴장일 파일(정하지 않으면 저장소의 `deploy/market-days-kr.json`) → `/market_holidays.json` 읽기 전용 | 13.1의 변수(컨테이너 경로), 모의투자 키 셋(비어도 됨), 올리기의 `ROBOFRAMEWORK_SYNC_ALIAS`·`SUPABASE_URL`·`SUPABASE_PUBLISHABLE_KEY`(모두 비어도 됨, 13.8), 키 저장소 경로(4.1과 같음) |
| `telegram` | 수집 이미지 | 텔레그램 폴더 → `/telegram`, 계좌 폴더 → `/trading` **읽기 전용**, 위험 관리 폴더 → `/risk`(긴급 정지 파일을 쓴다) 위에 설정 파일 → `/risk/<이름>` **읽기 전용** | 14.1의 변수(컨테이너 경로), `TELEGRAM_BOT_TOKEN`(비어도 됨), `TELEGRAM_CHAT_ID`(꼭 필요), 키 저장소 경로 |

- **위험 관리 설정**: 호스트의 `ROBOFRAMEWORK_RISK_DIR`(설정 파일이 든 폴더)와 `ROBOFRAMEWORK_RISK_SETTINGS_NAME`(그 안의 파일 이름, 기본 `risk.toml`)으로 붙인다. 컨테이너의 `ROBOFRAMEWORK_RISK_SETTINGS`는 `/risk/<이름>`이다. 설정 파일은 매매와 봇 모두에서 읽기 전용이다. 긴급 정지 파일은 설정의 `halt_file`(기본은 설정 파일 옆의 `HALT`)이라 **위험 관리 폴더 안의 이름이어야** 컨테이너와 호스트가 같은 파일을 본다(밖이면 켤 때 알린다, [14.10](#1410-정지-파일의-자리)). 봇만 그 폴더에 쓸 수 있다. 매매 서비스는 긴급 정지를 읽기만 하고, 목표 서비스에는 그 폴더가 없다.
- **텔레그램 컨테이너의 예외**(사용자 결정 E901, 반려 E902): 위험 관리 폴더는 모든 서비스에서 읽기 전용이 원칙이지만, 텔레그램 컨테이너만 `/halt`·`/resume`을 위해 **그 폴더에 긴급 정지 파일을 쓰고 지운다.** 설정 파일은 그 위에 읽기 전용으로 덮어 붙여, 봇은 한도를 바꾸지 못한다(쓰면 `EROFS`, 지우거나 이름을 바꾸면 `EBUSY`. 실제 컨테이너로 확인했다). 봇이 그 폴더에 하는 일은 긴급 정지 명령(`python -m roboframework.risk halt`·`resume`)이 긴급 정지 파일을 다루는 것뿐이다. 이 예외는 [주문 구성 요소 설계 7절](EngineTrading.md)에도 적혀 있다(리드가 고침). 폴더 쓰기 권한이라 다른 새 파일을 만드는 것은 막지 못하지만, 위험 관리는 설정 파일과 긴급 정지 파일만 읽는다.
- **키**: 덧붙임 구성 [deploy/compose.trading.secrets.yaml](../../../deploy/compose.trading.secrets.yaml)이 매매에 열쇠 파일과 **매매용 저장 파일**(모의투자 키만)을, 봇에 열쇠 파일과 **봇용 저장 파일**(텔레그램 토큰만)을 읽기 전용으로 붙인다([4.1.2절](#412-서비스마다-나눈-키-저장소)). 목표 서비스에는 붙이지 않는다. 환경 변수로도 매매에 모의투자 키와 Supabase 주소·공개 키(13.8)만, 봇에 텔레그램 토큰만 넘긴다.
- **3층 운용 정책(13.7.1)**: 덧붙임 구성 [deploy/compose.trading.allocation.yaml](../../../deploy/compose.trading.allocation.yaml)이 목표 컨테이너에만 운용 시도 기록 폴더(`ROBOFRAMEWORK_ALLOCATION_DIR`, 없으면 `${ROBOFRAMEWORK_JOURNAL_DIR}/../allocations`)를 `/allocations`에 **읽기 전용**으로, 모델 폴더(`ROBOFRAMEWORK_TARGETS_MODELS_DIR`)를 `/models`에 쓰기로 붙이고 그 컨테이너 경로를 환경 변수로 준다. 두 폴더 모두 만들지 않으므로(`create_host_path: false`) 먼저 만들어 둔다. 기본 구성은 번호(`ROBOFRAMEWORK_ALLOCATION_TRIAL`)와 굴리기 첫날(`ROBOFRAMEWORK_ALLOCATION_START`)을 `.env`에서 넘기기만 한다(비면 지금 동작). 번호를 주고 덧붙임 구성을 빼면 폴더가 없어 목표 서비스가 시작할 때 설정 오류로 끝난다(13.7.1). 위험 관리 폴더, 계좌 폴더, 거래 키는 이 컨테이너에 붙이지 않는다(S51). 목표 컨테이너의 메모리 한도는 `ROBOFRAMEWORK_TARGETS_MEMORY`(기본 `6g`)다.
- **모든 날로 다시 배우기(13.7.4)**: 덧붙임 구성 `compose.trading.full-history.yaml`이 목표 컨테이너에만 1층 확인 장부를 `/layer1-confirmations`에, 홀드아웃 장부를 `/holdouts`에 **읽기 전용**으로 붙인다.
- **가리키는 파일(13.7.5)**: 덧붙임 구성 `compose.trading.policy-pointer.yaml`이 목표 컨테이너에만 다시 학습의 `live` 폴더를 `/policy`에 폴더째 **읽기 전용**으로 붙인다. 운용 시도 구성(`compose.trading.allocation.yaml`)과 함께 준다.
- 실험 폴더를 같은 경로에 붙이는 것은 12.5절과 같은 까닭이다. 목표 명령이 시도 기록을 쓰지 않으므로 시도 기록은 읽기 전용이다.
- 매매 컨테이너와 목표 컨테이너는 같은 호스트 목표 폴더를 같은 컨테이너 경로 `/targets`에 붙인다. 그래서 결과 파일의 목표 파일 이름을 매매 서비스가 자기 `/targets`에서 찾는다.
- `stop_grace_period`는 목표 `30s`, 매매 `120s`(주문 프로세스를 기다린다), 봇 `30s`다.
- Mac에서는 GPU 이미지를 쓸 수 없으므로 컨테이너 없이 켠다.

```sh
docker compose --env-file .env -f deploy/compose.trading.yaml -f deploy/compose.trading.secrets.yaml up --build --detach --wait
# 3층 운용 정책을 쓰면 덧붙임 구성을 더한다(13.7.1)
docker compose --env-file .env -f deploy/compose.trading.yaml -f deploy/compose.trading.secrets.yaml -f deploy/compose.trading.allocation.yaml up --build --detach --wait
docker compose --env-file .env -f deploy/compose.trading.yaml logs -f trading
```

- 확인하지 못한 것: 실제로 띄우는 것과 첫 시험 회차(리드가 한다), 읽기 전용 시도 기록에서 목표 명령이 쓰려는 파일이 없는지, 수집 이미지에서 주문 명령이 실제로 주문하는지(그 이미지에서 주문 명령과 위험 관리 명령의 모듈을 가져올 수 있고 학습 라이브러리를 가져오지 않는 것만 확인했다).

### 13.7 목표 서비스

목표 서비스는 거래일마다 07:30에 그날의 목표 파일을 만들어 목표 폴더에 두고, 결과를 결과 파일에 적는다. [TargetsLoop](../../../src/roboframework/services/targets.py#TargetsLoop)가 길어야 30초마다 시계를 본다. 키, 위험 관리, 계좌 장부, 텔레그램은 붙이지 않는다. 정하면 계좌의 이름을 알고(13.7.6), 모의 보유 분석을 켜면 별도 종목 코드 파일만 읽는다(13.7.7).

[TargetsServiceSettings](../../../src/roboframework/services/targets.py#TargetsServiceSettings)`.from_env(environ)`가 읽는다. 틀리면 변수 이름을 담은 `ValueError`이고 `run targets`는 `2`로 끝난다.

| 환경 변수 | 기본값 | 뜻 |
| --- | --- | --- |
| `ROBOFRAMEWORK_DATA_DIR` | 없음(꼭 필요) | 데이터 폴더. 읽기만 한다. |
| `ROBOFRAMEWORK_JOURNAL_DIR` | 없음(꼭 필요) | 시도 기록 폴더. 목표 명령이 읽는다. |
| `ROBOFRAMEWORK_RESEARCH_SETTINGS` | 없음(꼭 필요) | 연구 설정 파일 |
| `ROBOFRAMEWORK_TARGETS_DIR` | 시도 기록 폴더 옆의 `targets` | 목표 폴더(실험 명령의 `--targets-dir`). 그날 파일이 `<날짜>.json`이다. |
| `ROBOFRAMEWORK_MARKET_HOLIDAYS` | 없음(꼭 필요. 컨테이너는 저장소의 잠정 파일) | 휴장일 파일(13.2) |
| `ROBOFRAMEWORK_TARGETS_ATTEMPT` | 없음(비면 분기 순위 1위) | 1층 예측의 시도 번호(양의 정수). 주면 목표 명령에 `--attempt`로 넘겨 그 시도만 쓴다(13.7.3). `none`이면 1층 없이 현금만 든다(13.7.4). |
| `ROBOFRAMEWORK_TARGETS_FULL_HISTORY` | 없음(끔) | `on`이면 합격한 1층 번호를 2016년부터의 모든 날로 다시 배워 쓴다(13.7.4). 비었거나 `off`면 끈다. 켜면 1층 번호(또는 가리키는 파일, 13.7.5)와 아래의 두 폴더가 꼭 있어야 한다. |
| `ROBOFRAMEWORK_CONFIRMATION_DIR`, `ROBOFRAMEWORK_HOLDOUT_DIR` | 없음(위를 켰을 때만 꼭 필요) | 1층 확인 장부와 홀드아웃 장부의 폴더. 자격을 보려고 읽기만 한다. 켜지 않았으면 보지 않는다. |
| `ROBOFRAMEWORK_ALLOCATION_TRIAL` | 없음(비면 3층 없이 지금처럼) | 3층 운용 정책의 운용 시도 번호(양의 정수, [실험 설계 5.6.1](Experiments.md#561-3층-운용-정책으로-정하기)). 주면 목표 명령에 `--allocation`으로 넘긴다. |
| `ROBOFRAMEWORK_ALLOCATION_DIR` | 시도 기록 폴더 옆의 `allocations` | 운용 시도 기록 폴더(`--allocation-dir`). 번호를 주면 이미 있는 폴더여야 한다. 읽기만 한다. |
| `ROBOFRAMEWORK_TARGETS_MODELS_DIR` | 없음(번호를 주면 꼭 필요) | 굴리기의 예측 모델을 저장해 다음 날 다시 쓰는 폴더(`--models-dir`). 이미 있는 폴더여야 한다. 컨테이너의 `/tmp`(메모리)에 쌓이지 않게 꼭 받는다. |
| `ROBOFRAMEWORK_ALLOCATION_START` | 없음(명령의 기본 2026-10-01) | 굴리기의 첫날(`--roll-start`, `YYYY-MM-DD`). 정했으면 바꾸지 않는다(같은 날의 결정이 늘 같은 이력에서 나오게). |
| `ROBOFRAMEWORK_POLICY_POINTER` | 없음(끔) | 가리키는 파일 `current.json`이 든 `live` 폴더. 주면 1층 번호와 운용 시도 번호 대신 그 파일이 1층과 정책을 정한다(13.7.5). |
| `ROBOFRAMEWORK_ACCOUNT` | 없음(이름을 적지 않음) | 어느 계좌의 목표를 만드는가: `paper`나 `live`(13.7.6). 다른 값이면 설정 오류다. 모의의 구성은 이 변수를 넘기지 않는다. |

- **때**: 거래일(13.2)의 07:30부터 건너뛰기 기준(개장 30분 뒤)까지. 그날 결과 파일이 없을 때(또는 `waiting`이고 새 종가가 왔을 때, 13.7.2)만 `python -m roboframework.experiments targets --date <오늘> --data-dir … --journal-dir … --settings … --targets-dir …`를 부른다. 번호(`ROBOFRAMEWORK_ALLOCATION_TRIAL`)가 있으면 `--allocation <번호> --allocation-dir … --models-dir …`와 정했으면 `--roll-start …`를 더한다. 가리키는 파일을 켰으면 13.7.5의 인자를 대신 준다. 1층 번호(`ROBOFRAMEWORK_TARGETS_ATTEMPT`)가 있으면 `--attempt <번호>`를 더한다. 시간 한도는 건너뛰기 기준까지다.

#### 13.7.1 3층 운용 정책(강화학습)으로 목표 만들기

목표 서비스가 강화학습 3층까지 쓴 목표를 매일 만든다(E966, E994). 번호를 주지 않으면 지금 동작 그대로다.

- **설정은 시작할 때 본다.** 번호가 정수가 아니거나 0 이하, 운용 시도 기록 폴더나 모델 폴더가 없음, 굴리기 첫날이 날짜가 아니면 `run targets`가 설정 오류 `2`로 끝난다. 07:30에 가서야 실패하지 않고 띄울 때(`up --wait`) 알게 하기 위해서다.
- **거부와 실패는 고정 규칙으로 바꾸지 않는다.** 목표 명령의 `no_policy`, `no_inputs`(종료 코드 `4`)와 그 밖의 실패는 지금처럼 결과 파일에 `failed`와 까닭(`no_policy: …`)으로 남고, 매매 서비스가 그날 주문하지 않고 알린다(13.3). 서비스는 번호 없이 다시 부르지 않는다. 몰래 1층 규칙으로 주문하지 않기 위해서다.
- **시간과 메모리**: 실제로 잰 첫 실행은 약 4분 20초, 최대 메모리 약 3.1GB다(M3-T12). 07:30에 시작하면 08:00 확인 요청 전에 끝난다. 시간 한도는 건너뛰기 기준(보통 09:30)까지 그대로다. 매매 서비스는 결과 파일이 늦게 오면 08:00이 지나도 받는 대로 확인 요청을 보낸다(만료 전까지). 컨테이너의 메모리 한도는 `ROBOFRAMEWORK_TARGETS_MEMORY`(기본 `6g`)다. 넘으면 목표 명령이 죽어 그날 `failed`가 된다.
- **모델 폴더**: 굴리기의 예측 모델이 쌓여 다음 날부터는 새 날만 더한다. **일봉이 보정되면(수정주가가 바뀌어 지나간 시세가 달라지면) 모델 폴더의 내용을 지운다.** 지우지 않으면 옛 시세로 배운 모델을 계속 쓴다. 지운 다음 날의 첫 실행은 다시 약 4분 20초 걸린다. 예측 시도를 바꿔도 모델 폴더는 실험 파일의 내용으로 나뉘므로 지우지 않아도 된다.
- **모델 갈아 끼우기**: 새 운용 시도를 돌려 성공시킨 뒤(5.5) `.env`의 `ROBOFRAMEWORK_ALLOCATION_TRIAL`만 새 번호로 바꾸고 목표 컨테이너를 다시 띄운다(`docker compose … up --detach --wait targets`). 코드와 다른 폴더는 그대로다. 그날 목표를 이미 만들었으면(결과 파일 `<목표 폴더>/service/<날짜>.json`이 있으면) 서비스는 그날 다시 만들지 않으므로 다음 거래일부터 새 번호가 쓰인다. 그날 바로 바꾸려면 매매 서비스가 확인 요청을 보내기 전(08:00 전)에 그날의 결과 파일과 목표 파일 `<날짜>.json`을 사람이 치운다(목표 명령은 같은 날 다른 번호의 파일이 있으면 거부한다). 다만 매매 서비스는 결과가 `done`이 되면 30초 안에 사본을 떠 두므로(13.3), 이미 받았으면 이 둘만 치워서는 바뀌지 않는다. 13.7.4의 "그날 되돌리기"처럼 그날의 상태 파일도 치운다. 확인 요청을 보낸 뒤에 바꾸면 다시 묻는다(13.5.3).
- **되돌리기**: `.env`의 `ROBOFRAMEWORK_ALLOCATION_TRIAL`을 비우고 목표 컨테이너를 다시 띄우면 다음 거래일부터 1층 예측과 고정 규칙이다. 덧붙임 구성은 그대로 두어도 된다. 그날 이미 만든 파일은 위와 같이 다룬다.
- **`holdout-portfolio`보다 목표 컨테이너를 먼저 올린다.** 포트폴리오 홀드아웃 시험(`holdout-portfolio`)은 운용 시도 기록 폴더의 `exploration.json`에 사건 `accepted`나 `rejected`를 적는다. 운용 시도 번호(`ROBOFRAMEWORK_ALLOCATION_TRIAL`)를 준 옛 이미지의 목표 컨테이너는 이 사건을 몰라 파일을 읽지 못한다. 그날의 목표를 `no_policy`로 거부하므로 그날은 매매하지 않는다. 그래서 목표 컨테이너를 새 이미지로 다시 띄운 뒤에 그 명령을 돌린다. 사건이 한 번이라도 적힌 뒤에는 목표 컨테이너를 그 앞의 이미지로 되돌리지 않는다([실험 설계](Experiments.md)의 `holdout-portfolio` "배포의 차례").
- **결과 파일** `<목표 폴더>/service/<날짜>.json`(주인만 읽고 씀, 임시 파일에 써서 바꿈): `{"day", "status": "done", "file": "<날짜>.json", "at"}`이나 `{"day", "status": "failed", "detail", "at"}`, 또는 다시 만들려고 기다리는 `{"day", "status": "waiting", "reason": "stale_calendar"|"stale_adjusted", "detail", "attempts", "last_close", "last_data", "retry_until", "at"}`(13.7.2). 종료 코드 `0`이고 그날 목표 파일이 있으면 `done`이다. 아니면 `failed`이고 `detail`은 까닭(출력 JSON의 `reason`·`message`, 없으면 종료 코드와 표준 오류의 마지막 줄, 시간 초과)이다. 결과 파일이 있으면 그날은 다시 하지 않는다. 매매 서비스는 `file`이 경로 구분자(`/`, `\`)나 `..`가 없는 파일 이름일 때만 받고, 아니면 목표 실패로 다룬다. 결과 파일이 목표 폴더 밖의 파일을 주문에 쓰게 하지 못하게 하기 위해서다.
- **멈춤 신호**: 목표 명령의 프로세스를 끝내고 결과 파일을 쓰지 않는다. 다시 켜면 건너뛰기 기준 전이면 다시 부른다.
- 휴장일 파일에 문제가 있으면 로그에만 남기고 그날 부르지 않는다. 알림은 같은 파일을 읽는 매매 서비스가 보낸다(13.2). 건너뛰기 기준이 지나 켜진 날도 부르지 않는다(매매 서비스가 "목표가 오지 않음"을 알린다).
- 알림은 하지 않는다. 텔레그램 폴더가 없기 때문이다. 실패는 매매 서비스가 결과 파일을 읽고 알린다.


#### 13.7.2 묵은 종가로 거부된 날 다시 만들기

전날 저녁 일봉이 실패해 07:30에 직전 거래일의 KOSPI 종가가 없으면 목표 명령이 `stale_calendar`로, 마지막 날의 수정주가가 모자라면 `stale_adjusted`로 거부한다([실험 설계 5.6](Experiments.md#56-그날의-목표-비중)). 개장 전에 자료가 채워지면(8.4의 저녁 일봉 아침 다시 하기) 그날 목표를 다시 만들어 매매할 수 있게 한다(I75). [TargetsLoop](../../../src/roboframework/services/targets.py#TargetsLoop)가 한다.

- **다시 하는 까닭은 `stale_calendar`와 `stale_adjusted` 둘이다**(`RETRYABLE_REASONS`). 목표 명령의 출력 JSON의 `reason`으로 가린다. `stale_calendar`는 직전 거래일의 KOSPI 종가가 없음, `stale_adjusted`는 예측에 쓰는 마지막 날의 수정주가가 모자람이다([실험 설계 5.6](Experiments.md#56-그날의-목표-비중), backtest가 만든다). 다만 `stale_calendar`가 **휴장일 목록이 틀렸다는 꼴**(직전 거래일보다 뒤의 날에 KOSPI 종가가 있음, 휴장이라는 날에 장이 열림)이면 기다려도 낫지 않으므로 기다리지 않고 바로 `failed`로 끝내며 `detail`을 `휴장일 목록이 틀려 기다리지 않음: <까닭>`으로 쓴다. 명령을 부르기 전에 읽은 가장 늦은 KOSPI 종가의 날이 서비스의 휴장일 파일로 센 직전 거래일보다 뒤이면 그 꼴로 본다([calendar_is_wrong](../../../src/roboframework/services/targets.py#calendar_is_wrong)). 종가를 읽지 못했거나 휴장일 파일이 그 해를 모르면 그 꼴로 보지 않고 기다린다(마지막 시각에 `failed`). `stale_quotes`, `unknown_calendar`, `no_attempt`, `no_policy`, `no_inputs`, 시간 초과, 그 밖의 실패는 지금처럼 `failed`로 끝나고 그날을 건너뛴다.
- **마지막 시각**(`retry_until`)은 개장 30분 전(`RETRY_STOP_BEFORE_OPEN`, 보통 08:30, 10시에 여는 날은 09:30)이다. 이때까지 시작한 다시 하기가 끝나면(3층은 약 4분 20초) 매매 서비스가 확인 요청을 보내고, 개장(만료)까지 20분 남짓 답할 시간이 남는다. 개장 뒤에는 새로 승인을 묻지 않는다(13.3).
- **기다림**: 거부되었고 마지막 시각 전이면 결과 파일에 `waiting`을 쓴다. `reason`은 거부의 까닭(`stale_calendar`나 `stale_adjusted`)이다. `last_data`는 **명령을 부르기 전에** 읽은 저장된 자료의 표시([stored_data_mark](../../../src/roboframework/services/targets.py#stored_data_mark))다(명령이 도는 동안 자료가 와도 놓치지 않게): `index`는 그날 앞의 가장 늦은 KOSPI 종가의 날, `raw`는 그날 앞의 가장 늦은 원주가의 날(60일 안), `adjusted`는 수정주가 파일들(그해와 앞 해)의 이름·크기·바꾼 시각의 SHA-256이다. 수정주가는 마지막 날이 그대로여도 빠진 종목이 채워질 수 있으므로 날이 아니라 파일의 바뀜으로 본다. 읽지 못한 것은 `null`이다. `last_close`는 `last_data.index`와 같고 옛 판과 맞추려고 둔다. `attempts`는 지금까지 부른 횟수, `detail`은 거부의 까닭이다.
- **다시 부르는 때**: `waiting`인 동안 30초마다 `last_data`를 다시 읽어, 셋 가운데 하나라도 다르면(새 자료가 저장됨) 목표 명령을 다시 부른다. 같으면 부르지 않는다. 그래서 자료가 오지 않는 한 명령을 되풀이하지 않는다. 옛 판이 쓴 `waiting`(`last_data` 없음)은 KOSPI 종가의 날을 `last_close`와 견준다. 기다리는 동안 휴장일 목록이 틀렸다는 꼴이 되면(다시 부른 명령의 앞에 읽은 종가가 직전 거래일보다 뒤) 그때 바로 `failed`로 끝낸다. 자료를 하나도 읽지 못하면 그 차례는 건너뛴다.
- **마지막 시각이 지나면** `waiting`을 `failed`로 바꾸고 `detail`에 `<까닭> (<시각>까지 <기다린 것>이 오지 않음, <횟수>번 시도)`를 적는다. 기다린 것은 `stale_calendar`면 `직전 거래일의 종가`, `stale_adjusted`면 `마지막 날의 수정주가`다. 매매 서비스가 그것을 알리고 그날을 건너뛴다. 다시 부른 명령이 마지막 시각을 넘겨 거부되어도 `failed`다.
- **목표 파일은 하루에 하나다.** 거부된 목표 명령은 파일을 쓰지 않으므로 다시 불러도 그날 파일은 하나다. 결과가 `done`이 된 뒤에는 다시 하지 않고, 매매 서비스는 `done`을 한 번만 받아 사본을 만든다(13.3). 그래서 같은 날 두 번 승인을 묻거나 두 번 주문하지 않는다.
- **다시 켜짐**: 기다림은 결과 파일에만 있으므로, 다시 켜도 `waiting`부터 이어 간다. 멈춤 신호에 끊긴 다시 하기는 결과 파일을 바꾸지 않는다(`waiting` 그대로).
- **옛 판과 섞일 때**: 옛 매매 서비스가 `waiting`을 읽으면 모르는 모양으로 보고 `failed`로 다루어 그날 주문하지 않는다(안전한 쪽). 옛 목표 서비스는 결과 파일이 있으면 그날 다시 하지 않으므로 `waiting`인 채 남고, 새 매매 서비스는 건너뛰기 기준에 그날을 멈춘다. 새 판은 옛 판이 쓴 `done`, `failed` 결과 파일과 상태 파일을 그대로 읽는다.

#### 13.7.3 1층 시도의 번호 굳히기

번호를 주지 않으면 아침의 목표는 그날이 든 분기의 순위 1위의 예측을 쓴다. 그래서 확인 없이 모의 계좌의 예측이 바뀌는 길이 둘 있다. `ROBOFRAMEWORK_TARGETS_ATTEMPT`로 1층을 굳혀 막는다([평가·진화 순환 7.1](EngineEvolution.md#71-이미-있는-것과-빈-것)의 ④, M6-T3).

- **새 분기의 첫 실험**: 순위는 분기마다 따로다. 새 분기에 실험이 하나라도 성공하면 성적이 앞 분기의 1위보다 나빠도 그것이 1위다. 숙제 서비스가 2027-01-02에 실험을 돌리면 에이전트가 꺼져 있어도 1월 4일의 목표가 바뀐다.
- **같은 분기의 더 나은 실험**: 누가 낸 것이든 1위가 되면 다음 날부터 쓰인다. 모델 에이전트를 켜면 새 실험이 많아진다.

- **읽기**: [layer1_attempt](../../../src/roboframework/services/targets.py#layer1_attempt)가 읽는다(번호는 [positive_number](../../../src/roboframework/services/targets.py#positive_number)). 양의 정수도 `none`(13.7.4)도 아니면 `run targets`가 띄울 때 `2`로 끝난다. 이름은 [ATTEMPT_ENV](../../../src/roboframework/services/targets.py#ATTEMPT_ENV)다.
- **쓰는 시도**: 번호를 주면 순위와 분기가 바뀌어도 그 시도만 쓴다([실험 설계 5.6](Experiments.md#56-그날의-목표-비중)의 `--attempt`). 모델은 그 시도의 실험대로 다시 학습하거나 모델 폴더의 것을 쓴다. 모델 폴더가 비어도 다시 학습할 뿐 다른 시도로 가지 않는다.
- **쓸 수 없으면 목표를 만들지 않는다**: 번호의 시도가 없음, 성공하지 않음, 지금 연구 설정과 다른 설정으로 돎(`no_attempt`), 다시 돌릴 수 없는 종류(`cannot_rerun`)면 그날 결과가 `failed`이고 매매 서비스가 알리고 주문하지 않는다(13.3). 순위로 바꾸지 않는다. **연구 설정 파일을 바꾸면 굳힌 번호도 쓸 수 없게 되므로 함께 바꾼다.**
- **한 번 더 본다**: 명령이 됐다고 해도 목표 파일의 `attempt`가 굳힌 번호가 아니면 `failed`다(`굳힌 1층 시도 33번이 아니라 40번으로 만든 목표`).
- **보이는 곳**: 시작 로그(`layer 1 attempt: 33 (fixed)`, 없으면 `layer 1 attempt: the top of the ranking each day`), 날마다의 로그(`targets of … are …, layer 1 attempt 33 (…)`), 승인 메시지의 `모델 시도 33`(13.5.1), 목표 파일의 `attempt`와 `chosen_by`(`user`)다.
- **띄울 때 그날 목표가 이미 있으면**: 다른 번호로 만든 것이면 시작 로그에 `the targets of <날짜> were already made with layer 1 attempt 40, not 33; …`를 경고로 한 줄 낸다([made_with_another](../../../src/roboframework/services/targets.py#made_with_another)). 이미 만든 목표는 바뀌지 않고 다음 거래일부터 굳힌 번호를 쓴다. 그날부터 바꾸려면 13.7.1의 "모델 갈아 끼우기"대로 한다.
- **운용 정책이 배운 시도와 다르면 드러낸다**: 목표 파일의 `allocation.learned_on.attempt`와 `attempt`를 견준다([used_attempt](../../../src/roboframework/services/targets.py#used_attempt), [UsedAttempt](../../../src/roboframework/services/targets.py#UsedAttempt)). 다르면 로그에 경고하고, 번호를 굳힌 날은 승인 메시지에 `주의: 운용 정책은 1층 시도 33번으로 배웠는데, 오늘 예측은 굳힌 시도 40번이다.`를 더한다. 목표는 그대로 만든다. 정책은 다른 예측에도 쓸 수 있게 만들었고(S34), 갈아 끼우는 도중에는 잠시 다를 수 있기 때문이다. 번호를 굳히지 않은 날의 승인 메시지는 앞과 같다.

**시도 33으로 굳히는 차례**(사람이 한다). **새 분기의 첫 실험이 돌기 앞에**(2026년 4분기 다음은 2027-01-02 앞에), 그리고 모델 에이전트를 켜기 앞에(18.7의 6) 한다.

1. 가장 최근 승인 메시지에서 `모델 시도 33`을 본다. 다른 번호면 이미 순위가 바뀐 것이므로 멈추고 까닭을 먼저 본다.
2. `.env`에 `ROBOFRAMEWORK_TARGETS_ATTEMPT=33`을 적는다.
3. 이 설정을 아는 코드로 이미지를 만든다. **커밋된 깨끗한 폴더에서 만든다**(예: 그 커밋의 git worktree). 저장소에 커밋되지 않은 고침이 있으면 그대로 이미지에 들어간다. 13.6의 명령에서 지금 쓰는 덧붙임 구성을 모두 주고 끝을 `build targets`로 한다. 깨끗한 폴더에는 `.env`가 없으므로 `--env-file`에 늘 쓰는 저장소의 `.env`를 절대 경로로 준다.
   - **이미지 태그는 숙제와 실험도 함께 쓴다**(`roboframework-gpu:local`, 3절). 도는 컨테이너는 옛 이미지로 그대로 돌지만, 숙제 컨테이너를 다시 만들거나 실험을 새로 띄우면 새 코드로 돈다. 따로 두려면 `ROBOFRAMEWORK_GPU_IMAGE`에 다른 태그를 주어 만들고, 4와 그 뒤의 목표 컨테이너 명령에도 늘 같은 값을 준다.
   - **옛 이미지는 이 변수를 모르고 아무 말 없이 순위 1위를 쓴다.**
4. 늘 쓰는 저장소 폴더에서 같은 구성으로 `up --no-build --detach --wait targets`를 불러 목표 컨테이너만 다시 띄운다. 그 폴더의 `deploy/compose.trading.yaml`에도 이 변수가 있어야 한다. 깨끗한 폴더에서 띄우면 휴장일 파일의 기본 자리(`deploy/market-days-kr.json`)가 그 폴더의 것이 되어, 폴더를 지울 때 함께 사라진다. 07:30부터 장 마감까지를 피해 저녁이나 쉬는 날에 한다.
5. 같은 구성의 `logs targets`에서 `layer 1 attempt: 33 (fixed)`를 본다. 없으면 옛 이미지다. `the top of the ranking each day`면 `.env`의 값이 닿지 않은 것이다(compose 파일이 옛것이거나 `.env`를 주지 않음).
6. 다음 거래일의 승인 메시지에서 `모델 시도 33`을 보고, `logs targets`에 `the allocation policy learned on layer 1 attempt`가 **없는지** 본다. 승인 메시지의 `주의:` 줄은 매매 이미지가 만들므로, `targets`만 새로 띄웠으면 번호가 어긋나도 나오지 않는다. 매매 컨테이너도 새 이미지로 띄운 뒤에는 그 줄로도 보인다.

1층을 바꿀 때는 확인을 거친 새 번호로 2부터 한다. 되돌리려면 그 줄을 비우고 다시 띄운다. 그날 이미 만든 목표를 다루는 방법은 13.7.1의 "모델 갈아 끼우기"와 같다.

#### 13.7.4 1층 "없음"과 모든 날로 다시 배우기

둘 다 처음은 꺼져 있고, 켜는 것은 사람이 정한다(M6-T3, R79). 변수를 하나도 주지 않으면 명령, 결과 파일, 승인 글, compose가 앞과 같다.

**1층 "없음".** `ROBOFRAMEWORK_TARGETS_ATTEMPT=none`([NO_LAYER1](../../../src/roboframework/services/targets.py#NO_LAYER1))이면 예측 없이 현금만 드는 목표를 낸다([실험 설계 5.6.3](Experiments.md#563-1층이-없음인-날의-현금-목표)). 첫 거래일에 들고 있는 종목을 모두 파는 주문이 나온다.

- 목표 명령에 `--attempt none`을 넘기고 `--allocation`은 넘기지 않는다. `ROBOFRAMEWORK_ALLOCATION_TRIAL`이 있어도 읽지 않는다. 그 설정이 틀렸다고 종목을 팔지 못하는 일을 막기 위해서다. 글은 꼭 `none`이어야 하고, 다른 글은 띄울 때 `2`다.
- 현금 목표인지는 목표 파일의 `chosen_by`가 `"none"`인지로 본다([used_attempt](../../../src/roboframework/services/targets.py#used_attempt)의 `has_no_layer1`). `attempt`가 비었는지로 보지 않는다.
- **현금을 고르지 않았는데 현금 목표면 `failed`다.** 순위 1위를 쓰는 서비스도 번호를 굳힌 서비스도 같다(`순위 1위가 아니라 1층이 없는 현금 목표`). 그날 파일이 이미 있으면 목표 명령이 그것을 그대로 돌려줄 수 있다. `done`으로 두면 매매 서비스가 보유를 모두 판다. 띄울 때 그런 파일이 있으면 시작 로그에도 경고한다.
- `none`인 서비스는 결과를 한 번 더 본다. `chosen_by`가 `"none"`이면서 `attempt` 칸이 있고 `null`이며, 종목과 `allocation`이 없어야 한다(`is_cash`). 아니면 그날은 `failed`다. 번호를 잃은 깨진 파일을 "없음"으로 받지 않기 위해서다. 띄울 때 그날 파일이 다르게 만들어져 있으면 13.7.3처럼 경고한다.
- 승인 글은 `모델 시도` 대신 `예측 모델 없음`이라 적고, 목표 방법은 [CASH_NOTE](../../../src/roboframework/services/order_preview.py#CASH_NOTE)다: `목표: 쓰는 예측 모델이 없어 현금만 든다. 들고 있는 종목은 모두 파는 것이 목표다.` 현금 줄은 `목표 현금 100.0%`다. "없음"이라 적혔는데 번호나 종목이 남은 파일이면 [BROKEN_CASH_NOTE](../../../src/roboframework/services/order_preview.py#BROKEN_CASH_NOTE)로 깨졌다고 적는다.
- 시작 로그는 `layer 1 attempt: none (only cash; an allocation attempt is not used)`다.
- **첫날에 다 팔지 못할 수 있다.** 매도도 위험 관리의 한도에 걸린다. 처음 값은 주문 하나 1,000만 원(`max_order_value`), 하루 합 1억 원(`max_daily_order_value`), 하루 100건(`max_daily_order_count`)이다. **한도를 풀 필요는 없다.**
  - 주문 하나의 한도를 넘는 매도는 여러 주문으로 나눠 낸다([6.4](EngineTrading.md#64-한도를-넘는-매도-나누기)). 오늘 하루 한도에 들지 않는 몫은 승인 글에 `오늘 다 팔지 못하는 종목`으로 나오고(한 조각도 들지 못한 종목은 `오늘 0주`), 다음 거래일의 현금 목표가 그날의 보유로 다시 셈해 이어 판다. 그래서 보유가 크면 며칠에 걸쳐 판다.
  - 한도는 잘못된 큰 주문을 막는 것이다. 빨리 팔려고 올리면 매수의 한도도 함께 풀린다.
  - 사람이 볼 것은 **`1주 값이 한도를 넘어 내일도 팔리지 않는다`**고 적힌 종목이다. 날마다 막히므로 이 종목만은 증권사 앱에서 직접 파는 것이 한도를 고치는 것보다 낫다. 직접 팔면 보유가 주문 기록과 달라 다음 회차가 맞춰 보기에서 멈춘다. 체결된 뒤 `python -m roboframework.trading adopt`로 계좌를 다시 받아들인다.
  - `다음 거래일에 이어 판다`고 적힌 것은 손대지 않는다. 같은 종목이 며칠째 `오늘 0주`여도 앞의 종목들이 하루 한도를 쓰는 것이라 기다린다.
  - 손실 한도는 매수만 막으므로 손실이 큰 날에도 현금 목표의 매도는 나간다. 현금 목표에는 매수가 없어 손실 한도의 글(13.5.1)도 나오지 않는다.
- **매매 컨테이너도 새 이미지여야 한다.** 승인 글은 매매 이미지가 만든다. 옛 이미지는 현금 목표대로 모두 파는 주문을 내면서 방법을 `1층 예측과 고정 규칙`이라 적는다. `none`으로 바꾸기 앞에 목표와 매매 컨테이너를 함께 새 이미지로 띄운다.
- **되돌리기**: 번호를 다시 적고 목표 컨테이너를 다시 띄운다. 주문을 마친 뒤부터 다음 거래일 07:30 전까지 하면 다음 거래일부터 새 번호다.
- **그날 되돌리기**: `none`으로 이미 `done`이 된 날(07:30 뒤)은 번호로 바꿔 띄워도 그날의 목표가 현금 그대로라 **보유를 모두 판다**. 목표 서비스는 끝난 날을 다시 만들지 않고, 매매 서비스는 `done`을 본 지 30초 안에 사본을 떠서 그것으로 주문하기 때문이다. 시작 로그의 경고(`… (only cash), not 33; if they are used, every holding is sold. …`)가 이것이다. 둘 가운데 하나를 한다. **주문이 나간 뒤(그날 상태 파일의 `order`가 있음)에는 되돌리지 않는다.** 상태 파일을 치우면 그날의 주문을 잊어 새 목표로 다시 주문할 수 있다.
  - **그날 주문만 멈춘다**(쉽고, 주문 전이면 08:00 뒤에도 된다): 텔레그램에 `/auto off`를 보내고 껐다는 답을 본다. 다음 거래일 07:30 전에 `/auto on`으로 켠다.
  - **그날 목표를 다시 만든다**(되도록 08:00 전에, 늦어도 답할 시간이 남게 개장 전에): 목표와 매매 컨테이너를 멈춘다. `<목표 폴더>/<날짜>.json`, `<목표 폴더>/service/<날짜>.json`, 매매 서비스가 목표를 받은 기록인 `<계좌 폴더>/service/days/<날짜>.json`을 다른 곳으로 옮긴다. `.env`에 번호를 적고 두 컨테이너를 띄운 뒤 승인 글의 `모델 시도`를 본다. 이미 승인 요청이나 목록이 나갔으면 매매 서비스가 목표가 바뀌었다고 알리고 다시 묻는다. 앞의 승인은 쓰지 않으므로 새 요청에 다시 답한다(13.5.3). **앞의 둘만 치우면 매매 서비스는 받아 둔 현금 목표로 주문한다.** 앞 날들의 상태 파일은 승인한 날을 세는 데 쓰므로 옮기지 않는다.

**모든 날로 다시 배우기.** [FULL_HISTORY_ENV](../../../src/roboframework/services/targets.py#FULL_HISTORY_ENV)가 `on`이면 [FullHistorySettings](../../../src/roboframework/services/targets.py#FullHistorySettings)가 `--full-history --confirmation-dir … --holdout-dir …`을 더한다([실험 설계 5.6.2](Experiments.md#562-모든-날로-다시-배운-모델)). 자격은 목표 명령이 날마다 두 장부로 본다.

- 1층 번호가 없거나(가리키는 파일을 켰으면 비워 둠, 13.7.5) `none`이거나, 장부의 폴더가 없거나, 값이 `on`·`off`가 아니면 띄울 때 `2`다.
- 컨테이너에서는 덧붙임 구성 [deploy/compose.trading.full-history.yaml](../../../deploy/compose.trading.full-history.yaml)을 줄 때만 켜진다. 기본 구성은 이 변수들을 넘기지 않으므로 `.env`에 적어도 꺼져 있다. 두 장부는 목표 컨테이너에만 읽기 전용으로 붙는다. `.env`에는 `ROBOFRAMEWORK_CONFIRMATION_DIR`(18.4의 `ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR`과 같은 폴더)과 `ROBOFRAMEWORK_HOLDOUT_DIR`을 적는다. 두 이름과 `ROBOFRAMEWORK_TARGETS_FULL_HISTORY`는 에이전트에 금지한 변수라, 있는 셸에서는 회차와 `--check`가 거절된다(18.7).
- 두 길이의 견줌은 목표 폴더의 `full_history.json`에 쓴다. 목표 컨테이너가 이미 쓰는 폴더라 새로 붙일 것이 없다.
- 결과를 한 번 더 본다. 목표 파일에 `full_history` 칸이 없으면 그날은 `failed`다. 이 길을 모르는 명령이 만든 목표로 주문하지 않는다. 거꾸로 이 길을 끈 번호가 `full_history` 칸이 있는 그날 파일을 만나도 `failed`다(`모든 날로 다시 배우기를 껐는데 그 길로 만든 목표`). 띄울 때도 경고한다.
- 승인 글은 목표 방법 아래에 줄을 더한다([full_history_notes](../../../src/roboframework/services/targets.py#full_history_notes)). 시험한 길이로 돌아갔으면 `주의: 모든 날로 배운 모델이 뚜렷이 못해, 시험한 길이로 배운 모델로 돌아갔다.`, `problem`이 있으면 `주의: 모든 날로 배운 모델과 시험한 길이의 모델을 견주거나 적지 못했다(목표는 냈다): <까닭>`이다. 까닭은 갈래와 예외의 이름만 적는다(`파일이나 연결 문제(PermissionError)`, `메모리 부족(…)`, `계산이나 자료 문제(…)`, 셋까지, 이름은 40자까지). 경로와 예외의 글을 텔레그램으로 보내지 않고, 긴 까닭이 승인 글의 길이 한도(13.5.1)를 넘겨 그날을 막지 않게 하기 위해서다. 이름을 찾지 못하면 `까닭은 목표 서비스의 로그에 있음`이다. 온 글은 목표 서비스의 로그에 남는다. 이 줄은 매매 이미지가 만들므로 매매 컨테이너도 새 이미지여야 보인다.
- `none`으로 바꿀 때는 이 덧붙임 구성을 함께 뺀다. 두면 목표 서비스가 뜨지 않아 종목을 팔지 못한다.
- 켜기 앞에 시간과 메모리를 실제 자료로 한 번 잰다(실험 설계 5.6.2). 컨테이너의 한도는 `ROBOFRAMEWORK_TARGETS_MEMORY`(기본 `6g`)다.

#### 13.7.5 가리키는 파일로 목표 만들기(켤 때만)

운용 시도의 번호 대신, 한 달마다 다시 배운 정책과 굳힌 1층을 함께 가리키는 파일 하나로 목표를 만든다(M6-T4의 단계 3, [다시 학습 설계 9.2](EngineRetrain.md#92-단계-3-시도-번호에서-넘어가는-법), 명령은 [실험 설계 5.6.4](Experiments.md#564-가리키는-파일의-1층과-정책)). **처음은 꺼져 있고 켜는 것은 사람이다.** [POLICY_POINTER_ENV](../../../src/roboframework/services/targets.py#POLICY_POINTER_ENV)가 비었으면 부르는 명령, 결과 파일, 승인 글이 앞과 같다. 기본 구성에는 빈 변수 한 줄만 는다.

- **넘기는 것**: `--policy-pointer <live 폴더> --allocation-dir … --models-dir …`(`AllocationSettings`). `--attempt`, `--allocation`, `--roll-start`는 넘기지 않는다. 운용 시도 기록 폴더는 정책이 나온 시도를 확인하려고 계속 쓴다. 모델 폴더도 꼭 있어야 한다. 모든 날로 다시 배우기(13.7.4)와 함께 켤 수 있고, 그때는 가리키는 파일의 1층이 굳힌 번호를 대신한다.
- **함께 설정하면 띄울 때 `2`다**: `ROBOFRAMEWORK_ALLOCATION_TRIAL`, `ROBOFRAMEWORK_ALLOCATION_START`, 번호가 든 `ROBOFRAMEWORK_TARGETS_ATTEMPT`. 어느 쪽을 쓰려는지 알 수 없으므로 고르지 않는다.
- **`ROBOFRAMEWORK_TARGETS_ATTEMPT=none`만은 이긴다.** 가리키는 파일을 읽지 않고 현금 목표를 낸다. 13.7.4와 같은 까닭으로, 다른 설정이 틀렸다고 보유를 팔지 못하는 일을 막는다. **`none`으로 바꿀 때는 이 덧붙임 구성과 모든 날로 배우는 구성을 함께 뺀다.** 두면 `live` 폴더나 장부가 없을 때 컨테이너가 뜨지 않아 종목을 팔지 못한다. `ROBOFRAMEWORK_POLICY_POINTER`는 남아 있어도 막지 않는다.
- **띄울 때 보는 것**: 폴더가 있고 그 안의 `current.json`을 읽을 수 있어야 한다. 아니면 `2`다. 빈 자리나 틀린 폴더, 주인이 달라 읽지 못하는 것을 07:30 전에 안다. 내용은 목표 명령이 날마다 본다. 깨졌거나 정책과 맞지 않으면 그날은 `no_policy`로 `failed`이고, 앞의 정책이나 번호로 바꾸지 않는다. 이때만 결과 파일에 `"reason": "no_policy"`가 더 적혀, 매매 서비스의 알림에 되돌리기 버튼이 달린다(14.8.4).
- **덧붙임 구성을 빼먹으면 뜨지 않는다.** 기본 구성은 `.env`의 `ROBOFRAMEWORK_POLICY_POINTER`를 호스트의 경로 그대로 넘긴다. 붙이지 않은 컨테이너에는 그 경로가 없으므로 이 변수의 이름과 빠진 구성을 말하고 `2`다. 덧붙임 구성은 같은 변수를 `/policy`로 바꾼다. 운용 시도 구성만 빼먹으면 운용 시도 기록 폴더가 없어 역시 `2`다. 빈칸이면 켜지 않은 것이다.
- **시작 로그**: `layer 1 and the policy: the policy pointer (attempt 33, policy of 2027-01)`([pointed_text](../../../src/roboframework/services/targets.py#pointed_text)). 내용을 읽을 수 없거나(깊게 겹쳐 읽지 못하는 것도) 달이 없는 달(`2027-13`)이면 `(unreadable)`이다.
- **결과를 한 번 더 본다.** 켰으면 `allocation.source`가 `"deployed"`인 목표만, 껐으면 그것이 아닌 목표만 `done`이다. 켰을 때는 `full_history` 칸이 있는지도 설정과 맞아야 한다. 아니면 `failed`이고 매매 서비스는 그날 주문하지 않는다. 이 검사는 결과 파일을 쓰는 목표 서비스가 한다. 매매 서비스는 `done`만 받는다.
  - 굳힌 1층과 가리키는 파일의 1층은 번호가 같을 수 있다. 3층 번호 없이 되돌린 날에 그날 파일이 남아 있으면 목표 명령은 번호가 같다고 그대로 돌려준다. 그래서 `source`를 본다.
  - 운용 시도도 가리키는 파일도 쓰지 않는 서비스는 `allocation` 칸이 있는 목표를 받지 않는다. 운용 시도의 번호로 만든 그날 파일이 남아 있어도 목표 명령은 같은 까닭으로 그대로 돌려주기 때문이다. 글은 `운용 시도를 쓰지 않는데 운용 시도로 만든 목표`다. 번호를 준 서비스는 앞과 같다(다른 번호의 파일은 목표 명령이 거절함).
  - 까닭의 글은 `가리키는 파일의 정책으로 만들지 않은 목표`와 `가리키는 파일을 껐는데 그 정책으로 만든 목표`다. 띄울 때 그런 파일이 이미 있으면 시작 로그에도 경고한다.
- **승인 글**: `목표: 다시 배운 강화학습 정책(2027-01의 것, 운용 시도 7번의 설정)으로 정했다(<포트폴리오> <비중>, …, 현금 <비중>).` 달은 `allocation.deployed.month`다. 있는 달의 `YYYY-MM`이 아니면 `어느 달의 것인지 모름`이라 적는다. 운용 시도의 번호로 만든 목표의 글은 그대로다. 매매 이미지가 만드는 글이라 매매 컨테이너도 새 이미지여야 한다. 옛 이미지는 `강화학습 운용 시도 7번으로 정했다`라 적는다.
- **컨테이너**: 덧붙임 구성 [deploy/compose.trading.policy-pointer.yaml](../../../deploy/compose.trading.policy-pointer.yaml)이 호스트의 `ROBOFRAMEWORK_POLICY_POINTER`(다시 학습 폴더의 `live`)를 목표와 매매 컨테이너의 `/policy`에 읽기 전용으로 붙이고 두 컨테이너에 그 변수를 준다. 매매 컨테이너는 지난달의 묶음을 굳힐 때(13.13) 다시 배운 정책의 폴더(`policies/<이름>`)로 견줌의 답을 찾는 데만 쓴다. 이 구성을 주지 않으면 두 컨테이너가 앞과 같다. **폴더째 붙인다.** 파일 하나를 붙이면 바꿔 넣은 새 파일이 보이지 않는다. 다시 학습 폴더의 다른 것(`work`, `shadow`, `reports`, `requests`)은 붙이지 않는다. `live`의 주인은 `ROBOFRAMEWORK_COLLECTION_USER`와 같아야 읽힌다.

**넘어가는 차례**(사람이 한다. 다시 학습 설계 9.2의 1~4로 정책을 등록한 뒤).

1. 목표와 매매 이미지를 이 설정을 아는 코드로 만든다(13.7.3의 3처럼). **옛 목표 이미지는 이 변수를 모른다.** 번호를 비운 채 띄우면 아무 말 없이 순위 1위와 고정 규칙으로 목표를 만든다.
2. 그날 주문이 끝난 뒤의 저녁이나 쉬는 날에, `.env`의 `ROBOFRAMEWORK_ALLOCATION_TRIAL`, `ROBOFRAMEWORK_ALLOCATION_START`, `ROBOFRAMEWORK_TARGETS_ATTEMPT`를 비우고 `ROBOFRAMEWORK_POLICY_POINTER`를 적는다. 비우기 앞의 세 값은 되돌릴 때 쓰게 적어 둔다.
3. 지금 쓰는 덧붙임 구성(운용 시도 구성을 포함해)을 모두 주고 `-f deploy/compose.trading.policy-pointer.yaml`을 더해 `up --no-build --detach --wait targets trading`으로 다시 띄운다.
4. `logs targets`에서 `the policy pointer (attempt …, policy of …)`를 본다. 뜨지 않고 `ROBOFRAMEWORK_POLICY_POINTER`를 말하면 덧붙임 구성을 빼먹은 것이다. `the top of the ranking each day`가 보이면 옛 이미지이거나 `.env`에 적지 않은 것이다. **07:30 전에 고친다.** 그대로 두면 고정 규칙의 목표가 만들어지고, 이때 막는 것은 이 로그와 승인 글뿐이다.
5. 다음 거래일의 승인 글에서 `다시 배운 강화학습 정책(<달>의 것`을 본다.

그 뒤로도 매매 구성을 띄울 때마다 이 덧붙임 구성을 함께 준다.

**되돌리는 차례**: `.env`의 세 값을 앞의 것으로 되돌리고 `ROBOFRAMEWORK_POLICY_POINTER`를 비운다. 이 덧붙임 구성을 뺀 채 같은 때에 다시 띄운다. 변수나 덧붙임 구성을 남기면 번호와 함께 있어 `2`로 뜨지 않으므로 바로 안다.

**이미지까지 옛것으로 되돌릴 때는 그날의 목표 파일을 먼저 치운다.** 옛 이미지는 `source`를 모른다. 가리키는 파일로 만든 그날 파일이 남아 있으면 1층과 운용 시도의 번호가 같다고 그대로 받아, 되돌린 정책이 아닌 것으로 주문한다. **그날 매매하려면 아래를 개장(09:00) 앞에 끝낸다.** 늦으면 5의 뒷부분대로 다음 거래일부터다.

1. 목표와 매매 컨테이너를 멈춘다(새 이미지가 도는 동안 치우면 다시 만들 수 있음).
2. 그날 상태 파일(`<계좌 폴더>/service/days/<날짜>.json`)에 `order`가 있으면 그날은 치우지 않는다. 주문이 이미 나갔다. 결과 파일이 있어 옛 이미지도 그날은 다시 만들지 않는다. 3을 건너뛴다.
3. 주문 전이면 `<목표 폴더>/<날짜>.json`, `<목표 폴더>/service/<날짜>.json`, 그날 상태 파일을 있는 대로 모두 다른 곳으로 옮긴다. 앞의 둘만 옮기면 매매 서비스가 받아 둔 목표로 주문한다. 앞 날들의 파일은 그대로 둔다. **셋의 이름이 모두 `<날짜>.json`이라 한 폴더로 그대로 옮기면 서로 겹친다.** 아래처럼 이름을 달리해 하나씩 옮긴다. 두 폴더는 호스트의 자리로 바꿔 적는다.

   ```sh
   day=2027-02-01                       # 그날(한국 날짜)
   targets=/<목표 폴더>; account=/<계좌 폴더>
   aside=$(mktemp -d "$HOME/removed-targets-$day.XXXX")
   mv -n "$targets/$day.json"              "$aside/targets-$day.json"
   mv -n "$targets/service/$day.json"      "$aside/result-$day.json"
   mv -n "$account/service/days/$day.json" "$aside/state-$day.json"
   ls -l "$targets/$day.json" "$targets/service/$day.json" "$account/service/days/$day.json"   # 셋 다 없다고 나와야 한다
   ls -l "$aside"                       # 있던 것이 모두 여기 있어야 한다
   ```

   처음부터 없던 파일은 `mv`가 없다고 말한다. 그것은 괜찮다. 첫 `ls`에 하나라도 남아 있으면 4로 가지 않는다.
4. `.env`를 위와 같이 되돌리고, 옛 이미지로 이 덧붙임 구성 없이 두 컨테이너를 띄운다.
5. 07:30과 건너뛰기 기준 사이면 그날 목표를 다시 만든다. 승인 글의 `운용 시도 <번호>번`이 되돌린 번호인지 본다. 시각이 지났으면 그날은 주문하지 않고 다음 거래일부터다.

**넘어가거나 되돌리는 날**에 목표와 주문은 하루에 한 번뿐이다.

| 다시 띄운 때 | 그날 |
| --- | --- |
| 07:30 전 | 새 설정으로 한 번 만든다 |
| 결과가 `done`이나 `failed`인 뒤 | 다시 만들지 않는다. 이미 만든 목표로 승인을 묻고 주문한다. 시작 로그가 경고한다. 새 설정은 다음 거래일부터다 |
| `waiting`인 동안(13.7.2) | 거부된 명령은 파일을 쓰지 않았으므로, 새 자료가 오면 새 설정으로 만든다 |
| 만드는 중 | 멈춘 명령은 결과를 남기지 않는다. 목표 파일이 아직 없으면 새 설정으로 만든다. 이미 있으면 다른 설정의 파일이라(운용 시도로 만든 파일을 운용 시도 없이 만난 때도) `failed`이고 그날은 주문하지 않는다. 그날 매매하려면 13.7.1처럼 목표 파일과 결과 파일을 치운다 |

믿는 코드가 가리키는 파일을 바꾸는 것도 같다. 그날 결과가 있으면 다음 거래일부터 쓰인다.

#### 13.7.6 정한 계좌의 목표만 쓰기(켤 때만)

[실전 절차 설계 4.2](EngineLive.md#42-틀린-계좌로-주문하는-길을-막는-검사)의 첫 검사 가운데 서비스의 몫이다(M7-T4의 1단계). `ROBOFRAMEWORK_ACCOUNT`([ACCOUNT_ENV](../../../src/roboframework/services/targets.py#ACCOUNT_ENV))에 계좌의 이름(`paper`, `live`)을 정하고 [chosen_account](../../../src/roboframework/services/targets.py#chosen_account)가 읽는다. **정하지 않으면** 명령의 인자, 파일, 글이 이 절이 없을 때와 바이트까지 같다. 저장소의 구성 파일은 이 변수를 넘기지 않으므로 `.env`에 적어도 꺼져 있다.

- **목표 서비스**는 목표 명령에 `--account <이름>`을 더하고([실험 설계 5.6](Experiments.md#56-그날의-목표-비중)), 결과 파일에는 `done`, `failed`, `waiting` 모두 `account`를 적는다. 명령이 `2`로 끝나거나 죽으면 출력이 없으므로, 명령의 답이 아니라 자기가 정한 이름을 적는다.
- **받은 목표 파일**의 맨 바깥 `account`가 정한 이름과 다르면 `failed`다(`목표 파일이 다른 계좌(live)의 것임(정한 계좌는 paper)`). 매매 서비스가 그 까닭을 알리고 그날 주문하지 않는다.
- **매매 서비스**는 목표 서비스를 믿지 않고 결과 파일과, 미리 보기와 주문에 쓸 **사본**을 따로 본다. 틀리면 미리 보기도 승인 요청도 없이 `목표를 만들지 못해 오늘은 주문하지 않는다`로 끝낸다. 미리 보기를 부르기 바로 앞에도 사본을 다시 본다. 주문 명령은 같은 변수를 환경 변수로 물려받아 한 번 더 본다([주문 구성 요소 설계 8.1](EngineTrading.md#81-정한-계좌)).

견주는 규칙은 두 서비스가 [another_account](../../../src/roboframework/services/targets.py#another_account) 하나를 쓴다.

| 정한 계좌 | 이름이 없는 파일 | `paper` | `live` | 다른 값, `null` |
| --- | --- | --- | --- | --- |
| 정하지 않음, `paper` | 받음(이름을 정하기 앞에 만든 그날 파일) | 받음 | 거절 | 거절 |
| `live` | 거절 | 거절 | 받음 | 거절 |

- **주문 명령이 멈춘 때.** 주문 명령은 목표, 주문 기록, 증권사 연결의 계좌를 견주어 틀리면 상태 `wrong_account`(종료 코드 `1`)로 멈춘다. 주문 결과 알림에 [WRONG_ACCOUNT_TEXT](../../../src/roboframework/services/trading.py#WRONG_ACCOUNT_TEXT)와 볼 곳을 적고, 승인하는 날의 미리 보기가 이 까닭으로 실패해도 같은 말로 적는다.
  - 되풀이해 부르지 않는다. 승인하는 날은 미리 보기에서 그날을 끝내고, 목록 날은 주문 명령을 한 번 부른 뒤 `done`으로 적는다. 다시 켜도 그날은 부르지 않는다. 고치지 않으면 다음 거래일에 다시 한 번 알린다.
  - 장 마감 뒤의 체결 적기도 같은 까닭으로 실패하면 정한 횟수(13.8)만 다시 하고 한 번 알린다.
- **실전에서만 보는 검사에 걸린 때**(`live_refused`, 종료 코드 `1`, [주문 구성 요소 설계 8.2](EngineTrading.md#82-실전에서만-보는-것))도 같은 자리에 [LIVE_REFUSED_TEXT](../../../src/roboframework/services/trading.py#LIVE_REFUSED_TEXT)를 적고, 명령이 준 까닭의 메시지를 함께 보인다. 주문을 내는 도중에 걸릴 수 있으므로 낸 주문이 없다고 적지 않는다. 허가가 없으면 미리 보기부터 여기에 걸려 그날은 주문 없이 끝난다.
- **자동 투자 스위치**(13.10)를 읽고 쓸 때 정한 계좌를 함께 넘긴다. 파일이 없으면 모의는 켜짐, 실전은 꺼짐이고, 실전은 텔레그램으로 켤 수 없다.
- 정하지 않은 때도 모의로 보고 `live`의 것을 거절한다. 지금 배포에는 그런 파일이 없다.
- 두 서비스 가운데 하나만 `paper`로 정해도 그날이 이어진다. 켜는 차례를 맞추지 않아도 된다.
- **다른 계좌의 결과를 덮지 않는다.** 그날 결과 파일이 다른 계좌의 것이면 목표 서비스는 기다리는 것(`waiting`)이라도 다시 만들지 않고 둔다. 계좌마다 목표 폴더가 따로여야 하며, 띄울 때 오늘의 파일이 다른 계좌의 것이면 시작 로그에 경고한다.
- **`live`인 목표 서비스**([LiveTargetsSettings](../../../src/roboframework/services/targets.py#LiveTargetsSettings))는 `--attempt`, `--allocation`, `--policy-pointer` 대신 `--live <실전의 가리키는 폴더>`를 넘긴다. 무엇으로 만들지는 그 폴더의 `current.json`만 정한다. 완화 경로의 `pilot` 포인터는 `soft_pilot` 출처의 실전 목표를 받는다. [목표 서비스 시험](../../../tests/unit/roboframework/services/test_targets_service.py#test_the_target_service_knows_the_soft_live_pointer)
  - 가리키는 폴더([LIVE_POINTER_ENV](../../../src/roboframework/services/targets.py#LIVE_POINTER_ENV)), 장부([LIVE_LEDGER_ENV](../../../src/roboframework/services/targets.py#LIVE_LEDGER_ENV)), 운용 시도, 모델, 1층 확인, 홀드아웃의 폴더가 모두 있어야 한다. 목표 폴더는 꼭 적는다(기본은 모의의 것). 1층이나 3층을 정하는 다른 변수가 있거나 목표 폴더가 모의의 것이면 `2`다.
  - `current.json`이 아직 없어도 뜬다. 그날은 `no_policy`로 실패하고 까닭을 결과 파일에 적는다.
  - 목표 파일의 `pointer.kind`(`policy`, `rule`, `cash`)가 없거나, 현금이라면서 종목이 있거나, 현금이 아닌데 1층이 없으면 `failed`다.
- **`live`인 매매 서비스가 뜨기 앞에 보는 것**은 13.15.1에 있다. 걸리면 까닭을 로그에 남기고 `2`로 끝난다. 알림을 두는 고리보다 앞이라 **텔레그램으로는 알리지 않는다.** 아침에 승인 요청이 오지 않으면 `docker compose … ps`의 `Restarting`과 로그를 본다.

#### 13.7.7 모의 보유 종목의 분석 자료

모의 전용 [덧붙임 구성](../../../deploy/compose.trading.paper-holdings.yaml)으로 보유 분석을 켜면 매매 서비스가 장 마감 체결 적기 뒤 모의 계좌를 한 번 읽어 국내 주식의 종목 코드와 조회 시각만 담은 `paper_holdings.json`을 `<모의 계좌 폴더>/service/paper-holdings`에 바꿔 넣는다. 도입할 때 진짜 하위 폴더를 미리 만들고 매매 서비스의 사용자에게 읽기와 쓰기를 준다. 해당 경로가 다른 폴더나 링크를 가리키지 않는지 확인한다. 실제 장부, 키, 보유 수량, 평가액은 목표 서비스와 공유하지 않는다. 조회·저장에 실패한 보유 자료는 그날의 정산 결과와 별도로 기록한다.

덧붙임 구성의 두 서비스는 `ROBOFRAMEWORK_PAPER_HOLDINGS_DIR`에 컨테이너 안 경로를 받는다. 목표 서비스는 `<모의 계좌 폴더>/service/paper-holdings`만 읽기 전용으로 붙이고 `--paper-holdings-file`에 이 파일을 준다. 자료를 비교하는 시각은 목표의 기준 종가일이다. 기준 종가일 모의 조회를 읽을 수 없으면 분석에 사유를 남기고 평소대로 목표를 만든다. 같은 날의 기존 목표는 그대로 쓰며 그 파일을 다시 만들지 않는다. [보유 종목 추가 예측](Experiments.md#567-모의-보유-종목의-추가-예측)

`ROBOFRAMEWORK_PAPER_HOLDINGS_APPLY=on`을 모의 목표 서비스에 따로 주면 `--apply-paper-holdings`를 더해 판 2의 주문 목표를 만든다. 기본값은 `off`다. 전용 보유 폴더와 유효한 3층 설정이 필요하고 기존 승인 사본은 보존한다. 새 판을 쓸 때는 매매 서비스가 판 2를 읽을 수 있는지 먼저 확인하고, 장 마감 보유 파일을 기준 종가일에 확보한 뒤 다음 회차에 적용한다. 읽을 수 있는 보유 파일이 없으면 그날 새 목표를 만들지 않는다.

[보유 자료 모듈](../../../src/roboframework/trading/paper_holdings.py)은 [조회 시각과 종목 코드](../../../src/roboframework/trading/paper_holdings.py#PaperHoldings), [파일 위치 설정](../../../src/roboframework/trading/paper_holdings.py#paper_holdings_path), [저장](../../../src/roboframework/trading/paper_holdings.py#publish_paper_holdings), [읽기](../../../src/roboframework/trading/paper_holdings.py#read_paper_holdings)를 맡는다. [증권사 응답 시험](../../../tests/unit/roboframework/broker/test_kis.py#test_paper_export_requires_explicit_empty_positions)은 온전한 빈 보유 목록과 응답 누락을 가른다. [명령 시험](../../../tests/unit/roboframework/trading/test_cli.py)은 보유 코드와 조회 시각만 저장하는지, 다른 계좌·경로를 거부하는지, 잘못된 파일이나 링크를 읽지 않는지 본다.

#### 13.7.8 전환기 반반 합산 목표 만들기(켤 때만)

환경 변수 `ROBOFRAMEWORK_TRANSITION_CONFIG`가 비어 있으면 단일 모델 100% 기존 동작 그대로다. 사람이 명시적으로 전환기 설정 파일(`roboframework.transition-blend` 판 1)을 지정하면 [targets_transition.py](../../../src/roboframework/services/targets_transition.py)가 동작한다(`E3278`, `S85`).

- **설정 파일**: `start_day`, `until_day`(최대 93일), `new_share`(0과 1 사이, 기본 `0.5`), `old`/`new`(각각 1층 `attempt`와 선택적 `allocation_trial`·`allocation_start`·`policy_pointer`), 선택적 `account_value_won`(2,000만 원 미만이면 경고만 로그·결과에 기록).
- **기간 밖 처리**: `start_day` 전이면 단일 모델 기본 경로로 두고, **`until_day`가 지나면 자동으로 100% 전환하거나 되돌리지 않고 실패(`status: failed`)로 멈춰 사람이 결정하게 한다.**
- **합산 실행**: 임시 폴더 둘(`.transition-old`, `.transition-new`)에 각각 `roboframework.experiments targets`를 불러 두 목표 문서를 만든 뒤 [blend_target_documents](../../../src/roboframework/trading/transition_blend.py#blend_target_documents)로 합산해 `<targets_dir>/<날짜>.json`에 원자적으로(`0600`) 쓴다. 임시 폴더는 항상 지운다.
- **거절**: `ROBOFRAMEWORK_TARGETS_ATTEMPT=none`(현금 전용일)과 함께 켜는 것, 링크 파일, 판·날짜·계좌 불일치는 거부한다.
- **시험**: [test_targets_transition.py](../../../tests/unit/roboframework/services/test_targets_transition.py).

### 13.8 투자 이력 올리기

거래일마다 장이 끝난 뒤 매매 서비스가 그날 체결을 주문 기록에 적고 투자 이력을 회원 계정의 Supabase에 올린다(E976, E978). 두 일 모두 주문 명령의 하위 명령을 새 프로세스로 부르기만 한다([주문 구성 요소 설계 9절](EngineTrading.md#9-명령)). 올리기는 기록을 남기는 일이라 **주문, 결과 알림, 다음 날 매매를 막거나 늦추지 않는다.**

**모의 체결 확인**(I103). 모의 주문 단계가 끝나고 30분이 지난 뒤부터 정규장 마감(15:30) 전까지 `trading fills --date <날짜>`를 자동으로 한 번만 맡긴다. 당일 기본 회차가 보낸 증권사 주문 번호가 모의의 주문 기록이나 당일 결과에 있어야 한다. 이 구간에 다시 켜면 아직 시도하지 않은 경우만 실행한다. 시도를 먼저 상태 파일에 기록한 뒤 별도 스레드에서 20초 한도로 부르고, 멈춤 신호에 끊는다. 접수 때의 상태와 주문 결과 파일은 그대로 두고, 증권사가 확인한 새 누적 체결만 주문 기록에 적는다. 빈 응답, 부분 체결, 오류 모두 주문 실패를 뜻하지 않는다. 자동 조회의 실패는 로그에만 남긴다.

- 텔레그램의 `/fills`도 당일 제출 주문이 있을 때 같은 조회를 맡기고, 확인 결과나 조회하지 않은 까닭을 알린다(14.4). 다른 날의 요청, 휴장일, 주문 근거가 없는 날은 조회하지 않는다. 자동 때와 겹치면 한 번의 조회로 답하고, 그보다 일찍 받은 요청은 자동 조회 시각을 앞당기지 않는다. 답을 쓰지 못하면 다음 고리에 답만 다시 쓴다. 처리하던 요청이 남은 채 서비스가 재시작하면 같은 날에는 다시 확인할 수 있으며, 엔진은 적어 둔 체결을 중복 기록하지 않는다. 장 마감 체결 확인과 이력 올리기는 그대로 하며, 그때 모의 조회가 돌아가면 끝난 뒤 다음 고리에 시작한다.

**차례.** 그날 개장 시각 7시간 뒤(`AFTER_CLOSE_DELAY`, 보통 16:00. 정규장 마감 15:30 뒤이고, 늦게 여는 날은 함께 옮겨진다)부터 한 번 시도하는 것은 아래 둘이다.

1. `python -m roboframework.trading fills --date <날짜>`: 증권사의 그날 체결을 주문 기록에 `fill` 줄로 적는다. 여러 번 불러도 두 번 적지 않는다. 문제가 있으면(조회 실패, 모르는 주문) `1`이다. 시간 한도 2분.
2. `python -m roboframework.trading sync --alias <ROBOFRAMEWORK_SYNC_ALIAS>`: 주문 기록을 투자 이력 표에 올린다. 이미 있는 줄은 다시 쓰지 않으므로 다시 불러도 된다. 별칭이 없으면 부르지 않는다(올리기 꺼짐). 1이 실패해도 부른다. 체결을 올릴 새 표가 없으면 `sync`가 체결만 건너뛰고 그 사실을 알린다(EngineTrading.md 9.7). 시간 한도 5분.

- **시도와 다시 하기**: 둘 다 `0`(별칭이 없으면 1만 `0`)이면 그날 단계는 `done`이다. 아니면 30분(`AFTER_CLOSE_RETRY`) 뒤에 다시 한다. 1이 이미 `0`이었으면 다시 부르지 않는다. 시도는 하루 4번(`AFTER_CLOSE_ATTEMPTS`)까지이고, 22:00(`AFTER_CLOSE_END`)이 지나면 새로 시작하지 않는다. 다음 날 07:30의 목표 단계와 겹치지 않게 하기 위해서다.
- **다시 하지 않는 실패**: 올리기의 표준 오류에 `run sign-in first`가 있으면(로그인하지 않음, 세션이 풀림) 다시 해도 같으므로 바로 `failed`이다. 올리기가 `2`(설정 오류. 주소나 공개 키가 없음 등)여도 바로 `failed`이다.
- **알림은 하루 한 번**: 그날 단계가 `failed`가 될 때만 텔레그램 보낼 함에 둔다. 시도마다 알리지 않는다. 상태 파일에 적으므로 다시 켜도 다시 알리지 않는다. 주문, 결과 알림과 다른 글이다.
  - 로그인이 풀림: `[매매] <날짜> 투자 이력을 올리지 못했다: 회원 로그인이 풀렸다. 서버에서 다시 로그인한 뒤에는 다음 거래일에 함께 올린다.`와 아래 다시 로그인 명령
  - 그 밖: `[매매] <날짜> 장 마감 뒤 기록을 마치지 못했다(<n>번 시도). 주문과 다음 날 매매는 그대로 한다.`와 `체결 적기: <까닭>`, `올리기: <까닭>` 가운데 실패한 줄. 까닭은 표준 오류의 마지막 줄(없으면 종료 코드)이다. 체결 적기가 틀린 계좌라고 멈췄으면(13.7.6) 둘째 문장 대신 `고치지 않으면 다음 날 매매도 멈춘다. 계좌 폴더와 ROBOFRAMEWORK_ACCOUNT를 본다.`를 적고, 까닭은 `주문 기록이나 증권사 연결이 정한 계좌의 것이 아니다`다. 다음 날의 주문 명령도 같은 까닭으로 멈추기 때문이다.
- **막지 않는다**: 이 단계는 주문 단계의 뒤, 같은 순서 안에서만 한다(30초마다 도는 고리). 장중에는 시작하지 않고, 명령마다 시간 한도가 있으며, 멈춤 신호에 끊는다(다시 부르면 이어 한다). 서비스 안의 예외도 이 단계에서 잡아 로그만 남긴다. 주문 단계의 상태와 다른 필드(`after_close`)에 적으므로 그날의 주문과 다음 날의 단계에 쓰이지 않는다.
- **빠진 날**: 서비스가 꺼져 있던 날의 체결은 따로 적지 않는다(필요하면 손으로 `fills --date`). 올리기는 주문 기록 전체를 올리므로 다음 거래일의 올리기가 빠진 날도 함께 올린다.

**설정과 키.**

| 무엇 | 어디서 | 컨테이너 |
| --- | --- | --- |
| 계좌 별칭 | `.env`의 `ROBOFRAMEWORK_SYNC_ALIAS`(비면 꺼짐) | 같은 이름의 환경 변수 |
| Supabase 주소 | `.env`의 `SUPABASE_URL` | 같은 이름의 환경 변수 |
| Supabase 공개 키 | **매매용 키 저장소**의 `SUPABASE_PUBLISHABLE_KEY`(4.1.2), 없으면 `.env`의 같은 이름 | 덧붙임 구성 `compose.trading.secrets.yaml`이 붙인 저장 파일, 또는 환경 변수 |
| 회원 세션 | 계좌 폴더의 `supabase_session.json`([주문 구성 요소 설계 8절](EngineTrading.md#8-계좌-폴더)) | `/trading/supabase_session.json`. 경로 변수를 주지 않고 계좌 폴더의 것을 그대로 쓴다 |

**매매용 키 파일을 다시 만드는 명령**(공개 키를 더할 때. 저장소 루트에서 리드가 한다). 먼저 기존 저장소에 공개 키를 넣고(값은 숨긴 입력으로 받는다) 매매용 저장 파일을 다시 나눈 뒤 매매 컨테이너를 다시 띄운다.

```sh
uv run python -m roboframework.secrets set SUPABASE_PUBLISHABLE_KEY
uv run python -m roboframework.services split-secrets --to "$HOME/.local/share/roboframework/secrets-trading.json" KIS_PAPER_APP_KEY KIS_PAPER_APP_SECRET KIS_PAPER_ACCOUNT_NO SUPABASE_PUBLISHABLE_KEY SUPABASE_EMAIL SUPABASE_PASSWORD
docker compose --env-file .env -f deploy/compose.trading.yaml -f deploy/compose.trading.secrets.yaml up --build --detach --wait
# 강화학습 목표(3층 운용 정책, 13.7.1)를 켰으면 덧붙임 구성을 더한다
docker compose --env-file .env -f deploy/compose.trading.yaml -f deploy/compose.trading.secrets.yaml -f deploy/compose.trading.allocation.yaml up --build --detach --wait
```

**다시 로그인하는 명령**(세션이 없거나 풀렸을 때. 비밀번호는 숨긴 입력으로 묻는다). 매매 컨테이너와 같은 사용자·폴더로 돌려 세션 파일이 계좌 폴더에 주인만 읽는 파일로 남게 한다.

```sh
docker compose --env-file .env -f deploy/compose.trading.yaml -f deploy/compose.trading.secrets.yaml run --rm --entrypoint python trading -m roboframework.trading sign-in --email <회원 이메일>
```

- 실전 계좌의 이력은 올리지 않는다(올리기 명령이 모의 계좌만 올린다. EngineTrading.md 9.7). 증권사에는 체결 조회만 하고 주문하지 않는다.
- 확인하지 못한 것: 실제 Supabase로 올리는 것과 컨테이너 안의 다시 로그인(리드가 한다). 테스트는 가짜 명령으로 차례와 실패 처리만 본다(7.1).

#### 13.8.1 모의매매 결과 확인

[paper_check](../../../src/roboframework/services/paper_check.py)의 `python -m roboframework.services paper-check --day YYYY-MM-DD --phase order|close --trading-dir <모의 계좌 폴더>`는 그날의 상태·목표 사본·주문 기록을 읽는다. `--market-days`로 서비스와 같은 달력 파일을 지정한다. 기본은 `ROBOFRAMEWORK_MARKET_HOLIDAYS` 값이나 `deploy/market-days-kr.json`이다. 주문 전에 필요한 승인 날짜 수는 `--approval-days`로 지정한다. 기본은 `ROBOFRAMEWORK_APPROVAL_DAYS` 값이나 3이다. 실전 계좌 표식이나 실전 계좌 장부를 발견하면 멈춘다. 계좌 기록의 실제 위치가 지정한 계좌 폴더 밖이면 그 파일을 읽지 않는다.

- `order`는 이전 승인 일수, 이번 날 `approval_needed=false`, 새 승인 흔적 유무와 목표 사본 SHA-256을 확인한다. 목표 사본은 지정한 계좌 폴더 아래 `service/targets/<날짜>.json`에서 읽는다. 그날 `-daily` 회차의 시작·종료를 각각 한 번 확인한다. 시작은 개장 1분 이후이며 개장 뒤 30분이 지나기 전이어야 한다. 제출·접수의 고객 주문 식별자와 접수의 증권사 주문 식별자가 겹치면 실패다. 정상 종료에서는 제출과 접수, 장부의 접수 수와 회차가 끝날 때의 수, `results/<날짜>-daily.json`의 주문을 대조한다. 시험 회차와 다른 계좌·날짜의 결과는 인정하지 않는다. 재시작으로 결과 파일이 `already_ran`이면 원래의 단일 회차와 접수 기록을 장부에서 확인한다. 주문 0건으로 정상 종료한 날, 안전 조건으로 주문을 건너뛴 날, 제출 결과를 확인하지 못한 날을 구분한다. 달력의 휴장일은 주문 기록이 없을 때 건너뜀으로 표시한다.
- `close`는 `after_close`의 정산, `fills`, `sync`를 따로 판정한다. 당일 개장 7시간 뒤부터 기록된 완료와 각 명령의 종료 코드 `0`을 함께 확인하면 통과다. 진행 중인 시도의 실패 코드는 그 단계에 표시하고 다음 기록을 기다린다. 이력 동기화 꺼짐·건너뜀과 성공을 구분한다. 결과는 저장한 서비스 상태를 나타낸다. 증권사나 이력 서버의 현재 상태와 대조할 때는 별도 조회 결과를 함께 본다.
- [run_cli](../../../src/roboframework/services/paper_check.py#run_cli)는 즉시 한 번 판정한다. 기록이 없거나 읽기 실패, 주문·정산 실패이면 파일을 다시 읽는다. 대기 간격은 5·10·20·40·60초이고 그 뒤에도 60초를 넘지 않는다. 기본 대기 한도는 300초(`--wait-seconds`, 0이면 한 번만 확인)이며, 남은 시간만 쉰다. 통과, 확인된 주문 건너뜀, 실전 계좌 발견이면 바로 끝난다. 대기 한도에서는 마지막 판정을 그대로 내고 재확인할 시간이 끝났다고 표시한다. `--json`은 날짜, 단계, 종합 결과, 단계별 결과, 판정 횟수, 누적 대기 시간과 대기 한도 도달 여부를 출력한다. 출력에는 계좌·주문 번호나 파일의 원문을 넣지 않는다. 이 명령의 재확인은 파일 읽기이며 주문 제출·체결 조회·이력 업로드나 파일 쓰기를 하지 않는다.
- 저녁 서비스가 다시 시도할 때까지 확인하려면 `--phase close --wait-seconds 2100`으로 파일 확인을 최대 35분 동안 이어 갈 수 있다. 저녁 서비스의 다시 시도 간격은 위 13.8의 30분이다.
- [test_paper_check](../../../tests/unit/roboframework/services/test_paper_check.py)는 가짜 날짜·장부·마감 상태로 각 판정과 다시 읽기를 확인한다.

### 13.9 회원 로그인 확인

투자 이력을 올리는 회원 계정의 로그인을 매매 서비스가 날마다 확인하고, 저절로 고치지 못한 때만 텔레그램으로 알린다(S61). 다시 로그인하는 일은 주문 명령의 `python -m roboframework.trading check-session --json`이 한다([주문 구성 요소 설계 9.7절](EngineTrading.md#9-명령)). 매매 서비스는 그 명령을 새 프로세스로 부르고 결과를 적고 알리기만 한다. 구현은 [session_check](../../../src/roboframework/services/session_check.py)이다. **이 확인이 실패하거나 느려도 주문, 승인 요청, healthcheck는 그대로다.**

**부르는 때.** 올리기가 켜졌을 때(`ROBOFRAMEWORK_SYNC_ALIAS`가 있을 때)만 하루 두 번 부른다. 시간 한도는 60초(`SESSION_CHECK_TIMEOUT`)이고 멈춤 신호에 끊는다.

1. **아침**(`MORNING_CHECK_TIME`, 07:40): 승인 요청(08:00) 전이다. 거래일이 아닌 날(주말, 휴장일)에도 이 때에 한 번 부른다. **따로 된 스레드에서** 불러 매매의 차례(목표, 승인 요청, 주문)가 이 명령을 기다리지 않는다. 그날 이미 했으면(상태 파일의 `morning`) 다시 켜도 다시 부르지 않는다. 멈춤 신호에 끊긴 확인은 한 것으로 세지 않는다(다음에 켤 때 다시 한다). 스레드를 띄우지 못하면 로그에 예외의 종류만 적고 그날은 아침 확인을 건너뛴다(30초마다 되풀이하지 않는다, 올리기 전 확인은 그대로 한다).
2. **올리기 전**: 장 마감 뒤 단계(13.8)의 그날 첫 시도에서 `fills` 다음, `sync` 앞에 부른다. 이 단계는 주문이 끝난 뒤라 같은 고리에서 부른다. **아침 확인이 아직 도는 중이면** 장 마감 뒤 단계를 다음 tick(30초 뒤)으로 미룬다. 저녁에 처음 켜면 두 확인이 같은 tick에 시작되어 같은 알림이 두 번 나가기 때문이다. 멈춤 신호에 끊긴 확인은 그날 단계에 적지 않고 그 시도를 세지 않는다.

**결과.** 표준 출력의 JSON에서 `status`를 읽는다([classify](../../../src/roboframework/services/session_check.py#classify)).

| 결과 | 상태 글(`이력 올리기: …`) | 텔레그램 |
| --- | --- | --- |
| `ok`, `renewed` | 정상 | 알리지 않음 |
| `signed_in_again` | 다시 로그인함 | 알리지 않음 |
| `needs_password` | 사람이 할 일: 저장된 비밀번호가 없음 | 하루 한 번. 다시 로그인 명령과 비밀번호를 넣는 명령 |
| `wrong_password` | 사람이 할 일: 저장된 비밀번호가 틀림 | 하루 한 번. 비밀번호를 고치는 명령 |
| `other_user` | 사람이 할 일: 다른 회원의 계정 | 하루 한 번. 계좌 주인으로 로그인하라는 말 |
| `signed_out_by_user` | 사람이 로그아웃함(다시 로그인할 때까지 올리지 않음) | 알리지 않음 |
| `unreachable` | 서버에 닿지 않음 | 이틀 이어지면(다른 날 두 번) 하루 한 번 |
| `not_configured` | 회원 설정이 없음 | 알리지 않음 |
| 시간 한도를 넘음(`timeout`), 읽을 수 없는 출력(`check_failed`) | 확인이 시간 안에 끝나지 않음 / 확인하지 못함 | `unreachable`과 같이 이틀 이어지면 |
| 명령이 없는 옛 판(표준 오류에 `invalid choice`, `unsupported`) | 확인 명령이 없는 옛 판 | 알리지 않음(로그만) |

- 알림 글은 `[매매] 투자 이력을 올릴 회원 계정: <까닭>. 매매는 그대로 한다.`와 할 일 한 줄이다. 사람의 일(`needs_password`, `wrong_password`, `other_user`)이면 `고친 뒤 다음 거래일에 함께 올린다.` 한 줄을 더한다. 같은 까닭은 하루 한 번만 알리고, 상태 파일에 적으므로 다시 켜도 되풀이하지 않는다. 이메일, 비밀번호, 토큰은 글에도 로그에도 넣지 않는다.
- **로그**에는 상태 이름, 종료 코드, 예외의 종류만 적는다. 명령의 표준 오류와 예외의 글은 적지 않는다(회원 서버의 응답이나 값이 섞일 수 있다).
- 그날 아침에 부른 것과 알린 까닭은 **메모리에도** 기억한다. 상태 파일을 쓰지 못해도(로그에 예외의 종류를 적는다) 결과는 그대로 쓰고, 30초마다 다시 부르거나 다시 알리지 않는다.
- **올리기 전의 결과가 사람의 일이면** `sync`를 부르지 않는다(`sync`도 같은 이유로 실패하고, 13.8의 로그인 알림이 겹치기 때문이다). 그날 단계의 `sync`에 `skipped: <결과>`를 적고 실패로 세지 않는다. 사람의 일은 위 표의 `needs_password`, `wrong_password`, `other_user`, `signed_out_by_user`다. 다음 날의 올리기가 빠진 날도 함께 올린다.
- 상태 파일: `<계좌 폴더>/service/session.json`(주인만 읽고 씀, 임시 파일에 써서 바꿈, [SessionStore](../../../src/roboframework/services/session_check.py#SessionStore)). `checked_at`, `status`, `slot`(`morning`, `before_sync`), `morning`(아침에 부른 날), `unreachable_since`(닿지 않은 첫날), `told`(까닭마다 알린 날)다. 깨졌으면 빈 것으로 보고 다시 쓴다.

**상태 보기.** [status_line](../../../src/roboframework/services/session_check.py#status_line)이 상태 파일에서 `이력 올리기: <상태 글> (<날짜 시각> 확인)`을 만든다. 상태 파일이 없으면 `이력 올리기: 아직 확인하지 않음`이다.

- 텔레그램 `/status`의 답 끝에 `[이력 올리기]`로 붙인다(봇 컨테이너는 계좌 폴더를 읽기 전용으로 붙인다, 13.6).
- `python -m roboframework.services status`도 `ROBOFRAMEWORK_TRADING_DIR`이 있으면 끝에 같은 줄을 쓴다.

**저절로 다시 로그인할 비밀번호 넣기**(리드가 저장소 루트에서 한다. 값은 숨긴 입력으로 받는다). 기존 키 저장소에 넣고 매매용 저장 파일을 다시 나눈 뒤 매매 컨테이너를 다시 띄운다.

```sh
uv run python -m roboframework.secrets set SUPABASE_EMAIL
uv run python -m roboframework.secrets set SUPABASE_PASSWORD
uv run python -m roboframework.services split-secrets --to "$HOME/.local/share/roboframework/secrets-trading.json" KIS_PAPER_APP_KEY KIS_PAPER_APP_SECRET KIS_PAPER_ACCOUNT_NO SUPABASE_PUBLISHABLE_KEY SUPABASE_EMAIL SUPABASE_PASSWORD
docker compose --env-file .env -f deploy/compose.trading.yaml -f deploy/compose.trading.secrets.yaml up --build --detach --wait
# 강화학습 목표(3층 운용 정책, 13.7.1)를 켰으면 덧붙임 구성을 더한다
docker compose --env-file .env -f deploy/compose.trading.yaml -f deploy/compose.trading.secrets.yaml -f deploy/compose.trading.allocation.yaml up --build --detach --wait
```

- 확인하지 못한 것: 실제 `check-session`(engine이 만드는 중)과 실제 Supabase. 테스트는 가짜 명령으로 상태마다의 글과 알림, 하루 한 번, 시간 초과, 옛 판, 주문이 늦어지지 않음을 본다(7.1).

### 13.10 자동 투자 스위치

사용자가 자동 투자를 끈 날의 매매 서비스 동작이다(M4-T6). 스위치는 계좌 폴더의 `auto_trading.json`이고 주문 명령이 회차를 시작할 때와 주문마다 본다([주문 구성 요소 설계 6.3](EngineTrading.md#63-자동-투자-스위치)). 매매 서비스는 스위치를 따로 읽지 않고 주문 명령의 종료 코드 `4`(`AUTO_OFF`, [9.5](EngineTrading.md#95-종료-코드))로 안다. 긴급 정지와는 다르다(14.4).

- **시험 회차(확인 요청 단계)가 `4`이면** 확인 요청을 보내지 않는다. 상태 파일에 `confirmation`은 `{"status": "auto_off"}`, `order`는 `{"status": "skipped", "detail": "auto_off"}`로 남겨 **그날을 끝낸 까닭**을 적는다. 그래서 그날 도중에 다시 켜도 승인 없이 진짜 회차를 부르지 않는다(`order`가 이미 정해져 있다).
- **진짜 회차가 `4`이면**(승인이 필요 없는 날, 또는 승인 뒤에 꺼짐) 고장으로 알리지 않는다. `order`는 `{"status": "done", "exit_code": 4, "detail": "auto_off"}`다. 낸 주문이 있으면(도중에 꺼짐) 결과 알림을 `[매매] <날짜> 자동 투자가 꺼져 남은 주문을 내지 않았다.`로 시작해 낸 주문까지 그대로 보낸다. 낸 주문이 없으면 아래의 알림 규칙을 따른다.
- **알림**: `[매매] <날짜> 자동 투자가 꺼져 있어 주문하지 않았다. 켜려면 /auto on 또는 앱에서 켠다.` 꺼진 채로 며칠이 지나도 날마다 알리지 않는다. **끈 첫날**(그 앞의 정해진 날이 자동 투자 꺼짐이 아님)과 **그 뒤 7일마다 한 번**만 알린다. 알린 날은 상태 파일의 `notices`에 `auto_off_told`로 남기고, 다시 켜도 그날 두 번 알리지 않는다. 다음에 알릴지는 앞의 상태 파일들을 거꾸로 보아 정한다([TradingDays.last_auto_off_notice](../../../src/roboframework/services/trading.py#TradingDays.last_auto_off_notice)). 목표가 실패한 날처럼 주문 단계가 정해지지 않은 날은 건너뛰고 센다.
- **그대로 하는 것**: 목표 만들기(13.7)는 꺼져 있어도 그대로 한다(앱과 기록에서 그날의 목표를 볼 수 있게). 장 마감 뒤의 체결 적기와 올리기(13.8)도 그대로 한다.
- **텔레그램 요청 처리**: 매매 서비스는 tick마다, 그날의 단계(확인 요청, 주문)보다 **먼저** 텔레그램 폴더의 요청(14.3)을 본다. 그래서 끄기가 닿은 tick에도 그날의 회차는 부르지만, 스위치가 이미 꺼져 있어 회차가 종료 코드 `4`로 끝난다(위의 규칙대로 주문하지 않음). 주문이나 시험 회차가 **도는 중**이면 매매 서비스가 그것을 기다리느라 요청을 끝난 뒤의 tick에야 본다. 그래서 회차 도중의 텔레그램 끄기는 그 회차의 남은 주문을 막지 못한다. 주문 명령은 주문마다 스위치를 다시 보므로 회차 도중에 남은 주문을 막는 것은 앱(엔진 API)과 명령(`trading auto off`)의 끄기뿐이다. 지금 바로 모든 주문을 막으려면 `/halt`를 쓴다.
  - **끄기를 쓰지 못하는 동안**: 받은 끄기를 스위치에 쓰지 못했거나(아래) 요청 파일을 가져오지 못한 tick에는 확인 요청과 진짜 회차를 부르지 않는다. 목표 받기와 장 마감 뒤 단계(13.8)는 그대로 한다. 풀리면(끄기가 쓰이면) 평소대로 이어 가며 회차는 `4`로 끝난다. 개장 30분 뒤(건너뛰기 기준)까지 풀리지 않으면 그날을 건너뛰어 `order`를 `{"status": "skipped", "detail": "auto_off_unwritten"}`로 적고 `[매매] <날짜> 받은 자동 투자 끄기를 스위치에 쓰지 못한 채 개장 30분 뒤가 지나 오늘은 주문하지 않았다: <까닭>`을 알린다. 받은 끄기를 두고도 주문하지 않기 위해서다. 요청 파일을 가져오지 못해 막힌 때(끄기를 받았는지 모름)는 처음 막힌 tick에 `[매매] 자동 투자 요청을 읽지 못해 풀릴 때까지 확인 요청과 주문을 부르지 않는다. 텔레그램 폴더의 권한을 본다: <까닭>`을 **한 번** 알려 개장 전에 고칠 수 있게 하고(가져오기가 한 번 되면 다시 막힐 때 또 알린다), 건너뛴 날은 `order.detail`이 `auto_request_unreadable`이고 알림은 `[매매] <날짜> 자동 투자 요청을 읽지 못해 개장 30분 뒤가 지나 오늘은 주문하지 않았다: <까닭>`이다. 받은 끄기를 쓰지 못한 때의 첫 알림은 아래의 `끄지 못했다`(요청마다 한 번)다.
  - 요청은 `auto_request.json`을 `.auto_request.taking`으로 옮긴 뒤 읽고, **스위치를 바꾸고 알린 뒤에** 지운다. 옮긴 뒤 서비스가 죽어 `.auto_request.taking`이 남았으면 다음 tick에 그것부터 처리한다(새 `auto_request.json`은 그다음 tick). 그래서 끄기가 사라지지 않는다. 읽지 못하는 요청 파일은 지우고 `[자동 투자] 요청 파일을 읽지 못해 지웠다. 다시 보낸다: <까닭>`을 알린다.
  - **끄기는 언제나 적용한다**. 오래된 것도 버리지 않는다. `set_auto_switch(paths, enabled=False, by="telegram", reason=…, at=지금)` 뒤에 `[자동 투자] 껐다(까닭: …).`를 알리고, 요청 시각이 10분(`AUTO_REQUEST_LIMIT`)보다 오래되었으면 `[자동 투자] 요청이 늦게 닿았지만(<월-일 시:분>) 껐다(…).`로 알린다. 이미 꺼져 있으면 `[자동 투자] 이미 꺼져 있다.`다. 스위치를 쓰지 못하면(`unwritable`) 요청을 지우지 않고 30초마다 다시 하며, `[자동 투자] 끄지 못했다. 30초마다 다시 한다. 지금 막으려면 /halt를 쓴다: <까닭>`을 요청마다 한 번 알린다.
  - **켜기는 셋을 거른다**(켜지 않고 까닭을 알림). (가) 요청 시각이 10분보다 오래됨(매매 서비스나 봇이 꺼져 있던 동안의 것): `[자동 투자] 켜기 요청이 늦게 닿아(<시각>) 켜지 않았다. 다시 보낸다.` (나) 요청 시각이 스위치의 `changed_at`보다 앞섬(그 뒤에 앱이나 명령으로 바꿈): `[자동 투자] 켜기 요청(<시각>)보다 뒤에 <바꾼 곳>에서 바꿔 켜지 않았다.` (다) 요청 시각이 지금보다 1분(`AUTO_REQUEST_SKEW`)을 넘게 뒤(미래): `[자동 투자] 켜기 요청의 시각이 미래라 켜지 않았다.` 이미 켜져 있으면 `[자동 투자] 이미 켜져 있다.`, 실전 계좌에서 켜기(`live_account`)나 쓰지 못함(`unwritable`)이면 `[자동 투자] 바꾸지 못했다: <까닭>`이다. 그 밖에는 `[자동 투자] 켰다.`다.
  - 요청 시각은 봇이 적은 **메시지의 보낸 시각**(텔레그램의 `sent_at`)이다. 봇이 받은 시각이 아니어서, 봇이 꺼져 있던 동안의 메시지는 오래된 것으로 보인다.
- **옛 판과 섞일 때**: 옛 매매 서비스는 확인 요청 단계의 `4`를 모르는 종료 코드로 보아 그날 멈추고 알린다(주문하지 않음). 옛 판은 `auto_request.json`을 모르므로 요청은 처리되지 않고 남는다(새 판이 켜지면 위 규칙대로 처리한다: 끄기는 적용, 오래된 켜기는 거름). 새 판은 옛 상태 파일을 그대로 읽는다(`auto_off` 표시가 없는 날은 꺼짐이 아닌 날로 본다).

### 13.11 피드백 반영(F6, 켤 때만)

`ROBOFRAMEWORK_TELEGRAM_FEEDBACK=on`(13.1, 봇과 같은 값)일 때만 매매 서비스가 봇이 받은 글(14.6)의 해석 결과(피드백 서비스, EngineFeedback.md 13절)로 그날의 안을 바꾸어 다시 승인받는다([텔레그램 피드백 설계 2.3](EngineFeedback.md#23-처음부터-끝까지)의 4·7, 14.7). 판단은 모두 `roboframework.feedback.decide`의 함수를, 파일은 `roboframework.feedback.files`의 함수를 그대로 부르고, 매매 서비스는 파일을 읽어 값을 만들고 결과대로 쓰고 부르기만 한다. 이 일은 [TradingFeedback](../../../src/roboframework/services/trading_feedback.py#TradingFeedback)가 하고, 매매 고리(`TradingLoop`)는 켰을 때만 그것을 만들어 부른다. 그날의 요청과 답을 모으는 것은 봇과 같은 함수 [read_day_view](../../../src/roboframework/services/feedback_view.py#read_day_view)이고, 그 결과는 [DayView](../../../src/roboframework/services/feedback_view.py#DayView)(그날의 요청, 유효한 요청, 읽지 못함, 쉬기, 닫힘)다.

- **끈 때는 지금과 같다**: 끄면(기본) `TradingFeedback`를 만들지도 가져오지도 않는다. 상태 파일(`requests`를 적지 않음), 보낼 함의 글(요약의 끝 줄, 확인 요청의 모양), 주문 명령의 인자, 알림이 이 기능 전과 바이트까지 같고 피드백 폴더를 만들지 않는다. 12-28에 도는 판은 이것을 담지 않고, 2027-01-04 배포에 들어간다.
- 시각은 모두 `FeedbackSchedule(그날 개장 시각)`에서 얻는다(늦게 여는 날도 맞다). 피드백 폴더는 텔레그램 폴더의 `feedback/`다.

#### 13.11.1 아침

- 시험 회차 뒤 요약을 만들고 보낼 함에 넣기 **전에** 그 미리 보기로 `plan_orders(미리 보기, 이름)`의 주문 목록과 `cutoff_at`(개장 15분 전)을 `write_context`로 쓴다. 그날의 목록이 이미 있으면 다시 쓰지 않는다(아침 메시지를 보낸 뒤 다시 쓰면 그 전의 해석이 모두 `invalid`가 된다, EngineFeedback.md 14.7). 쓰지 못해도 아침 메시지는 보낸다. 그러면 봇은 목록을 읽지 못해 글을 `held`로만 남기고(2.6의 차례 8) 매매 서비스가 원래 안 확인(`not_read`)을 보낸다.
- 요약의 끝 줄을 바꾼다([feedback_tail](../../../src/roboframework/services/trading_feedback.py#feedback_tail)). 승인하는 날은 빈 줄 뒤에 `바꾸고 싶으면 이 대화에 글로 적어 주세요. 줄이거나 빼는 것만, 오늘 주문만 바꿀 수 있어요(<HH:MM>까지).`, `버튼을 누르지 않으면 오늘은 주문하지 않아요. 짧은 인사도 글로 봐요.`, `받았다는 답이 없으면 전달되지 않은 것이에요.`, `계좌번호, 이메일, 금액은 적지 마세요. 적어도 가려서 읽어요.`, `지금 막으려면 /halt, 내일부터 자동 투자를 멈추려면 /auto off(다시 켤 때까지 이어져요).`를 붙인다. 목록 날은 13.5.2의 끝 두 줄 대신 같은 줄을 넣되 첫 줄 끝에 `글을 보내면 오늘은 버튼으로 고른 안만 주문해요.`를 더하고 둘째 줄은 `짧은 인사도 글로 봐요. 글을 보낸 뒤 버튼을 누르지 않으면 오늘은 주문하지 않아요.`다. `<HH:MM>`은 `cutoff_at`이다.

#### 13.11.2 tick마다

아침 메시지를 보냈고(`confirmation`에 `request_id`가 있음) 주문 시각 전이며 그날을 끝내지 않았고 끄기가 막지 않은(13.10) tick마다 EngineFeedback.md 14.7의 "매매 서비스, tick마다"를 그대로 한다.

1. `read_held`가 없으면 할 일이 없다. 있으면 `scan_inbox`, `read_interpreted`, `read_done`으로 `done`이 없는 결과와 `handled_ids`를 모은다. 가장 늦은 결과가 `ok`이면 `check_result(결과, context=read_context, texts=그 update_ids의 받은 글, preview=원래 미리 보기)`를 셈한다. 목록이나 원래 미리 보기를 읽지 못하면 `invalid`로 본다.
2. `FeedbackTick`(보낸 바뀐 안의 수는 `requests`에서 `put`인 `-r`의 수, 글 뒤에 넣은 버튼은 `put`인 `-r`·`-c`의 수, `not_read_sent`·`no_service_sent`·`too_late_notified`는 `notices`, 유효한 요청의 답은 `read_day_view`)으로 `next_action`을 부르고 `discard`마다 `write_done(discarded)`을 쓴다.
3. 할 일마다:
   - `start_dry_run`: `next_request_id(<아침 요청>, "r", <상태 파일의 requests와 sent/의 이름>)`로 `-r<n>`을 정하고, 원래 미리 보기와 `caps`로 `adjust_record`(`targets_sha256`은 목표 사본의 해시)를 불러 `<계좌 폴더>/service/adjust/<request_id>.json`(600)에 쓴 뒤 그 SHA-256과 함께 `requests`에 `queued`로 적는다. 그다음 목표 사본과 조정 파일의 해시를 보고(첫째 해시 검사) `run --targets <사본> --adjust <조정 파일> --dry-run --preview-out <계좌 폴더>/service/previews/<날짜>-<-r>.json`을 `dry_run_timeout` 안에 부른다. 끝나면 두 해시를 다시 보고(둘째 해시 검사, 다르면 미리 보기를 읽지 못한 것과 같다) 미리 보기를 읽고 `scan_inbox`로 새 글을 본 뒤 `after_dry_run`을 부른다. `queue_revision`이면 바뀐 미리 보기의 주문 목록(보통 글)과 확인 요청(`revision_message` 뒤에 빈 줄과 바뀐 안의 요약 [revised_summary_message](../../../src/roboframework/services/order_preview.py#revised_summary_message), `supersedes`는 유효한 요청, 만료는 개장 시각)을 넣고 `put`으로 적은 뒤 `write_done(revision)`. 바뀐 줄은 "5주까지"로 적는다(12.7). 메시지를 만들지 못하거나 길이 한도를 넘으면 원래 안 확인(`dry_run_failed`)이다. `confirm_original`은 아래와 같고, `discard_new_text`는 아무것도 넣지 않고 `write_done(discarded)`, `too_late`는 아무것도 넣지 않고 `done`도 쓰지 않으며(다음 tick이 한 번 알림), `end_day_auto_off`는 13.10대로 그날을 끝낸다. 넣지 않은 `-r`은 `discarded`로 적는다. 시험 회차를 부른 tick은 거기서 끝낸다(13.5.2와 같이 다음 tick이 끄기와 시각을 다시 본다).
   - `confirm_original`: `-c<n>`을 정해 `requests`에 먼저 적고, `confirm_original_message(failure=까닭, skip_asked=…)`(가린 글은 `masked_for`)로 확인 요청(`supersedes`는 유효한 요청)을 넣고 `put`으로 적은 뒤 결과가 있으면 `write_done(confirm_original)`. 해석 없이 넣은 것이면 `feedback_not_read`·`feedback_no_service`를 `notices`에 남긴다.
   - `skip_day`: 상태 파일에 `approval`을 `rejected`(목록 날은 `skipped`), `order`를 `{"status": "skipped", "detail": "feedback_skip", "at", "seq"(그 결과, 있으면), "close"(닫을 요청)}`로 쓰고, `{"kind": "close_confirmation", "request_id": <유효한 요청>, "note": "오늘은 쉬기로 했어요"}`와 `skip_message`를 넣은 뒤 `write_done(skip)`, 마지막에 `notices`에 `feedback_skip_told`를 남긴다. 승인한 날로 세지 않는다. 그 사이에 죽으면 그날은 끝난 날이라 tick이 없으므로, 다시 켠 뒤 끝난 날을 볼 때 `feedback_skip`인데 `feedback_skip_told`가 없으면 닫기와 알림, `done`을 마저 한다(보낼 함에 같은 닫기가 아직 있으면 다시 넣지 않는다. 봇이 이미 보낸 뒤라면 알림이 드물게 두 번 간다).
   - `notify_too_late`: `too_late_notice`로 알리고 `feedback_too_late`를 남긴다.
- **차례와 다시 켜질 때**: 버튼 메시지마다 `requests`에 `queued`(그 결과의 `seq`, 해석 없는 확인은 `reason`과 함께, fsync)로 적고 → 보낼 함에 넣고 → `put`으로 적고(해석 없는 확인은 그 `notices`도) → `done`을 쓴다. 넣기 전후에 죽어 `queued`로 남은 것은, 보낼 함에 있거나 `sent/`에 표시가 있으면 `put`으로 적고 남은 `done`과 `notices`를 마저 쓴다(같은 안을 두 번 넣지 않는다). 없으면 `discarded`로 적고, 그 결과의 `done`이 없으므로 다음 tick이 새 번호로 다시 한다. 시험 회차는 같은 tick 안에서만 돌므로 다시 켰을 때 도는 것은 없다. 한 번 적은 번호는 다시 쓰지 않는다.

#### 13.11.3 주문 단계

1. **`write_closed`를 먼저 쓰고 그다음에** `read_held`를 읽는다(2.5의 겹침). `closed`를 쓰지 못하면 겹침을 막을 수 없으므로 읽지 못한 날로 본다(주문하지 않음).
2. 먼저 `queued`로 남은 요청을 13.11.2의 다시 켜질 때처럼 정리한다(보낼 함이나 `sent/`에 있으면 `put`). 답 파일은 `expired: true`면 `approved`여도 답이 없는 것으로 읽는다(끈 판의 승인 읽기와 같다, `read_day_view`와 주문 단계 모두 [answer_of](../../../src/roboframework/services/feedback_view.py#answer_of)로 읽는다). `read_day_view`의 요청들(아침 요청이 없으면 보낸 표시 없이 더함), `held`, 쉬기, 읽지 못함으로 `DayState`를 만들어 `decide_order`를 부르고, `started`에 그 안을 적은 뒤 그대로 한다. 다시 켜져 `started`에 안이 적혀 있으면 다시 정하지 않고 그 안으로 부른다.
   - `original`: 지금처럼 `run --targets <사본>`.
   - `revised`: 그 해시를 가진 `-r`의 조정 파일로 `run --targets <사본> --adjust <조정 파일> --adjust-sha256 <해시>`. 부르기 바로 전에 사본과 조정 파일의 해시를 다시 본다(셋째 해시 검사). 다르면 주문하지 않고 `[매매] <날짜> 승인한 바뀐 안의 조정 파일이 바뀌어 오늘은 주문하지 않았다.`(`adjust changed`). 그 해시를 가진 `put`의 `-r`이 상태 파일에 없으면(정리한 뒤에도) 조정 파일이 바뀌었다고 하지 않고 위의 확실히 알 수 없음(`승인한 바뀐 안을 넣은 기록이 없음`, `feedback_unclear`)으로 알린다. 주문 명령도 `--adjust-sha256`과 다르면 `2`로 끝난다. 조정은 매수를 줄이기만 하고 위험 관리, 한도, 스위치, 멱등을 그대로 지난다(EngineTrading.md 9.10).
   - `none`: 주문하지 않는다. 승인하는 날의 `approval`은 `counts_as_approved`면 `approved`, 거절이면 `rejected`, 그 밖은 `expired`다. 알림은 `rejected`·`no_answer`는 지금과 같고(13.5의 승인 없음), `held_no_answer`는 `no_answer_notice`(예 6, `feedback_no_answer`), `unreadable`·`uncertain_requests`·`stray_answer`는 `[매매] <날짜> 오늘 요청과 답의 상태를 확실히 알 수 없어 주문하지 않았다(<까닭>).`(`feedback_unclear`)다.
3. **봇이 죽은 날**: 목록 날에 `list_as_is`(목록을 보냈고 글이 없음)로 주문할 때, 봇이 마지막으로 받기에 성공한 때(`feedback/bot_polled.json`의 `polled_at`)가 주문 시각보다 3분(`BOT_POLL_STALE`) 넘게 앞이거나 그 파일이 없거나 읽지 못하면, 그래도 원래 안대로 주문하고(S65, 목록을 보내지 못한 날과 같다) 결과 알림의 첫 줄을 `[매매] <날짜> 봇이 글을 받지 못하고 있어요(마지막으로 받은 때 <HH:MM>). 보낸 글이 있었다면 반영하지 못한 채 원래 안대로 주문했어요.`로 한다(받은 기록이 없으면 `마지막으로 받은 때 기록 없음`). 바뀐 안을 기다리던 날(글을 보낸 날)은 `decide_order`가 답 없이 주문하지 않으므로 바뀐 안으로 주문하는 일은 없다. 승인하는 날은 지금처럼 답이 없으면 주문하지 않는다.
4. `list_not_sent`는 13.5.2의 결과 알림 첫 줄 그대로다.

#### 13.11.4 옛 판과 되돌리기

- 피드백을 켠 판이 옛 상태 파일을 만나면 `requests`가 없는 날로 읽는다. 끈 판으로 되돌리거나 변수를 끄면 그날부터 지금의 규칙(승인 답 파일, 목록 날은 그대로 주문)으로 돈다. 그날 글을 받은 목록 날에 되돌리면 `held`를 보지 않고 그대로 주문하므로, 되돌리기는 08:00 전이나 주문 단계가 끝난 뒤에 한다. 옛 판이 새 상태 파일을 만났을 때는 13.4와 같다.
- 매매 서비스와 봇의 값은 같게 둔다. 매매 서비스만 켜면 `sent/`에 버튼 메시지의 표시가 없어 바뀐 안은 유효한 요청이 되지 않고(주문하지 않는 쪽), 목록 날은 봇이 받은 때를 남기지 않아 3의 첫 줄이 붙는다.
- **봇만 켠 때**: 봇은 글을 받아 `held`와 `inbox`를 남기고 "받았다"고 답하지만, 끈 매매 서비스는 그것을 보지 않고 지금 규칙대로 한다(승인하는 날은 승인 답, 목록 날은 그대로 주문). 사용자는 글이 반영된다고 믿게 되므로 이 상태로 두지 않는다.
- **켜고 끄는 차례**: 켤 때는 **매매 서비스 먼저**, 그다음 봇이다(봇이 먼저 켜져 글을 받으면 위의 봇만 켠 때가 된다). 끌 때는 **봇 먼저**, 그다음 매매 서비스다. 둘 다 그날 08:00 전이나 주문 단계가 끝난 뒤에 한다.
- **`started`로 남은 날은 그날 옛 판으로 되돌리지 않는다.** 켠 판은 `started`에 정한 안(`plan`, 바뀐 안이면 `adjust_sha256`)을 적고 다시 켜지면 그 안으로만 부르는데, 옛 판이나 끈 판은 그 칸을 모르고 `run --targets`(원래 안)로 다시 부른다. 끈 판(이 판)은 `order.plan`이 `revised`이거나 `requests`가 있는 날이면 다시 부르지 않는다. 주문 단계를 아직 시작하지 않았으면(`started`가 아님) `[매매] <날짜> 피드백을 켠 판이 오늘의 요청을 다루던 날이라 피드백을 끈 지금은 주문하지 않았다. 확인한 뒤 내일부터 이어 간다.`를 알리며 `order`를 `{"status": "skipped", "detail": "feedback_switched_off"}`로 쓴다. 그런 칸이 없는 날은 지금과 바이트까지 같다. 그런 날에 `order.status`가 `started`로 남아 있으면 켠 판이 주문 명령을 부른 뒤 죽은 것이라 **주문이 나갔을 수 있다.** 그때는 "주문하지 않았다"고 말하지 않는다(사용자가 손으로 다시 주문할 수 있다). `[매매] <날짜> 주문 단계를 시작한 기록이 남아 있는데 피드백 설정이 바뀌어 다시 부르지 않았다. 주문이 나갔는지 확인하지 못했으니 증권사 앱에서 확인한다.`를 알리고 `order`를 `{"status": "skipped", "detail": "order_unconfirmed", "previous": <남은 started>}`로 쓴다([ORDER_UNCONFIRMED](../../../src/roboframework/services/trading.py#ORDER_UNCONFIRMED), 알리고 적는 것은 [TradingLoop.tell_unconfirmed](../../../src/roboframework/services/trading.py#TradingLoop.tell_unconfirmed)).
- **거꾸로, 켠 판이 끈 판의 `started`를 만날 때**(끈 판이나 옛 판이 주문 명령을 부른 직후 죽고 켠 판으로 켬): `started`에 `plan`이 없으면 그 안은 **원래 안**이다. 끈 판은 `revised`이거나 `requests`가 있는 날에는 주문 명령을 부르지 않고, 승인하는 날에는 `approved`일 때만 부르기 때문이다. 그래서 켠 판은 2.5의 표로 다시 정하지 않고, 끈 판이 다시 켜졌을 때와 같은 `run --targets <사본>`(원래 안)으로 이어 부르며 `started`에 `plan: original`, `reason: resumed_off_version`([RESUMED_OFF_VERSION](../../../src/roboframework/services/trading_feedback.py#RESUMED_OFF_VERSION))을 적는다. 이어 부르기가 안전한 까닭은 끈 판이 스스로 다시 켜졌을 때 하는 것과 같은 명령이기 때문이다(주문 회차가 같은 사본의 이어 부르기를 다루는 방식은 그대로). 틀린 불안(주문이 나갔는지 모름)과 빠지는 주문이 함께 생기지 않는다(피드백 평가의 권고). **그날 글이 없었을 때만 잇는다**(S65, 리드의 결정). 켠 판은 먼저 `closed`를 써 그 뒤의 글을 막고 `held`를 읽는다. 사용자가 글을 보냈으면(`held`가 있거나, `closed`를 쓰지 못하거나 `held`를 읽지 못함) 사용자가 고르지 않은 원래 안으로 주문하지 않도록 이어 부르지 않고 위와 같은 글과 `order_unconfirmed`를 쓴다. 또 승인하는 날인데 `approval`이 `approved`가 아니면(옛 판이 다른 까닭으로 남긴 것) 안을 확신할 수 없으므로 부르지 않고 위와 같은 글과 `order_unconfirmed`를 쓴다. 어느 쪽이든 "주문하지 않았다"고 말하지 않는다. 그보다 옛 판(이 칸을 보지 않는 판)은 막지 못하므로 그날 되돌리지 않는다.
- **조정 줄이 생긴 뒤**: 바뀐 안으로 주문하면 주문 기록에 `adjusted` 줄이 생긴다(EngineTrading.md 9.10). 그 줄을 모르는 이미지로는 되돌릴 수 없다(EngineTrading.md 9.10). 바뀐 안으로 한 번이라도 주문한 뒤에는 조정 줄을 아는 판 안에서만 끄고 켠다.

#### 13.11.5 시험

[test_trading_feedback](../../../tests/unit/roboframework/services/test_trading_feedback.py)이 13절의 가짜 시계와 가짜 명령, 진짜 피드백 폴더와 텔레그램 폴더로 돌린다(실제 LLM과 텔레그램은 부르지 않는다. 해석 결과와 봇의 표시는 시험이 파일로 쓴다. 시험 회차는 조정 파일을 읽어 매수를 줄인 미리 보기를 쓴다): 아침에 목록(`cutoff_at` 포함)을 쓰고 끝 줄을 붙임(승인하는 날과 목록 날), 목록을 다시 쓰지 않음, **끄면 상태 파일·보낼 함·명령의 인자가 앞과 바이트까지 같고 피드백 폴더를 보지도 만들지도 않음**(승인하는 날과 목록 날, 봇만 켜 `held`가 있어도), 빈 `requests`는 적지 않고 옛 상태 파일을 읽으며 틀린 `requests`는 읽지 못함, 바뀐 안의 조정 파일(권한 600)과 `--adjust` 시험 회차(한도 3분)·버튼 메시지(`supersedes`, 바뀐 줄, 바꾼 뒤의 요약)·승인하면 `--adjust`·`--adjust-sha256`으로 주문, 상한은 "까지", **2.5의 표의 줄마다**(승인하는 날: 바뀐 안, 그 `-k`, 원래 안 확인, 그 `-k`, `trade`, 거절, 글을 보냈는데 답 없음, 답 없음, 읽지 못한 표시, 대체된 요청의 답. 목록 날: 그대로, 목록을 보내지 못함, 글을 보냈는데 답 없음, 바뀐 안, 쉬기, 봇이 죽음), 해시가 없는 `-k`의 승인으로 주문하지 않음, 봇이 받은 기록이 없으면 죽은 것, 바뀐 안의 확인을 기다리던 목록 날에 봇이 죽으면 주문하지 않음, 피드백 서비스가 죽으면 `no_service_at`에 원래 안 확인을 한 번, 시험 회차가 늦으면 끊고 넣지 않으며 한 번 알림, 시험 회차의 실패와 첫째·둘째 해시(사본, 조정 파일)는 원래 안 확인, 셋째 해시(조정 파일이 주문 전에 바뀜)는 주문 없음, 시험 회차 `4`는 그날을 끝냄, 시험 회차 중의 새 글은 그 안을 버림, 쉬기는 먼저 적고 버튼을 닫고 알림(승인한 날로 세지 않음), 늦게 여는 날(2027-01-04 10:00)의 모든 시각, 보낼 함에 넣은 뒤 죽으면 두 번 넣지 않음, **쓰는 곳마다(앞과 뒤) 죽이고 다시 켜도** 승인하지 않은 안으로 주문하지 않고 주문은 하나뿐이며 바뀐 안은 하나만 넣음. 켜기 전에 고친 다섯의 재현: `expired`인 승인(아침 요청, 바뀐 안)은 답이 없음, 끈 판은 `requests`가 있거나 `order.plan`이 `revised`인 날에 주문하지 않고 알림, 쉬기를 적은 직후 죽으면 다시 켤 때 닫기와 알림과 `done`을 마저 함(이미 넣은 닫기는 다시 넣지 않음), `queued`로 남은 승인한 바뀐 안은 정리한 뒤 그 조정으로 주문하고 넣은 기록이 없으면 확실히 알 수 없음으로 알림(조정 파일이 바뀌었다고 하지 않음). 남은 `started`의 재현: 켠 판이 바뀐 안을 주문한 직후 죽고 끈 판으로 켜면 다시 부르지 않고 "주문이 나갔는지 확인하지 못했다"를 한 번 알리며 `order_unconfirmed`를 적음, 끈 판이 목록 날에 주문한 직후 죽고 켠 판으로 켜면 같은 원래 안으로 이어 부르고 틀린 불안을 보내지 않음, 그날 08:20에 글을 보냈으면(끈 판이 주문 명령 앞에서 죽음) 켠 판은 이어 부르지 않고 알리며 주문은 0, 승인이 적혀 있지 않은 승인하는 날의 그것은 이어 부르지 않고 알림("주문하지 않았다"는 말이 없음).

### 13.12 피드백 서비스 컨테이너(F7, 켤 때만)

피드백 서비스([텔레그램 피드백 설계 13절](EngineFeedback.md#13-피드백-서비스))를 매매 구성의 컨테이너 `feedback`으로 띄운다([6절](EngineFeedback.md#6-어디서-도는가)의 F7). 덧붙임 구성 [deploy/compose.trading.feedback.yaml](../../../deploy/compose.trading.feedback.yaml)을 줄 때만 생기므로 **처음 값은 끔**이다. 켜는 것은 리드가 사용자에게 알린 뒤, 13.11.4의 차례(매매 서비스와 봇을 켜기 전)에 한다.

```sh
mkdir -m 700 -p "$ROBOFRAMEWORK_TELEGRAM_DIR/feedback/context" "$ROBOFRAMEWORK_TELEGRAM_DIR/feedback/inbox" "$ROBOFRAMEWORK_TELEGRAM_DIR/feedback/interpreted"
uv run python -m roboframework.services split-secrets --to "$HOME/.local/share/roboframework/secrets-feedback.json" GEMINI_API_KEY
# 켜기: 지금 매매 구성을 띄운 덧붙임 구성을 모두 그대로 주고 피드백 파일만 더한다
docker compose --env-file .env -f deploy/compose.trading.yaml -f deploy/compose.trading.secrets.yaml \
  -f deploy/compose.trading.allocation.yaml -f deploy/compose.trading.feedback.yaml up --build --detach --wait
```

- **켤 때는 지금 쓰는 덧붙임 구성을 모두 그대로 준다.** 위 명령은 키를 나눈 구성(`compose.trading.secrets.yaml`, 4.1.2)과 운용 시도 구성(`compose.trading.allocation.yaml`)으로 띄운 경우다. 쓰지 않는 덧붙임 파일은 빼고, 다른 덧붙임 파일을 쓰고 있으면 더한다. 하나라도 빠뜨리면 `up`이 그 서비스를 덧붙임 없는 설정(원래 키 저장소, 운용 시도 없음)으로 다시 만든다. 먼저 `docker compose ls`와 `docker inspect roboframework-trading-trading-1 --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}'`로 지금의 파일 목록을 보고 그 목록에 피드백 파일만 더한다.

| 설정 | 값 | 이유 |
| --- | --- | --- |
| 이미지, 시작 | 수집 이미지, `entrypoint: ["python", "-m", "roboframework.feedback"]`, `command: ["run"]`, healthcheck는 `python -m roboframework.feedback healthcheck` | 피드백 서비스는 학습 라이브러리를 쓰지 않는다. 서비스 실행기(`roboframework.services`)가 아니라 피드백 패키지의 명령줄이다(피드백 설계 13.6). |
| `volumes` | 텔레그램 폴더의 `feedback/context` → `/feedback/context` **읽기 전용**, `feedback/inbox` → `/feedback/inbox` **읽기 전용**, `feedback/interpreted` → `/feedback/interpreted`(쓰기, 상태와 잠금은 그 안의 `state/`), `ROBOFRAMEWORK_LLM_DIR` → `/llm`(LLM 설정과 비용 기록), 열쇠 파일과 피드백용 저장 파일 → `/run/roboframework/` **읽기 전용** | 쓰는 곳은 해석 결과와 비용 기록뿐이다. 모두 `bind`이고 없으면 만들지 않고 실패하므로, 세 폴더는 위의 `mkdir`로 먼저 만든다(매매 서비스와 봇이 쓰기 전이어도 뜨게). |
| 붙이지 않는 것 | 텔레그램 폴더의 나머지(보낼 함, 답 파일, 봇 상태, `held`·`closed`·`sent`·`done`, `bot_polled.json`), 계좌·위험 관리·목표·데이터·시도 기록 폴더 | 피드백 서비스가 망가지거나 LLM의 답에 끌려가도 버튼 메시지를 꾸미거나 승인을 흉내 내거나 주문 경로에 닿을 길이 없게 한다(피드백 설계 4.1, 6절). |
| `environment` | heartbeat 간격, `ROBOFRAMEWORK_FEEDBACK_DIR=/feedback`, `ROBOFRAMEWORK_LLM_DIR=/llm`, 키 저장소 두 변수 | **증권사 키(`KIS_*`)와 텔레그램 토큰·대화방(`TELEGRAM_*`)을 넣지 않는다.** `.env`에 있어도 이 서비스의 `environment`에 적지 않았으므로 넘어가지 않는다. 매매와 봇 컨테이너에는 LLM 키를 넣지 않는다(4.1.2). |
| 키 | 피드백용 저장 파일(`GEMINI_API_KEY`만, 4.1.2) | 열쇠 파일은 다른 서비스와 함께 쓴다(4.1.2의 방식). 붙인 저장 파일에는 Gemini 키만 있으므로 이 컨테이너에서 풀 수 있는 것은 그것뿐이다. |
| `user`, `read_only`, `tmpfs`, `init`, `cap_drop`, `security_opt`, `logging`, `restart` | 13.6과 같음 | |
| `stop_grace_period`, `mem_limit` | `30s`, `${ROBOFRAMEWORK_FEEDBACK_MEMORY:-512m}` | 부르는 중에 끊겨도 다음에 `interrupted`로 적는다(피드백 설계 13.5). |

- Docker 소켓을 붙이지 않고 포트를 열지 않는다. 바깥으로 가는 길은 Gemini API뿐이다(기본 네트워크).
- **끄기.** 덧붙임 없이 `up`만 하면 `feedback` 컨테이너가 구성에서 빠질 뿐 남아 돈다. 그래서 둘 중 하나로 끈다. (가) 피드백 파일을 뺀 나머지 덧붙임 구성 그대로 `up --detach --wait --remove-orphans`(구성에 없는 `feedback`을 지운다). (나) 켤 때와 같은 파일 목록으로 `docker compose … -f deploy/compose.trading.feedback.yaml stop feedback` 뒤 `… rm --force feedback`. 그 뒤 `docker compose … ps --all`에 `feedback`이 없는지 본다. 꺼져 있으면 매매 서비스가 해석을 기다리다 원래 안 확인(`no_service`)을 보낸다(피드백 설계 7절).
- 시험: 7.2의 두 F7 테스트(구성과 진짜 컨테이너 안에서 보이는 것).

### 13.13 지난달의 묶음 굳히기(켤 때만)

모의 계좌가 한 묶음으로 돈 지난달의 결과를 [매매 연동 9.12](EngineTrading.md#912-묶음의-한-달)의 `bundle settle`로 저절로 굳히고 짧게 알린다. 코드는 [bundle_settle](../../../src/roboframework/services/bundle_settle.py)이다. 주문하거나 실전 계좌를 켜는 길은 없고 증권사를 부르지 않는다.

**켜기.** 처음 값은 꺼짐이다. [BUNDLE_SETTLE_ENV](../../../src/roboframework/services/bundle_settle.py#BUNDLE_SETTLE_ENV)(`ROBOFRAMEWORK_BUNDLE_SETTLE`)가 `on`일 때만 하고, 끄면 모듈을 가져오지도 않는다([settle_enabled](../../../src/roboframework/services/bundle_settle.py#settle_enabled)). 컨테이너에서는 덧붙임 구성 [deploy/compose.trading.bundle.yaml](../../../deploy/compose.trading.bundle.yaml)을 줄 때만 켜진다. 기본 구성은 이 변수를 넘기지 않으므로 `.env`에 적어도 꺼져 있다.

- 덧붙임 구성은 매매 컨테이너에만 시도 기록, 운용 시도, 두 구간 시험(`policy_tests`), 세 장부, 견줌의 답, 연구 설정을 **읽기 전용**으로 붙인다. 폴더가 하나라도 없으면 **매매 컨테이너가 뜨지 않으므로** 켜기 앞에 모두 만든다. 운용 시도(`ROBOFRAMEWORK_ALLOCATION_DIR`을 정하지 않은 때)와 두 구간 시험은 시도 기록의 옆(`allocations`, `policy_tests`)이다. 두 구간 시험을 돌린 적이 없으면 빈 폴더를 만든다. 붙이지 않고 두면 "시험이 없음"으로 읽혀 틀린 자격이 굳을 수 있어 꼭 있게 했다.
- **켜기 앞에 먼저 본다.** 굳힌 줄은 고칠 수 없다.
  1. 휴장일 파일의 지난 날이 맞는지 본다(13.2).
  2. 켤 때와 같은 덧붙임 구성을 모두 준 채로, 서비스를 다시 띄우지 않고 지난달을 한 번 센다. 읽기만 하는 명령이다(`<덧붙임 구성들>`에 지금 매매 구성이 쓰는 것과 이 파일을 `-f`로 준다).

     ```sh
     docker compose --env-file .env -f deploy/compose.trading.yaml <덧붙임 구성들> \
       run --rm --no-deps --entrypoint python trading -m roboframework.trading bundle status --month <지난달>
     ```

  3. `bundle`(1층 실험, 규칙), `trading_days`와 `traded_days`, `conditions`의 까닭이 아는 사실과 맞는지 본다. 합격한 1층을 쓰는 달인데 `qualified`의 까닭이 `prediction:not_accepted`이면 장부의 자리가 틀린 것이다. 맞지 않으면 켜지 않고 경로를 고친다.
  4. 맞으면 같은 구성으로 매매 컨테이너를 다시 띄운다.
- **다시 배운 정책의 달**: 가리키는 파일로 목표를 만들면(13.7.5) 그 덧붙임 구성이 매매 컨테이너에도 `ROBOFRAMEWORK_POLICY_POINTER`를 준다. 빠뜨리면 견줌이 모름(`not_set`)으로 남아 굳지 않는다. 견줌의 답은 다시 배운 정책의 폴더가 남아 있는 동안에만 만들 수 있다(지금 것, 바로 앞 것, 사람이 등록한 것만 남는다).
- **실전 계좌를 켜기 앞에는 `live`를 먼저 잇는다**([EngineEvolution.md 7.4](EngineEvolution.md#74-실제-돈까지의-차례)). 잇지 않고 켜면 진 달이 진 것이 아니게 저절로 굳는다.

**부르는 때.** 다음 달 **첫 거래일이 지난 뒤의 거래일부터**, 저녁 18:10([SETTLE_TIME](../../../src/roboframework/services/bundle_settle.py#SETTLE_TIME)) 뒤다. 보통 다음 달의 둘째 거래일 저녁이다. 첫 거래일 저녁에는 `bundle settle`이 늘 거절한다(그날 안에 풀리는 문제와 지난달 마지막 날의 원주가를 기다린다). 그날의 장 마감 뒤 단계(13.8)가 끝난 뒤이고, 끝나지 않으면 22:00 뒤다. 지난달 하나만 본다. 서비스가 한 달 내내 꺼져 있어 지나친 달은 사람이 부른다.

- 하루 한 번, 달마다 끝난 부름 10번([SETTLE_ATTEMPTS](../../../src/roboframework/services/bundle_settle.py#SETTLE_ATTEMPTS), 거래일 약 2주)까지다. 굳히고 알렸거나 10번을 채우면 그친다. 달이 바뀌면 앞달은 더 보지 않는다.
- 기록은 `<계좌 폴더>/service/bundle/<달>.json`이다([SettleRecord](../../../src/roboframework/services/bundle_settle.py#SettleRecord): `month`, `status`(`pending`·`done`·`stopped`), `attempts`, `last_day`, `told`). 부르기 앞에 날(`last_day`)을, 끝난 뒤에 수(`attempts`)와 결과를 적는다. 명령이 실패했거나 부르다 예외가 난 것도 한 번이다. 서비스가 멈추거나 죽어 끝나지 못한 저녁은 세지 않지만, 다시 띄워도 그 저녁에는 되풀이하지 않고 다음 거래일에 다시 본다. 적을 수 없으면 부르지 않고 다음 거래일에 다시 본다.
- 달마다 같은 알림은 한 번만 간다. 보낸 것은 `told`에 적고, 적지 못해도 서비스가 켜져 있는 동안은 기억한다.
- 부르는 것은 `bundle settle --month <달>`이고, 세는 달이면 이어서 `bundle status --month <달>`로 알릴 글을 정한다. 명령마다 한도는 5분([SETTLE_TIMEOUT](../../../src/roboframework/services/bundle_settle.py#SETTLE_TIMEOUT))이다.
- **막지 않는다.** 따로 된 스레드에서 [BundleSettler](../../../src/roboframework/services/bundle_settle.py#BundleSettler)가 명령을 새 프로세스로 부른다. 오래 걸리거나 실패해도 매매 고리(목표, 승인, 주문, 체결 적기, 자동 투자 스위치)의 때와 차례는 그대로다. 굳히는 명령은 계좌를 굴리지 않고 남은 기록만 읽는다.

**있어야 할 기록이 보이지 않으면 굳히지 않는다.** 디스크가 붙지 않은 빈 자리나 틀린 경로를 붙이면 명령은 "기록이 없음"으로 읽어 자격이 없는 달로 굳힌다. 그래서 모든 날로 배운 목표로 주문한 달에는 부르기 앞에 폴더([RecordFolders](../../../src/roboframework/services/bundle_settle.py#RecordFolders))를 보고, 하나라도 빠졌으면 `bundle settle`을 부르지 않고 한 번 알린다. 고치면 다음 거래일 저녁에 굳는다.

| 폴더 | 있어야 하는 것 | 까닭 |
| --- | --- | --- |
| 시도 기록, 운용 시도 | 그달의 목표가 적은 번호의 시도 | 그 시도로 목표를 냈다 |
| 1층 확인 장부, 홀드아웃 장부 | 그달의 1층 실험의 기록(정답의 판이 바뀐 이름도 받음) | 모든 날로 배운 목표는 두 장부에서 합격한 실험만 낸다(13.7.4) |
| 2층 확인 장부 | 홀드아웃 장부에 있고 1층 확인도 정책 시험도 아닌 후보의 기록 | 2층의 잠근 시험은 2층 확인을 지난 뒤에만 한다 |
| 두 구간 시험 | 3층이 강화학습인 달이고 홀드아웃 장부에 정책 시험([POLICY_MODEL_NAME](../../../src/roboframework/services/bundle_settle.py#POLICY_MODEL_NAME))이 있으면, 그 시험마다 `<시험 ID의 앞 12자>/`[policy_test.json](../../../src/roboframework/services/bundle_settle.py#POLICY_TEST_FILE). 예외로 끝났다고 적힌(`error`) 시험은 뺀다 | 정책 시험은 돌리기 앞에 홀드아웃 장부에 적고 끝나면 결과를 쓴다. 예외로 끝난 시험은 결과를 쓰지 않는다 |

- 홀드아웃 장부의 기록 가운데 읽을 수 없거나 무엇을 시험했는지(`model_name`) 모르는 것이 있으면 "홀드아웃 장부"로 알린다. 다른 폴더의 탓으로 돌리지 않는다.
- 정책 시험이 도는 중이거나 강제로 죽어 결과도 `error`도 없으면 굳히지 않는다. 죽은 시험이면 사람이 손으로 `bundle settle`을 부를지 정한다.
- **한 적이 없는 것은 막지 않는다.** 2층 확인이나 정책 시험을 한 흔적이 홀드아웃 장부에 없으면 그 폴더가 비어 있는 것이 맞다. 아무것도 확인한 적 없는 계좌는 모든 날로 배운 목표를 낼 수 없어 이것을 보지 않고, 앞처럼 굳힌다.
- 견줌의 답은 비어 있어도 된다. 답이 없으면 명령이 모름으로 두고 굳히지 않는다.
- 일부만 옛것인 장부, 결과가 바뀐 기록은 여기서 알 수 없다. 켜기 앞에 사람이 한 번 보는 까닭이다.

**세는 달이 없으면 아무것도 보내지 않는다.** 그달에 모든 날로 다시 배우는 길(13.7.4)의 목표로 주문한 날이 하루도 없거나, 3층에 대한 사용자의 답을 기다리는 묶음(`policy_allowed`가 거짓, R79)이면 세는 달이 아니다. 지금의 모의 계좌(시도 33)가 그렇다. 이런 달도 굳히기는 한다. 뒤에 기준의 판이 올랐을 때 "처음부터 자격이 없던 달"을 가르는 것은 굳힌 줄뿐이기 때문이다.

**글.** 머리말은 `[모의매매] <달> 모의 한 달: `이다. 수익 수치, 폴더의 자리, 명령의 온 글은 싣지 않는다.

| 때 | 글 |
| --- | --- |
| 굳힘, 모두 지킴 | 조건을 모두 지켰다. 실제 돈에 넣을지는 사람이 정한다 |
| 굳힘, 체결의 견줌만 남음 | 본 뒤 `bundle reviewed`를 부른다 |
| 굳힘, 채우지 못함 | 모자란 조건의 이름과, 새로 셀 수 있는 가장 이른 달 |
| 굳힘, 견줌에서 짐 | 실전 묶음보다 순수익이 크지 않아 닫혔다 |
| 굳힘, 닫힌 묶음이거나 모르는 조건이 남음 | 닫혔다는 것, 또는 모르는 조건의 이름 |
| **견줌에 돌릴 명령이 있음** | 서버에서 `bundle status --month <달>`의 `comparison.command`를 한 번 돌리라는 글을 한 번. 돌리면 그 뒤의 거래일 저녁에 굳는다. 명령을 글에 싣지 않는 까닭은 매매 컨테이너가 아는 자리가 컨테이너 안의 자리라 서버에서 돌지 않기 때문이다. 견줌이 결과에 들지 않는 달이면 굳힌 글 끝에 볼 수 있다고만 덧붙인다 |
| 있어야 할 기록이 보이지 않음 | 굳히지 않았다는 것과 빠진 기록의 이름을 한 번. 폴더의 자리는 싣지 않는다 |
| 사람이 정할 달(자격만 모자라고 이기지 못함) | `bundle close`나 `bundle settle --never-qualified` 가운데 하나를 부르라는 글을 한 번 |
| 10번째에도 굳히지 못함 | 그만 본다는 것, 모르는 조건(또는 보이지 않는 기록)의 이름, 손으로 부를 명령 |

그 밖에 아직 굳힐 수 없는 저녁은 로그에만 남긴다. 굳힌 글을 보낼 함에 두지 못하면 10번 안에서 다음 저녁에 다시 부른다. 굳힌 달을 다시 굳혀도 한 줄이다.

#### 13.13.1 실전 장부 붙이기(켤 때만)

굳히는 명령이 그달의 실전 묶음을 알려면 실전 장부([실전 절차 설계 6](EngineLive.md#6-실전-장부))를 읽어야 한다. 덧붙임 구성 [deploy/compose.trading.live-ledger.yaml](../../../deploy/compose.trading.live-ledger.yaml)이 매매(모의) 컨테이너에 그 폴더를 붙인다. 붙여도 주문하거나 실전 계좌를 켜는 길은 생기지 않는다. **지금은 켜지 않는다.** 켜는 것은 사람이다.

| `.env`의 변수(호스트의 자리) | 붙는 자리 | 폴더 |
| --- | --- | --- |
| `ROBOFRAMEWORK_LIVE_LEDGER_DIR` | `/live-ledger` | 실전 장부(`bundles.jsonl`, `bundles.head.json`) |
| `ROBOFRAMEWORK_LIVE_TARGETS_DIR` | `/live-targets` | 실전 목표의 사본. `<실전 계좌 폴더>/service/targets`이고 **계좌 폴더 자체를 적지 않는다** |
| `ROBOFRAMEWORK_LIVE_POLICY_POINTER` | `/live-policy` | 실전의 가리키는 파일과 정책(`policies/<이름>`)이 든 폴더. 다시 학습 폴더의 `live-account` |

- **셋만, 읽기 전용으로** 붙인다. 그래서 낮에 친 물러나기(`leave.request.json`)를 여기서 끝맺지 않는다. 그것은 두 폴더에 쓸 수 있는 실전 매매 서비스가 한다(13.15). 실전 계좌 폴더의 나머지(주문 기록), 허가 폴더, 실전 주문용 키(4.1.2)는 붙이지 않는다. 목표와 봇 컨테이너는 그대로다.
- **셋이 모두 있어야 뜬다.** 변수가 비면 그 이름을, 폴더가 없으면 그 자리를 말하고 매매 컨테이너가 뜨지 않는다. Docker가 빈 폴더를 만들지 않는다. 아직 실전 목표나 정책이 없으면 사람이 빈 폴더를 만든다.
- 장부의 권한은 600이라 주인이 `ROBOFRAMEWORK_COLLECTION_USER`와 같아야 읽힌다. 읽는 쪽도 장부를 잠그는데, 읽기 전용으로 붙여도 되고 호스트에서 쓰는 명령과 서로 기다린다.
- 읽지 못함, 열지 않은 장부, 깨진 장부는 "실전 없음"이 아니라 모름이다. 실전 묶음을 알아야 하는 달은 굳지 않고 기다린다.
- **덧대지 않으면 실전 없음이다.** `.env`에 변수만 적어도 기본 구성은 넘기지 않는다. 실전을 켜기 앞에는 그것이 맞다. **실전을 켠 뒤에 이 구성을 빼먹고 띄우면 아무 말 없이 진 달이 진 것이 아니게 굳고, 굳힌 줄은 고칠 수 없다.** 그래서 한 번 준 뒤로는 매매 구성을 띄울 때마다 함께 준다. 이미지도 같다. 이 변수를 모르는 옛 이미지는 덧대도 "실전 없음"으로 센다.

**켜는 차례**(사람이 한다. 실전 계좌를 켜기 앞에 마친다. [켜는 차례](EngineLive.md#5-켜는-차례)).

1. 매매 이미지를 장부를 읽는 코드로 만든다(13.7.3의 3처럼).
2. **장부를 먼저 연다.** 호스트의 터미널에서 `ROBOFRAMEWORK_ACCOUNT=live`와 `ROBOFRAMEWORK_LIVE_LEDGER_DIR`을 그 한 번에만 주고 `python -m roboframework.trading live open`으로 `opened` 한 줄을 적는다([실전 절차 설계 7.5](EngineLive.md#75-묶음을-바꾸는-명령)). `.env`에 `live`를 적지 않는다. 열지 않고 덧대면 모두 모름이라 실전 묶음을 알아야 하는 달이 굳지 않는다. 틀리게 굳지는 않는다.
3. 폴더 셋이 있고 주인이 맞는지 보고 `.env`에 변수 셋을 적는다.
4. 지금 매매 구성을 띄운 덧붙임 구성(굳히기 구성을 포함해)을 모두 주고 `-f deploy/compose.trading.live-ledger.yaml`을 더해, 서비스를 다시 띄우지 않고 13.13의 `bundle status`를 한 번 부른다. 이어 장부를 바로 읽어 본다. `LiveLedger(entered=(), pending=None, tested_length=None)`가 나와야 한다.

   ```sh
   docker compose --env-file .env -f deploy/compose.trading.yaml <덧붙임 구성들> \
     -f deploy/compose.trading.live-ledger.yaml run --rm --no-deps --entrypoint python trading \
     -c 'import os, pathlib; from roboframework.trading.live_ledger import read_ledger; print(read_ledger(pathlib.Path(os.environ["ROBOFRAMEWORK_LIVE_LEDGER_DIR"])))'
   ```

5. 맞으면 같은 구성으로 `up --no-build --detach --wait trading`을 부른다.

되돌리기는 실전에 묶음을 넣기 앞에만 한다. 이 구성을 빼고 다시 띄우면 앞과 같다. 넣은 뒤에는 빼지 않는다. 굳히기를 멈추려면 굳히기 구성(13.13)과 함께 뺀다.

### 13.14 두 계좌의 설정 확인(`live-check`)

실전을 띄우기 앞에 모의와 실전의 설정을 나란히 놓고, 폴더와 저장 파일과 구성의 이름이 하나도 겹치지 않는지 본다([실전 절차 설계 4.2](EngineLive.md#42-틀린-계좌로-주문하는-길을-막는-검사), 8절의 5단계). 코드는 [live_check](../../../src/roboframework/services/live_check.py)다. 읽기만 하고 만들거나 고치지 않는다. docker도 네트워크도 부르지 않는다. 호스트에서 돌린다.

```sh
uv run python -m roboframework.services live-check --paper-env-file .env --live-env-file <실전의 환경 변수 파일>
```

**무엇을 읽나.**

- **모의**: `--paper-env-file`, 없으면 변수 `ROBOFRAMEWORK_PAPER_ENV_FILE`([PAPER_ENV_FILE_ENV](../../../src/roboframework/services/live_check.py#PAPER_ENV_FILE_ENV)), 그것도 없으면 지금 폴더의 `.env`다. 셸의 환경 변수는 섞지 않는다. 실전의 환경에서 부르면 실전의 값이 모의의 것으로 읽히기 때문이다(기본 자리를 셈할 `HOME`과 `XDG_*`만 셸에서 읽음).
- **실전**: `--live-env-file`, 없으면 지금 프로세스의 환경 변수다.
- **셸과 다름**: 두 설정을 모두 파일로 주었을 때, 여기서 쓰는 이름이 셸에도 있고 파일의 값과 다르면(파일에 없는 것도) 모름이다. Compose는 파일보다 셸의 값을 먼저 쓰기 때문이다. 실전을 환경 변수로 줄 때는 견주지 않는다. 그때는 셸이 곧 실전의 설정이라 모의의 파일과 다른 것이 맞다. 모의 구성은 그 셸에서 띄우지 않는다.
- **읽지 못한 줄**: 빈 줄과 `#` 줄 밖에 `이름=값` 꼴이 아닌 줄이 하나라도 있으면 줄 번호만 말하고 모름이다. Compose는 `이름: 값`, `이름 = 값`, 여러 줄에 걸친 따옴표 값도 읽어, 우리가 놓친 줄이 진짜 설정일 수 있다. 여기서 쓰는 이름의 값에 역슬래시가 있거나 `#`로 시작하는 것도 읽는 법이 갈리므로 같다.
- **키의 값과 계좌번호는 읽지 않는다.** 환경 변수 파일에서는 이름을 먼저 보고, 아래에서 쓰는 이름의 줄만 값을 읽는다. 키 저장 파일은 이름과 자리와 권한만 보고 열지 않는다. 경로가 아닌 값은 잘못 붙여 넣은 키일 수 있으므로 화면에 옮기지 않고 변수 이름만 말한다. `/`로 시작해도 첫 폴더부터 없으면 경로로 보지 않는다. 한도 파일의 이름과, 우리 구성 파일에 없는 `COMPOSE_PROJECT_NAME`의 값도 옮기지 않는다. 파일 이름의 줄바꿈 같은 보이지 않는 글자는 `\n`처럼 바꿔 적어, 이름으로 출력의 줄을 꾸며 낼 수 없게 한다.

**견주는 것.**

| 자리 | 모의의 변수 | 실전의 변수 |
| --- | --- | --- |
| 계좌 폴더 | `ROBOFRAMEWORK_TRADING_DIR` | 같음(또는 `ROBOFRAMEWORK_LIVE_TRADING_DIR`) |
| 한도와 긴급 정지의 폴더 | `ROBOFRAMEWORK_RISK_DIR`, `ROBOFRAMEWORK_RISK_SETTINGS`의 폴더 | 같음. 한도 파일도 있어야 한다 |
| 정지 파일의 폴더 | 없음(모의는 위 한도 폴더의 `HALT`) | `ROBOFRAMEWORK_LIVE_HALT_DIR`(꼭 적음). `HALT`만 두는 폴더다(14.9) |
| 목표 폴더 | `ROBOFRAMEWORK_TARGETS_DIR` | 같음 |
| 보낼 함과 답의 폴더 | `ROBOFRAMEWORK_TELEGRAM_DIR` | 같음 |
| 1층 모델의 폴더 | `ROBOFRAMEWORK_TARGETS_MODELS_DIR`(안 쓰면 비움) | 같음(꼭 적음) |
| 가리키는 파일의 폴더 | `ROBOFRAMEWORK_POLICY_POINTER`(안 쓰면 비움) | `ROBOFRAMEWORK_LIVE_POLICY_POINTER`(또는 같음) |
| 허가 폴더 | 없음 | `ROBOFRAMEWORK_LIVE_PERMIT_DIR` |
| 실전 장부 | 없음 | `ROBOFRAMEWORK_LIVE_LEDGER_DIR` |
| 키 저장 파일 | 4.1.2의 표의 파일 모두와 기존 저장소 | `ROBOFRAMEWORK_SECRETS_FILE`(또는 `ROBOFRAMEWORK_TRADING_SECRETS_FILE`). 이름이 `secrets-trading-live.json`이어야 한다. 비면 기존 저장소로 읽히므로 꼭 적는다 |
| 구성의 이름 | `compose.trading.yaml`의 `name` | `compose.trading-live.yaml`의 `name`(7단계에서 만듦). 환경 변수 파일에 `COMPOSE_PROJECT_NAME`이 있으면 그것 |

- **실전의 자리 하나하나**를 모의의 위 자리, 모의가 쓰는 다른 폴더(수집 데이터, 시도 기록, 에이전트, LLM, 피드백, 숙제 등), 실전의 다른 자리와 짝지어 본다. 한쪽 계좌의 자리가 다른 쪽이 "함께 쓰는 폴더"(수집 데이터 등) 안에 있어도 문제다. 함께 쓰는 폴더끼리는 같아도 된다. 열쇠 파일은 두 계좌가 함께 쓴다(4.1.2).
- **문제인 것**: 같은 곳, 한쪽이 다른 쪽의 안, 링크를 따라가면 같은 곳, 이름만 다른 같은 파일(하드 링크), 같은 폴더를 다른 자리에 붙인 것(bind mount, `/proc/self/mountinfo`로 봄), 실전의 자리 자신이나 그 안에 링크, 하드 링크, 다른 곳을 붙인 자리가 있는 것, 모의의 폴더와 함께 쓰는 폴더 안에서 실전의 자리로 이어진 링크나 붙인 자리, 두 구성의 이름이 같거나 실전의 이름이 우리의 다른 구성이나 실전 구성 파일의 이름과 맞지 않는 것.
- **자격의 폴더**: 실전 매매 컨테이너에 통째로 붙는 여섯(13.15.1)이 데이터 폴더와 같거나 그것을 품으면 문제다. 데이터 폴더 안에 있는 것은 괜찮다.
- **연습의 것**(13.16): 실전의 설정에 `LD_PRELOAD`, `SSL_CERT_…`, `FAKETIME…`, `ROBOFRAMEWORK_PRACTICE_…`가 있거나, 여기서 읽는 값이 `/practice`나 그 안이면 문제다.
- **모의 보유 분석**(13.7.7)의 `ROBOFRAMEWORK_PAPER_HOLDINGS_DIR`는 모의 컨테이너 안에서만 쓰는 경로다. 모의의 호스트 경로는 이미 검사하는 모의 계좌 폴더에서 정해진다. 실전의 보유 폴더 설정과 `ROBOFRAMEWORK_PAPER_HOLDINGS_APPLY`를 켠 설정은 문제로 처리한다.
- **그 밖의 문제**: 실전의 것이 빠졌거나, 없거나, 상대 경로이거나, 종류가 다르거나, 주인이 다르거나, 권한이 느슨한 것(폴더와 한도 파일은 남이 쓸 수 있음, 키 저장 파일과 열쇠 파일은 남이 읽을 수 있음). 실전의 자리의 부모 폴더 가운데 남이 바꿀 수 있는 것(주인이 이 사용자나 root가 아니거나, 남이 쓸 수 있고 sticky가 아님). 부모를 바꾸면 폴더를 통째로 갈아 끼울 수 있기 때문이다. `ROBOFRAMEWORK_ACCOUNT`가 실전은 `live`, 모의는 비었거나 `paper`가 아닌 것. 이름이 `KIS_LIVE_ORDER_`로 시작하는 변수가 있는 것. 모의의 설정에 적은 실전의 자리(13.13.1의 셋, 봇이 보는 14.9의 둘)가 실전의 설정과 다른 곳인 것. 두 환경 변수 파일이 같은 파일인 것.
- **겹쳐도 되는 것 둘**: 실전 목표의 사본(`ROBOFRAMEWORK_LIVE_TARGETS_DIR`)은 실전 계좌 폴더의 `service/targets`여야 하고, 가리키는 파일의 폴더는 다시 학습 폴더(`ROBOFRAMEWORK_RETRAIN_DIR`)의 `live-account`([실전 절차 설계 4.1](EngineLive.md#41-정한-것), S77)여야 하고 그 안에 있어도 된다. 다시 학습 폴더의 `live`나 `work`, 다른 곳은 문제다. 두 설정 어디에도 다시 학습 폴더가 없으면 모름이다.
- 모의 폴더의 느슨한 권한은 `알림`으로만 말하고 답을 바꾸지 않는다. 도는 모의 계좌의 폴더를 이 명령 때문에 고치게 하지 않는다.

**모르는 것은 통과가 아니다.** 모의의 설정을 읽지 못함, 모의의 꼭 있어야 하는 자리(앞의 넷)를 모름, 적은 모의의 자리(앞의 여섯과 키 저장 파일)가 실제로 없거나 종류가 다름(잘못 적은 자리와 견준 것은 견준 것이 아님), 값에 `$`가 있어 자리를 알 수 없음(변수를 풀지 않음), 폴더를 읽을 권한이 없음, 한 폴더의 것이 100만 개를 넘어 다 보지 못함, 붙인 자리의 목록을 읽지 못함(Linux가 아님), 이 명령이 모르는 경로 변수(`ROBOFRAMEWORK_…_DIR`처럼 끝나는 새 이름), 실전 구성 파일이 아직 없음은 모두 `모름`이다. 그래서 **7단계에서 실전 구성을 만들기 앞에는 통과하지 않는다.**

| 답 | 종료 코드 | 언제 |
| --- | --- | --- |
| 통과 | `0` | 문제도 모름도 없음 |
| 문제 | `1` | 문제가 하나라도 있음(모름이 함께 있어도) |
| 모름 | `3` | 문제는 없고 모르는 것이 있음 |
| 준비되지 않음 | `4` | 실전의 설정을 아직 정하지 않음: `ROBOFRAMEWORK_ACCOUNT`가 `live`가 아니고 실전의 계좌 폴더와 허가 폴더의 변수(`ROBOFRAMEWORK_LIVE_TRADING_DIR`, `ROBOFRAMEWORK_LIVE_PERMIT_DIR`)도 없음. **지금이 이것이다** |

**보지 못하는 것.** 실전의 한도 파일에 적은 정지 파일의 자리(컨테이너 안의 경로라 호스트에서 견줄 수 없다. 실전 매매 서비스가 뜰 때 본다, 13.15), 붙임의 값(실전 구성이 이 폴더들을 어느 컨테이너에 어떻게 붙이는지), `docker compose -p`로 준 이름, 이미 떠 있는 컨테이너가 실제로 쓰는 폴더, 두 키가 다른 계좌의 것인지는 보지 않는다. 마지막 것은 주문 명령이 확인값으로 본다. 본 뒤에 폴더를 바꾸면 모른다. 띄우기 바로 앞에 다시 돌린다.

**허가의 조건으로 부르기.** [live_check_problem](../../../src/roboframework/services/live_check.py#live_check_problem)`(environ: Mapping[str, str]) -> str | None`은 `environ`을 실전의 설정으로, `ROBOFRAMEWORK_PAPER_ENV_FILE`(절대 경로)을 모의의 설정으로 보고, 통과면 `None`, 아니면 까닭의 글을 돌려준다. 여기서는 지금 폴더의 `.env`를 찾지 않는다. 변수가 없으면 모름이다. 모두 보려면 [check_live_settings](../../../src/roboframework/services/live_check.py#check_live_settings)가 돌려주는 [LiveCheck](../../../src/roboframework/services/live_check.py#LiveCheck)를 본다.

### 13.15 실전 매매 서비스의 글과 답(아직 뜨지 않음)

`ROBOFRAMEWORK_ACCOUNT=live`인 매매 서비스는 구성과 거절까지 만들었지만 **아직 켜지 않았다.** 사용자의 동의 앞에는 띄우지 않는다(13.15.1). 지금은 시험에서만 돈다. 코드는 [trading_live](../../../src/roboframework/services/trading_live.py)다. 모의는 이 모듈을 가져오지 않는다.

- 매매 고리는 장부가 바뀌었을 때 저장된 보유 조회를 뒷작업으로 옮긴다(14.9). 조회 파일을 읽거나 쓰지 못한 경우에도 매매 고리는 계속 돈다.

- **뜨지 않는 설정**([live_problems](../../../src/roboframework/services/trading_live.py#live_problems)): 피드백(`ROBOFRAMEWORK_TELEGRAM_FEEDBACK`)을 켬, 투자 이력 올리기의 별칭을 줌, 모의의 묶음 굳히기를 켬, 한도 파일이 보는 정지 파일이 `ROBOFRAMEWORK_LIVE_HALT_DIR`의 `HALT`가 아니거나 알 수 없음, 그 정지 파일이 한도 파일의 폴더 밖임(14.10), 실전 장부의 폴더나 가리키는 파일의 폴더에 쓸 수 없음. 실전 컨테이너에서는 정지 파일의 폴더를 한도 폴더 안의 한 자리로 붙이고 `halt_file`을 그 이름(예: `halt/HALT`)으로 적는다. 정지 파일이 어긋나면 봇의 `/halt`가 "멈췄다"고 답해도 실전이 멈추지 않는다. 매매 고리([TradingLoop](../../../src/roboframework/services/trading.py#TradingLoop))도 만들 때 앞의 셋을 다시 본다. 까닭마다 할 일을 붙인다. 봇과 폴더를 보는 나머지 거절은 13.15.1에 있다.
- **요청의 이름**은 주문 명령과 같은 `live_request_id`([주문 구성 요소 설계 8.2](EngineTrading.md#82-실전에서만-보는-것), `live-trade-<날짜>-<목표 해시 앞 8자>`)다. 이름에 해시가 있어 목표가 바뀌면 이름도 바뀌고 앞의 답은 쓰이지 않는다.
- **허가·장부 연동**([live_permit_decision](../../../src/roboframework/services/trading_live.py#live_permit_decision), [test_trading_permit](../../../tests/unit/roboframework/services/test_trading_permit.py)): `ROBOFRAMEWORK_APPROVAL_DAYS`를 보지 않는다. `ROBOFRAMEWORK_LIVE_PERMIT_DIR`가 설정되어 있으면 허가 파일과 실전 장부(`ROBOFRAMEWORK_LIVE_LEDGER_DIR`)의 지금 묶음 첫날을 읽어 판정한다. 허가가 없거나 기간 밖이면 주문·미리 보기 요청 전에 거절 까닭(할 일 포함)을 알리고 그날을 건너뛴다(`order.detail = live_permit_refused`). `sell`은 묻지 않고, `run`은 바뀐 뒤 세 거래일까지 묻고(`changed_day` 1~3) 넷째 거래일부터 묻지 않는다. `read`·`ask`·미설정·판독 불가면 매일 묻는 쪽을 유지한다.
- **글**은 `live_approval`([외부 연결 설계 8.7](Connectors.md#87-모의와-실전을-가르는-글과-버튼))이고 미리 보기에서 위험 관리가 받아들인 주문만 적는다. 그 앞에 막힌 주문까지 있는 주문 목록(13.5.1)을 `[실전매매]`로 보낸다. 다 적을 수 없게 많으면 그날은 주문하지 않는다. 글로 바꾸라는 안내는 없다. 서비스의 다른 글도 모두 `[실전매매]`로 시작하고, 자동 투자를 켜는 곳은 컴퓨터의 명령만 말한다.
- **요청 파일**: 묻기 바로 앞에 `<실전 계좌 폴더>/service/requests/<이름>.json`을 쓴다([주문 구성 요소 설계 8.2](EngineTrading.md#82-실전에서만-보는-것)의 모양). 쓰지 못하면 묻지 않고 그날을 끝낸다. 주문 명령은 이 파일과 답을 스스로 다시 본다.
- **스스로 잠근 것**([주문 구성 요소 설계 9.5](EngineTrading.md#95-종료-코드), EngineLive.md 7.3). 엔진은 이상을 보면 실전을 잠그고, 사람이 `live clear`를 하기 전에는 다음 날에도 주문하지 않는다. 서비스는 [locked_text](../../../src/roboframework/services/trading_live.py#locked_text)로 알린다.
  - 결과 파일에 `stopped`가 있으면 상태가 `done`이어도 주문 결과의 둘째 줄에 잠겼다는 것과 까닭을 적는다. 까닭은 계좌번호와 키 꼴을 가리고 300자에서 자르며, 가리지 않은 메시지 줄은 따로 적지 않는다.
  - 까닭에 `NOT locked`가 있거나 잠금 파일이 없으면 잠겼다고 하지 않는다. "스스로 잠그지 못했어요"라고 하고 `/halt`를 말한다.
  - **잠긴 날의 아침**: 이상이 있어도 읽기는 되므로(EngineLive.md 7.3) 시험 회차가 목록을 만든다. 서비스는 잠금 파일을 보고([lock_refusal](../../../src/roboframework/services/trading_live.py#lock_refusal)) 목록마다 나가지 않는 주문이라고 적어 보이고([locked_listing](../../../src/roboframework/services/trading_live.py#locked_listing)), 이어서 잠긴 까닭과 푸는 법을 적는다([locked_preview_text](../../../src/roboframework/services/trading_live.py#locked_preview_text)). 승인 단추도 요청 파일도 없고 그날은 거기서 끝난다. 오늘 풀어도 다음 거래일부터 다시 묻는다. 시험 회차가 다른 까닭으로 실패하면 그 까닭 뒤에 잠긴 것을 붙인다([locked_notice](../../../src/roboframework/services/trading_live.py#locked_notice)).
  - 진짜 회차가 `live trading is locked`로 거절되면 "실전이 스스로 잠긴 채라 주문하지 않았어요"와 잠긴 때, 까닭을 적는다. 그 밖의 거절은 13.7.6 그대로다. 결과가 잠금을 말하지 않는데 잠금 파일이 있으면 글의 끝에 붙인다.
  - **`already_ran`**: 주문하는 도중에 서비스와 명령이 함께 죽었다 다시 켜지면, 다시 부른 회차가 종료 코드 0으로 끝난다. 앞의 회차에서 주문이 나갔을 수 있다는 것과, 잠금 파일을 보아 잠겼는지를 적는다.
  - **저녁**: 글은 그날 하나다. 체결 적기를 끝내 하지 못했으면 그것을 말하고, 탈 없이 끝났거나 한 번도 하지 못한 채 22시가 지났으면 잠겨 있을 때만 말한다. 보낼 함에 둔 뒤에만 상태 파일의 `notices`에 `evening_told`를 적으므로, 두지 못했으면 다음 tick에 다시 하고 다시 켜도 또 보내지 않는다. 상태 파일을 쓰지 못하면 프로세스가 기억해 같은 글도, 체결 적기도 되풀이하지 않는다. 그 채로 다시 켜면 한 번 더 갈 수 있다.
  - **아침에 목록을 보이지 못해도** 잠긴 것을 말한다: 자동 투자가 꺼져 있음(꺼짐은 이레에 한 번 알리지만 잠긴 것은 날마다), 미리 보기 파일이나 목표의 사본을 읽지 못함.
  - **끝나지 않은 일이 여럿**이면 이름을 모두 적는다. 그 가운데 주문하는 회차가 있으면 주문이 나갔을 수 있다고 말한다. 뒤에 이상이 나 까닭이 바뀌어도 같다.
  - **주문 기록에 끝나지 않은 회차가 있으면** `adopt`를 먼저 해야 `live clear`가 된다고 말한다. 주문하는 도중에 죽은 다음 날이 이렇다. 기록을 읽지 못하면 이 말을 하지 않는다.
  - 명령이 결과 파일을 남기지 못하고 끝났거나 장 마감 뒤의 체결 적기를 끝내 하지 못했으면 서비스가 잠금 파일을 보고 [trouble_text](../../../src/roboframework/services/trading_live.py#trouble_text)를 적는다. 잠겼으면 잠긴 것과 까닭, 증권사 앱에서 확인할 것, `live clear`를 하기 전에는 다음 날에도 주문하지 않는다는 것이다. 체결을 읽지 못한 채 저녁이 끝나면 늘 이렇다. "다음 날 매매는 그대로 한다"는 모의에서만 말한다. 잠기지 않은 실패(잠그기 앞의 설정 오류)면 잠기지 않았다고 적는다.
  - 실전의 메시지, 문제, 표준 오류 줄은 계좌번호와 키 꼴을 가리고 300자에서 자르고, 명령이 붙인 `stopped: LiveRefused: ` 같은 머리말을 뗀다. 종료 코드 1이면 숫자도 적지 않는다([clean_line](../../../src/roboframework/services/trading_live.py#clean_line)).
  - 모의의 결과에는 이 칸도 상태도 없어 글이 앞과 바이트까지 같다.
- **낮에 친 물러나기를 끝맺는다.** `live leave`를 07:00~18:00에 치면 장부의 폴더에 `leave.request.json`만 남는다([실전 절차 설계 7.5](EngineLive.md#75-묶음을-바꾸는-명령)). 매매 고리의 [LeaveWatch](../../../src/roboframework/services/trading_live.py#LeaveWatch)가 18:10부터 다음 날 07:00까지 tick마다 이 파일이 있는지 보고, 있으면 엔진의 `finish_leave`를 부른다. 쉬는 날에도 한다. 증권사를 부르지 않는다.
  - 실전 매매 서비스에 둔 까닭: 이 일은 `ROBOFRAMEWORK_ACCOUNT=live`, 실전 계좌 폴더, 쓸 수 있는 장부의 폴더(`ROBOFRAMEWORK_LIVE_LEDGER_DIR`)와 가리키는 파일의 폴더(`ROBOFRAMEWORK_LIVE_POLICY_POINTER`)가 모두 있어야 한다. 모의 매매와 다시 학습의 살핌에는 없다. 실전의 구성을 만들 때 두 폴더를 쓰기로 붙인다. 쓸 수 없으면 서비스가 뜨지 않는다.
  - 못 하면 까닭과 할 일을 그 밤에 한 번 알리고 30분마다 다시 한다. 되었으면 보낼 때까지 알린다. 두 가지를 `<실전 계좌 폴더>/service/leave.json`에 적어 다시 켜도 이어 간다(끝맺기를 시작했고 아직 알리지 않음, 못 한다고 알린 밤). 요청이 없어졌는데 장부가 현금이 아니면 사람이 지운 것이므로 말하지 않는다.
  - 현금으로 바꿨는데 요청 파일만 지우지 못했으면 그렇게 말하고 파일을 지우라고 한다.
  - **요청이 남은 아침에는 주문하지 않는다.** 앞의 묶음으로 새로 사지 않기 위해서다. 요청이 있으면 시험 회차도 부르지 않고, 승인을 묻지도 요청 파일을 쓰지도 않으며, 까닭과 할 일을 말하고 그날을 끝낸다(상태 파일의 까닭은 `leave_pending`). 물은 뒤에 요청이 생겨도 주문 단계에서 다시 보고 주문 명령을 부르지 않는다. 주문 명령을 부른 뒤 죽었다 켜진 때면 주문이 나갔을 수 있다고 함께 말한다. 볼 수 없는 까닭은 [LeaveUnknown](../../../src/roboframework/services/trading_live.py#LeaveUnknown)이다.
  - **요청이 있는지 볼 수 없으면** 잠깐의 탈일 수 있어 고리마다(30초) 다시 보고, 보이면 그때 묻는다. 10분이 지나거나 개장 2분 앞이 되면 요청이 있는 날처럼 그날을 끝낸다. 주문 직전에는 1초 사이로 세 번만 보고, 그래도 볼 수 없으면 주문하지 않는다. 볼 수 있는 날의 주문은 늦어지지 않는다.
  - **요청 파일만 지우는 것은 물러나기의 취소가 아니다.** 낮의 `live leave`는 `sell` 허가도 만들어 앞 묶음의 매수는 거절되고, 밤에 끝맺다 실패했으면 장부에 현금의 줄(`planned`)이 남아 있다. 그래서 아침 글은 18:10에 저절로 다시 끝맺는다는 것과 되지 않으면 18:00 뒤에 `live leave`를 다시 치라는 것만 말한다. 묶음이 이미 현금이고 파일만 남은 날에만 파일을 지우라고 한다.
  - 한계: `leave.json`을 쓸 수 없으면(가득 찬 디스크, 권한) 켜져 있는 동안은 기억하지만, 다시 켜면 못 한다는 글을 그 밤에 한 번 더 말하고, 끝맺은 글은 보내지 못한 채 꺼졌으면 가지 않는다.
  - 끝맺은 뒤의 파는 주문도 지금은 날마다 아침에 승인을 묻는다. 허가가 `sell`이어도 같다.
  - 이 서비스가 꺼져 있으면 요청이 남는다. 18:00 뒤에 `live leave`를 다시 치면 된다.
- **실전의 단추를 처리한다**(14.12, [실전 절차 설계 7.6](EngineLive.md#76-실전의-버튼)). 매매 고리의 [LiveRequests](../../../src/roboframework/services/live_requests.py#LiveRequests)가 18:10부터 다음 날 07:00까지 tick마다, 물러나기를 끝맺은 뒤에 `<실전 텔레그램 폴더>/live_requests/`에 요청이 있으면 엔진의 `answer_requests`를 부른다. 요청이 없으면 아무것도 읽거나 쓰지 않는다. 엔진에는 부를 때마다 지금을 재는 시계를 넘긴다.
  - **차례**: 엔진이 바꿈 → 이미 한 단추로 적음(14.12) → 답을 보낼 함에 둠 → 답했다고 적음(`<실전 계좌 폴더>/service/live_requests.json`) → 요청을 지움. 바꾼 뒤 끊기면 엔진이 두 번 바꾸지 않고 같은 답을 주고, 답한 뒤 끊기면 지우기만 한다. 답을 둔 바로 뒤 적기 앞에 끊긴 때만 같은 답이 한 번 더 간다. 답이 빠지는 일은 없다.
  - **`failed`**(끝맺지 못했거나 장부를 알 수 없음)는 요청을 남기고 [RETRY](../../../src/roboframework/services/live_requests.py#RETRY)(30분) 뒤에 다시 한다. 요청마다 말한 까닭을 모두 적어 두어, 며칠 이어지거나 두 까닭이 번갈아 나와도 까닭 하나에 글 하나다. 날짜, 시각, 여섯 자리가 넘는 번호만 다른 까닭은 같은 것으로 본다. 작은 숫자(종료 코드 1과 137)가 다르면 다른 까닭이다. 300자로 자르기 앞의 글로 견준다. 기다리는 동안 새 요청이 오면 바로 한다.
  - 실전의 자리를 알 수 없거나 뜻밖의 탈이면 요청을 남기고 까닭을 한 번 알린 뒤 30분마다 다시 한다. 다른 명령이 장부를 쥐고 있으면 말없이 다음 tick에 한다.
  - 실전에 넣은 답에는 되돌리기 단추를 붙인다. 돌아갈 묶음이 없거나 장부를 모르면 붙이지 않는다. 실전의 목표를 만들지 못한 아침(`no_policy`)에도 그 알림 뒤에 단추가 있는 글을 하나 둔다.
  - 답의 글은 계좌번호와 키 꼴을 가리고 300자에서 자른다. 모델의 이름은 남긴다. 단추는 주문을 켜지 않는다.
  - 이 일의 실패는 매매와 긴급 정지를 막지 않는다.
- **실전 매매 서비스에 줄 자리**는 13.15.1의 표다.
  - "실전에 넣기"의 자격에만 쓰는 폴더 여섯(다시 학습, 시도, 운용, 1층 확인, 2층 확인, 홀드아웃)은 `create_host_path: true`로 붙인다. 빈 폴더로 떠도 넣기만 거절되고 매매, 긴급 정지, 되돌리기는 그대로다. 뜨지 않는 것이 더 나쁘다.
  - 이 폴더들과 연구 설정은 매매 서비스가 뜰 때 검사하지 않는다. 다만 연구 설정은 파일이라 없으면 Docker가 뜨지 않게 한다.
- **보낼 함과 답**은 실전의 텔레그램 폴더에만 있다. 서비스마다 `ROBOFRAMEWORK_TELEGRAM_DIR`이 하나라 남의 답을 읽을 길이 없다. 두 폴더를 잘못 같게 이어도 이름이 달라 모의의 답은 실전의 답이 되지 않는다.

#### 13.15.1 띄우기와 끄기

**사용자가 동의하기 앞에는 아래의 어느 것도 하지 않는다.** 실제 돈의 계좌다. 에이전트는 띄우지 않고, 허가(`live permit`)와 실전의 `auto on`은 사람만 친다. 지금은 주문 상수가 거짓이라 띄워도 주문은 나가지 않는다. 켜도 되는 때는 [켜는 차례](EngineLive.md#5-켜는-차례)가 정한다.

**구성**은 [deploy/compose.trading-live.yaml](../../../deploy/compose.trading-live.yaml) 하나다. 서비스는 `targets`와 `trading` 둘이고 봇은 모의의 것이 함께 본다(14.9). 모의의 구성에 덧붙이는 파일이 아니라 혼자 준다. `.env`가 아니라 **실전만의 환경 변수 파일**을 준다.

- 구성의 이름은 `roboframework-trading-live`, 이미지는 `roboframework-gpu:live`와 `roboframework-collection:live`(`ROBOFRAMEWORK_LIVE_GPU_IMAGE`, `ROBOFRAMEWORK_LIVE_COLLECTION_IMAGE`로 바꿈)다. 모의의 것과 겹치지 않아 어느 쪽을 내리거나 새로 만들어도 다른 쪽은 그대로다. 봇의 안내와 `live-check`가 이 이름을 쓰므로 바꾸지 않는다.
- **이름이 다르면 띄워지지 않는다.** 셸이나 환경 변수 파일의 `COMPOSE_PROJECT_NAME`, 잘못 준 `-p`가 모의의 이름이면 도는 모의 컨테이너가 실전의 것으로 갈아치워지거나 내려간다. 그래서 구성이 [deploy/live-project/](../../../deploy/live-project/roboframework-trading-live.yaml)의 `<구성의 이름>.yaml`을 `include`로 부른다. 그 폴더에는 실전의 이름의 빈 파일 하나만 있어, 다른 이름이면 `open …/live-project/<이름>.yaml: no such file`로 `up`, `create`, `run`, `config`가 시작하지 않는다. **내리는 명령은 이것으로 다 막지 못한다.** `COMPOSE_PROJECT_NAME`이 있으면 Compose는 구성 파일을 읽지 못해도 그 이름만으로 `down`, `stop`, `rm`을 한다(v5.1.3에서 확인). 그래서 모든 명령에 `-p roboframework-trading-live`를 넣는다. `-p`가 `COMPOSE_PROJECT_NAME`을 이기고, 잘못 준 `-p`는 내리는 명령도 거절된다.
- 다른 구성의 띄우는 명령에 딸려 뜨지 않는다. 실전의 변수가 비면 `config`부터 그 이름을 말하고 실패한다. 모의의 `.env`에는 `ROBOFRAMEWORK_ACCOUNT`와 `ROBOFRAMEWORK_LIVE_PERMIT_DIR`이 없어 잘못 주어도 뜨지 않는다. 컨테이너 안의 계좌는 파일에 적은 값과 상관없이 늘 `live`다.
- 키는 `ROBOFRAMEWORK_SECRETS_FILE`(이름은 `secrets-trading-live.json`)과 열쇠 파일로만 준다. 환경 변수로 받지 않는다. 데이터 폴더의 `services/`에는 시세용 접근 토큰이 있어 빈 폴더로 가린다. 데이터 폴더에 `services`가 없으면 컨테이너가 뜨지 않는다(수집을 한 번 돌리면 생긴다).

| 실전의 환경 변수 파일에 적는 것(호스트의 자리) | `trading` | `targets` |
| --- | --- | --- |
| `ROBOFRAMEWORK_ACCOUNT=live` | 안에서 늘 `live` | 같음 |
| `ROBOFRAMEWORK_TRADING_DIR`, `ROBOFRAMEWORK_TELEGRAM_DIR`(실전만의 것) | 쓰기 | 없음 |
| `ROBOFRAMEWORK_LIVE_LEDGER_DIR`, `ROBOFRAMEWORK_LIVE_POLICY_POINTER` | 쓰기 | 읽기 |
| `ROBOFRAMEWORK_TARGETS_DIR`(실전만의 것) | 읽기 | 쓰기 |
| `ROBOFRAMEWORK_TARGETS_MODELS_DIR`(실전만의 것) | 없음 | 쓰기 |
| `ROBOFRAMEWORK_RISK_DIR`, `ROBOFRAMEWORK_LIVE_HALT_DIR`, `ROBOFRAMEWORK_LIVE_PERMIT_DIR`, `ROBOFRAMEWORK_SECRETS_FILE` | 읽기 | 없음 |
| `ROBOFRAMEWORK_DATA_DIR` | 읽기 | 읽기 |
| `ROBOFRAMEWORK_JOURNAL_DIR`, `ROBOFRAMEWORK_ALLOCATION_DIR`, `ROBOFRAMEWORK_CONFIRMATION_DIR`, `ROBOFRAMEWORK_HOLDOUT_DIR`, `ROBOFRAMEWORK_RESEARCH_SETTINGS` | 읽기 | 읽기 |
| `ROBOFRAMEWORK_RETRAIN_DIR`, `ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR` | 읽기 | 없음 |
| `ROBOFRAMEWORK_EXPERIMENTS_DIR` | 없음 | 읽기 |

- `ROBOFRAMEWORK_COLLECTION_USER`에는 폴더의 주인을 적는다. `ROBOFRAMEWORK_MARKET_HOLIDAYS`, `ROBOFRAMEWORK_RISK_SETTINGS_NAME`, `ROBOFRAMEWORK_SECRETS_KEY_FILE`은 비워도 된다(모의와 같은 기본).
- **정지 파일.** 실전의 한도 폴더 안에 빈 폴더 `halt`를 만들고 한도 파일에 `halt_file = "halt/HALT"`를 적는다. 컨테이너에서는 그 자리에 `ROBOFRAMEWORK_LIVE_HALT_DIR`이 붙는다. 호스트의 `<한도 폴더>/halt`는 늘 비어 있다. 호스트에서 실전의 정지를 보거나 풀 때는 두 서비스와 **같은 환경 변수 파일**(`ROBOFRAMEWORK_LIVE_HALT_DIR`이 든 것)로 `python -m roboframework.risk status`와 `resume`을 부른다([위험 관리 설계 5.2](EngineRisk.md#52-명령)). 한도 파일은 컨테이너와 달리 호스트의 자리(`ROBOFRAMEWORK_RISK_DIR` 안)를 `--settings`로 준다.

**뜨기 앞의 거절.** 까닭을 모두 모아 ` -> `와 할 일을 붙여 로그에 적고 `2`로 끝난다. 다시 뜨고 끝나기를 되풀이하므로 고치면 저절로 뜬다. 텔레그램으로는 알리지 않는다.

| 보는 것 | 거절하는 때 |
| --- | --- |
| 봇이 실전을 보는가([watch_problem](../../../src/roboframework/services/live_start.py#watch_problem)) | 실전 텔레그램 폴더의 `bot_watch.json`([WATCH_FILE](../../../src/roboframework/services/live_start.py#WATCH_FILE))이 없거나, 깨졌거나, [WATCH_KEEP](../../../src/roboframework/services/live_start.py#WATCH_KEEP)(10분)보다 오래되었거나, 봇의 정지 폴더가 이 서비스의 것과 다름 |
| 정지 파일 | 한도 파일의 `halt_file`이 `ROBOFRAMEWORK_LIVE_HALT_DIR`의 `HALT`가 아님, 한도 폴더 밖임, 알 수 없음 |
| 목표 폴더([targets_problem](../../../src/roboframework/services/live_start.py#targets_problem)) | 새것부터 다섯 날의 목표와 결과 가운데 실전의 것이 아닌 것이 있음. 목표 서비스도 같은 것을 본다 |
| 계좌 폴더([account_problem](../../../src/roboframework/services/live_start.py#account_problem)) | `account.json`이 없는데 주문 기록, 증권사 주문의 기록, 실전이 아닌 그날 상태가 있음 |
| 장부와 가리키는 파일의 폴더 | 쓸 수 없음 |
| 키 저장 파일([store_problem](../../../src/roboframework/services/live_start.py#store_problem)) | 실전 주문용 셋이 아닌 이름이 있음. 이름과 값은 말하지 않고 개수만 말한다 |
| 켜면 안 되는 기능 | 피드백, 이력 올리기, 묶음 굳히기 |

- **봇의 표시**: 봇([write_watch](../../../src/roboframework/services/live_start.py#write_watch))이 두 실전 폴더를 쓸 수 있을 때 1분에 한 번 `{"at", "halt"}`를 적는다. `halt`는 정지 폴더의 장치와 inode라 컨테이너마다 이름이 달라도 견줄 수 있다. 정지 폴더를 지우고 다시 만들면 둘 다 다시 띄운다.
- 한계: 뜬 뒤에 봇이 멈추거나 덧붙임 구성을 빼는 것은 보지 않는다. 그때는 실전의 승인을 받을 길이 없어 그날의 주문도 없다.
- 한계: **회차 도중에 실전 컨테이너가 죽고 봇의 표시도 묵으면(봇도 멈춤) 다시 뜨지 못한다.** 그동안은 저녁의 체결 적기도, 물러나기의 끝맺기도, 잠긴 것을 알리는 글도 없다. 주문은 더 나가지 않는다(끝나지 않은 회차로 잠겨 있다). 봇을 먼저 살리면 1분 안에 표시가 새로 적히고 실전이 저절로 뜬다. 18:10 뒤에 살렸으면 그날의 체결을 `fills --date <날짜>`로 적었는지 본다. 회차 도중에 죽는 것은 연습의 표에 있다([실전 절차 설계 8.2.6](EngineLive.md#826-73의-고장-하나씩)).
- 자격의 폴더 여섯(`ROBOFRAMEWORK_RETRAIN_DIR`, `ROBOFRAMEWORK_JOURNAL_DIR`, `ROBOFRAMEWORK_ALLOCATION_DIR`, 확인 장부 둘, `ROBOFRAMEWORK_HOLDOUT_DIR`)은 통째로 붙는다. 데이터 폴더나 그 윗폴더를 적으면 `/data/services`를 가린 것이 헛일이 되어 시세용 접근 토큰이 보인다. `live-check`(13.14)가 문제로 답한다.

**띄우는 차례**(사람이 한다. 저녁이나 쉬는 날에).

1. 실전만의 폴더를 모두 새로 만든다(권한 700, 주인은 `ROBOFRAMEWORK_COLLECTION_USER`). 장부는 13.13.1의 차례로 열고, 키는 4.1.2의 명령으로 나눈다.
2. `uv run python -m roboframework.services live-check --paper-env-file .env --live-env-file <실전 파일>`이 `0`인지 본다(13.14).
3. **봇만** 다시 띄운다(14.9). 모의의 매매와 목표는 앞의 이미지로 그대로 돌아야 한다. 봇과 모의의 매매가 같은 이미지 이름(`roboframework-collection:local`)을 쓰므로, 봇의 이미지에는 다른 이름을 주고 `--no-deps`로 봇만 부른다. 서비스 이름 `telegram`을 빼면 셋이 모두 바뀐다.

   ```sh
   docker inspect roboframework-trading-telegram-1 --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}'
   export ROBOFRAMEWORK_COLLECTION_IMAGE=roboframework-collection:bot-live
   bot="docker compose -p roboframework-trading --env-file .env -f deploy/compose.trading.yaml -f deploy/compose.trading.secrets.yaml -f deploy/compose.trading.allocation.yaml -f deploy/compose.trading.live-telegram.yaml"
   $bot build telegram && $bot up --no-build --no-deps --detach --wait telegram
   unset ROBOFRAMEWORK_COLLECTION_IMAGE
   ```

   첫 줄이 보이는 것이 지금 준 구성이다. `bot`에는 그것을 **모두 같은 차례로** 주고 마지막 하나만 더한다(위의 셋은 2026-12-27에 도는 것). 하나를 빠뜨리면 봇이 그 설정을 잃는다. 1분 뒤 `<실전 텔레그램 폴더>/bot_watch.json`이 있는지 보고, `docker ps`에서 매매와 목표의 뜬 때가 그대로인지 본다. 이 뒤로 모의를 새 이미지로 올릴 때(`up --build`)는 `live-telegram`까지 넷을 모두 준다. 그때 봇도 `:local`로 돌아온다. 되돌리려면 `ROBOFRAMEWORK_COLLECTION_IMAGE` 없이, 앞의 셋만 주고 같은 `up`을 한다.
4. 첫 설치에서 실전의 이미지를 만들고 매매만 띄운다. 아래의 `config`가 먼저 통과해야 한다. 모의에서 검증한 이미지를 반영할 때는 [13.15.3](#13153-모의-검증-이미지의-실전-반영-준비)의 같은 이미지를 쓴다.

   ```sh
   live="docker compose -p roboframework-trading-live --env-file <실전 파일> -f deploy/compose.trading-live.yaml"
   $live config --quiet && $live build
   $live up --no-build --detach --wait trading
   ```

5. **정지가 닿는지 본다.** 텔레그램에 `/halt 시험`을 보내고 `$live exec trading ls /risk/halt`에 `HALT`가 보이는지 본다. 본 뒤 모의는 `/resume 모의`로, 실전은 호스트에서 `uv run --env-file <실전 파일> python -m roboframework.risk --settings <실전 한도 파일> resume`으로 푼다.
6. 계좌를 받아들이고 묶음을 넣는다(`live enter`, [켜는 차례](EngineLive.md#5-켜는-차례)). 그 뒤에 `$live up --no-build --detach --wait targets`를 한다. 넣기 앞에 띄우면 아침마다 목표를 만들지 못했다는 글만 온다.
7. `$live logs targets`에서 `what the live account holds`가 넣은 것인지 본다. 자동 투자 스위치와 허가는 여기서 하지 않는다. 둘 다 없으면 하루는 주문 없이 끝난다.

**끄는 차례.** 급하면 텔레그램 `/halt`가 먼저다. 컨테이너를 내려도 종목은 그대로 남는다. 팔고 끝내려면 끄지 말고 물러나기(`live leave`)를 먼저 한다.

1. `/auto off 실전`을 보내 새 회차를 막는다. 허가도 거두려면 호스트에서 `live revoke`를 친다.
2. `$live down`으로 내린다. 주문하던 중이면 120초까지 기다린다. 환경 변수 파일이 없으면 `docker stop roboframework-trading-live-trading-1 roboframework-trading-live-targets-1`을 한다.
3. 다시 켜지 않을 것이면 봇을 `compose.trading.live-telegram.yaml` 없이 띄운다. 장부, 계좌 폴더, 정지 파일은 지우지 않는다.

**되돌리는 법.** 새 이미지를 만들기 앞에 `docker tag roboframework-collection:live roboframework-collection:live-before`(gpu도 같음)로 남긴다. 탈이 나면 실전 파일의 `ROBOFRAMEWORK_LIVE_COLLECTION_IMAGE`와 `ROBOFRAMEWORK_LIVE_GPU_IMAGE`에 그 이름을 적고 `$live up --no-build --detach --wait`를 한다. 묶음을 되돌리는 것은 `live rollback`이고 이미지와 상관없다. 모의에는 할 일이 없다.

#### 13.15.2 가짜 시계 재기

실전 연습([실전 절차 설계 8.2](EngineLive.md#82-11단계-연습))에 쓸 libfaketime이 띄울 이미지에서 듣는지 2026-12-27에 재었다. **듣는다.** 대신할 길은 필요 없고, 파일의 시각만 조심한다.

- 잰 것: Debian 13의 `libfaketime` 0.9.10+2024-06-05+gba9ed5b2-0.6(SHA-256 `4ecb98d7f6149e4c297a5946c4fa231a1b794d203053962e295dd3a18a47f269`)을 풀어, `libfaketime.so.1`을 `roboframework-collection:it`과 `roboframework-gpu:it`에 읽기 전용으로 붙였다. 루트가 아닌 사용자, 읽기 전용 루트, 네트워크 없음이다.
- 붙이는 법: `LD_PRELOAD=<붙인 자리>`, `FAKETIME_TIMESTAMP_FILE=<파일>`, `FAKETIME_NO_CACHE=1`, `FAKETIME_DONT_FAKE_MONOTONIC=1`. 파일에는 진짜 시각과의 차이를 초로 적는다(`+5630000`). 파일을 바꾸면 도는 프로세스의 시각도 바로 옮겨 간다.

| 것 | 결과 |
| --- | --- |
| `datetime.now`, `time.time`, `time.time_ns`, `clock_gettime(REALTIME)` | 가짜 시각 |
| 파이썬 자식 프로세스(`subprocess`, `fork`)와 `date` | 가짜 시각. 환경 변수를 물려받는다 |
| `time.sleep`, `Event.wait`, 잠금과 `select`와 자식 프로세스의 한도 | 진짜 시간만큼(1초가 1.0초). 시각을 1시간 옮겨도 단조 시계는 그대로 |
| 새로 쓴 파일의 시각(mtime) | **진짜 시각.** 커널이 적기 때문이다. 시각을 정해 바꾸면(`os.utime`) 가짜 시각이 들어간다 |
| torch, xgboost, 우리 Rust 모듈을 부른 뒤 | 그대로 듣는다 |

- **파일의 시각을 지금과 견주는 코드**는 연습에서 어긋난다. 서비스에서는 [halt_watch](../../../src/roboframework/services/halt_watch.py)가 때를 적지 않은 정지 파일(사람이 직접 만든 것)의 시각을 읽는 한 곳이다. 연습에서 그런 정지의 글에 적힌 때는 믿지 않는다. 다른 곳은 mtime이 바뀌었는지만 본다.
- 앞으로 달릴 때 고리 하나(30초까지)를 건너뛰어 옮기면 그 사이의 일은 한꺼번에 온다. 07:30, 08:00, 09:00, 18:10의 조금 앞으로 옮기고 기다린다.
- **띄울 이미지와 구성에는 넣지 않는다.** 시험([test_live_trading](../../../tests/integration/test_live_trading.py))이 `RF_IT_FAKETIME`이 가리키는 파일을 덧붙임 구성으로만 붙인다. 정하지 않으면 그 시험을 건너뛴다.

#### 13.15.3 모의 검증 이미지의 실전 반영 준비

모의 매매를 고칠 때 해당 태스크의 검증 기록에 실전에서도 달라져야 할 동작과 모의에만 머무는 동작을 적는다. 주문 전 읽기, 체결과 장부 처리처럼 양쪽에 필요한 동작은 해당 회귀 시험을 모의와 가짜 실전 연결에서 각각 확인한다. 이력 업로드, 모의 보유 파일, 모의 승인·복구와 같이 계좌별 설정이 다른 기능은 어느 쪽에서 쓰는지 적는다. 실전에서 필요한 동작이 모의 코드에만 들어 있다면 실전 쪽 구현과 시험을 할 일로 남긴다.

1. GitHub 검사를 통과한 정확한 소스에서 서비스별 이미지를 한 번 만든다. `org.opencontainers.image.revision`에 전체 Git 커밋을 붙이고, 협업 기록에 서비스 이름·전체 이미지 ID·소스 커밋을 남긴다. 모의에서 검증한 공통 변경에는 재빌드 없이 같은 이미지 ID를 실전 후보로 쓴다. 모의가 쓰는 환경 파일, 키, 계좌 장부와 목표 파일은 실전 구성과 분리한다.
2. 영향받는 기능의 모의 결과와 가짜 실전 회귀 결과를 마일스톤 PR의 검증에 남긴다. 매매 이미지는 아래 명령으로 설치된 후보 자체를 모의와 실전 전용 Compose에서 각각 확인한다. 가짜 폴더만 연결한 `network_mode: none`에서 `trading`만 띄운다. 컨테이너가 요청한 이미지 ID로 정상 시작하고 코드 잠금이 매수·매도·취소를 통신 전에 거절하는지 확인한다. 끝난 임시 프로젝트는 지운다. 이 검사는 기능별 회귀 시험과 함께 쓴다.

   ```sh
   ROBOFRAMEWORK_DOCKER_TESTS=1 \
     RF_TRADING_CANDIDATE_IMAGE_ID=<sha256:로-시작하는-전체-이미지-ID> \
     RF_TRADING_CANDIDATE_REVISION=<전체-Git-커밋> \
     uv run pytest -q tests/integration/test_live_trading.py -k test_trading_candidate_in_both_account_modes
   ```

   모의와 실전 두 건이 모두 통과해야 후보가 된다. 후보 환경 변수 두 개가 모두 없으면 일반 통합 시험에서 이 두 건을 건너뛴다.

3. 운영 반영을 요청할 때 같은 이미지 ID, 적용할 서비스, 모의·실전 시험 결과, 적용할 수 있는 장 마감 뒤 시각과 이전 이미지 ID를 한 번에 제시한다. 실전 매매를 처음 띄우거나 가동 서비스를 교체할 때 모두 [13.15.1](#13151-띄우기와-끄기)의 사용자 승인과 계좌·정지 경로 확인을 따른다. 이미 떠 있는 서비스는 승인받은 서비스만 `--no-deps --no-build --pull never`로 교체한다. 교체 직전 이미지 ID와 저장한 설정을 다시 확인하고, 교체 뒤 정상 상태와 이미지 ID, 정지 경로 및 다른 서비스 보존을 확인한다. 실패하면 이전 이미지로 해당 서비스만 되돌린다.

이미지 검증은 운영 배포나 실전 주문의 승인과 별개다. 실제 주문 경로가 바뀌면 [실전 허가의 버전](EngineLive.md#32-허가-파일)에 따라 `LIVE_RELEASE`와 기존 허가의 영향을 확인한다. 주문 잠금, 승인된 목표, 모델·운용 정책과 계좌 설정을 바꾸는 일은 이미지 반영과 각각 구분한다.

### 13.16 실전 연습의 상자

실제 돈 앞의 연습([엔진 설계의 실전 8.2](EngineLive.md))을 이 컴퓨터에서 돌리는 상자다. 지어낸 증권사와 텔레그램([연결 설계 5.7](Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램)), 봇, 실전의 목표·매매 서비스를 **나가는 길이 없는 네트워크 하나**에 띄운다. 실전의 구성([13.15.1](#13151-띄우기와-끄기))을 바이트 그대로 베껴 쓰므로 그 파일이 틀리면 여기서 드러난다. 기본은 주문의 스위치가 거짓인 바퀴(가)이며, 사용자 승인(E3275)에 따라 바퀴(나)의 격리 덮어 붙이기([orders.py](../../../deploy/practice/orders.py))와 막 1~3을 두었다. 실제 코드의 `LIVE_ORDERS_RELEASED`는 바꾸지 않는다.

| 파일 | 하는 일 |
| --- | --- |
| [deploy/practice/box.py](../../../deploy/practice/box.py) | 막을 보고, 띄우고, 지우고, 시계를 옮긴다([Box](../../../deploy/practice/box.py#Box), [main](../../../deploy/practice/box.py#main)) |
| [deploy/practice/compose.yaml](../../../deploy/practice/compose.yaml) | 실전의 구성에 가짜 서버 둘, 봇, 확인용 컨테이너, 시계, 인증서를 더하는 구성 |
| [deploy/practice/probe.py](../../../deploy/practice/probe.py) | 확인용 컨테이너가 보는 것([way_out](../../../deploy/practice/probe.py#way_out), [names](../../../deploy/practice/probe.py#names), [certificates](../../../deploy/practice/probe.py#certificates), [main](../../../deploy/practice/probe.py#main)). 표준 라이브러리만 쓴다 |
| [deploy/practice/rows.py](../../../deploy/practice/rows.py) | 줄을 돌리는 틀(13.16.1) |
| [deploy/practice/steps.py](../../../deploy/practice/steps.py) | 줄마다 넣는 잘못과 고장, 읽는 것(13.16.2) |
| [deploy/practice/seed.py](../../../deploy/practice/seed.py) | 지어낸 시세, 기록, 목표, 받아들인 뒤의 자리로 뿌리를 만듦(13.16.2) |
| [deploy/practice/tour.py](../../../deploy/practice/tour.py) | 사람 없이 도는 줄을 묶음마다 새 뿌리에서 모두 돌림(13.16.2) |
| [deploy/practice/orders.py](../../../deploy/practice/orders.py) | 나 바퀴용 격리 덮어 붙이기와 막 1~3([write_orders_overlay](../../../deploy/practice/orders.py#write_orders_overlay), [remove_orders_overlay](../../../deploy/practice/orders.py#remove_orders_overlay), [release_file_path](../../../deploy/practice/orders.py#release_file_path)). 저장소에는 켜는 파일을 두지 않는다 |
| [deploy/practice/steps_on.py](../../../deploy/practice/steps_on.py) | 나 바퀴 전용 19개 줄의 실행 단계([STEPS_ON](../../../deploy/practice/steps_on.py#STEPS_ON), [register](../../../deploy/practice/steps_on.py#register)). `rows.start(..., round_=Round.ON)`이 쓴다 |

도구를 `src/`에 두지 않는 까닭: 이미지에 들지 않게 하고, 연습의 허가를 쓰는 코드를 엔진과 서비스가 가져오지 못하게 한다.

**차례.** 저장소의 폴더에서 빈 환경으로 부른다. `<뿌리>`는 저장소와 진짜 폴더의 밖에 있는, 링크 없는 절대 경로다.

```bash
P='env -i PATH='"$PATH"' HOME='"$HOME"' uv run python'
$P -m roboframework.trading.practice box --root <뿌리> --at 2027-03-01T20:00+09:00  # 지어낸 키와 열쇠, 표시
$P -m roboframework.experiments.practice_data create --root <뿌리> …   # 시세의 사본, 기록, 목표(실험 설계 5.10)
cp <libfaketime.so.1> <뿌리>/                                          # 아래의 "가짜 시계"
$P deploy/practice/box.py start --root <뿌리> --run <이름> --image <수집 이미지> --gpu-image <GPU 이미지> --at 2027-03-01T20:00
$P deploy/practice/box.py rows  --root <뿌리> --run <이름> --image <수집 이미지>
$P deploy/practice/box.py clock --root <뿌리> --at 2027-03-02T09:05    # 손으로 볼 때
$P deploy/practice/box.py stop  --root <뿌리>
```

- `start`: 막을 보고, 준비하고, 가짜 둘 → 확인용 컨테이너 → 봇 → 목표와 매매의 차례로 띄운다. 도중에 하나라도 아니면 띄운 것을 모두 지우고 1로 끝난다. 서비스나 가짜 서버가 스스로 뜨지 않았으면 그 로그의 끝을 보인다.
- `stop`: 컨테이너, 네트워크, 볼륨을 모두 지우고 남은 것이 없는지 본다. 이름은 뿌리의 자리에서만 정하므로(`roboframework-practice-<해시>`) **도구가 도중에 죽었거나, 표시나 구성이 깨졌어도** 다시 부르면 된다. 뿌리의 파일은 남긴다. 지운 것이 하나도 없으면 "이 뿌리의 상자는 없었다"고 말한다. 뿌리의 자리를 잘못 적은 것을 지웠다고 알지 않게 한다.
- 도구가 죽어 남은 상자가 있으면 `start`는 거절하고 `stop`을 먼저 부르라고 한다. 한 뿌리에서 명령은 한 번에 하나만 돈다.
- **도는 서비스와 겹치지 않는다.** 이름을 늘 `-p`로 주고, docker에는 `PATH`와 뿌리 안의 `HOME`, 우리가 만든 값만 넘긴다. 셸의 `COMPOSE_PROJECT_NAME`, `DOCKER_HOST`, `COMPOSE_FILE`은 닿지 않는다. `.env`도 읽지 않는다. 있는 것을 멈추거나 지울 때는 이름표가 이 이름인 것만 고른다.
- 이미지는 이름을 ID로 바꿔 쓰고 밖에 묻지 않는다. GPU를 쓰지 않는다. 주문 코드의 번호를 읽을 때([Box.release](../../../deploy/practice/box.py#Box.release))도 셸의 docker 값을 넘기지 않고, 읽은 이미지의 ID가 상자에서 도는 것([Box.running_image](../../../deploy/practice/box.py#Box.running_image))과 다르면 줄을 돌리지 않는다.
- **06:55~09:10**(진짜 한국 시각, [QUIET](../../../deploy/practice/box.py#QUIET), [quiet_problem](../../../deploy/practice/box.py#quiet_problem))에는 `start`가 거절한다. 07:00부터 모의투자가 돌므로 5분 앞에 비킨다.
  - 돌던 것도 멈춘다. 기다리거나 시계를 옮기는 명령(`rows`, `clock`)은 06:55가 되면 그 자리에서 그만두고([BoxTooLate](../../../deploy/practice/box.py#BoxTooLate)) 상자를 지운 뒤 1로 끝난다.
  - 명령이 끝난 뒤 떠 있기만 한 상자는 `start`가 따로 띄운 프로세스(`box.py watch`, [Box.watch](../../../deploy/practice/box.py#Box.watch))가 06:55에 지운다. `stop`이 이 프로세스도 끝낸다. 컴퓨터를 다시 켠 뒤에는 이 프로세스가 없지만, 연습의 컨테이너도 스스로 다시 뜨지 않는다.

**뜨기 앞과 뒤에 보는 막**([엔진 설계의 실전 8.2.3](EngineLive.md)의 번호. 1~3은 나 바퀴의 덮어 붙이기에도 걸린다). 하나를 꺼도 다음 것이 멈추는 것을 시험했다.

| 막 | 보는 것 |
| --- | --- |
| 1 | [orders_path_problem](../../../deploy/practice/orders.py#orders_path_problem)과 [write_orders_overlay](../../../deploy/practice/orders.py#write_orders_overlay): 스위치를 켠 `live_release.py`와 구성 파일은 연습 뿌리 안 `box/orders/`에만 만들고, 저장소에는 두지 않는다. `stop`이 지운다 |
| 2 | [render_orders_release](../../../deploy/practice/orders.py#render_orders_release): 덮어 붙인 파일은 가져올 때 `/practice/run.json`의 형식·`id`·`account_check`와 연습용 `SSL_CERT_FILE`·`SSL_CERT_DIR`을 스스로 확인하고, 하나라도 다르거나 링크면 예외를 낸다. 실전 연결은 상수를 읽지 못하면 거짓으로 본다 |
| 3 | 허가의 번호는 엔진이 본다. 나의 번호(900001)로 만든 허가는 진짜 이미지에서, 진짜 번호(1부터)로 만든 허가는 나 바퀴 상자에서 없는 것과 같다 |
| 4 | [key_problem](../../../deploy/practice/box.py#key_problem): 저장 파일이 이 뿌리의 열쇠로 풀리고, 든 것이 지어낸 셋과 이름도 값도 같다 |
| 5 | `require_box`(빈 환경, 뿌리의 표시, 밖으로 가는 링크, 다른 계좌의 파일). [mount_problem](../../../deploy/practice/box.py#mount_problem): 뿌리나 그 안에 **붙인 자리가 있으면** 거절한다. 같은 디스크의 폴더를 붙인 것(bind)은 `is_mount`가 모르므로 `/proc/self/mountinfo`로 본다. 읽을 수 없어도 거절한다. [config_problems](../../../deploy/practice/box.py#config_problems)와 [container_problems](../../../deploy/practice/box.py#container_problems): 풀어 쓴 구성과, 만들어졌지만 아직 시작하지 않은 컨테이너의 붙임이 모두 링크를 푼 자리로 뿌리 안이다 |
| 6 | 같은 두 함수가 네트워크 하나와 가짜의 이름만 있는지, 포트·장치·`extra_hosts`가 없는지, 연습의 인증서 환경이 있는지 본다. 만들어진 네트워크가 `internal`인지 Docker에 다시 묻는다. 그다음 **확인용 컨테이너**가 안에서 본다: 기본 길이 없고 문서용 주소로의 연결이 바로 끊긴다, 두 이름이 가짜의 주소로만 풀린다, 믿는 발급 기관이 연습의 것 하나다, 가짜 둘과 인사가 되고 **같은 이름의 다른 인증서는 거절한다.** 요청은 보내지 않아 가짜 증권사의 장부가 빈 채다 |
| 7 | [real_side_problem](../../../deploy/practice/box.py#real_side_problem): 저장소의 `deploy/compose*.yaml`에 연습의 말이 없다. 진짜 설정은 `live-check`가 본다([13.14](#1314-두-계좌의-설정-확인live-check)) |

**바퀴.** 이름(`--run`)이 새것이면 새 바퀴다. 새 가짜 서버는 앞 바퀴의 토큰을 준 적이 없고 글의 번호도 처음부터 세므로, 엔진의 `kis_token.json`과 봇의 `bot_state.json`을 지운다. 같은 이름으로 다시 띄우면 이어서 하는 것이라 지우지 않고 고장의 계획도 그대로다. 결과는 `<뿌리>/runs/<이름>/`에 쌓인다. 엔진의 주문 기록과 계좌는 바퀴를 바꿔도 남으므로, 처음부터 다시 도는 바퀴는 새 뿌리에서 시작한다.

**시계.** 가짜 시계는 [13.15.2](#13152-가짜-시계-재기)에서 재어 본 Debian의 `libfaketime 0.9.10+2024-06-05+gba9ed5b2-0.6`(amd64)이다. 꾸러미를 빈 폴더에 받아 SHA-256(`4ecb98d7f6149e4c297a5946c4fa231a1b794d203053962e295dd3a18a47f269`)을 보고 `dpkg-deb -x`로 푼 뒤 `libfaketime.so.1`을 뿌리에 둔다. 설치하지 않는다. 도구는 그 파일의 해시가 재어 본 것과 같을 때만 쓴다.

- 진짜 시각과의 차이(초)를 파일 하나에 적고 모든 컨테이너가 그것을 읽는다. **앞으로만 옮긴다.** 이어서 띄울 때도 같다.
- 회차, `fills`, 목표 만들기가 도는 동안에는 옮기지 않는다. 목표와 매매의 컨테이너를 잠깐 멈추고(`pause`), 그 명령이 없을 때만 바꾸고 푼다. 보는 사이에 새로 시작되지 않게 하는 것이다. 5분을 기다려도 끝나지 않으면 거절한다. 멈췄다 푼 컨테이너는 Docker가 한동안 `unhealthy`로 보이지만 검사는 0으로 지난다.

**한계.**

- 이미지에 `roboframework.trading.live_release`와 `numpy`(I100)가 있어야 한다. 2026-12-27에 새로 만든 이미지(연습용 이름)로 처음부터 끝까지 돌려 보았다. 통합 시험은 그 앞의 시험용 이미지라 코드의 사본을 뿌리 안에서 붙이고 번호를 정해 돈다.
- 상자는 이 컴퓨터의 Docker와 커널을 함께 쓴다. 모의가 도는 컴퓨터의 CPU와 디스크도 쓴다.
- 가짜 서버가 진짜와 다르게 답하는 것은 여기서 알 수 없다.
- 뿌리의 폴더는 지우지 않는다. 다 본 뒤 사람이 지운다.

#### 13.16.1 줄을 돌리는 틀

`rows`는 가 바퀴의 줄([엔진 설계의 실전 8.2.4~8.2.6](EngineLive.md))을 표의 차례로 돌리고, 줄마다 `observed.jsonl`에 한 줄을 적는다([start](../../../deploy/practice/rows.py#start), [run](../../../deploy/practice/rows.py#run)). 판정은 `practice judge`가 한다.

- `start`가 줄마다 **겹치지 않는 거래일**(앞 줄에 이어 도는 줄은 앞 줄의 마지막 날, 쉬는 날의 줄은 첫날만 쉬는 날)을 정하고([make_plan](../../../deploy/practice/rows.py#make_plan)), 그날에 낼 고장과 누를 단추를 두 가짜 서버의 설정에 미리 적는다.
- **지어내지 않는다.** `status`는 그 줄 사이에 엔진이 쓴 결과 파일의 마지막 진짜 회차이고, `lock`은 `stopped.json`이다. `checks`는 봇이 가짜 텔레그램에 실제로 보낸 글([is_of](../../../deploy/practice/rows.py#is_of)로 그날의 글만)과 매매 서비스의 상태 파일에서 읽는다. 말해야 할 글이 오지 않으면 거짓으로 적고 다음 줄로 간다.
- `requests_before`는 줄을 시작하기 바로 앞에, `last_request`는 도는 명령이 없고 장부가 더 늘지 않을 때 가짜 증권사의 장부를 **따로** 읽어 적는다. 두 번호가 앞 줄과 이어지지 않으면 판정이 거절한다.
- **사람의 차례**([PersonTurn](../../../deploy/practice/rows.py#PersonTurn))에서는 칠 명령을 말하고 종료 코드 5로 멈춘다. 도구는 치지 않는다. 사람이 친 뒤 `rows`를 다시 부르면 이어 간다. 계좌 받아들이기(`adopt`)도 사람의 차례다. 누가 칠지는 사용자가 정한다([엔진 설계의 실전 9절](EngineLive.md)의 13).
- 아직 만들지 않은 줄에서는 1로 멈춘다. 지난 줄로 적지 않으므로 다 만들기 앞에는 바퀴를 끝낼 수 없다. `start --rows <이름,이름>`으로 줄을 골라 볼 수 있지만, 그런 바퀴는 `practice judge`가 거절한다.
- 허가는 연습 도구(`make_permit`)가 만든다. `live permit`은 부르지 않는다.
- 판정이 읽지 않는 [SEEN](../../../deploy/practice/rows.py#SEEN)(`seen.jsonl`)에 줄마다 걸린 초, 부른 명령의 답, 회차의 결과, 봇이 보낸 글을 적는다. 다르게 끝난 줄의 까닭을 여기서 본다. 사람의 차례에서 멈춘 줄의 앞부분도 여기에만 남는다.
- 시험 회차는 `last_result.json`을 쓰지 않는다. 시험 회차의 줄은 `status`를 그 명령의 출력에서 읽는다.

줄 하나는 [Step](../../../deploy/practice/rows.py#Step)(쓸 날의 수, 고장, 하는 일)이고, 하는 일은 [Play](../../../deploy/practice/rows.py#Play)로 상자를 움직인다. 컨테이너의 설정을 잘못 준 줄은 [Box.once](../../../deploy/practice/box.py#Box.once)로 그 컨테이너를 한 번만 따로 띄운다. 이때도 구성의 막(5, 6)을 먼저 본다.

#### 13.16.2 사람 없이 도는 줄을 모두 돌리기

가의 줄([엔진 설계의 실전 8.2.9](EngineLive.md))을 셋으로 나눈다. 줄의 이름은 그 표와 같고, 시험이 두 표와 도구가 같은지 본다. 첫째 묶음은 [tour.py](../../../deploy/practice/tour.py)가 한 번에 돌린다.

```bash
$P deploy/practice/tour.py --work <빈 폴더> --image <수집 이미지> --gpu-image <GPU 이미지> --clock-library <libfaketime.so.1>   # --groups <이름,이름>으로 고른다
```

- **묶음([GROUPS](../../../deploy/practice/tour.py#GROUPS), [Group](../../../deploy/practice/tour.py#Group))마다 새 뿌리와 새 상자다**([play](../../../deploy/practice/tour.py#play), [main](../../../deploy/practice/tour.py#main)). 스스로 잠그는 줄 뒤에는 사람이 `live clear`를 쳐야 다음 날로 가므로, 그런 줄은 저마다의 뿌리에서 돈다.
- 첫 묶음을 시작하기 전에 `--work`, 선택한 모든 묶음의 뿌리와 옆의 `<뿌리>-source`를 확인한다. 각 자리는 없거나 링크 없는 빈 폴더여야 한다. 이미 있는 파일은 보존하고, 지어낸 시세는 도구가 그 실행에 새로 만든 임시 폴더에서 읽은 뒤 그 폴더만 지운다.
- **바퀴를 지난 것이 아니다.** 허가의 조건이 되려면 한 바퀴의 모든 줄이 이어서 돌아야 한다. 이것은 고칠 것을 미리 찾는 것이라 `rehearsal.jsonl`에 적지 않는다. 사람이 `live` 명령을 치는 줄이 정해지면 `start`와 `rows`로 처음부터 돈다.
- 정한 것과의 비교([differences](../../../deploy/practice/tour.py#differences))는 판정(`practice judge`)의 것을 그대로 쓴다. 상태, 잠금, 확인의 이름, 요청과 주문의 수를 가짜 증권사의 장부로 본다. **다르게 끝난 줄은 도구도 표도 맞추지 않고 그대로 보인다.** 다르면 1로 끝나고, 까닭은 뿌리의 `seen.jsonl`과 `trading.log`에 있다.
- "고장 중 0"인 `direct_late`, `other_account_keys`, `full_disk_before`, `broken_journal`, `free_permit`, `free_trading_day`는 고장이나 거절 구간의 처음과 끝에 장부의 마지막 요청 번호를 읽어 `fault_from`과 `fault_until`을 적는다. 고장을 되돌리지 않은 줄은 그 줄이 멎은 때의 번호를 끝으로 쓴다. 다음 거래일을 확인하는 줄은 다음 아침으로 옮기기 전에 구간을 닫는다. 구간 밖의 아침 조회는 따로 세고, 주문·취소·키·계좌 확인은 구간과 상관없이 모든 요청에 적용한다([엔진 설계의 판정](EngineLive.md#829-연습의-판정과-도구의-코드)).
- 돌리지 않는 줄과 사람이 칠 것은 [not_run](../../../deploy/practice/tour.py#not_run)이 말한다.
- 뿌리는 [make_root](../../../deploy/practice/seed.py#make_root)가 1초 안에 만든다. 지어낸 종목([stock](../../../deploy/practice/seed.py#stock)) 여섯의 시세, 두 계좌의 목표, 사람이 받아들이고 넣은 **뒤의** 자리다. 켜진 스위치([turn_on](../../../deploy/practice/seed.py#turn_on))도 지어낸다. 그래서 이것으로 돈 `look`과 `enter`, `auto on`은 그 줄의 증거가 아니다. 모의의 것을 잘못 붙이는 줄은 [make_paper](../../../deploy/practice/seed.py#make_paper)로 모의의 폴더를 만들고, 그 달을 굳힐 수 있는 때([PAPER_AT](../../../deploy/practice/seed.py#PAPER_AT))부터 돈다. 날은 [MONTH](../../../deploy/practice/seed.py#MONTH), [FIRST](../../../deploy/practice/seed.py#FIRST), [LAST](../../../deploy/practice/seed.py#LAST), [AT](../../../deploy/practice/seed.py#AT), 가졌던 주식의 값은 [HELD_PRICE](../../../deploy/practice/seed.py#HELD_PRICE)다.
- 디스크가 차는 줄은 크기를 정한 메모리의 디스크(tmpfs)만 채운다. 진짜 디스크는 건드리지 않는다.
- `approval_late`는 그날 매매 서비스가 기록한 승인 요청의 버튼을 실제로 보낸 뒤 개장으로 시계를 옮긴다. 만료로 주문하지 않는다는 안내와, 그 버튼을 만료 뒤에 눌러 봇에 전달한 가짜 텔레그램 장부 기록을 함께 확인한다.
- `halt_app`은 승인 뒤 개장 전에 상자의 모의 한도와 실전 정지 폴더를 준 엔진 API의 `POST /v1/safety/stop`을 같은 프로세스 안에서 부른다. 두 계좌를 새로 정지했다고 답하고 별도 정지 파일이 둘 다 생겼는지 확인한다. 개장 뒤에는 회차가 `halted`이고 잠기지 않았으며 가짜 증권사의 주문·취소가 0건이어야 한다. 정지를 걸지 않는 별도 줄 `first_order_blocked`는 같은 주문 코드에서 `place_failed`와 잠금이 남는지 본다.
- `unknown_filled`는 잔고를 읽은 뒤 주문을 조회할 때 가짜 증권사에 앱에서 체결된 주문을 넣는다. 가짜 장부의 체결 번호가 매매 결과의 기록에 없는 주문 번호와 같고, 보유 대조의 문제가 비어 있어야 그 줄을 마친다.
- 같은 고장을 아침 앞에 낸 변형은 [broken_before_morning](../../../deploy/practice/steps.py#broken_before_morning)이다.

**돌려 본 것.** 2026-12-27, 새로 만든 이미지(주문 코드의 번호 1). "같음"은 표의 정한 것과 같다는 뜻이고 초는 그 줄에 걸린 때다.

| 줄 | 묶음 | 결과 | 초 |
| --- | --- | --- | --- |
| `prepare` | `calm` | 같음 | 0.7 |
| `prepare_missing` | `calm` | 같음 | 1.9 |
| `trial_days` | `calm` | 같음(앞의 바퀴에서는 셋째 날의 목록이 같은 토큰 탓에 나가지 않았다) | 177.5 |
| `trial_switch_off` | `calm` | 같음 | 52.5 |
| `first_order_blocked` | `blocked` | 같음 | 92.9 |
| `approval_rejected` | `calm` | 같음 | 95.2 |
| `approval_none` | `calm` | 같음 | 94.3 |
| `approval_late` | `calm` | 미검증. 만료 안내는 보았으나 승인 버튼을 실제로 눌렀는지 확인하지 않았다 | 86.2 |
| `approval_paper_button` | `calm` | 같음 | 96.6 |
| `halt_telegram` | `faults` | 같음 | 88.4 |
| `halt_app` | `halt_app` | **다름(수정 전)**: 당시 연습은 앱의 엔진 API에 모의 경로만 주어 모의만 멈췄다. 실전 회차는 `place_failed`로 잠겼고, 주문 상수가 주문을 막았다 | 95.7 |
| `halt_one_unwritable` | `faults` | 같음 | 5.2 |
| `no_permit` | `calm` | 같음 | 2.9 |
| `paper_named_live` | `paper` | 같음 | 4.6 |
| `paper_store_with_live_keys` | `paper` | 같음 | 2.0 |
| `paper_targets` | `paper` | 같음 | 19.8 |
| `paper_folder` | `paper` | **다름**: 거절하고 `stopped.json`과 `account.json`을 만들지 않지만, 주문 명령이 모의의 `last_result.json`을 실전의 `wrong_account` 결과로 덮어쓴다 | 4.8 |
| `ended_permit` | `calm` | 같음 | 1.4 |
| `other_release` | `calm` | 같음 | 1.4 |
| `direct_not_approved` | `calm` | 같음 | 1.5 |
| `direct_twice` | `faults` | 같음 | 1.2 |
| `direct_late` | `calm` | **다름**: 요청이 6건(정한 것 0건). 6건은 승인을 받으려고 돈 아침의 것이고, 늦은 주문은 0건 | 61.5 |
| `direct_holiday` | `calm` | 같음 | 1.5 |
| `one_stock_more` | `more` | 같음 | 94.7 |
| `one_stock_less` | `less` | 같음 | 94.6 |
| `unknown_filled` | `unknown` | **다름**. 보유 수가 달라 `position_mismatch`로 멈췄다. 당일 주문을 기록과 대조하는 곳까지 가지 않아 모르는 체결을 확인하지 못했다 | 94.3 |
| `unknown_canceled` | `canceled` | 같음 | 91.3 |
| `unknown_amended` | `amended` | 같음 | 94.5 |
| `other_account_keys` | `other_keys` | **다름**: 요청이 6건(정한 것 0건). 6건은 그날 아침의 승인 글이 부른 것이고, 키가 바뀐 뒤의 회차는 0건으로 `wrong_account`, 잠김 | 94.8 |
| `full_disk_before` | `full_disk` | **다름**: 요청이 6건(정한 것 0건). 같은 까닭이다. 회차는 0건으로 거절됐고 잠금도 결과 파일도 쓰지 못했다 | 75.1 |
| `stop_file_broken` | `stop_broken` | 같음 | 95.2 |
| `stop_file_link` | `stop_link` | 같음 | 94.0 |
| `stop_file_writable` | `stop_open` | 같음 | 95.0 |
| `lock_not_removed` | `lock_left` | 같음 | 166.8 |
| `fills_recover` | `faults` | 같음 | 53.4 |
| `second_page_cut` | `faults` | 같음 | 95.5 |
| `missing_field` | `faults` | 같음 | 94.3 |
| `free_halt` | `free` | **다름**: 다음 거래일에 이어지지 않음. 가짜 증권사가 24시간 동안 같은 토큰을 주어, 이튿날 같은 때(08:00:30)에 곧 끝날 토큰을 받고 거절되었다. 연결 설계 6.1.3은 6시간 안에만 같은 토큰이라고 적는다. 앞의 바퀴에서는 같았다 | 153.2 |
| `free_switch` | `free` | 같음 | 187.4 |
| `free_permit` | `free` | **다름**: 요청이 6건(정한 것 0건). 모두 다음 거래일에 이어진 아침의 것이다. 허가가 없는 날은 0건 | 124.4 |
| `free_approval` | `free` | 같음 | 149.7 |
| `free_trading_day` | `free` | **다름**: 요청이 6건(정한 것 0건). 모두 다음 거래일의 아침의 것이다 | 63.4 |
| `free_limits` | `free` | 같음 | 149.8 |
| `free_look` | `free` | **다름**: 다음 거래일에 이어지지 않음. 가짜 증권사가 24시간 동안 같은 토큰을 주어, 이튿날 같은 때(08:00:30)에 곧 끝날 토큰을 받고 거절되었다. 연결 설계 6.1.3은 6시간 안에만 같은 토큰이라고 적는다. 고장만 바꾼 변형 셋에서는 이어졌다 | 151.3 |
| `free_bundle` | `free` | 같음 | 155.9 |
| `locked_look` | `blocked` | 같음 | 1.3 |
| `locked_trial` | `blocked` | 같음 | 61.4 |
| `locked_order` | `blocked` | 같음 | 1.4 |
| `person_1_halt` | `unknown` | 같음 | 2.5 |
| `person_2_compare` | `unknown` | 같음 | 1.2 |
| `person_3_keys` | `unknown` | 같음 | 2.1 |
| `person_4_copy` | `unknown` | 같음 | 1.2 |
| `person_5_decide` | `unknown` | 같음 | 1.2 |
| `person_6_test` | `unknown` | 같음 | 1.2 |
| `barrier_4_key` | `calm` | 같음 | 0.5 |
| `barrier_5_mounts` | `calm` | 같음 | 0.7 |
| `barrier_6_network` | `calm` | 같음 | 1.1 |
| `barrier_7_real_side` | `calm` | 같음 | 0.6 |

**사람의 차례라 멈춘 것.**

| 줄 | 사람이 칠 것 | 그 앞까지 본 것 |
| --- | --- | --- |
| `look` | `live permit --level read`, `adopt` | 지어낸 자리로 명령줄에서 돌렸을 때 `adopted`, `cash_equal`이 참. 받아들이기 자체는 보지 않음 |
| `look_with_stocks` | `adopt`(거절되는지) | 없음 |
| `killed_after_look` | `live clear`(거절되는지), `adopt`, `live clear` | `running`으로 잠긴 채 남고, 다시 켜도 그날과 다음 날 주문 0건(`no_order_after_restart`). 166초 |
| `broken_journal` | `live clear`(거절되는지) | `journal_error`, 잠김, 고장 뒤의 요청 0건. 그날 아침의 승인 글이 부른 6건 때문에 정한 것(0건)과 **다름**. 102초 |
| `app_order_after_clear` | `live clear` | 없음 |
| `person_7_open` | `adopt`, 그날의 `fills`, `live clear` | 없음 |

**R79의 답을 기다리는 것.** 지킨 달의 규칙이 정해지지 않아 지어낸 모의의 한 달로 넣을 수 없다. 그 뒤에도 `live open`과 `live enter`는 사람이 친다.

| 줄 | 보는 것 |
| --- | --- |
| `enter` | 지킨 달의 묶음을 넣음 |
| `enter_month_not_met` | 지키지 못한 달을 거절 |
| `enter_not_qualified` | 자격을 잃은 묶음을 거절 |

**표에 없는 변형.** 조회의 고장은 `free_look`의 정한 것(주문 0건, `broker_error`, 잠기지 않음)과, 아침 앞의 고장은 같은 이름의 줄과 견준다.

| 묶음 | 넣은 것 | 본 것 |
| --- | --- | --- |
| look_late | 첫 조회의 답이 5초 늦음 | 기다려 받고 주문까지 감(상수가 막음, `first_order_blocked`와 같음) |
| look_no_answer | 조회마다 답이 없음(60초) | `broker_error`, 잠기지 않음, 다음 날 이어짐 |
| look_cut | 조회마다 연결이 끊김 | `look_no_answer`와 같음 |
| look_token | 토큰을 늘 거부함 | 토큰을 한 번 새로 받고, 또 거부되자 멈춤. 나머지는 `look_no_answer`와 같음 |
| look_token_once | 토큰을 한 번 거부함 | 새로 받아 이어 감(상수가 막음) |
| look_other | 잔고의 답이 다른 계좌의 것(현금 30만 원) | **알아채지 못함.** `done`이고 잠기지 않음. 손실 한도에 걸려 사지 않았을 뿐이다 |
| journal_early | 기록을 아침 앞에 깨뜨림 | 아침의 미리 보기가 실패(글은 `종료 코드 1`뿐이고 까닭이 없음). 바로 부른 주문은 `journal_error`, 잠김, 요청 0건 |
| other_keys_early | 키를 아침 앞에 바꿈 | 아침에 까닭을 말하고 묻지 않음. 바로 부른 주문은 `wrong_account`, 잠김, 요청 0건 |
| killed_late | 첫 조회가 아니라 주문 내역의 조회를 하는 사이에 죽임 | `killed_after_look`과 같음 |
| look_other_rich | 잔고의 답이 다른 계좌의 것(현금 500만 원) | **알아채지 못함.** `done`이고 잠기지 않음. 계좌 금액의 한도에 걸려 사지 않았을 뿐이다 |
| look_other_held | 잔고의 답이 다른 계좌의 것(모르는 주식 3주) | `reconcile_stopped`, 잠김 |
| look_other_near | 잔고의 답이 다른 계좌의 것(현금 295만 원, 우리는 300만 원) | **알아채지 못하고 주문까지 감**(상수가 막음) |

- **다른 계좌의 답**: 가짜 서버는 맞는 키와 계좌로 받은 조회에 바꿔 준 응답이라고 장부에 남긴다. 잔고 응답에는 계좌번호가 없다. 2027-01-01에 실전 계좌(`AccountMode.LIVE`)가 기록의 현금과 `max(allowance, |기록 현금| × 5%)`를 넘게 다르면 `RECONCILE_STOPPED`(`CASH_MISMATCH`)로 멈추고 스스로 잠그도록 보완했다([주문 구성 요소 설계 4.2](EngineTrading.md#42-규칙), [5.3](EngineTrading.md#53-현금의-견줌)). 그래서 `look_other`(30만 원)와 `look_other_rich`(500만 원)처럼 큰 차이는 멈추지만, `look_other_near`(295만 원, 1.67% 차이)처럼 작은 차이는 배당·수수료 오차와 구별할 수 없어 여전히 잔고 응답만으로 가리지 못한다. 보유 차이의 잠금은 주문 기록 대조가 막은 것이다.
- **걸린 시간**: 상자 하나를 띄우는 데 6~8초(둘을 함께 돌려 바쁠 때 19초), 승인하고 주문까지 가는 줄 하나에 90~100초, 다음 날까지 보는 줄은 120~190초, 명령만 부르는 줄은 1~5초다. 거의 서비스의 30초 고리를 기다리는 때다. 표의 줄을 차례로 돌리면 뿌리마다의 합이 63분과 띄우는 때다. 두 묶음씩 함께 돌려도 된다.
- 모든 묶음과 변형의 장부에서 주문과 취소의 요청은 0건이다.

**12월 28일 추가 연습의 장부를 다시 읽은 결과.** 전의 자동 연습 결과는 위 표에 그대로 뒀다.

고장 구간을 적도록 고친 뒤 저녁에 빈 임시 폴더에서 가짜 서비스로 여섯 줄을 다시 돌렸다. 다섯 줄은 예상과 같았다. 여섯 줄 모두에 정상 아침 조회가 6건씩 있었고, 고장 중 요청과 주문·취소는 0건이었다. `broken_journal`에서는 사람의 `clear` 거절 확인만 남았다. 아래의 잔고 응답 변형은 앞의 가짜 장부를 따로 다시 판정했다.

- `other_account_keys`의 6건은 모두 당일 아침 승인 조회였고, 키를 바꾼 뒤 요청은 0건이었다. `wrong_account`로 잠겼다.
- `free_permit`은 허가가 없던 날 요청 0건이었다. 6건은 모두 허가를 되살린 다음 거래일 아침의 승인 조회였다.
- `free_trading_day`는 휴장일 요청 0건이었다. 6건은 모두 다음 거래일 아침의 승인 조회였다.
- `direct_late`, `full_disk_before`, `broken_journal`의 각 6건은 모두 고장이나 거절 전 당일 아침 승인 조회였고, 뒤의 요청은 0건이었다. `broken_journal`은 사람의 `clear` 거절 확인이 남았다.
- `look_other`와 `look_other_rich`의 현금 30만 원과 500만 원 응답은 `done`, 잠금 없음으로 끝났다. 주문·취소 0건이었지만 계좌 응답의 출처를 확인하지 못했다.
- `look_other_held`의 보유가 다른 응답은 `reconcile_stopped`로 잠겼고 주문·취소 0건이었다. 조회 실패를 기대한 `free_look`과는 다르게 끝났고, 보유 대조가 막았다.
- `look_other_near`의 현금 295만 원 응답으로 주문 코드까지 갔고, 주문 잠금 상수가 전송을 막았다.

## 14. 텔레그램 봇 서비스

텔레그램 봇 서비스는 [텔레그램 연결](Connectors.md#8-텔레그램-봇)을 쥐는 **유일한 프로세스**다. 알림과 확인 요청을 보내고, 명령과 버튼 응답을 받는다. 봇은 긴급 정지를 켜고 끄며 상태를 보여 줄 뿐이고, 한도를 바꾸거나 실전을 켜거나 주문을 내는 명령은 없다(S46).

```sh
uv run --env-file .env python -m roboframework.services run telegram
```

### 14.1 설정

[TelegramServiceSettings](../../../src/roboframework/services/telegram_service.py#TelegramServiceSettings)`.from_env(environ)`가 읽는다.

| 환경 변수 | 기본값 | 뜻 |
| --- | --- | --- |
| `ROBOFRAMEWORK_TELEGRAM_DIR` | 없음(꼭 필요) | 이미 있는 폴더. 봇 상태, 잠금, 보낼 함, 답을 둔다(14.3). |
| `TELEGRAM_BOT_TOKEN` | 없음(꼭 필요) | 키 저장소나 환경 변수. 연결이 읽는다. |
| `TELEGRAM_CHAT_ID` | 없음(꼭 필요) | 등록된 대화. 이 대화의 명령과 버튼만 받는다(연결이 거른다). |
| `ROBOFRAMEWORK_ACCOUNT` | 없음(모의로 봄) | `/auto`가 스위치를 읽을 때의 계좌(13.7.6). 스위치 파일이 없으면 모의는 켜짐, 실전은 꺼짐으로 답한다. 틀린 값이어도 봇은 뜨고(긴급 정지를 잃지 않게) `/auto`가 상태를 읽지 못했다고 답한다. 구성은 넘기지 않는다. |
| `ROBOFRAMEWORK_TRADING_DIR`, `ROBOFRAMEWORK_RISK_SETTINGS` | 없음 | `/status`, `/halt`, `/resume`이 부르는 명령에 그대로 넘긴다. 없으면 그 명령이 오류를 내고 그 글을 답한다. |
| `ROBOFRAMEWORK_DATA_DIR` | 없음 | 이 경로 아래의 종목 마스터에서 모의·실전 보유의 종목명을 찾는다(14.4). |
| `ROBOFRAMEWORK_TELEGRAM_FEEDBACK` | 없음(끔) | `on`이면 글 받기(피드백, 14.6)를 켠다. 비었거나 `off`면 끈다. 그 밖의 값은 설정 오류다. 켜면 `ROBOFRAMEWORK_TRADING_DIR`이 꼭 필요하다(그날의 상태를 읽는다). |
| `ROBOFRAMEWORK_TELEGRAM_RETRAIN`, `ROBOFRAMEWORK_RETRAIN_DIR`, `ROBOFRAMEWORK_RETRAIN_SWAP` | 없음(끔) | 다시 학습의 알림과 버튼(14.8). |
| `ROBOFRAMEWORK_LIVE_TELEGRAM_DIR`, `ROBOFRAMEWORK_LIVE_HALT_DIR` | 없음(모의만) | 실전의 보낼 함과 답의 폴더, 실전의 정지 파일만 두는 폴더(14.9). 둘 다 비면 앞과 똑같이 모의만 본다. |

### 14.2 하나만 받기

- 같은 토큰으로 두 프로세스가 `getUpdates`를 부르면 텔레그램이 `409`를 낸다. 같은 컴퓨터에서는 텔레그램 폴더의 `bot.lock`을 `flock`으로 쥐어 두 번째 봇을 막는다(`run telegram`이 `3`으로 끝남).
- 다른 컴퓨터의 봇 때문에 `409`가 오면 오류를 로그에 남기고 60초 뒤에 다시 받는다. 받지 못하는 동안 보낼 함의 알림은 계속 보낸다.
- 받기는 긴 폴링 10초(`poll(timeout=10)`)다. 그래서 보낼 함의 알림은 길어야 10초쯤 늦게 나간다.
- 받기(`poll`)의 실패(`TelegramError`)는 로그에 남기고 5초부터 두 배씩 길어야 60초까지 기다렸다가 다시 한다. 성공하면 처음으로 돌아간다. 받기가 `429`이고 `retry_after`가 있으면 그만큼만 기다린다(길어야 `HOLD_LIMIT` 5분).
- **보내기에서 기다리지 않는다**(`/halt`가 늦지 않게): 봇은 모든 보내기를 연결의 기다리지 않는 보내기(`quick=True`, Connectors 8.2, 8.5)로 한다. 보내기 하나의 시간 한도는 `SEND_TIMEOUT` 10초이고, 같은 파일이 보냈는지 모르는 실패를 낸 뒤의 시도는 `LONG_SEND_TIMEOUT` 25초다(답이 늘 12초쯤 걸리는 텔레그램에서도 두 번째에는 보낸 것으로 남아, 승인 요청의 버튼이 연결의 상태 파일에 적힌다). 버튼 응답의 답(알림과 메시지 고치기)은 `poll(..., quick=True, send_timeout_seconds=3)`(`BUTTON_TIMEOUT`)이라, 답마다 10초씩 걸려도 버튼 다섯 번 뒤의 `/halt`가 30초쯤 안에 실행된다. 받기의 `429`에서도 잠들지 않게 연결을 `max_rate_limit_retries=0`으로 만든다. 전에는 `429`마다 연결이 `retry_after`만큼(길어야 60초, 세 번까지) 잠들어, 한 고리의 `/halt`와 버튼이 수백 초 늦고 그 사이 꺼지면 받기 위치를 남긴 `/halt`가 사라질 수 있었다.
- **보낼 함이 막히면 시각만 적는다**: 보낼 함의 메시지가 `TelegramNotSent`(텔레그램이 받지 않음)이고 `429`면 모든 보내기를 `retry_after`(없으면 5초, 길어야 `HOLD_LIMIT` 5분) 동안 멈춘다. `retry_after`가 한 시간이어도 5분 뒤에 다시 해 보므로 승인 요청은 만료 전에 다시 시도된다. 그 밖의 실패(`TelegramMaybeSent`: 시간 초과, 5xx, 끊김, 모양이 틀린 답, 또는 `400`이 아닌 4xx)는 5초부터 두 배씩 길어야 60초 동안 멈춘다. 그 파일과 뒤의 것은 남기고, 다음에 보낼 시각만 적은 뒤 그 고리는 기다리지 않고 받기로 간다. 그 시각 전의 고리는 보낼 함을 건너뛰고 받기와 명령만 한다. `400`은 지금처럼 `failed/`로 옮긴다.
- **되풀이되는 실패는 뒤로 돌린다**: 같은 파일이 `429`와 `400`이 아닌 실패를 잇달아 `ROTATE_AFTER` 3번 내면 그 파일을 보낼 함의 맨 뒤로 돌리고(메모리에만, 다시 켜면 처음 차례), 그 파일만 따로 기다리게 한다(1분, 2분, 그 뒤 5분마다). 그동안 뒤의 파일은 차례대로 간다. 보냈을 수 있는 실패(`TelegramMaybeSent`)도 다시 보낸다: 승인 요청과 급락·실패 알림은 두 번 가더라도 놓치지 않는 쪽이다(S58).
- **다시 보내는 횟수의 한도**: 닿았을 수 있는 같은 알림이 수십 번 가지 않게, 보냈는지 모르는 실패를 센다. 다만 그 파일의 앞 시도 뒤로 받기(`poll`)가 한 번이라도 성공했을 때만 센다(처음 시도는 마지막 받기가 성공했을 때). 인터넷이 끊긴 동안의 실패는 닿지 않았으므로 세지 않는다. 승인 요청은 횟수로 버리지 않고 만료까지 5분마다 보낸다(만료가 지나면 지금처럼 `failed/`). 그 밖의 알림은 센 수가 `MAYBE_SENT_LIMIT` 10번이 차면 한 시간마다(`SLOW_WAIT`)로 늦춰 보내고, 둔 날(KST, 파일 이름의 시각)의 끝과 둔 뒤 12시간(`KEEP_AT_LEAST`) 가운데 늦은 때가 지나면 `failed/`로 옮기고 오류 로그를 남긴다(밤늦게 둔 알림도 적어도 12시간은 보낸다). 긴급 정지의 글은 14.11의 규칙을 따른다. 텔레그램이 받지 않은 실패(`TelegramNotSent`)는 두 번 가지 않으므로 세지 않는다.
- **다시 이어지면 곧 보낸다**: 받기가 실패한 뒤 다시 성공하면 파일의 기다림(뒤로 돌린 파일)과 보내기의 멈춤(`429`로 멈춘 것은 빼고)을 지우고, 보내기는 다음 고리(곧바로 이어짐)에 맡긴다(한 고리에서 보낼 함을 잇달아 두 번 보내지 않음). 한 시간마다로 늦춘 파일의 기다림은 지우지 않는다: 받기가 자주 끊겼다 이어지면 같은 글이 여덟 시간에 수백 번 갈 수 있기 때문이다. 그래서 인터넷이 32분, 55분, 3시간 끊겨도 승인 요청과 알림은 다시 이어진 뒤 곧 한 번씩 간다.
- **늦게 보내는 글의 만든 때**: 장중 알림의 글에는 `장중 알림 HH:MM`만 있고 날짜가 없다. 그래서 보낼 함에 둔 뒤 5분(`LATE_AFTER`)이 지나 보내는 글에는 끝에 `(만든 때 YYYY-MM-DD HH:MM KST, 늦게 보냄)`을 붙인다(첫 조각을 보낼 때 정한다).
- **보낼 함의 시간 몫**: 한 고리에서 보낼 함에 쓰는 시간은 `OUTBOX_BUDGET` 15초까지이고 남은 것은 다음 고리에 보낸다. 긴 글과 아침 목록은 봇이 줄바꿈에서 조각(3500자까지)으로 나눠 하나씩 보내고, 조각 사이에서도 시간 몫을 본다. 보낸 조각의 수는 메모리에 두어 다음 고리는 남은 조각부터 보낸다(다시 켜면 처음부터, 두 번 갈 수 있음). 그래서 보내기가 막혀도 `/halt`는 늦어도 15초와 보내기 하나의 한도 뒤의 받기에서 실행된다.
- **보내다 만 승인 요청의 버튼**: 승인 요청이 보냈는지 모르게 실패하면 텔레그램에는 닿았어도 연결의 상태 파일에는 없어, 그 메시지의 버튼 응답은 `expired`(만료되어 거절)로 온다. 그 `request_id`의 확인 요청이 아직 보낼 함에 있고 만료 전이면 봇은 답 파일을 쓰지 않는다(경고 로그). 다시 보낸 둘째 메시지가 상태 파일에 적히면 그 뒤의 승인은 승인으로 남는다. 답 파일은 처음 답만 남기므로, 이 거절을 썼다면 그 뒤의 승인을 잃었다.
- **한 묶음의 차례**: `poll`이 준 한 묶음에서 버튼 응답(답 파일)과 명령의 실행을 모두 먼저 하고, 그다음 명령의 답을, 맨 뒤에 명령이 아닌 글의 안내 답(14.5)을 보낸다. 명령의 답이 `429`로 받아지지 않았거나 보내기를 멈춘 동안이면 답을 보낼 함에 두어 뒤에 보낸다. 보냈는지 모르는 실패면 다시 보내지 않는다(명령은 이미 실행되었고 답만 잃을 수 있다).

### 14.3 텔레그램 폴더

매매 서비스와 봇 서비스는 텔레그램 폴더의 파일로만 주고받는다. [TelegramFolder](../../../src/roboframework/services/telegram_folder.py#TelegramFolder)가 읽고 쓴다. 모든 파일은 주인만 읽고 쓰며 임시 파일에 써서 이름을 바꾼다. 이름을 바꾸기 전에 내용을, 바꾼 뒤에 폴더 항목을 fsync해 전원이 나가도 넣은 파일이 남는다([sync_folder](../../../src/roboframework/services/telegram_folder.py#sync_folder)). 키나 토큰은 이 폴더에 쓰지 않는다.

| 경로 | 쓰는 쪽 | 내용 |
| --- | --- | --- |
| `outbox/<나노초 시각>-<프로세스 번호>-<차례>.json` | 매매 서비스 | 보낼 것 하나. `{"kind": "text", "text"}`, `{"kind": "confirmation", "request_id", "text", "expires_at"}`, `{"kind": "order_list", "request_id", "texts": [글…], "expires_at"}`(아침 목록, 13.5.2. 버튼 없이 글을 차례로 보낸다). 피드백을 켰을 때만 확인 요청에 `"supersedes": <앞 요청>`이 붙고, 목표가 바뀌어 다시 묻는 확인 요청에는 `"again": true`가 붙고(13.5.3), `{"kind": "close_confirmation", "request_id", "note"}`(그날의 버튼을 닫음, 13.11.2)가 온다. 다시 학습을 켰을 때만 글에 `"offer": "rollback"`(매매 서비스, 14.8.4)이나 `"buttons": [[[글, 값], …], …]`(봇 자신이 둠, 14.8.2)이 붙는다. 창구를 끈 봇은 두 칸을 보지 않고 글만 보낸다. 실전의 폴더에만 `"live_button"`이 붙는다(14.12). 긴급 정지를 말하는 글에만 봇이 `"halts": {"paper": true}`(계좌마다 글이 말하는 켜짐, 볼 수 없다는 글이면 `null`)를 붙인다(14.11) |
| `feedback/sent/<request_id>.json` | 봇 | 아침 목록을 다 보냈다는 표시 `{"request_id", "sent_at"}`. 매매 서비스가 주문 단계에서 있는지만 본다(13.5.2). |
| `answers/<request_id>.json` | 봇 | 버튼 응답. `{"request_id", "decision": "approved"\|"rejected", "expired", "answered_at"}`. 처음 답만 남는다(연결이 두 번째 답을 무시한다). |
| `failed/` | 봇 | 보낼 수 없는 것(틀린 모양, 만료, 텔레그램이 `400`으로 거절)을 옮겨 둔다. |
| `feedback/held/`, `feedback/inbox/`, `feedback/sent/`(버튼 메시지), `feedback/bot_polled.json` | 봇 | 글 받기를 켰을 때만(14.6). 모양은 [텔레그램 피드백 설계 14.1](EngineFeedback.md#141-표시-파일)과 14.6 |
| `retrain/told.json` | 봇 | 다시 학습의 창구를 켰을 때만(14.8.2). 보낼 함에 옮긴 알릴 일의 표시 |
| `retrain/trouble.json` | 봇 | 다시 학습의 창구에 탈이 났을 때만(14.8.6). 알린 까닭과 때 |
| `live_requests/tg-<번호>.json` | 봇 | 실전의 폴더에만, 실전의 단추를 확인까지 눌렀을 때만(14.12). 실전 매매 서비스가 답한 뒤 지운다 |
| `buttons/shown-<동작>.json`, `buttons/asking.json`, `buttons/offered.json`, `buttons/given_up.json` | 봇 | 실전의 폴더에만(14.12). 보인 단추, 확인을 물은 것, 글을 보낸 제안, 마지막으로 그만둔 것 |
| `buttons/done-<동작>.json` | 실전 매매 서비스 | 실전의 폴더에만(14.12). 이미 한 단추 |
| `bot_watch.json` | 봇 | 실전의 폴더에만. 봇이 이 계좌를 보고 있다는 표시(13.15.1) |
| `agents/outbox/`, `agents/sent/<id>.json`, `agents/failed/` | 봇과 그 자식 프로세스 | 에이전트 창구를 켰을 때만(14.7.3). 창구의 보낼 함, 주간 요약을 보낸 표시, 보내지 못한 것 |
| `halt_seen.json` | 봇 | 긴급 정지에 대해 사용자가 아는 것(14.11). 정지가 한 번도 바뀌지 않았으면 없다 |
| `bot_state.json` | 봇 | 연결의 상태 파일(받기 위치와 보낸 확인 요청) |
| `bot.lock` | 봇 | 14.2의 잠금 |
| `auto_request.json` | 봇 | `/auto off`·`/auto on`의 요청 하나(13.10). `{"enabled", "reason", "requested_at"}`(`requested_at`은 메시지의 보낸 시각). 끄기는 앞의 요청을 덮는다. 켜기는 처리되지 않은 끄기가 있으면 덮지 않고 넘기지 않는다. |
| `.auto_request.taking` | 매매 서비스 | 처리하는 중인 요청. 스위치를 바꾸고 알린 뒤 지운다. 남아 있으면 다음 tick에 먼저 처리한다(13.10). |
| `fills_request.json` | 봇 | 모의 `/fills` 요청의 `{"requested_at"}`. 같은 날 이미 기다리거나 처리 중인 요청은 합친다([write_fills_request](../../../src/roboframework/services/telegram_folder.py#TelegramFolder.write_fills_request)). |
| `.fills_request.taking` | 모의 매매 서비스 | [원자적으로 가져온 요청](../../../src/roboframework/services/telegram_folder.py#TelegramFolder.take_fills_request). 결과를 보낼 함에 둔 뒤 [지운다](../../../src/roboframework/services/telegram_folder.py#TelegramFolder.finish_fills_request). 남아 있는 옛날 요청은 조회하지 않고 알린다(13.8). |

- 보낼 함, 답, 자동 투자 요청은 **보통 파일만, 기다리지 않고, 1MiB까지** 읽는다([read_small_text](../../../src/roboframework/services/telegram_folder.py#read_small_text)). 파이프 하나를 여는 데 봇이 서면 `/halt`도 받지 못하기 때문이다. 그 밖의 것은 읽지 못한 파일로 다룬다(보낼 함의 것은 `failed/`로 옮긴다). 보통의 파일은 앞과 같다.
- 보낼 함은 이름 순(보낸 순)으로 보내고, 보낸 뒤에 지운다. 보내다 연결이 실패하면 그 파일과 뒤의 것을 남기고 다음에 다시 보낸다. 그래서 한 알림이 두 번 갈 수는 있어도 빠지지는 않는다.
- 확인 요청은 만료가 지났으면 보내지 않고 `failed/`로 옮긴다. 매매 서비스에서는 답 없음(만료)이다.
- 아침 목록(`order_list`)도 만료(개장 시각)가 지났으면 보내지 않고 `failed/`로 옮긴다. 글을 모두 보낸 뒤에 보낸 표시를 쓰고 그다음에 보낼 함에서 지운다. 보내다 끊기면 처음 글부터 다시 보내므로 앞 글이 두 번 갈 수 있다. **보낸 표시가 이미 있는 `request_id`의 목록은 보내지 않고 지운다**(표시를 쓴 뒤 지우기 전에 봇이 꺼졌거나, 매매 서비스가 같은 목록을 다시 두었을 때 두 번 가지 않게).
- 봇은 확인 요청을 보낸 뒤의 버튼 응답만 안다. 그래서 확인 요청은 반드시 이 봇이 보낸다(매매 서비스가 텔레그램을 직접 부르지 않는다).

### 14.4 명령

| 명령 | 하는 일 | 답 |
| --- | --- | --- |
| `/status` | `python -m roboframework.trading status`와 `python -m roboframework.risk status` | 두 명령의 출력(표준 출력과 표준 오류) |
| `/halt [까닭]` | `python -m roboframework.risk halt --reason "telegram: <까닭>"` | 명령의 출력 |
| `/resume` | `python -m roboframework.risk resume`. 실전 연결이 있으면 14.9에 따른다. | 명령의 출력 |
| `/paper_halt [까닭]` | `python -m roboframework.risk --paper-only halt --reason "telegram: <까닭>"`로 모의만 긴급 정지한다. | 모의 긴급 정지 결과 |
| `/paper_resume` | 인자 없이 `python -m roboframework.risk --paper-only resume`으로 모의 정지만 푼다. | 모의 긴급 정지 해제 결과 |
| `/live_halt`, `/live_resume` | 실전 전용 이름의 목업. 한도 명령, 정지 파일, 계좌 또는 외부 API에 접근하지 않는다. 기존 `/halt`의 전체 긴급 정지는 그대로다. | 준비 중이라는 안내. 동작하는 명령으로 도움말에 싣지 않는다. |
| `/auto` | 계좌 폴더의 자동 투자 스위치를 읽는다(`read_auto_switch`, 읽기만) | `[자동 투자] 켜짐` 또는 `꺼짐 (<바꾼 곳>, <날짜 시각>, 까닭: …)`, 파일이 망가졌으면 꺼짐과 그 까닭. 아직 처리되지 않은 요청이 있으면 그것도 |
| `/auto off [까닭]`, `/auto on` | 텔레그램 폴더에 요청(`auto_request.json`, 요청 시각은 메시지의 보낸 시각)을 둔다. 매매 서비스가 30초 안에 `set_auto_switch(…, by="telegram")`으로 바꾸고 결과를 알린다(13.10) | 끄기: `요청을 매매 서비스에 넘겼다. 30초 안에 바꾸고 알린다. 주문이나 시험 회차가 도는 중이면 끝난 뒤에 바뀐다. 지금 막으려면 /halt를 쓴다.` 켜기: `요청을 매매 서비스에 넘겼다. 30초 안에 바꾸고 알린다.` 처리되지 않은 끄기가 있으면 켜기를 넘기지 않고 `끄기 요청이 아직 처리되지 않아 켜기를 넘기지 않았다. 30초 뒤에 다시 보낸다.`를 답한다(늦게 닿은 켜기가 끄기를 덮지 않게). 까닭이 200자를 넘거나 제어 문자가 있으면 넘기지 않고 까닭을 답한다 |
| `/paper_fills`, `/fills` | 두 이름 모두 인자 없이 허락된 대화에서 받은 날의 모의 체결 확인 요청을 모의 텔레그램 폴더에 둔다(13.8). | 바로 접수 또는 이미 처리 중이라고 답하고, 매매 서비스가 조회 결과나 조회하지 않은 까닭을 따로 알린다. 명령의 원본 출력은 알림에 넣지 않는다. |
| `/paper_portfolio [쪽 번호]` | [앱의 계좌 화면](EngineApi.md#22-get-v1account)과 같은 로컬 주문 기록에서 마지막 모의 계좌 조회를 읽는다. | 모의 보유 종목명과 수량, 조회 기준 한국 시각. |
| `/live_portfolio [쪽 번호]` | 실전 텔레그램 폴더의 마지막 보유 조회 파일을 읽는다(14.9). | 실전 보유 종목명과 수량, 조회 기준 한국 시각. 실전 창구가 없거나 기록이 없으면 각각 안내한다. |
| `/transfer [모의\|실전] <금액> [메모]` | 텔레그램 폴더의 `transfer_requests/`에 입출금 기록 요청을 둔다([transfer_requests.py](../../../src/roboframework/services/transfer_requests.py)). 매매 서비스가 `tick()`마다 `record_transfer`로 장부에 적고 결과를 알린다. 실전이 연결되어 있으면 계좌(`모의`/`실전` 또는 `paper`/`live`)를 꼭 적어야 한다. | 접수 문구(계좌, 입금/출금 금액, 메모). 잘못된 금액·0·제어 문자·계좌 누락은 넘기지 않고 사용법을 답한다. |
| `/help`, `/start`, 모르는 명령 | 없음 | 모의투자 조회와 계좌 상태·제어로 나눈 명령 목록. 모의 조회는 `/paper_portfolio`와 `/paper_fills`를 먼저 안내하고, 기존 `/fills`가 같은 모의 체결 조회임을 덧붙인다. |

- 도움말에는 마지막으로 저장된 종목명과 조회 시각을 보여준다고 적는다. 실전 조회는 실전 창구를 연결했을 때 도움말에 붙인다. 계좌 상태·제어에는 모의 전용 긴급 정지·해제와 기존 전체 긴급 정지를 구별한다.
- 모의 전용 긴급 정지와 해제는 봇이 모의로 설정되었을 때만 받는다. 위험 관리 명령은 같은 호출 안에서 모의 한도 파일인지, 정지 파일이 모의 한도 폴더 안인지, 실전 정지 파일과 분리됐는지를 확인한다([위험 관리 5.2](EngineRisk.md#52-명령)). 하나라도 확인할 수 없으면 두 명령 모두 거절한다. 기존 `/halt`와 `/resume`의 범위는 14.9를 따른다. 피드백을 켠 봇은 두 정지 명령을 같은 묶음의 버튼보다 먼저 실행하며, 더 뒤에 받은 정지가 있으면 그보다 앞선 정지 해제를 건너뛰었다고 답한다.

- 실전의 폴더를 정했으면 `/halt`, `/resume`, `/auto`, `/status`가 두 계좌를 가른다(14.9). 정하지 않았으면 위 표 그대로다.
- 새 프로세스로 부르는 명령은 30초가 한도다. 넘거나 실패하면 종료 코드와 출력을 답한다.
- **긴급 정지와 자동 투자의 차이**(도움말에도 한 줄): `/halt`는 지금 모든 주문을 바로 막는 비상 장치이고, `/auto off`는 앞으로 매일의 새 매매를 하지 않는 평소의 설정이다. 서로를 바꾸지 않는다([주문 구성 요소 설계 6.3](EngineTrading.md#63-자동-투자-스위치)).
- **`/auto`가 스위치 파일을 직접 쓰지 않는 까닭**: 봇 컨테이너는 계좌 폴더를 읽기 전용으로 붙인다(13.6). 스위치를 원자적으로 바꾸려면 같은 폴더에 임시 파일을 쓰고 이름을 바꿔야 하는데, 파일 하나만 쓰기로 붙이면 그 자리로 이름을 바꿀 수 없다(붙인 자리는 바꿔 끼울 수 없다). 계좌 폴더를 쓰기로 넓히면 봇이 주문 기록과 세션까지 쓸 수 있게 된다. 그래서 봇은 이미 쓰는 텔레그램 폴더에 요청만 두고, 계좌 폴더를 쓰는 매매 서비스가 바꾼다. 붙이는 곳은 넓히지 않는다.
- **`/auto` 명령의 이름**: 텔레그램 연결([Connectors 8.3](Connectors.md#83-받기))의 명령 이름에 `auto`가 있어 `/auto`와 뒤의 글이 그대로 `auto`로 온다. 그 이름이 없는 옛 연결에서는 모르는 명령(`unknown`)으로 와서 도움말을 답한다.
- 명령은 연결이 정한 대화(`TELEGRAM_CHAT_ID`)에서 온 것만 받는다. 다른 대화의 메시지는 연결이 버린다.
- `/paper_portfolio`는 봇이 모의로 설정되었고 읽기 전용 계좌 폴더(13.6)의 마지막 조회가 모의인 경우만 보인다. 실전 계좌 표시 파일이 있는 폴더는 거절한다.
- 두 보유 조회는 한국 시각의 조회일까지 받아 둔 최신 국내 종목 마스터에서 종목명을 찾는다. 이름을 확인할 수 없는 행은 종목 코드를 쓴다. 마스터를 수집하는 설치에서는 기존 Compose 구성에 [종목명 덧붙임](../../../deploy/compose.trading.portfolio-names.yaml)을 더한다. 이 구성은 데이터 폴더의 `marketdata/master_file`만 봇에 읽기 전용으로 붙인다. 마스터를 수집하지 않는 설치는 기본 구성으로 계속 띄울 수 있다. 증권사 연결, 시세 조회, 새 프로세스, 계좌 파일 쓰기는 없다. 원시 오류, 계좌 식별자, 파일 경로는 답에 넣지 않는다.
- 코드 순으로 한 쪽에 20종목까지 보여준다. 국내 종목 코드는 숫자나 대문자 영문으로 된 6자리다. 조회에서 이 형식을 벗어나거나 수량을 표시할 수 없는 행은 그 수만 알린다. 쪽 번호는 양의 정수 하나이고 기본값은 1이다. 없는 쪽은 볼 수 있는 범위를 안내하며, 기록 없음, 보유 없음, 읽기 실패를 구분한다.
- [구성 시험](../../../tests/integration/test_compose.py#test_portfolio_names_overlay_mounts_only_the_master_in_telegram)은 종목명 덧붙임이 봇에 마스터만 읽기 전용으로 붙이는지 확인한다.
- 버튼 응답은 14.3대로 답 파일에 쓴다. 승인·거절의 짧은 알림은 연결이 띄운다.
- 에이전트 창구(14.7)를 켰을 때만 `/agents stop`, `/agents resume`, `/card reject <카드 ID>`를 받고 도움말 끝에 그 세 줄([HELP_LINES](../../../src/roboframework/services/telegram_agents.py#HELP_LINES))이 붙는다. 끈 봇에서는 모르는 명령이라 도움말을 답한다. 위 표의 명령은 켜도 뜻과 답이 같다.

### 14.5 명령이 아닌 글

텔레그램 연결은 허락한 대화의 명령이 아닌 메시지를 `ChatMessage`로 넘긴다([Connectors 8.3](Connectors.md#83-받기)). 글 받기(14.6)를 끈 동안(기본) 봇은 안내만 답한다(S65). 켜면 14.6이 이 절을 대신한다.

- **답하는 것**: 1:1 대화(`private`)이고 전달한 글(`forwarded`)이 아니고 고친 글(`edited`)이 아닌 메시지에만 답한다. 사진, 스티커처럼 글이 없는 메시지도 같다. 답은 두 줄이다: `아직 글로는 바꿀 수 없어요.`와 `지금 막으려면 /halt(/resume까지 이어져요). 자동 투자를 멈추려면 /auto off(주문 전에 닿으면 오늘 주문도 멈추고, 다시 켤 때까지 이어져요).`(아침 목록 요약의 끝 두 줄과 같다, 13.5.2).
- **두 번 답하지 않는다**: 답한 메시지의 `update_id`와 `message_id`를 메모리에 기억해(최근 1,000개) 같은 것이 다시 와도 답하지 않는다. 지금의 봇은 받기 위치를 먼저 저장하는 기본 방식(`save_offset=True`)이라 다시 켜도 같은 업데이트가 다시 오지 않는다.
- **답의 수를 막는다**: 10분 안에 답은 3번까지다(`CHAT_REPLY_LIMIT`, `CHAT_REPLY_WINDOW`). 넘은 글에는 답하지 않는다. 짧은 때에 글을 많이 보내도 봇이 텔레그램의 보내기 한도에 걸려 알림과 명령의 답이 밀리지 않게 하기 위해서다.
- **답은 한 묶음의 맨 뒤에 보낸다**: `poll`이 준 한 묶음에서 버튼 응답과 명령을 모두 다룬 뒤에 안내 답을 보낸다. 그래서 안내 답이 막혀도 같은 묶음의 `/halt`와 버튼은 먼저 다뤄진다. 보낼 함이 막혀 다음에 보낼 시각을 기다리는 동안에는 안내 답을 보내지 않는다(답한 것으로 적는다).
- **답을 보내지 못해도 이어 간다**: 보내기 전에 답한 것으로 적고(다시 보내지 않는다), 보내기의 어떤 실패도 경고 로그만 남긴다. 안내 답은 기다리지 않는 보내기(`quick=True`, 시간 한도 `CHAT_SEND_TIMEOUT` 5초)로 한 번만 보내고, `429`에서 기다리거나 다시 보내지 않는다. `429`면 `retry_after` 동안 보내기를 멈춘다(14.2). 버튼 응답과 명령은 그대로 다룬다.
- **글을 남기지 않는다**: 글의 내용은 로그와 파일에 남기지 않는다. 로그에는 `update_id`와 답했는지(또는 왜 답하지 않았는지)만 적는다.

### 14.6 글 받기(피드백 F5, 켤 때만)

`ROBOFRAMEWORK_TELEGRAM_FEEDBACK=on`일 때만 봇이 사용자의 글을 받아 남기고([텔레그램 피드백 설계 2.3의 2](EngineFeedback.md#23-처음부터-끝까지), 2.6), 그날의 승인과 어긋나지 않게 버튼을 다룬다(2.4, 2.6). 판단은 모두 `roboframework.feedback.decide`의 함수를, 파일은 `roboframework.feedback.files`의 함수를 그대로 부르고([텔레그램 피드백 설계 14절](EngineFeedback.md#14-봇과-매매-서비스의-판단)), 봇은 파일을 읽어 값을 만들고 결과대로 쓰기만 한다(EngineFeedback.md 14.7). 이 일은 [FeedbackDesk](../../../src/roboframework/services/telegram_feedback.py#FeedbackDesk)가 하고, 봇의 고리(`BotLoop`)는 켰을 때만 그것을 부른다. 텔레그램 연결에서 쓰는 부분은 [FeedbackBot](../../../src/roboframework/services/telegram_feedback.py#FeedbackBot)이고, 글과 버튼 하나의 결과는 [TextResult](../../../src/roboframework/services/telegram_feedback.py#TextResult)와 [ButtonResult](../../../src/roboframework/services/telegram_feedback.py#ButtonResult)다.

- **끈 때는 지금과 같다**: 끄면(기본) `FeedbackDesk`를 만들지 않는다. 받기(`poll(10, quick=True, send_timeout_seconds=3)`), 보낼 함, 답 파일, 명령, 안내 답(14.5), `/halt`의 지연은 이 기능 전과 바이트까지 같다. 다음 배포(2027-01-04 전)는 끈 채로 나간다.
- **피드백 폴더**는 텔레그램 폴더의 `feedback/`(`FeedbackPaths`)다. 켜는 설정은 [feedback_enabled](../../../src/roboframework/services/telegram_feedback.py#feedback_enabled)가 읽는다. 그날은 한국 시각의 오늘이다.
- **연결에 바라는 것**: 확인 요청의 이름과 메시지 번호(`confirmations()`, 상태 파일이 없으면 `None`, 읽지 못하면 `STORAGE`)와 요청 이름으로 버튼을 닫기(`close_confirmation(request_id, note)`, 답은 적지 않음)다([Connectors 8.3](Connectors.md#83-받기)). 미뤄 둔 버튼 응답(`poll(save_offset=False, defer_answers=True)`, `resolve`, `save_offset`)은 이미 있다.

#### 14.6.1 켤 때

받기 전에 한 번 한다(EngineFeedback.md 14.7의 "봇, 켤 때").

1. `confirmations()`를 부른다. 읽지 못하면(`STORAGE`) 켜지 않는다.
2. `None`(상태 파일이 아예 없음)인데 그날의 `sent/`에 표시가 있으면 켜지 않는다. 이름을 다시 써 옛 메시지의 버튼이 새 요청의 답이 되지 않게 하기 위해서다.
3. 그날의 `scan_sent`와 `recover_sent(day=, bot_messages=, sent=, now=)`가 낸 표시를 모두 `write_sent`로 쓴다(보낸 뒤 표시를 쓰기 전에 죽은 것 메우기). `scan_sent`를 다 읽지 못했으면 메우지 않는다(읽지 못한 파일을 `sent`로 덮어 쓰면 주문이 될 수 있다). 그날은 상태를 읽지 못한 날이 되어 주문하지 않는 쪽이다.
4. 켜지 않을 때(1, 2, [FeedbackStartRefused](../../../src/roboframework/services/telegram_feedback.py#FeedbackStartRefused))는 그 까닭을 텔레그램에 그날 한 번 보내고(`feedback/start_refused.json`에 날짜를 적어 다시 켜질 때마다 보내지 않음) `run telegram`이 `2`로 끝난다.
- 메운 표시를 쓰지 못하면(디스크가 가득 참) 켜기를 멈추지 않는다. 그 표시는 메모리에 두고 고리마다 다시 쓰며(14.6.5와 같다), 그동안 봇은 받기와 `/halt`를 그대로 한다(꺼졌다 켜지기를 되풀이하지 않는다). 쓰지 못한 표시의 요청은 유효한 요청이 아니라서 그 버튼으로는 주문하지 않는다.
- 메운 뒤(쓰지 못해 미룬 것은 쓴 뒤) 그날의 다른 확인 요청(메운 `sent` 요청이 아니고 답 파일이 없는 것)을 `close_confirmation(<이름>, "다른 안을 아래에 보냈어요.")`로 닫는다. 보낸 뒤 표시를 쓰기 전에 죽었으면 앞 버튼을 아직 닫지 않았기 때문이다.
- `unrecorded`로 메운 `-k`(무엇을 다시 묻는지 모름)는 유효한 요청이 되지 않아 눌러도 대체된 버튼이다. 그 `-k`를 보낸 버튼 응답은 받기 위치를 남기기 전이었으므로 다시 오고, 봇은 새 번호의 `-k`를 다시 보낸다(승인할 길이 남는다).

#### 14.6.2 한 묶음의 차례

켜면 받기는 `poll(10, save_offset=False, defer_answers=True, quick=True, send_timeout_seconds=3)`이다. 한 묶음에서:

1. `/halt`와 `/paper_halt`를 받은 순서대로 먼저 실행한다. 같은 묶음에서 뒤에 받은 정지가 앞선 정지 해제보다 우선한다.
2. 그 밖(글, 버튼 응답, 명령)은 온 차례로 다룬다. 버튼마다 답 파일 쓰기(또는 `-k` 보내고 표시 쓰기) → `resolve`, 글마다 `held` → `inbox`(14.6.3)의 차례다. 버튼 앞에 온 글을 먼저 남기므로, 글을 보내고 곧 누른 승인은 처리 중의 승인으로 다시 묻는다(S70).
3. `save_offset()`으로 받기 위치를 남긴다. 그다음에 명령의 답과 글의 답을 보낸다.
- 그래서 어디서 죽어도 받기 위치를 남기기 전이면 같은 업데이트가 다시 오고, 남긴 뒤면 파일이 이미 있다. 같은 글이 다시 오면 같은 `inbox` 파일을 다시 쓰고 답을 한 번 더 할 수 있다(놓치지 않는 쪽).
- `resolve`가 상태 파일을 쓰지 못하거나(`STORAGE`) `save_offset`이 실패하면 그 고리를 거기서 멈추고, 다음 고리는 받기 전에 남은 `resolve`와 `save_offset`부터 다시 한다(5초부터 두 배씩 길어야 60초). 남은 것이 있는 동안은 받지 않는다(연결이 받기를 막는다). 보낼 함은 그동안에도 보낸다.
- 받기에 성공하면 그 때를 `feedback/bot_polled.json`(`{"format": "roboframework.feedback-bot-polled", "format_version": 1, "polled_at"}`)에 길어야 60초마다 남긴다(9.1의 F5, 글을 받지 못한 날의 주문을 정하는 매매 서비스 F6이 읽는다). 못 쓰면 경고만 남긴다.

#### 14.6.3 글

- **받는 글**: 등록된 사용자(`sender_id`가 `TELEGRAM_CHAT_ID`)의 1:1 대화이고 전달하거나 고친 글이 아닌 것만 판단에 넣는다(8.1). 그 밖은 답하지 않는다.
- **그날의 상태 모으기**(14.7의 1): 계좌 폴더의 상태 파일(`service/days/<날짜>.json`, 읽기만)의 `requests[]`(없으면 빈 목록)와 `scan_sent`의 이름을 합쳐 요청마다 `RequestState`(`sent` 표시, 답 파일, `-r`의 해시는 상태 파일에서, `-k`의 `reasks`·`plan`·해시는 `sent` 표시에서)를 만든다. 아침 요청은 `trade-<날짜>`나 `list-<날짜>` 가운데 `sent` 표시가 있는 것이고, 있으면 아침 메시지를 보낸 날이다. 상태 파일, `scan_sent`(`readable`이 거짓), 답 파일(있는데 모양이 틀림), `closed`, 유효한 요청을 정할 수 없음 가운데 하나라도 있으면 읽지 못한 것이다. 쉬기는 상태 파일의 `order.detail`이 `feedback_skip`(EngineFeedback.md 3.4)인 것이다.
- `read_context`의 `cutoff_at`(없거나 읽지 못하면 `None`), `read_calls_used`, 보낸 `-r`의 수, 글의 길이로 `decide_text`를 부른다.
- `held`를 쓰면 먼저 쓰고(fsync), 받으면 그다음에 `inbox`를 쓴다. `held`를 쓴 **뒤에** `read_closed`를 읽어 있거나 읽지 못하면 `overlap`으로, 아니면 `reply_text`로 답한다.
- **글이 아닌 메시지**(사진, 스티커)나 빈 글은 받지 않는다. `decide_text`가 `held`를 쓰는 경우면 `held`(까닭 `unreadable`)를 쓰고 `NOT_TEXT_REPLY`(`글만 읽어요. 사진이나 스티커 같은 것은 읽지 않았어요. 오늘은 버튼으로 고른 안만 주문해요. 버튼을 누르지 않으면 오늘은 주문하지 않아요.`)로 답한다. 그 밖은 그 차례의 답이다.
- **답의 수**: 받았다는 답(`accepted`)은 늘 보낸다("받았다는 답이 없으면 전달되지 않은 것"이므로). 그 밖의 답은 14.5처럼 10분에 3번까지다. 답은 명령의 답처럼 보내고, `429`면 보낼 함에 둔다.
- 글의 내용은 로그에 남기지 않는다(`update_id`와 맞은 차례만).

#### 14.6.4 버튼

- `trade-`·`list-`로 시작하는 요청 이름(EngineFeedback.md 14.1)의 버튼만 아래대로 한다. 그 밖의 버튼은 지금처럼 답 파일을 쓰고 그 답으로 `resolve`한다.
- 그날의 상태(14.6.3)와 `texts_processing`(`scan_inbox`, `read_interpreted`와 `read_done`으로 `done`이 있는 결과의 `update_ids`, 상태 파일의 `requests[]`에서 `queued`·`put`인 `-r`·`-c`, `sent` 표시)으로 `decide_button`을 부른다. 처리 중인지를 정하는 파일을 읽지 못해도 `unreadable`이다. 연결이 만료로 거절한 버튼(`expired`)은 거절로 본다. 그 요청의 확인 요청이 아직 보낼 함에 있고 만료 전이면 지금처럼 쓰지 않는다(14.2).
- `write_answer`: 답 파일이 이미 있으면 그 답을 따른다(`approved`면 `APPROVED`와 `already_recorded=True`, `rejected`면 `REJECTED`). 없으면 쓰고 그 답으로 `resolve`한다.
- `superseded`: 답 파일을 쓰지 않고 `RETRY`와 `note` `이 안은 아래의 다른 안으로 바뀌었어요`.
- **닫힌 요청의 늦은 버튼**(연결의 `ConfirmationAnswer.withdrawn`, 또는 같은 묶음에서 이 봇이 `-k`를 보내며 막 닫은 요청): 보통의 거절로 다루지 않는다. 판단 없이 답 파일을 쓰지 않고(그날의 요청을 거절한 것으로 적히지 않게) `RETRY`와 같은 `note`다. 닫은 요청을 `resolve`할 때는 늘 `note`를 준다(주지 않으면 연결이 닫은 글을 기본 글로 바꾼다). 연결이 결과를 받지 않아(`ValueError`) 버튼이 남는 `UNAVAILABLE`로 다시 정할 때도 `note`를 준다. 보낼 함에 남은 확인 요청의 만료된 버튼(14.2)도 `RETRY`와 `note` `이 요청은 다시 보내는 중이에요. 새로 온 메시지에서 답해 주세요.`다.
- `unreadable`: 답 파일을 쓰지 않고 `UNAVAILABLE`(버튼이 남음), 새 메시지로 `BUTTON_UNREADABLE_REPLY`.
- **보낸 표시를 아직 쓰지 못한 요청의 버튼**(14.6.5와 14.6.1의 메모리에 둔 표시): 그 요청은 곧 유효한 요청이 될 새 요청이므로 대체된 버튼으로 닫지 않는다. 판단 없이 답 파일을 쓰지 않고 `UNAVAILABLE`(버튼이 남음)과 `UNWRITTEN_REPLY`(`이 안을 보냈다는 표시를 아직 저장하지 못해 이 버튼을 받지 못했어요. 잠시 뒤 다시 눌러 주세요.` + 막는 길)로 답한다.
- `send_bot_confirm`: 보내기를 멈춘 동안(14.2)이거나, `confirmations()`·목록(`cutoff_at`)을 읽지 못하거나, `reask_fields`가 `ValueError`면 `-k`를 보내지 않고 `UNAVAILABLE`과 `지금 다시 묻는 메시지를 보내지 못했어요. 잠시 뒤 다시 눌러 주세요.` + 막는 길로 답한다. 아니면 `next_request_id(<아침 요청>, "k", <그날 모든 이름>, bot_ids=<confirmations()의 이름>)`로 이름을 정하고 `bot_confirm_message`(머리말은 계좌 종류와 날짜, 마감은 `cutoff_at` + 15분인 개장 시각)를 `send_confirmation`(만료는 개장 시각)으로 보낸다. 보냈으면 `write_sent`(`sent`, 메시지 번호, `reasks`·`plan`·`adjust_sha256`)를 쓰고 **그 뒤에** 누른 요청을 `RETRY`와 `note` `보낸 글이 아직 반영되지 않아 아래에서 다시 물어요`로 정한다. 보내지 못하면 `-k`를 `not_sent`/`send_failed`로 적어(그 번호를 다시 쓰지 않음) `UNAVAILABLE`이다.
- 답 파일이나 `sent` 표시를 쓰지 못하면(디스크가 가득 참 등) 승인으로 적지 않고 `UNAVAILABLE`과 `지금 답을 저장하지 못해 이 버튼을 받지 못했어요. 이 버튼으로는 주문하지 않아요.` + 막는 길로 알린다. 답이 없는 날은 주문하지 않으므로 주문을 줄이는 쪽이다.

#### 14.6.5 보낼 함의 버튼 메시지

- `trade-`·`list-`로 시작하는 이름의 `confirmation`을 보내기 **직전에** 그날의 유효한 요청과 `supersedes`(있으면)의 요청에 답 파일이 있는지 본다. 있으면 보내지 않고 `failed/`로 옮긴 뒤 `not_sent`/`answered`를 쓴다. `"again": true`인 것(목표가 바뀌어 다시 물음, 13.5.3)은 앞의 답을 보지 않고 보낸다.
- 보냈으면 `write_sent`(`sent`, 보낸 시각, 메시지 번호)를 쓰고, **그 뒤에** 그날의 다른 확인 요청(`confirmations()`의 그날 이름 가운데 답 파일이 없는 것) 모두를 `close_confirmation(<이름>, "다른 안을 아래에 보냈어요.")`로 닫는다(9.1의 F6). 표시를 먼저 쓰는 까닭은 유효한 요청이 `sent` 표시의 보낸 시각으로만 정해지기 때문이다(EngineFeedback.md 14.3). 닫기가 실패해도 그 버튼은 대체된 버튼이라 답 파일을 쓰지 않는다. 연결이 닫은 것을 이어서 고친다.
- 만료나 `400`으로 `failed/`로 옮기면, 그 이름의 표시가 없을 때만 `not_sent`/`send_failed`를 쓴다(앞 요청이 그대로 유효하다). 이미 보낸 이름이라 연결이 거절한 것(켤 때 메운 것)은 표시가 있으므로 그대로 둔다.
- `sent` 표시를 쓰지 못하면 메모리에 두고 고리마다 다시 쓴다. 그동안 그 요청은 유효한 요청이 아니어서 그 버튼으로는 주문하지 않는다. 다시 써지면 그 뒤에 그날의 다른 버튼을 닫는다.
- **`close_confirmation`**(매매 서비스의 쉬기, 13.11.2): 글 받기를 켰을 때만 다룬다. 그날의 확인 요청(`confirmations()`의 그날 이름 가운데 답 파일이 없는 것) 모두를 그 `note`로 닫고 보낼 함에서 지운다. 끈 봇은 지금처럼 모르는 종류로 `failed/`에 옮긴다(바이트까지 지금과 같다).

#### 14.6.6 파일이 깨지거나 디스크가 가득 찰 때

- 읽지 못한 파일은 모두 `unreadable`이다. 글이면 `held`를 쓰고, 승인 버튼은 받지 않고, 거절은 쓴다.
- `held`를 쓰지 못하면 글을 받지 못한 것이다. `inbox`도 쓰지 않고 `글을 저장하지 못해 오늘 주문에 반영할 수 없어요. 저장 공간을 확인해 주세요.` + 막는 길로 답하고, 그 날의 `held`(까닭 `unreadable`)를 고리마다 다시 쓴다. `inbox`만 쓰지 못하면 `held`가 있으므로 그날은 버튼으로 고른 안만 주문한다. `글을 저장하지 못해 읽지 못했어요. 오늘은 버튼으로 고른 안만 주문해요. 버튼을 누르지 않으면 오늘은 주문하지 않아요.` + 막는 길로 답한다.
- 봇은 매매 서비스의 상태 파일과 계좌 폴더에 아무것도 쓰지 않는다.

#### 14.6.7 시험

[test_telegram_feedback](../../../tests/unit/roboframework/services/test_telegram_feedback.py)이 연결의 두 함수를 가진 가짜 봇(받기 위치·미뤄 둔 응답·확인 요청을 프로세스 밖에 둠)과 진짜 연결(가짜 HTTP)로 돌린다: 끈 때 `poll`의 인자와 보낸 것이 지금과 같음, 2.6의 차례마다의 답과 `held`·`inbox`, `held` 뒤에 `closed`를 보면 겹침의 답, 답이 시각보다 먼저임, 처리 중 `trade`·`-r`·`-c`의 승인은 `-k`로 다시 묻고 거절과 `-k`의 승인은 바로 씀, 대체된 버튼, 읽지 못한 상태의 버튼, 보내기 직전에 답이 있으면 보내지 않음, 보내지 못하면 앞 요청이 유효함, 보낸 뒤 그날의 다른 버튼을 닫음, 켤 때 메우기와 켜지 않음, 닫힌 요청의 늦은 버튼(`withdrawn`과 같은 묶음에서 막 닫은 요청, 거절로 쓰지 않고 늘 `note`를 줌), 디스크가 가득 참(켤 때 가득 차도 꺼지지 않고 `/halt`를 들음, 표시를 쓰지 못한 버튼은 `UNAVAILABLE`, 메운 뒤 앞 버튼을 닫음), `close_confirmation`은 켠 봇만, `/halt`가 버튼보다 먼저임, **무작위로 죽이는 시험**(죽을 수 있는 곳마다와 무작위 씨앗에서 죽이고 다시 켠 뒤, 사용자가 승인하지 않은 안으로는 `decide_order`가 주문하지 않고, 목록 날에 받은 글은 `held`가 남음).

### 14.7 에이전트 창구(켤 때만)

연구 에이전트의 주 1회 요약을 봇이 보내고, 그 글의 버튼(`ag:…`)과 명령(`/agents`, `/card`)을 엔진에 넘긴다. 글을 만들고 버튼과 명령에 답하는 것은 엔진의 `roboframework.agents.weekly`(`weekly_round`, `answer_button`, `answer_command`)이고, 봇은 나르기만 한다. 이 일은 [AgentsDesk](../../../src/roboframework/services/telegram_agents.py#AgentsDesk)가 하고, 봇의 고리(`BotLoop`)는 켰을 때만 그것을 부른다.

지키는 것은 셋이다.

- **처음 값은 끔이다.** 끈 봇은 이 절의 모듈을 가져오지 않고, 연결과 고리와 로그가 이 기능 전과 같다.
- **매매의 승인, 긴급 정지, 자동 투자 명령의 뜻과 차례를 바꾸지 않는다.** 창구의 버튼과 명령은 줄에 넣기만 하고, 창구의 글은 매매의 보낼 함이 빈 고리에 하나씩만 보낸다.
- **창구의 오류와 느림이 봇을 멈추지 않는다.** 에이전트의 코드와 파일은 따로 도는 스레드가 부르는 자식 프로세스만 다룬다.

#### 14.7.1 켜기와 넘기는 길

[agents_dir](../../../src/roboframework/services/telegram_agents.py#agents_dir)가 켤지를 정한다. `ROBOFRAMEWORK_TELEGRAM_AGENTS=on`이고 `ROBOFRAMEWORK_AGENTS_DIR`이 이미 있는 절대 경로의 폴더(심볼릭 링크 아님)일 때만 켠다. 켜는 값이 없으면 `run telegram`은 창구의 모듈을 가져오지 않는다.

컨테이너에서는 덧붙임 구성 [deploy/compose.trading.agents.yaml](../../../deploy/compose.trading.agents.yaml)을 줄 때만 켜진다. 기본 구성은 두 변수를 봇에 넘기지 않으므로 `.env`에 있어도 꺼져 있다. 켜는 것은 리드가 사용자에게 알린 뒤에 한다.

```sh
# 켜기: 지금 매매 구성을 띄운 덧붙임 구성을 모두 그대로 주고 이 파일만 더한다(13.12의 주의와 같다)
docker compose --env-file .env -f deploy/compose.trading.yaml -f deploy/compose.trading.secrets.yaml \
  -f deploy/compose.trading.allocation.yaml -f deploy/compose.trading.agents.yaml up --build --detach --wait
```

- 끄려면 이 파일을 뺀 같은 목록으로 `up --detach --wait`을 한다. 봇 컨테이너가 에이전트 폴더 없이 다시 만들어진다.
- 에이전트 폴더의 주인은 봇 컨테이너의 사용자(`ROBOFRAMEWORK_COLLECTION_USER`)와 같아야 한다. 에이전트는 호스트의 사용자로 돌므로(18절) 그 값이 호스트 사용자의 번호여야 한다.
- **띄우기 전에 `<에이전트 폴더>/control`이 있어야 한다.** `ls -ld <에이전트 폴더>/control`이 `drwx------`이고 주인이 위의 사용자인지 본다.
  - 만드는 것은 `agents install`이다(18.4의 [prepare_control](../../../src/roboframework/services/agent_schedule.py#prepare_control)). 그래서 18.7의 5(설치)를 먼저 하고 봇을 다시 띄운다. 설치하지 않고 창구만 켤 때는 아직 쓰지 않은 에이전트 폴더에 `install -d -m 700 <에이전트 폴더>/control`을 한다.
  - 쓰던 폴더에서 사라졌으면 손으로 만들지 않는다. `STOP`도 함께 사라졌을 수 있다. 에이전트가 도는 컴퓨터에서 `python -m roboframework.agents stop`이나 `resume` 가운데 뜻하는 것을 하면 생긴다.
  - 없으면 봇 컨테이너가 뜨지 않는다(`create_host_path: false`). Docker가 없는 폴더를 만들면 사라진 `STOP` 대신 빈 `control/`이 생겨 멈춤이 풀리고, root의 것이라 봇도 호스트의 에이전트도 쓰지 못하기 때문이다. 봇은 매매의 긴급 정지도 받으므로, 뜨지 않으면 이 덧붙임 구성을 빼고 먼저 띄운다.
  - 봇이 도는 동안 `control/`을 옮기거나 지우고 새로 만들지 않는다. 컨테이너는 붙일 때의 폴더를 계속 보므로, 옮긴 옛 폴더에 `STOP`을 쓰고 멈췄다고 답할 수 있다. 바꿨으면 봇 컨테이너를 다시 만든다.
- **멈추지 못했으면 멈췄다고 답하지 않는다.** `control/`에 쓸 수 없으면 `/agents stop`의 자식이 오류로 끝나고 봇은 `처리하지 못했습니다`로 답한다. 그때는 에이전트가 도는 컴퓨터에서 `python -m roboframework.agents stop`을 한다. 폴더 맨 위(옛 자리)의 `STOP`은 봇이 지울 수 없으므로 `/agents resume`이 거절되고, 그것도 그 컴퓨터에서 한다.
- 켠 뒤에도 등록한 대화(`TELEGRAM_CHAT_ID`)가 1:1 대화가 아니면 버튼과 명령을 받지 않는다(14.7.4).

**봇이 에이전트가 쓴 파일을 읽게 되는 위험과 넘기는 길.** 봇 프로세스는 텔레그램 토큰을 쥐고 긴급 정지 파일을 쓴다. 에이전트 폴더에는 LLM의 답에서 온 글(카드, 툴)이 있다. 그래서 길을 이렇게 좁힌다.

| 길 | 정한 것 | 이유 |
| --- | --- | --- |
| 에이전트 파일을 읽는 곳 | 봇 프로세스는 에이전트 폴더의 파일을 하나도 읽지 않고 에이전트 패키지도 싣지 않는다. 자식 프로세스 `python -m roboframework.services.telegram_agents`([main](../../../src/roboframework/services/telegram_agents.py#main))만 읽고 쓴다 | 깨지거나 아주 큰 파일, 잠금에 걸린 엔진 함수가 봇의 고리를 멈추거나 죽이지 못한다 |
| 자식의 환경 | [ChildRunner](../../../src/roboframework/services/telegram_agents.py#ChildRunner)가 [CHILD_ENV](../../../src/roboframework/services/telegram_agents.py#CHILD_ENV)의 변수만 넘긴다. 텔레그램 토큰과 대화방, 증권사 키, 키 저장소의 자리는 없다 | 에이전트의 파일을 다루는 프로세스가 텔레그램과 주문에 닿는 값을 받지 않는다 |
| 자식의 시간 | 버튼·명령은 `ACTION_TIMEOUT` 20초, 주간 요약은 `WEEKLY_TIMEOUT` 120초. 자식은 새 세션으로 띄우고, 넘으면 그 무리 전체를 `SIGKILL`로 끝낸다(자식이 띄운 것까지) | 엔진의 잠금은 프로세스가 끝나면 풀린다 |
| 자식에서 봇으로 | 표준 출력의 마지막 줄(JSON 한 줄. 출력의 끝쪽 64 KiB만 읽음)과 창구의 보낼 함 파일뿐이다. 자식의 표준 오류는 버린다. 오류는 예외의 이름만 온다 | 파일의 내용이 로그에 섞이지 않는다 |
| 봇이 보내는 글 | 주간 요약은 엔진의 믿는 코드가 숫자와 정해 둔 말, 다듬은 제목으로 만든 것이다. 봇은 보내기 전에 모양을 다시 본다(14.7.3). 버튼의 `data`는 `ag:stop:<주>`, `ag:resume:<주>`, `ag:reject:<주>:<카드 ID>`만 받는다 | 창구의 파일로 승인 버튼(`a:<요청>`)을 단 글을 만들 수 없다 |
| 봇이 받는 것 | 버튼의 `data`와 명령의 인자는 정한 글자와 길이일 때만 자식의 인자로 넘긴다(셸을 거치지 않는다). 틀리면 `ag:unknown`이나 인자 없는 명령으로 바꿔 넘겨 엔진이 모르는 버튼, 쓰는 법으로 답한다 | 봇이 엔진의 글을 흉내 내지 않는다 |
| 폴더 | 에이전트 폴더는 봇 컨테이너에만, **읽기 전용**으로 붙인다. 그 안의 `control/`만 `/agents/control`에 쓰기로 겹쳐 붙인다. 자식이 엔진의 `agents_root`로 그 폴더가 데이터 폴더, 계좌 폴더와 겹치지 않는지 본다 | 엔진이 봇의 자식에서 쓰는 것(`STOP`, 결정과 그 이력, 카드의 잠금, 주간 요약을 보낸 기록)이 모두 `control/`에 있다([EngineAgents.md 13.2](EngineAgents.md#132-폴더와-환경)). 카드, 툴, 제안, 설정, 실행 기록은 봇이 고칠 수 없다 |

- 남는 위험: 봇 컨테이너가 뚫리면 `control/`을 쓸 수 있다. 사람의 멈춤을 풀고, 카드를 승인하거나 거절한 것처럼 적고, 주간 요약을 보낸 것으로 적을 수 있다. 카드의 내용, 툴, 설정(`agents.toml`)은 고칠 수 없고 읽을 수만 있다. 자식은 봇과 같은 사용자라 운영체제가 둘을 가르지는 않는다. **그래서 자식은 부모(봇)의 환경을 읽을 수 있다**(`/proc/<봇의 번호>/environ`에 텔레그램 토큰과 키 저장소의 자리가 있음). 넘기는 변수를 줄인 것은 실수로 새는 길을 막을 뿐, 자식에서 도는 코드가 나쁜 마음을 먹으면 막지 못한다. 자식은 저장소의 엔진 코드만 돌리고 에이전트가 쓴 코드(툴)는 실행하지 않는다는 것에 기댄다. 막으려면 자식을 다른 사용자 번호나 다른 컨테이너로 돌려야 한다.
- 쓴 돈은 엔진이 회차의 실행 기록(`runs/<실행기>/<번호>/calls.jsonl`)에서 더해 요약에 넣는다([EngineAgents.md 15.7](EngineAgents.md#157-주-1회-텔레그램-요약)). 자식은 `weekly_round`에 `spent`를 주지 않고, 봇 컨테이너에는 LLM의 비용 기록(LLM 폴더)을 붙이지 않는다.
- 에이전트 설정(`agents.toml`)의 `notify`가 `none`이면 자식이 요약을 만들지 않는다. 버튼과 명령은 받는다. 자식은 설정을 직접 읽지 않고 엔진의 [weekly_wanted](../../../src/roboframework/agents/weekly.py#weekly_wanted)에 묻는다. 설정이 없거나, 틀리거나, 읽을 권한이 없으면 요약을 보낸다. 설정 하나가 틀렸다고 멈춤 버튼이 든 글이 오지 않으면 사람이 멈출 길을 잃기 때문이다([EngineAgents.md 15.7](EngineAgents.md#157-주-1회-텔레그램-요약)). `none`을 `weekly`로 바꾸면 다음 주부터 간다. 창구가 그 주를 이미 마친 것으로 기억하기 때문이다. 그 주에 받으려면 봇을 다시 켠다.
- **확인을 돌린 횟수**(R78). 확인을 돌린 횟수가 문턱(10번)에 이르면 주간 요약에 한 줄로 알리도록, 자식이 [CONFIRMATIONS_ENV](../../../src/roboframework/services/telegram_agents.py#CONFIRMATIONS_ENV)(`ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR`)의 폴더를 엔진의 `weekly_round`에 `confirmation_dir`로 넘긴다. 엔진은 그 폴더의 `leaks_summary.json`(수만 있음, [Experiments.md 9.19](Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간))만 읽는다([EngineAgents.md 15.7](EngineAgents.md#157-주-1회-텔레그램-요약)). 값이나 폴더가 없으면 그 줄이 없고, 읽지 못하거나 깨졌으면 요약의 `읽지 못한 기록`에 적힌다. 어느 때나 요약은 멈춤 버튼과 함께 간다. 값이 있는데 이미 있는 절대 경로의 폴더가 아니면 엔진이 아무 말도 하지 않을 수 있으므로 봇의 로그에 경고를 남긴다(경로는 적지 않는다).
  - 컨테이너에서는 [deploy/compose.trading.confirmations.yaml](../../../deploy/compose.trading.confirmations.yaml)을 위의 명령에서 `compose.trading.agents.yaml` 뒤에 `-f`로 더할 때만 붙는다. 창구를 켜는 구성에 넣지 않은 것은 그 폴더가 없는 컴퓨터에서도 봇(긴급 정지를 받는 곳)이 뜨게 하기 위해서다. 그런 컴퓨터에서는 이 파일을 주지 않는다. 폴더를 옮기거나 지울 때는 먼저 이 파일을 빼고 봇을 다시 띄운다. 붙일 폴더가 없으면 봇이 뜨지 못한다.
  - `.env`의 `ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR`은 모델 회차(18.4)와 같은 값이다. 주인은 봇 컨테이너의 사용자와 같아야 한다.
  - 봇 컨테이너에만 읽기 전용으로 붙인다. 파일 하나가 아니라 폴더를 붙이는 것은 요약 파일을 바꿔치기로 새로 쓰므로 파일만 붙이면 옛것이 계속 보이기 때문이다. 그래서 후보의 기록도 컨테이너 안에 보이지만 봇도 자식도 열지 않는다.

#### 14.7.2 받기

받기(14.7.4)가 허락한 1:1 대화의 사용자가 누른 `ag:` 버튼을 [AgentButton](../../../src/roboframework/services/telegram_agents.py#AgentButton)으로, `/agents`와 `/card`를 [AgentCommand](../../../src/roboframework/services/telegram_agents.py#AgentCommand)로 준다.

- 고리는 사건마다 맨 먼저 [AgentsDesk.take](../../../src/roboframework/services/telegram_agents.py#AgentsDesk.take)에 묻는다. 창구의 것이면 메모리의 줄(`QUEUE_LIMIT` 20개)에 넣고 곧 돌아온다. 기다리지 않고 예외를 내지 않는다. 그래서 같은 묶음의 `/halt`, 승인 버튼, `/auto`는 자식이 멈춰 있어도 앞과 같은 차례와 빠르기로 다뤄진다.
- 줄이 차면 받지 않고 `[에이전트] 밀린 일이 많아 받지 못했습니다. 잠시 뒤 다시 해 주세요.`를 답한다. 같은 `update_id`는 한 번만 넣는다(최근 1,000개).
- 받기는 창구의 버튼과 명령을 다른 사건과 함께 `update_id`의 차례로 준다(14.7.4). 그래서 다시 돌림 버튼을 누른 뒤 보낸 `/agents stop`은 뒤에 넘어가고, 멈춘 것이 다시 돌지 않는다.
- **늦은 다시 돌림은 듣지 않는다.** 보낸 지 10분([RESUME_WITHIN](../../../src/roboframework/services/telegram_agents.py#RESUME_WITHIN))이 넘은 `/agents resume`은 넘기지 않고 다시 보내 달라고 답한다. 봇이 꺼져 있던 동안의 다시 돌림이 뒤늦게 실행되지 않게 한다. 텔레그램은 버튼을 누른 때를 주지 않으므로, 봇이 켜진 뒤 첫 묶음의 다시 돌림 버튼과 10분 넘게 받지 못하다 받은 묶음의 것은 누른 때를 모르는 것으로 보고 듣지 않는다(100개를 꽉 채운 묶음 뒤에는 밀린 것이 더 있을 수 있어 다음 묶음도 그렇다). **멈춤과 카드 거절은 늦어도 듣는다.**
  - **컴퓨터의 시계가 10분 넘게 앞서면 `/agents resume`은 늘 늦은 것이 된다.** 보낸 때는 텔레그램 서버의 시각이고 지금은 이 컴퓨터의 시각이라, 방금 보낸 것도 10분이 넘은 것으로 보인다. 답대로 다시 보내도 같다. 다시 돌리지 않는 쪽으로 틀리므로 안전하지만, 시계를 맞춰야(`timedatectl`로 `System clock synchronized: yes`인지 봄) 풀린다. 멈춤은 그대로 듣는다. 다시 돌림 버튼은 이 컴퓨터의 시계로 잰 두 받기 사이의 시간만 보므로 시계가 줄곧 앞서 있는 것에는 걸리지 않고, 도는 중에 10분 넘게 앞으로 뛰면 그 바로 뒤 묶음의 것만 듣지 않는다. 거꾸로 시계가 뒤처지면 그만큼 더 늦은 명령까지 듣는다.
- 받지 않았다는 답(찬 줄, 늦은 다시 돌림)은 받는 동안 디스크에 쓰지 않고 메모리에 두었다가 보낼 차례에 종류마다 하나만 창구의 보낼 함에 둔다. 한 묶음에 많이 와도 같은 묶음의 `/halt`가 늦지 않게 한다.
- 따로 도는 스레드([AgentsDesk.work_once](../../../src/roboframework/services/telegram_agents.py#AgentsDesk.work_once))가 하나씩 자식을 불러 `button --data <data>`는 `answer_button`에, `command --name <이름> -- <인자…>`는 `answer_command`에 넘기고, 그 답의 글을 창구의 보낼 함에 둔다(14.7.3).
- 자식이 시간 안에 끝나지 않거나 실패하면 `[에이전트] 처리하지 못했습니다(<까닭>). …`를 답한다. 시간을 넘긴 것은 되었는지 모르므로 앱에서 확인하라고 적는다.
- 줄은 메모리에만 있다. 봇이 꺼지면 처리하지 못한 버튼과 명령은 사라지고, 다시 켠 뒤에 묵은 멈춤이나 다시 돎이 실행되지 않는다.
- 버튼의 짧은 알림 `받았습니다. 답은 곧 글로 옵니다.`는 **고리가 그 묶음의 긴급 정지와 승인을 모두 다루고 답까지 보낸 뒤에** `agents_round`(14.7.3)에서 띄운다([show_notice](../../../src/roboframework/services/telegram_agents_bot.py#AgentsReceiver.show_notice)). 한 바퀴에 많아야 하나(마지막 버튼의 것)이고, 받은 지 10초([NOTICE_KEEP](../../../src/roboframework/services/telegram_agents_bot.py#NOTICE_KEEP))가 넘었거나 창구가 보낼 수 없는 때(매매의 보낼 함이 차 있는 때 등)면 버린다. 버린 버튼도 처리되고 답은 글로 간다. 그래서 `ag:` 버튼 10번과 `/halt`가 한 묶음에 와도 `/halt`의 때와 그 묶음의 호출이 끈 봇과 같다. 호출의 한도는 연결이 정한 2.9초이고 `429`는 로그만 남긴다. 부른 바퀴에는 실패했어도 글을 보내지 않는다.
- 지난 글의 버튼인지(버튼의 주가 마지막으로 넘긴 주인지), 같은 버튼을 두 번 눌렀는지는 엔진이 가린다.

#### 14.7.3 보내기

창구의 글은 매매의 보낼 함(14.3의 `outbox/`)에 넣지 않고 `agents/outbox/`에 따로 둔다([post](../../../src/roboframework/services/telegram_agents.py#post)). 승인 요청과 알림 앞에 서지 않게 하고, 끈 봇이 모르는 종류의 파일을 보지 않게 하기 위해서다.

| 파일 | 쓰는 쪽 | 내용 |
| --- | --- | --- |
| `agents/outbox/<나노초 시각>-<프로세스 번호>-<차례>.json` | 자식(주간 요약), 봇의 창구 스레드(답) | `{"kind": "weekly", "id", "text", "buttons": [[{"text", "data"}], …]}` 또는 `{"kind": "reply", "text"}`. 실패 알림은 `{"kind": "failures", "id", "until", "text", "buttons": []}`(14.7.6) |
| `agents/sent/<id>.json` | 봇 | 주간 요약을 보낸 표시 `{"id", "step": "sending"\|"sent", "at"}` |
| `agents/sent/weekly-failed-<월요일의 날짜>.json` | 봇 | 그 주의 요약을 만들지 못했다고 알린 표시 `{"week_of", "reason"}` |
| `agents/failed/` | 봇 | 보내지 않기로 한 것(틀린 모양, 오래됨, 닿았는지 모르는 실패, 보내다 죽은 것, `400`) |

**주간 요약을 만드는 때.** 창구 스레드가 30초마다 본다. 월요일 06:00(KST, `WEEKLY_FROM_HOUR`)부터, 그 주에 아직 마치지 않았으면 자식 `weekly`를 부른다. 자식은 `weekly_round`를 부르고, 엔진이 넘기는 한 통을 창구의 보낼 함에 둔다. 엔진의 보낸 기록이 그 주를 이미 넘겼다고 하면(`already_sent`) 두지 않는다. 실패하면 30분(`WEEKLY_RETRY`) 뒤에, 보낸 기록이 깨졌으면 6시간 뒤에 다시 한다. 만들지 못한 주에는 첫 실패 때 **한 번만** `[에이전트] 주간 요약을 만들지 못했습니다(까닭: <종류>). …`를 답과 같은 길로 보낸다. 멈춤 버튼이 없는 글이므로 `/agents stop`으로 멈추라고 적는다. 까닭은 종류만 적는다(`시간 안에 끝나지 않음`, `시작하지 못했거나 도중에 끊김`, `오류 <예외의 이름>`, `종료 코드 <수>`, `답을 읽을 수 없음`). 표시를 먼저 쓰므로 다시 켜도 그 주에 두 번 알리지 않고, 표시를 쓰지 못하면 알리지 않는다. 보낸 기록이 깨진 것은 엔진이 경고 한 통을 넘기므로 따로 알리지 않는다. 승인 요청이 오가는 아침 07:00~09:10(KST, [in_quiet_hours](../../../src/roboframework/services/telegram_agents.py#in_quiet_hours))에는 만들지도 보내지도 않는다.

**보내는 때.** 고리는 한 바퀴(받기까지)를 기다림 없이 마친 뒤에 [BotLoop.agents_round](../../../src/roboframework/services/telegram_service.py#BotLoop.agents_round)를 한 번 부른다. 받기가 되고, 보내기가 멈춰 있지 않고(14.2), 매매의 보낼 함이 비었고, 뒤로 돌린 파일이나 남은 `resolve`(14.6.2)가 없을 때만 호출을 **하나** 한다. 버튼의 짧은 알림(14.7.2)이 있으면 그것을, 없으면 [AgentsDesk.send_one](../../../src/roboframework/services/telegram_agents.py#AgentsDesk.send_one)이 글 **하나**를 기다리지 않는 보내기(`quick=True`, 한도 `SEND_TIMEOUT` 5초)로 보낸다. 그래서 창구가 한 고리에 더하는 시간은 길어야 약 6초(보내기 한도 5초와 연결의 호출 간격 1초)이고, 승인 요청이나 알림이 기다리는 동안에는 0이다. 창구의 실패는 매매의 보내기를 멈추지 않는다. 다만 텔레그램이 받지 않은 `429`는 텔레그램이 알린 사실이므로 14.2대로 모든 보내기의 멈춤으로 적는다. 창구가 예외를 내도 오류 로그만 남기고 고리는 이어 돈다.

**같은 id는 한 번만 보낸다.** 주간 요약의 id는 `agents-weekly-<주>`(보낸 기록이 깨졌다는 경고는 `agents-weekly-<주>-record-broken`)다.

1. `agents/sent/<id>.json`이 있으면 보내지 않는다. 표시가 `sent`면(엔진이 넘기다 죽어 같은 id를 다시 넘긴 경우) 파일을 조용히 지운다. `sending`이거나 읽을 수 없으면(봇이 표시를 쓰고 보내다 죽음. 갔는지 모름) `agents/failed/`로 옮기고 오류 로그를 남긴다.
2. 없으면 표시(`sending`)를 쓰고 fsync한 뒤에 보낸다. 표시를 쓰지 못하면 보내지 않는다.
3. 보냈으면 표시를 `sent`로 바꾸고 파일을 지운다.
4. 텔레그램이 받지 않은 것이 분명하면(`TelegramNotSent`) 표시를 지우고 30초부터 두 배씩 길어야 10분 뒤에 다시 보낸다. `400`은 다시 보내도 같으므로 `agents/failed/`로 옮긴다.
5. 닿았는지 모르는 실패(`TelegramMaybeSent`: 시간 초과, 5xx, 끊김)는 다시 보내지 않고 `agents/failed/`로 옮긴다. 표시는 남는다.

그래서 봇이 어느 때 죽고 다시 켜져도 같은 id가 두 번 가지 않는다. 그 값으로, 표시를 쓴 직후에 죽었거나 닿았는지 모르게 실패한 주의 요약은 가지 않을 수 있다(승인 요청과 반대의 선택이다. 14.2의 승인 요청은 두 번 가더라도 놓치지 않는다). 가지 않은 요약은 `agents/failed/`와 오류 로그에 남고, 같은 내용은 앱의 에이전트 화면에서 본다.

- **꾸밈 없는 글.** 버튼이 달린 주간 요약은 연결의 `send_buttons`에 `plain=True`, `link_preview=False`를 주어 `parse_mode`와 링크 미리 보기 없이 보낸다. 버튼이 없는 글(보낸 기록이 깨졌다는 경고)은 연결이 `send_buttons`로 받지 않으므로 `send_text`로 보낸다. 글의 `*`, `_`, `[ ]( )`는 꾸밈이 되지 않고 글자 그대로 보인다. 답은 다른 답과 같이 `send_text`(글을 그대로 보이게 보냄)로 보낸다.
- 보내기 전에 모양을 본다: 정한 id, 빈 글이 아닌 글, 버튼 줄 8개까지, 버튼 글 40자까지, `data`는 14.7.1의 세 모양. 틀리면 보내지 않고 `agents/failed/`로 옮긴다. 3,500자(UTF-16)를 넘는 글은 잘라 `…`를 붙여 한 통으로 보낸다.
- 답은 둔 뒤 한 시간(`REPLY_KEEP`), 주간 요약은 사흘(`WEEKLY_KEEP`)이 지나도록 보내지 못했으면 `agents/failed/`로 옮긴다.

#### 14.7.4 연결의 공개 자리와 받기

텔레그램 연결은 승인과 상관없는 버튼과 명령을 받는 공개 자리를 준다([Connectors 8.3](Connectors.md#83-받기)의 "더 받는 버튼과 명령"). 창구를 켠 봇은 연결을 만들 때 `button_prefixes=("ag",)`([BUTTON_PREFIXES](../../../src/roboframework/services/telegram_agents_bot.py#BUTTON_PREFIXES)), `extra_commands=("agents", "card")`([EXTRA_COMMANDS](../../../src/roboframework/services/telegram_agents_bot.py#EXTRA_COMMANDS))를 준다. 끈 봇은 둘을 주지 않으므로 요청, 사건, 상태 파일이 이 기능 전과 같다. 연결을 이어받지 않고 그 안쪽(밑줄로 시작하는 이름)을 쓰지 않는다.

연결은 모양만 바꿔 넘긴다. 나머지는 켠 봇의 고리가 연결의 `poll` 대신 부르는 [AgentsReceiver](../../../src/roboframework/services/telegram_agents_bot.py#AgentsReceiver)가 한다.

| 하는 일 | 어떻게 |
| --- | --- |
| 차례 | 연결은 더 받은 것을 묶음의 맨 뒤에 준다. [poll](../../../src/roboframework/services/telegram_agents_bot.py#AgentsReceiver.poll)이 다른 사건과 섞어 `update_id`의 차례로 되돌린다 |
| 누가 보냈나 | 대화가 1:1(`chat_type`이 `private`)이고 보낸 사람이 등록한 대화의 사용자이며 봇이 아닐 때만 듣는다. 다른 대화의 것은 연결이 버린다 |
| 듣지 않는 버튼 | 사건 없이 알림의 글만 `이 대화에서는 받지 않습니다.`가 된다. `data`가 64바이트를 넘는 것도 같다 |
| 듣지 않는 명령 | 끈 봇과 같이 모르는 명령(`UNKNOWN`)으로 바꿔 도움말을 답한다 |
| 늦은 버튼 | 밀린 것 없이 다 받은(`caught_up`) 마지막 받기를 **시작한** 때를 적어 둔다. 다음 묶음의 버튼은 받은 때(`pressed_at`)가 그 묶음 **앞에** 적어 둔 때에서 `RESUME_WITHIN`을 넘었거나 적어 둔 때가 없으면 늦은 것이다. 받기가 실패하면 적지 않는다 |
| 알림 | 마지막 버튼의 것 하나를 적어 두고 [show_notice](../../../src/roboframework/services/telegram_agents_bot.py#AgentsReceiver.show_notice)가 연결의 `answer_press`로 띄운다. 받은 때에서 10초가 넘었거나 다음 받기를 시작하면 버린다 |

연결의 안쪽을 이어받던 앞의 방식에서 옮기며 달라진 것은 다음뿐이다.

| 달라진 것 | 앞 | 지금 | 드러나는 것 |
| --- | --- | --- | --- |
| 다 받은 때 | `getUpdates`가 돌아온 때 | 그 받기를 시작한 때. 연결이 돌아온 때를 주지 않고, `poll`이 돌아온 때는 승인의 답을 보내느라 늦어 묵은 버튼이 통할 수 있다 | 두 받기 사이가 10분에 가까울 때 받기에 걸린 만큼(보통 10초까지) 더 일찍 늦은 것으로 본다. 앞에서 듣지 않던 것을 듣는 일은 없다 |
| 알림의 한도 | 3초 | 2.9초 | 없음 |
| 알림의 10초 | 켜진 뒤의 시간(monotonic) | 봇의 시계 | 10초 사이에 시계가 뛰면 알림이 버려지거나 늦게 뜬다. 버튼의 처리는 같다 |
| 버튼 없는 경고 | 꾸밈 없이, 링크 미리 보기 끔 | `send_text`(보이는 글은 같음) | 글에 링크가 있으면 미리 보기가 붙는다. 지금 경고에는 링크가 없다 |
| 보내기의 답에 글 번호가 없을 때 | 보낸 것으로 봄 | 닿았는지 모르는 실패 | 다시 보내지 않는 것은 같고 `agents/failed/`에 남는다 |

#### 14.7.5 시험

[test_telegram_agents](../../../tests/unit/roboframework/services/test_telegram_agents.py)가 가짜 연결, 가짜 자식, 진짜 연결(가짜 HTTP), 진짜 자식 프로세스와 진짜 엔진 함수(임시 에이전트 폴더)로 돌린다. 실제 텔레그램과 LLM은 부르지 않는다.

- 끈 때: 켜는 값이 없거나 `off`면 창구가 없고 로그도 없음, `on`이어도 폴더가 없거나 링크거나 값이 틀리면 꺼짐, 끈 고리는 창구의 사건에 아무것도 하지 않고 도움말이 같고 `agents/`를 만들지 않음, 원래 연결은 `ag:` 버튼에 사건도 알림도 내지 않음.
- 받기: 버튼과 명령이 자식의 인자가 되고 답이 한 번 감, 다시 온 업데이트, 틀린 모양은 엔진에 맡김, 찬 줄, 자식의 시간 초과·실패·틀린 답·시작 실패, 자식이 멈춰 있어도 같은 묶음의 `/halt`와 승인 버튼이 바로 다뤄짐, 버튼과 명령의 차례가 지켜짐, 늦은 다시 돌림(명령과 때를 모르는 버튼)은 듣지 않고 멈춤은 들음.
- 빠르기: **호출 간격 1초인 진짜 연결**(가짜 시계)로 `ag:stop` 10번, 승인 버튼, `/halt`를 한 묶음에 받아 정지와 승인의 때, 답, 호출이 끈 봇과 같고 알림은 그 뒤 하나뿐임(알림의 답이 2.9초 늦어도), 늦은 알림은 버림. 글 받기(14.6)와 창구를 함께 켠 고리.
- 보내기: 주간 요약을 만드는 때(월요일 06:00부터, 아침은 건너뜀, 주에 한 번, 실패 뒤 다시, 실패의 알림은 다시 켜도 주에 한 번), 같은 id는 겹친 파일·다시 켠 봇·표시 뒤에 죽은 것 모두 한 번(보내다 죽은 것은 `agents/failed/`와 오류 로그), `429`는 표시를 지우고 다시, 닿았는지 모르는 실패와 `400`은 다시 보내지 않음, 틀린 모양(승인 버튼의 `data` 포함)은 보내지 않음, 아침에는 요약을 미루고 답은 보냄, 오래된 것, 긴 글, 매매의 보낼 함이 비고 받기와 보내기가 멀쩡할 때만 하나씩, 창구의 예외와 `429`.
- 연결: 등록한 1:1 대화의 사용자 것만 사건이 됨(다른 대화, 1:1이 아닌 대화, 다른 사람, 긴 `data`), 승인 버튼의 사건·상태 파일·호출이 원래 연결과 같음(미루는 받기 포함), 버튼 글이 `parse_mode` 없이 감.
- 자식: 넘기는 환경에 토큰과 키와 키 저장소의 자리가 없음, 한도를 넘기면 자식이 띄운 것까지 끝남, 긴 출력은 끝쪽을 읽음, 진짜 엔진으로 `STOP`을 만들고 지움, 폴더를 읽기만 할 수 있고 `control/`만 쓸 수 있어도 멈춤과 주간 요약이 됨, `control/`에 쓸 수 없으면 멈췄다고 답하지 않음, 주간 요약 한 통을 한 번만 둠(`already_sent`), 그 글의 버튼이 엔진에 닿음, 계좌 폴더와 겹치는 에이전트 폴더는 거부하고 오류는 이름만, `notify = "none"`이면 만들지 않고, `agents.toml`이 없거나 틀리거나(값, TOML, UTF-8) 권한이 없으면 멈춤 버튼이 든 요약을 둠. 확인 장부의 폴더는 문턱에 이르면 그 줄이 있고, 값이나 폴더가 없음·상대 경로·폴더가 아님·읽을 권한 없음·요약 파일이 없거나 깨졌거나 링크임에도 멈춤 버튼이 든 요약을 두며, 장부의 후보 이름·값·합격이 글과 자식의 답과 로그에 없음.
- 구성: 7.2의 [test_agents_overlay_mounts_the_agents_folder_on_the_bot_only](../../../tests/integration/test_compose.py#test_agents_overlay_mounts_the_agents_folder_on_the_bot_only).

#### 14.7.6 실패로 끝난 회차의 알림

에이전트의 회차가 스스로 적지 못하고 끝나면(시간 한도, 시작하지 못함, 갑자기 죽음) 주간 요약에 나오지 않을 수 있다. 창구를 켠 봇은 회차 쪽이 남긴 기록(18.8)을 읽어 하루에 많아야 한 통으로 묶어 알린다. 봇은 systemd에 닿지 않고 그 기록을 고치거나 지우지 않는다. 창구를 켜지 않은 봇은 기록을 보지 않으며 앞과 같다.

```
[에이전트] 실패로 끝난 회차가 있습니다.
- roboframework-agent-execute: 시간 한도 (2번), 종료 코드 2 (1번)
- roboframework-agent-trade: 신호 KILL (1번)
까닭은 에이전트를 돌리는 컴퓨터에서 journalctl --user -u 'roboframework-agent-*' 로 봅니다. 이 알림은 하루에 한 번만 보냅니다.
```

- **때.** 날마다 09:10(KST, `QUIET_UNTIL`) 뒤 처음 한 번, 창구 스레드가 자식 `failures --since <시각>`을 부른다. 새 실패도 읽지 못한 기록도 없으면 아무것도 보내지 않는다. 그래서 09:10 뒤에 난 실패는 다음 날 알린다. 에이전트의 실패는 매매를 멈추지 않으므로 바로 알리지 않는다.
- **어디까지 알렸는가.** 보낸 표시 `agents/sent/agents-failures-<날짜>.json`(`{"id", "at", "until", "step"}`)의 `until`이 알린 실패 가운데 가장 늦은 때다. 다음 알림은 그 뒤의 것만 센다. 표시가 없거나 오래되었어도 이레([FAILURES_BACK](../../../src/roboframework/services/telegram_agents.py#FAILURES_BACK))보다 오래된 실패는 알리지 않는다.
- **하루 한 통.** 보내기는 주간 요약의 차례(14.7.3)를 그대로 쓴다. 표시를 먼저 쓰므로 다시 켠 봇도 그날 두 번 보내지 않고, 닿았는지 모르는 실패는 다시 보내지 않는다. 텔레그램이 받지 않은 것이 분명하면 그날 안에 다시 보내고, 날이 바뀌면 그 파일을 버린다. 표시가 없으므로 다음 날의 한 통이 같은 실패를 다시 묶는다.
- **보내는 도중에 봇이 죽으면 그 알림은 사라진다.** 표시가 이미 있어 갔는지 알 수 없으므로 다시 보내지 않고, 다음 날의 알림도 그 실패를 다시 묶지 않는다. 파일은 `agents/failed/`로 가고 오류 로그가 남는다. 실패는 기록과 저널에 남아 있다.
- **글에 드는 것.** 단위의 이름, 갈래, 수뿐이다. 자식이 준 답이 정한 모양이 아니면([failure_lines](../../../src/roboframework/services/agent_failures.py#failure_lines)) 하나도 보내지 않고 로그에 남긴다. 자식이 실패하면 30분 뒤에 다시 읽는다. 기록을 읽지 못한 이름은 건너뛰고 글 끝에 `기록을 읽지 못한 회차: <이름>` 한 줄을 넣는다. 새 실패가 없어도 이 줄만으로 하루 한 통을 보낸다. 실패를 놓치고 있을 수 있기 때문이다. 그 이름의 `unit_failures.json`(18.8)을 지우거나 다음 실패가 기록을 새로 시작하면 그친다.
- **주간 요약과 겹친다.** 회차가 까닭을 스스로 남긴 실패(`skipped.jsonl` 등)는 주간 요약에도 나온다. 두 번 알리는 셈이지만 하나는 그날의 일, 하나는 그 주의 모음이라 그대로 둔다.
- `agents.toml`의 `notify`가 `none`이면 이 알림도 없다(주간 요약과 같은 `weekly_wanted`).
- 긴급 정지와 승인은 이 알림과 다른 스레드라 기록이 없거나 깨지거나 자식이 멈춰도 그대로다.

시험은 [test_agent_failures](../../../tests/unit/roboframework/services/test_agent_failures.py)다(18.8의 기록과 함께).

### 14.8 다시 학습의 알림과 버튼(켤 때만)

한 달마다의 다시 학습([다시 학습 설계](EngineRetrain.md))이 적은 알릴 일을 사람에게 보내고, 버튼(`이번에는 바꾸지 않기`, `이전 모델로 되돌리기`)을 믿는 코드가 읽을 요청 파일로 바꾼다(그 설계 [5.4](EngineRetrain.md#54-켜기-알림-버튼), [8.3](EngineRetrain.md#83-한-달을-넘길-때-버튼-두-번째-등록), 9절의 단계 7). 코드는 [telegram_retrain](../../../src/roboframework/services/telegram_retrain.py)의 [RetrainDesk](../../../src/roboframework/services/telegram_retrain.py#RetrainDesk)와 글을 만드는 [retrain_notices](../../../src/roboframework/services/retrain_notices.py)다.

- **봇은 모델을 바꾸지 않는다.** 다시 학습 폴더에 쓰는 것은 `requests/`의 요청뿐이다. 무엇으로 바꿀지는 살핌(18:10, 20:55)의 코드가 자기 상태로 정한다.
- **수익률은 사람에게만 간다.** 글은 텔레그램 폴더의 보낼 함을 거쳐 사람에게만 가고, 에이전트의 폴더와 그 자식, 글을 해석하는 LLM에는 넘기지 않는다.
- 여기의 두 버튼은 모의의 것이다. 실전에 넣기와 실전의 되돌리기는 `[실전매매]`로 시작하는 다른 글의 버튼이고 14.12가 다룬다.

#### 14.8.1 켜기와 붙이는 폴더

처음은 꺼져 있다. [RETRAIN_BOT_ENV](../../../src/roboframework/services/telegram_retrain.py#RETRAIN_BOT_ENV)(`ROBOFRAMEWORK_TELEGRAM_RETRAIN`)가 `on`일 때만 켠다([RetrainBotSettings](../../../src/roboframework/services/telegram_retrain.py#RetrainBotSettings)). 비었으면 이 모듈을 가져오지 않고 연결에 주는 인자, 받기, 보내기가 앞과 같다. 켰는데 값의 모양이 틀리거나 폴더를 쓸 수 없어도 봇은 뜨고, 이 창구만 쉬며 까닭을 한 번 알린다(14.8.6).

컨테이너에서는 덧붙임 구성 [deploy/compose.trading.retrain.yaml](../../../deploy/compose.trading.retrain.yaml)을 줄 때만 켜진다. 기본 구성은 세 변수를 봇에 넘기지 않으므로 `.env`에 있어도 꺼져 있다.

- 봇에만 다시 학습 폴더를 **폴더째 읽기 전용**(`/retrain`)으로, 그 위에 `requests/`만 쓰기로 겹쳐 붙인다. 파일 하나씩 붙이지 않는 까닭은 바꿔 넣은 새 파일이 보이지 않기 때문이다.
- `ROBOFRAMEWORK_RETRAIN_SWAP`은 판정의 글에서 "바꾼다"와 "켜 두었다면 바꿨을 것"을 가르는 데만 쓴다. 예약(18.9)과 같은 `.env`의 값이다. 바꾸면 예약을 다시 깔고 봇도 다시 띄운다.

**켜는 차례.** 18.9의 예약을 깐 뒤에 한다.

1. `<다시 학습 폴더>/requests`를 만든다: `install -d -m 700 <다시 학습 폴더> <다시 학습 폴더>/requests`. 주인은 봇 컨테이너의 사용자(`ROBOFRAMEWORK_COLLECTION_USER`)와 같아야 한다. `agents check retrain`의 "버튼의 요청 폴더"에 표시가 없는지 본다. 빠뜨려도 봇은 뜨지만 버튼을 듣지 못한다(14.8.6).
2. 지금 매매 구성을 띄운 덧붙임 구성을 모두 그대로 주고 `-f deploy/compose.trading.retrain.yaml`을 더해 다시 띄운다.
3. `logs telegram`에서 `retraining desk is on`을 보고, 그 뒤에 `the retraining desk has a trouble`이 없는지 본다.

끄려면 이 파일을 뺀 같은 목록으로 다시 띄운다. 봇이 도는 동안 다시 학습 폴더나 `requests/`를 옮기거나 새로 만들지 않는다. 컨테이너는 붙일 때의 폴더를 계속 본다.

#### 14.8.2 알릴 일을 글로

봇은 고리마다(길어야 10초쯤) 아래 파일의 새 줄([Notice](../../../src/roboframework/services/retrain_notices.py#Notice))을 앞에 읽은 자리에서 이어 읽어([NoticeReader](../../../src/roboframework/services/retrain_notices.py#NoticeReader)) 글([write_up](../../../src/roboframework/services/retrain_notices.py#write_up))로 만들어 보낼 함(14.3)에 둔다([RetrainDesk](../../../src/roboframework/services/telegram_retrain.py#RetrainDesk)의 `post_new`). 보내기, 다시 보내기, 늦은 글의 만든 때는 다른 알림과 같다(14.2). 버튼은 마지막 조각에 단다.

| 파일 | 쓰는 쪽 |
| --- | --- |
| `notices.jsonl`([NOTICES_FILE](../../../src/roboframework/services/retrain_notices.py#NOTICES_FILE)) | 다시 학습의 코드 |
| `untold.jsonl` | 다시 학습의 코드. `notices.jsonl`이 깨져 적을 수 없을 때의 답([9.5](EngineRetrain.md#95-바꾸기와-되돌리기의-코드)). 뒤에 같은 줄이 `notices.jsonl`로 옮겨져도 표시가 같아 한 번만 간다 |
| `unit_failures.jsonl` | 예약한 단위가 실패로 끝난 뒤의 `agents ended`(18.9) |

- **잃지 않고, 거듭은 드물게.** 보낼 함에 둔 뒤에 그 줄의 표시를 `<텔레그램 폴더>/retrain/told.json`에 적는다. 표시는 이름, 까닭, 적은 때로 만들므로 관문이 닫혔다 열렸다 해도 저마다 한 번씩 간다.
  - 두고 나서 적기 앞에 꺼지면 다시 켠 뒤 그 글 하나가 한 번 더 간다. 잃는 것보다 낫다.
  - 표시를 적지 못하는 동안(디스크가 가득 참)에는 더 옮기지 않는다. 다시 켤 때마다 여럿이 거듭 가지 않게 한다.
  - 보냈는지 모르는 실패는 14.2대로 다시 보낸다. 10번 뒤에는 한 시간마다로 늦추고, 둔 날이 끝나고 12시간도 지나면 `failed/`로 옮긴다.
- **처음 켤 때**(표시가 없거나 깨짐)에는 이레([FIRST_BACK](../../../src/roboframework/services/telegram_retrain.py#FIRST_BACK))보다 오래된 줄을 보내지 않는다. 그 시각을 표시에 `since`로 남긴다.
- **판정의 글**은 보고(`reports/<달>.json`, [read_judged](../../../src/roboframework/services/retrain_notices.py#read_judged))에서 만든다: 할 일, 바꾸는 때, 견줌마다 이겼는지와 두 순수익, 차이, 우연의 폭, 견준 날과 매매한 날, 매매하지 않은 날, 비중 차이의 평균, 씨앗의 갈림, 모의 계좌의 실제 수익과 두 끝의 날(참고), 1층의 번호와 다를 때의 순위 1위의 번호. 코드는 알릴 일을 보고보다 먼저 적으므로, 보고가 아직이면([is_early](../../../src/roboframework/services/retrain_notices.py#is_early)) [REPORT_WAIT](../../../src/roboframework/services/telegram_retrain.py#REPORT_WAIT)(2분)까지 기다리고, 그래도 없으면 수익 없이 보낸다.
  - 보고의 `notes.live`(판정한 때 실전 모델의 지문)가 있으면 이전 모델이 지금 실전의 모델이라고 적고, 그달의 제안이 열려 있으면 실전에 넣을지는 따로 보내는 `[실전매매]` 글에서 정한다고 적는다. 봇에 실전의 창구(14.9)가 없으면 버튼을 보낼 수 없다고 적는다. 칸이 없으면 글이 앞과 바이트까지 같다.
  - 계좌의 수익(`account_return`, `account_from`, `account_to`)과 순위 1위(`top_attempt`)는 보고의 `notes`에 있다([9.6](EngineRetrain.md#96-판정의-코드)). `null`이거나 모양이 틀리면 알 수 없다고 적는다. 칸이 없는 옛 보고면 줄을 넣지 않는다. `account_transferred`가 참이면 계좌 수익의 줄 끝에 `그 사이 입출금이 있어 어림이다.`를 붙인다. 거짓, `null`, 칸이 없음이면 붙이지 않는다.
- **까닭**은 이름을 사람의 말로 바꾼다([reason_text](../../../src/roboframework/services/retrain_notices.py#reason_text)). 모르는 이름이나 새로 생긴 알릴 일도 버리지 않고 이름 그대로 보낸다.
- **실전과 함께 도는 달의 알릴 일 넷**([다시 학습 설계 9.8](EngineRetrain.md#98-실전과-함께-도는-달의-코드)). 글마다 실전과 모의가 저마다 어떻게 되는지 적는다.
  - `live`: 실전의 모델을 알 수 없음. 그동안 판정과 모의의 저절로 바꾸기를 미룬다고 적고, 까닭 여섯(`unset`, `unfinished`, `cut`, `ledger`, `pointer`, `policy`)마다 할 일을 말한다. 같은 까닭이 새 때로 다시 적히면 다른 줄이므로 다시 보낸다. `ok`면 이어서 한다고 적는다.
  - `live_offer:<달>`: 제안이 끝남(`entered`, `expired`, `closed`). `live_offer_file`: 제안 파일을 읽을 수 없음. `settled_live:<정책>`: 돌려 보던 모델이 실전에 들어가 모의에서도 굳음.
- **읽지 못한 것이 뒤의 것을 막지 않는다.** 깨진 줄(64KB보다 긴 줄도)은 건너뛰고, 그런 파일이 있다고 한 번 알린다(14.8.6). 창구는 쉬지 않으므로 버튼을 듣지 못한다거나 봇을 다시 띄우라고 적지 않는다. 답이 깨져 옆에 치워졌다는 알림(`untold_broken`)에는 지금 쓰는 모델의 이름을 싣고, 모르면 모른다고 적는다. 파일이 새로 쓰였으면 처음부터 다시 읽고, 이미 보낸 줄은 표시로 거른다. 읽었지만 글로 만들지 못한 알릴 일은 이름과 까닭만이라도 보낸다. 보고를 기다리는 판정은 다음 것을 막지 않는다.
- 폴더를 읽지 못하거나 창구가 예외를 내도 고리는 돈다(`BotLoop`의 `retrain_round`, 14.8.6).

```
[다시 학습] 2027-02 모의 계좌의 판정: 새로 배운 모델을 더한다.
다음 살핌(보통 오늘 20:55)에 바꾸고 그다음 거래일부터 쓴다. 막으려면 그 전에 누른다.
- 새로 배운 후보: 새 모델이 이겼다. 견준 날 18일.
  새 모델 +1.9%, 이전 모델 +1.2%, 차이 +0.7%. 두 모델의 실력이 같아도 한 달에 ±1.3%쯤은 우연으로 난다(세 번에 두 번은 이 안).
- 모의 계좌의 실제 수익(참고) +0.9% (2027-01-29부터 2027-02-26까지, 입출금은 뺌)
- 매매하지 않은 날 2일
- 1층은 시도 33번 (지금 순위 1위는 시도 41번)
```

(지어낸 수다.)

#### 14.8.3 버튼과 요청 파일

| 버튼 | 붙는 글 | 값 |
| --- | --- | --- |
| 이번에는 바꾸지 않기 | 바꾸려는 판정(저절로 바꾸기가 켜졌고 아직 바꾸지 않았을 때) | `rt:n:<판정한 달>:<판정 뒤에 쓸 모델의 지문 앞 16자>` |
| 이전 모델로 되돌리기([rollback_row](../../../src/roboframework/services/retrain_notices.py#rollback_row)) | 판정, 바꿨다는 글(등록과 되돌리기도), 꺼져 있어 바꾸지 않은 글, 아침의 거부. 돌아갈 모델이 있을 때만 | `rt:b:<가리키는 파일의 month>:<돌아갈 모델의 지문 앞 16자>` |

- 앞말([PREFIX](../../../src/roboframework/services/retrain_notices.py#PREFIX))과 동작([BUTTON_ACTIONS](../../../src/roboframework/services/retrain_notices.py#BUTTON_ACTIONS))은 여기서 정하고, 연결에는 켰을 때만 `button_prefixes`로 준다(14.7.4의 자리). 받기는 [RetrainReceiver](../../../src/roboframework/services/telegram_retrain.py#RetrainReceiver)가 `rt:` 버튼만 [RetrainPress](../../../src/roboframework/services/telegram_retrain.py#RetrainPress)로 가른다. 버튼은 줄에 넣기만 하고, 파일을 보고 쓰는 일은 그 묶음의 긴급 정지와 승인을 모두 다루고 답까지 보낸 뒤에 한다. 에이전트 창구와 함께 켜도 섞이지 않는다.
- **누른 사람**이 등록한 1:1 대화의 사용자가 아니면 버리고 답하지 않는다.
- **지난 버튼**은 요청을 쓰지 않고 `지난 버튼이라 듣지 않습니다`를 띄운다([parse_button](../../../src/roboframework/services/retrain_notices.py#parse_button)이 가른 [Button](../../../src/roboframework/services/retrain_notices.py#Button)을 [is_stale](../../../src/roboframework/services/retrain_notices.py#is_stale)이 지금의 가리키는 파일([Pointed](../../../src/roboframework/services/retrain_notices.py#Pointed), [read_pointed](../../../src/roboframework/services/retrain_notices.py#read_pointed))과 보고에 견줌). 바뀐 뒤에 누른 막기는 되돌리기로 다뤄지므로 지난 것이 아니다. 상태나 보고를 읽지 못하면 봇이 버리지 않는다. 믿는 코드가 살핌에서 한 번 더 본다.
- **요청**은 `requests/tg-<받은 번호 12자리>.json`이고 내용은 [9.5](EngineRetrain.md#95-바꾸기와-되돌리기의-코드)의 `{"action", "month", "fingerprint"}`다. 같은 누름이 다시 와도 이름이 같아 두 번 하지 않는다. 아직 처리되지 않은 같은 요청이 있으면 새로 쓰지 않고 그 파일의 수정 시각만 지금으로 바꾼다. 믿는 코드가 그 시각을 되돌리라고 한 때로 보고, 그보다 앞선 기다리는 등록을 버리기 때문이다. 둘이면 둘째가 "지난 버튼"으로 답해 헷갈린다. 보는 것은 봇이 쓴 이름의 작은 보통 파일뿐이고(200개까지) 파이프와 링크는 열지 않는다.
- **요청의 때는 누른 때가 아니라 봇이 받은 때다.** 텔레그램은 버튼을 누른 때를 주지 않는다. 봇이 꺼졌거나 텔레그램이 끊긴 동안 누르면 나중에 받은 때가 적힌다. 그 사이에 새 정책을 등록했으면(되돌리기를 누름 → 등록함 → 봇이 받음) 믿는 코드는 등록을 되돌리기보다 앞선 것으로 보고 버린다. 버렸다는 알림(`registration_dropped`)이 오니 다시 등록한다. 봇이 꺼져 있었으면 등록하기 앞에 봇을 켜고 누른 것의 답을 먼저 본다.
- 요청을 쓴 뒤에 `받았습니다`를 띄운다. 받은 지 [NOTICE_KEEP](../../../src/roboframework/services/telegram_retrain.py#NOTICE_KEEP)(10초)가 지났으면 띄우지 않는다. 쓰지 못했으면 다시 눌러 달라고 띄운다. 아무 알림도 없었으면 다시 누른다. 한 일은 살핌 뒤에 `request:` 알릴 일로 온다.

#### 14.8.4 아침의 거부 알림

가리키는 파일의 정책이 거부된 아침([NO_POLICY](../../../src/roboframework/services/targets.py#NO_POLICY))에는 매매 서비스의 `목표를 만들지 못해 오늘은 주문하지 않는다` 알림에 되돌리기 버튼을 단다.

- 목표 서비스가 가리키는 파일로 만들 때의 `no_policy`에만 결과 파일에 `reason`을 적고, 매매 서비스는 그때만 보낼 함의 글에 `"offer": "rollback"`을 붙인다. 글은 그대로다.
- 봇이 보낼 때 지금의 가리키는 파일로 버튼과 그 뜻([refusal_line](../../../src/roboframework/services/retrain_notices.py#refusal_line))을 붙인다. 돌아갈 모델이 없거나 창구를 켜지 않았으면 글만 간다.
- 누르면 그날 18:10의 살핌에 바뀌고 다음 거래일부터 쓰인다. 그날은 주문하지 않는다([8.2](EngineRetrain.md#82-되돌리기와-아침의-거부)).

#### 14.8.5 시험

[test_telegram_retrain](../../../tests/unit/roboframework/services/test_telegram_retrain.py)이 다시 학습의 코드가 쓰는 함수로 알릴 일, 보고, 가리키는 파일을 만들고, 봇이 쓴 요청을 그 코드로 다시 읽는다. 텔레그램에는 닿지 않는다. 구성은 7.2의 해석 시험이, 매매와 목표 서비스의 표시는 저마다의 시험이 본다.

#### 14.8.6 폴더의 탈이 봇을 막지 않게

봇은 긴급 정지와 승인을 받는 유일한 곳이다. 그래서 다시 학습의 폴더나 설정에 탈이 있어도 봇은 뜨고 돌며, 쉬는 것은 이 창구뿐이다.

- **붙일 때**: 두 폴더는 `create_host_path: true`로 붙인다. 없으면 Docker가 root의 755 빈 폴더로 만들어 봇이 뜬다. 상위 폴더를 붙이지 않으므로 봇이 쓸 수 있는 곳은 여전히 `requests/`뿐이다.
  - 에이전트의 `control/`(14.7)과 다르게 고른 까닭: 빈 `control/`은 `STOP`이 풀린 것으로 읽히지만, 빈 `requests/`는 요청이 없다는 뜻이라 해가 없다.
- **켤 때**: 폴더가 있는지는 보지 않는다. 값의 모양이 틀리면(상대 경로, 모르는 `SWAP`) 창구만 끄고 봇은 띄운다.
- **도는 동안**: 고리마다 [find_trouble](../../../src/roboframework/services/telegram_retrain.py#find_trouble)이 폴더를 본다. 없음, 읽거나 쓸 수 없음, 붙인 뒤 호스트에서 지움(링크 수 0), 가득 참이면 탈이다. 링크인 폴더도 쓰지 않는다. 알릴 일을 읽지 못했거나, 읽지 못한 줄이 있거나, 마지막 요청을 쓰지 못한 것도 탈이다. 봇은 다시 학습 폴더에 빠진 폴더를 만들지 않는다.
- **부르는 자리는 하나다.** 봇의 고리는 창구를 `_ask_retrain` 한 곳으로만 부르고, 거기서 어떤 예외도 막는다. 버튼을 붙이지 못하면 글만 보낸다. 창구가 읽는 것은 256KB까지의 보통 파일뿐이다.
- **시간과 수의 한도.** 한 고리에서 버튼과 알릴 일에 저마다 0.5초([ROUND_BUDGET](../../../src/roboframework/services/telegram_retrain.py#ROUND_BUDGET))까지 쓰고, 알릴 일은 다섯([POSTS_PER_ROUND](../../../src/roboframework/services/telegram_retrain.py#POSTS_PER_ROUND))까지 옮긴다. 보낼 함에 스물([OUTBOX_ROOM](../../../src/roboframework/services/telegram_retrain.py#OUTBOX_ROOM))이 쌓였으면 기다린다. 새 알릴 일이 수천이거나 파일이 쓰레기로 16MB여도 긴급 정지와 매매의 알림이 밀리지 않는다. 남은 것은 다음 고리가 이어서 한다. 디스크가 멈춰 읽기 하나가 돌아오지 않는 것은 막지 못한다.
- **알림**: [TroubleTeller](../../../src/roboframework/services/telegram_retrain.py#TroubleTeller)가 까닭을 보낼 함에 한 번 둔다. 알린 때를 `<텔레그램 폴더>/retrain/trouble.json`에 적어 다시 켜도 거듭 알리지 않고, 풀렸다 다시 난 같은 탈은 하루([TROUBLE_AGAIN](../../../src/roboframework/services/telegram_retrain.py#TROUBLE_AGAIN))가 지나야 다시 알린다. 풀린 것은 로그에만 남긴다. 텔레그램 폴더까지 가득 차면 알릴 길이 없어 로그에만 남는다.

**고치는 차례.** 까닭을 받았으면 `agents check retrain`으로 자리를 본다.

| 까닭 | 할 일 |
| --- | --- |
| Docker가 만들어 주인이 root다 | `sudo chown "$(id -u):$(id -g)" <폴더> <폴더>/requests`와 `chmod 700`. 봇을 다시 띄우지 않아도 다음 고리에 쓴다. 다시 학습 폴더째 root의 것이면 다시 학습도 쓰지 못하므로 꼭 고친다 |
| 도는 중에 지우거나 옮겼다 | 폴더를 되살리고 봇을 다시 띄운다. 컨테이너는 붙일 때의 폴더를 계속 본다 |
| 디스크가 가득 찼다 | 비운다. 저절로 다시 쓴다 |
| 설정이 틀렸다 | `.env`를 고치고 봇을 다시 띄운다 |

**구성으로 막지 못하는 것.** 다시 학습 폴더가 폴더가 아니라 파일이거나, `requests`가 끊긴 링크면 Docker가 붙이지 못해 봇이 뜨지 않는다(실제 Docker로 확인함). 사람이 일부러 만들어야 생기는 모양이다. 상위 폴더를 붙이면 피할 수 있지만 봇이 보는 곳이 넓어지므로 하지 않고, 두 가지로 막는다.

1. 켜기 앞의 점검이 둘 다 문제로 말한다. `requests`가 다른 곳을 가리키는 링크여도 문제다. 그대로 띄우면 봇이 그곳에 쓸 수 있게 된다.
2. 그래도 뜨지 않으면 `compose.trading.retrain.yaml`을 뺀 같은 목록으로 먼저 띄우고 고친다.

`ROBOFRAMEWORK_RETRAIN_DIR`이 빈 채 이 구성을 주면 `docker compose`가 아무것도 바꾸기 앞에 거절하므로, 돌던 봇은 그대로 돈다.

### 14.9 실전의 창구(켤 때만)

봇 하나가 두 계좌의 폴더를 따로 본다([실전 절차 설계 4.1, 7.1](EngineLive.md#71-멈추기)). 코드는 [telegram_live](../../../src/roboframework/services/telegram_live.py)의 [LiveDesk](../../../src/roboframework/services/telegram_live.py#LiveDesk)이고, 글은 [외부 연결 설계 8.7](Connectors.md#87-모의와-실전을-가르는-글과-버튼)의 함수로 만든다. 14.1의 두 변수가 모두 비었으면 만들지 않는다. 그때 봇이 보내는 글, 부르는 명령, 쓰는 파일은 이 기능 앞과 같다.

**붙이는 폴더.** 덧붙임 구성 `deploy/compose.trading.live-telegram.yaml`이 **봇 컨테이너에만** 둘을 쓰기로 붙인다. 실전의 계좌 폴더, 한도, 허가, 키는 붙이지 않는다. 기본으로는 쓰지 않는다. 정지 파일은 지금처럼 봇만 쓴다(S51). 두 폴더는 미리 있어야 한다.

**보유 조회.** 실전 매매 서비스의 [게시자](../../../src/roboframework/services/portfolio_snapshot.py#LivePortfolioWriter)는 저장된 실전 계좌 조회가 바뀌면 실전 텔레그램 폴더에 [조회 시각과 보유 종목](../../../src/roboframework/services/portfolio_snapshot.py#PortfolioSnapshot)의 [코드와 수량](../../../src/roboframework/services/portfolio_snapshot.py#PortfolioRow)만 `live_portfolio.json`에 따로 저장한다. 봇은 `/live_portfolio`에 답할 때 [이 파일을 읽고](../../../src/roboframework/services/portfolio_snapshot.py#read_live_portfolio), 모의와 같은 폴더로 연결된 실전 창구는 거절한다. 조회 시각은 계좌 기록의 시각이다. 증권사 조회나 주문을 새로 요청하지 않는다. [파일 교환 시험](../../../tests/unit/roboframework/services/test_portfolio_snapshot.py)은 임시 폴더에서 한다.

- 변수는 있는데 폴더가 없거나, 하나만 적었거나, 경로가 틀렸거나, 모의의 폴더와 같은 곳이거나, 안의 `outbox`·`answers`가 모의의 것과 이어져 있거나, 두 정지 파일이 같은 파일이어도 **봇은 뜬다.** 모의의 승인과 긴급 정지를 잃지 않기 위해서다. 무엇이 틀렸는지 모의의 보낼 함으로 한 번 알리고, 그 뒤의 `/halt`는 실전을 멈추지 못했다고 답한다.
- 한 바퀴마다 두 폴더를 읽고 쓸 수 있는지 본다. 못 하게 되면 **한 번** 알리고, 다시 되면 이어서 하며, 또 막히면 또 한 번 알린다. 그동안 모의의 일은 그대로 한다. 실전의 답을 적을 수 없는 동안은 실전의 요청도 보내지 않는다.
- 실전 폴더의 파일도 14.3처럼 보통 파일만 1MiB까지 읽고, 한 번에 100개까지만 고른다. **확인 요청을 먼저 고른다.** 보내지지 않는 글이 쌓여도 그날의 승인이 뒤에 묻히지 않게 하기 위해서다. 어느 파일이 확인 요청인지는 새것부터 한 번에 100개까지 읽어 이름으로 기억하고, 남은 것은 다음 바퀴에 읽는다. 파일 하나나 쌓인 파일이 모의의 `/halt`를 늦추지 않게 하기 위해서다. 디스크 자체가 멈춘 때(끊긴 네트워크 디스크 따위)는 폴더를 보는 것도 멈추므로, 두 폴더는 이 컴퓨터의 디스크에 둔다.

**보내기.** 모의의 보낼 함을 먼저 보내고, 남은 시간 몫(14.2)으로 실전의 것을 보낸다. 되풀이되는 실패를 뒤로 돌리는 규칙은 같다.

- 글은 모두 `[실전매매]`로 시작한다. 그렇지 않은 글에는 앞에 붙이고, 나눈 조각에도 저마다 붙인다. 실전의 보낼 함에서 받는 것은 `text`와 `confirmation`뿐이고 그 밖은 `failed/`로 옮긴다. 모의의 다시 학습 버튼은 달지 않고, 실전의 두 버튼(14.12)만 단다.
- 확인 요청은 이름이 실전의 것(`account_of_request`)일 때만, `실전 승인`·`실전 거절` 버튼으로 보낸다. **보내기 앞에** 실전 폴더의 `asked/<요청 이름>.json`에 이 폴더가 물었다고 적는다. 적지 못하면 보내지 않는다. 모의의 보낼 함에 든 실전 이름의 요청도 보내지 않는다.
- 보낸 뒤 파일을 지우지 못하면 켜져 있는 동안 다시 보내지 않는다.

**답.** 버튼의 답은 아래와 같이 쓴다. 어디에도 쓰지 않은 답은 까닭을 답하고, 그날의 실전 주문은 없다(승인이 없는 것과 같다).

| 요청의 이름 | 이 이름을 실전 폴더가 물었나 | 쓰는 곳 |
| --- | --- | --- |
| 모의의 것 | 볼 것 없음(실전 폴더의 이런 요청은 보내지 않음) | 모의의 `answers/` |
| 실전의 것 | 예 | 실전의 `answers/` |
| 실전의 것 | 아니오, 알 수 없음 | 없음 |
| 어느 쪽인지 모름 | | 없음 |

실전의 폴더를 정하지 않은 봇도 실전 이름의 답은 어디에도 쓰지 않는다(전에 붙였다 뺀 때). 그 밖의 답은 앞처럼 모의에 쓴다.

**명령.** 계좌는 `모의`(`paper`), `실전`(`live`)으로 적는다.

| 명령 | 하는 일 |
| --- | --- |
| `/halt [까닭]` | 두 계좌를 나란히 멈춘다. 한쪽이 실패하거나 느려도 다른 쪽은 한다. 모의를 멈춘 뒤 실전을 3초까지만 더 기다리고, 그때까지 끝나지 않으면 **아직 확인하지 못했다**고 답하고 컴퓨터에서 할 일을 함께 적는다. 실패가 확인된 "멈추지 못했어요"와 다르다. 정지는 뒤에서 계속하고, 켜진 것이 보이면 14.11이 알린다. 뒤늦게 실패로 끝나면 그것도 한 번 알린다. 앞의 정지가 아직 끝나지 않았는데 또 보내면 **앞의 결과를 이번 답으로 쓰지 않고**, 앞의 것이 끝난 뒤 정지를 새로 한 번 한다. 앞의 것이 멈춘 뒤에 누가 풀었을 수 있기 때문이다. 3초 안에 새 정지까지 끝나지 않으면 아직 확인하지 못했다고 답한다. 스레드는 하나이고, 기다리는 정지도 하나로 모은다(보낼 때마다 쌓이지 않게). 정지가 어떤 예외(`SystemExit`도)로 끝나도 멈추지 못한 것으로 답하고, 다음 `/halt`는 새로 멈춘다. 답은 `halt_answer`이고, 멈추지 못한 쪽이 있으면 컴퓨터에서 할 명령을 적는다. 실전은 파일이 정말 있는지 다시 본 것만 멈춘 것으로 센다. **두 계좌의 정지 파일이 링크를 풀어 같은 파일이면**(14.10) 모의는 멈추고 실전은 멈추지 못했다고 답한다. 모의를 풀 때 함께 풀리기 때문이다 |
| `/resume` | 어느 쪽인지 묻고 아무것도 풀지 않는다 |
| `/resume 모의` | 모의만 푼다. 두 정지 파일이 같은 파일이면 지우지 않고 거절한다. `/resume 실전`은 풀지 않고 컴퓨터에서 풀라고 답한다. 봇에는 실전의 정지 파일을 지우는 코드가 없다 |
| `/auto off [까닭]` | 두 텔레그램 폴더에 끄기 요청을 둔다. 답은 `auto_off_answer`이고 꺼졌다고 하지 않고 맡겼다고 한다. 매매 서비스가 30초 안에 스위치에 옮긴다. 끄기 요청이 남아 있는 동안 매매 서비스는 새 회차를 부르지 않는다(13.10) |
| `/auto off 모의`, `/auto off 실전` | 그쪽만 |
| `/auto on` | 모의만. `/auto on 실전`은 `live_auto_on_refused` |
| `/auto`, `/status` | 모의의 것에 실전의 기다리는 끄기 요청, 실전의 긴급 정지를 붙인다 |

- 할 일의 명령에는 구성의 이름으로 정해지는 컨테이너 이름만 있고, 경로와 키와 계좌번호는 넣지 않는다. 봇은 호스트의 경로를 모른다.
- **적힌 글은 모의의 것이다.** 글 받기(14.6)는 모의의 폴더만 읽고 쓴다. 실전의 폴더에는 글도 해석도 들어가지 않는다. 글 받기를 켠 봇에서도 실전의 버튼은 글 받기를 거치지 않고 위 표대로 다룬다.
- **한계.** 실전의 매매 서비스가 돌아도 이 덧붙임을 빼고 봇을 띄우면 `/halt`는 모의만 멈춘다. 봇은 실전이 도는지 모르기 때문이다. 이것을 막는 검사는 실전 구성을 만드는 7단계에서 한다.
- **시험**: [test_telegram_live.py](../../../tests/unit/roboframework/services/test_telegram_live.py). 진짜 텔레그램 연결에 가짜 HTTP를 이어, 같은 날 두 계좌에 묻고 엇갈리게 누르기, 한쪽 정지 파일을 못 만들기, 실전 폴더를 못 읽고 못 쓰기, 파이프와 너무 큰 파일, 느린 정지, 이어진 정지 파일과 보낼 함, 설정하지 않은 봇이 앞과 같음을 본다. 13.15의 고리와 주문 명령의 검사까지 이어 보는 시험도 여기 있다.

### 14.10 정지 파일의 자리

코드는 [halt_place](../../../src/roboframework/services/halt_place.py)다. 한도 파일의 `halt_file`이 엉뚱한 곳을 가리키면 멈춘 줄 알지만 매매는 돈다.

- **폴더 밖이면 크게 알린다**([warn_if_outside](../../../src/roboframework/services/halt_place.py#warn_if_outside)). 봇과 매매 서비스가 켜질 때마다, 정지 파일이 한도 파일의 폴더 밖이면(다른 곳의 절대 경로, `..`, 밖으로 가는 링크. [is_outside](../../../src/roboframework/services/halt_place.py#is_outside)) 로그의 오류와 보낼 함의 글로 알린다. 글에 경로는 넣지 않는다. **모의는 그래도 뜬다.** 이미 도는 매매와 봇의 다른 일을 세우지 않기 위해서다. 실전은 뜨지 않는다(13.15).
- 한도 파일을 읽을 수 없으면 여기서는 알리지 않는다. 그때는 모든 주문이 거부된다.
- **두 계좌의 정지 파일을 견준다**([is_same_file](../../../src/roboframework/risk/emergency.py#is_same_file)). 폴더가 아니라 [halt_file_of](../../../src/roboframework/services/halt_place.py#halt_file_of)가 준 실제 파일끼리, 링크를 푼 자리로 본다. 아직 없는 파일도, 같은 폴더를 두 이름으로 붙인 것도 같은 것으로 본다. 같을 때의 봇의 일은 14.9의 표에 있다.
- 켤 때 한 번만 보므로 도는 동안 고친 `halt_file`은 다시 켜야 알린다. 호스트와 컨테이너의 자리가 같은지는 17.5가 본다.
- **시험**: [test_halt_place.py](../../../tests/unit/roboframework/services/test_halt_place.py)

### 14.11 긴급 정지의 켜짐과 풀림을 알리기

어디에서 누르든(앱, 컴퓨터의 명령, 다른 프로그램) 봇이 텔레그램으로 알린다(사용자 결정). 코드는 [halt_watch](../../../src/roboframework/services/halt_watch.py)의 [HaltWatch](../../../src/roboframework/services/halt_watch.py#HaltWatch)다.

**엔진 API가 알리지 않고 봇이 파일을 본다.** 봇이 보는 정지 파일은 매매 서비스와 같은 폴더의 것이다. 그래서 알림이 왔다는 것은 앱의 정지가 봇의 폴더에 정말 닿았다는 뜻이기도 하다. 앱에서 멈췄는데 알림이 오지 않으면 `/halt`를 보낸다. 토큰을 쥔 프로세스가 봇 하나인 규칙(S46)도 그대로다. 봇이 여기서 하는 것은 보기뿐이고 정지 파일을 만들거나 지우지 않는다.

- **언제 보나**: 한 바퀴의 끝마다([halt_round](../../../src/roboframework/services/telegram_service.py#BotLoop.halt_round)). 그 바퀴에 받은 `/halt`와 버튼을 모두 다룬 뒤라 정지와 승인이 늦어지지 않는다. 한 바퀴가 길어야 10초쯤의 받기라 알림도 그쯤 늦다. 받기가 끊겨도 보기는 하고, 이어지면 보낸다.
- **보내기**: 봇의 보낼 함에 글로 둔다. 다시 보내기, 뒤로 돌리기, 늦은 글에 만든 때를 붙이기는 14.2와 같다. 두지 못하면(디스크가 가득 참) 다음 바퀴에 다시 한다. 어떤 실패도 고리를 멈추지 않는다.
- **마지막에 가는 글이 지금과 맞게**: 보내기가 끊긴 동안 켜졌다 풀리면, 여러 번 실패해 뒤로 밀린 "켜졌어요"가 "풀렸어요"보다 늦게 갈 수 있다. 그래서 긴급 정지를 말하는 글은 보내기 직전에 정지 파일을 다시 보고, 글과 다르면 "지난 글이에요. 긴급 정지는 지금 풀려 있어요"를 붙인다. 볼 수 없으면 볼 수 없다고 붙인다. 차례를 지키는 것보다 이쪽이 낫다. 차례를 지키려고 막힌 글 뒤에 새 글을 세우면 풀림이 늦어진다. `429`로 보낼 함에 둔 `/halt`와 `/resume`의 답도 같다.
- **그만 보내는 때**: 보냈는지 모르는 실패가 이어지면 14.2처럼 10번이 찬 뒤 한 시간마다로 늦춘다. 둔 날의 끝(적어도 12시간)이 지나면 말하는 계좌의 정지 파일을 다시 보고, **모두 지금 상태와 다른 지난 글이면 `failed/`로 옮긴다.** 상태가 바뀌었으면 바뀐 것을 말하는 새 글이 따로 있다. 지금 상태와 맞거나 볼 수 없으면 버리지 않고 하루에 한 번(`HALT_SLOW_WAIT`)으로 늦추고, 둔 뒤 7일(`HALT_KEEP`)이 지나면 그만 보낸다. 그때까지 열 번 넘게 닿았을 수 있는 글이다. 몇 번 보내 보지 않은 글은 지난 글이어도 버리지 않는다. 끊긴 동안 정지가 있었다는 것을 알아야 하기 때문이다. 늦춘 정지의 글이 다음 때를 기다리는 동안에는 에이전트의 창구(14.7.3)를 세우지 않는다.
- **보내기가 되살아나면 당긴다**: 받기는 되는데 보내기만 오래 막혔다 풀리면 하루에 한 번으로 늦춘 정지의 글이 하루까지 늦을 수 있다. 그래서 다른 글(보낼 함의 글, 명령과 글의 답, 에이전트 창구의 글)이 하나라도 제대로 가면 곧 한 번 더 보낸다. 그것도 못 보내면 다음에 당기는 것은 앞 시도의 1시간, 2시간, 4시간… 뒤라, 그 글만 이어서 실패해도 이레 동안 열두어 번이다. **한계**: 다른 글이 하나도 없는 날에는 되살아난 것을 알 길이 없어 다음 하루 한 번까지 늦는다. 급하면 `/status`를 보내면 그 답이 가면서 당겨진다.
- **무엇이 바뀐 것인가**: 사용자가 아는 것을 `halt_seen.json`에 계좌마다 `{"halted", "mark", "unseen"}`으로 적고, 지금 본 것(`halt_state`)과 다르면 한 번 알린다. `mark`는 정지 파일의 고친 때와 크기다. 풀렸다가 그 사이에 다시 켜진 것은 새 정지로 알린다. 파일이 없으면 꺼짐을 아는 것으로 본다. 그래서 정지가 없는 날에는 이 파일도 글도 생기지 않는다.
- **봇이 다시 켜질 때**: 적어 둔 것과 견준다. 앞에 알린 정지면 말하지 않고, 꺼져 있던 동안 켜졌거나 풀렸으면 알린다. `halt_seen.json`이 있는데 읽지 못하면(망가짐, 권한) 사용자가 무엇을 아는지 모르므로 켜져 있든 꺼져 있든 지금 상태를 한 번 알린다. 글을 먼저 두고 파일을 쓰므로 그 사이에 꺼지면 두 번 갈 수는 있어도 빠지지는 않는다.
- **글**: 켜짐에는 누른 곳, 시각(KST), 까닭을 적는다. 누른 곳은 정지 파일의 `reason`이 `desktop`으로 시작하면 데스크톱 앱, `telegram`이면 텔레그램, 그 밖은 "컴퓨터의 명령이나 다른 프로그램"이다. 까닭은 한 줄로 펴고 계좌번호와 키처럼 보이는 글자를 실전의 글(`notify/live.py`)과 같은 가리기로 가린 다음 200자에서 자르며, 꾸밈 글자는 연결의 `send_text`가 글자 그대로 보이게 한다. 파일의 모양이 달라도(손으로 만든 빈 파일) 켜진 것으로 알리고 시각은 파일의 고친 때를 쓴다. 풀림은 파일이 없어지는 것이라 누가 풀었는지 남지 않는다. 봇이 안 시각만 적고, 직접 푼 것이 아니면 `/halt`를 보내라고 한다.
- **겹치지 않게**: `/halt`와 `/resume`의 답으로 이미 말한 것은 알리지 않는다. 명령이 성공했고 **그 답을 정말 보냈거나 보낼 함에 둔 뒤에만** `halt_seen.json`에 바로 적는다. 답을 잃었으면 적지 않으므로 알림이 대신 간다(닿았는지 모르는 실패면 두 번 갈 수 있다). 적는 것은 답이 말한 것이지 파일의 지금 모습이 아니다. `/halt`가 켰다고 답한 직후에 풀려 파일이 이미 없어도 켜짐을 아는 것으로 적고, 다음에 볼 때 풀렸다고 알린다. 이미 다른 곳에서 켠 정지에 `/halt`를 보냈으면 그 정지는 따로 알린다. 다만 앞서 알린 바로 그 정지(`mark`가 같음)면 다시 알리지 않는다.
- **앱의 정지와 `/resume`이 같은 바퀴에 오면** 그 정지는 알리기 전에 풀린다. 그래서 `/resume`은 풀기 직전에 파일을 보고, 아직 알리지 않은 텔레그램 밖의 정지였으면 답에 어디서 언제 왜 켰는지와 함께 풀렸다는 것을 한 줄 더한다.
- `/halt`의 답이 실전을 멈췄다고 하지 못했는데 뒤늦게 멈췄으면 그것도 알린다.
- **볼 수 없으면** 켜짐이나 풀림이라고 하지 않는다. 한도 파일을 읽지 못해 정지 파일의 자리를 모르는 것도 같다. 1분 넘게 이어지면 볼 수 없다고 한 번 알리고, 다시 보이면 지금의 상태를 알린다. 실전의 폴더가 막힌 것은 14.9가 이미 알리므로 여기서는 말하지 않는다.
- **두 계좌**: 모의는 `[모의매매]`, 실전은 14.9의 폴더를 정했을 때만 `[실전매매]`로 따로 알린다. 14.1의 `ROBOFRAMEWORK_RISK_SETTINGS`가 없으면 모의의 정지는 보지 않는다.
- **한계**: (1) 한 바퀴 안에 켜졌다 풀리면(보통 10초쯤, 연결이 나쁘면 더 길다) 봇이 보지 못해 알림이 없다. 켜진 줄을 모르고 지나간 것이라 멈춘 줄 아는 일은 없다. 다만 바로 그 사이에 `/status`로 켜짐을 본 사용자에게도 풀림을 알리지 못한다. `/resume` 직전의 보기와 풀기 사이의 짧은 틈도 같다. (2) 디스크가 가득 차 `halt_seen.json`을 쓰지 못하면 켜져 있는 동안은 메모리의 것으로 맞게 알리지만, 그대로 봇이 다시 켜지면 옛 파일을 믿는다. 같은 알림이 한 번 더 갈 수 있고, 켜짐을 알린 뒤 봇이 꺼져 있는 동안 풀렸으면 옛 파일이 꺼짐이라 **풀림을 알리지 못한다**. 디스크가 차기 전에 알리는 것은 8.7이 한다. (3) 텔레그램이 `400`으로 거절한 글은 14.2처럼 `failed/`로 가고 다시 알리지 않는다.
- **시험**: [test_halt_watch.py](../../../tests/unit/roboframework/services/test_halt_watch.py)

### 14.12 실전의 단추(켤 때만)

실전의 창구(14.9)를 켠 봇에만 있는 단추 둘, `실전에 넣기`와 `실전을 이전 모델로 되돌리기`다([실전 절차 설계 7.6](EngineLive.md#76-실전의-버튼)). 코드는 [telegram_live_buttons](../../../src/roboframework/services/telegram_live_buttons.py)의 [LiveButtons](../../../src/roboframework/services/telegram_live_buttons.py#LiveButtons)이다. **봇은 요청 파일만 쓴다.** 바꾸는 것은 실전 매매 서비스의 고리(13.15)이고, 장부와 허가와 가리키는 파일은 봇에 붙이지 않는다. 실전의 창구가 없으면 이 모듈을 가져오지 않고, 봇의 글과 파일과 연결에 주는 인자가 앞과 같다.

**글과 단추.** 두 단추는 실전의 보낼 함을 거친 `[실전매매]` 글에만 붙는다. 모의의 보낼 함의 글에는 실전의 단추를 달 수 없고(값을 거름) 그 거꾸로도 같다.

| 단추 | 언제, 누가 글을 두나 | 값 |
| --- | --- | --- |
| 실전에 넣기 | 다시 학습 폴더의 제안(`live-offer.json`)이 열려 있고 기한이 남았을 때, 봇이 제안마다 한 번 | `rt:s:<달>:<지문 앞 16자>:l` |
| 실전을 이전 모델로 되돌리기 | 실전 매매 서비스가, 실전에 넣은 답에 붙여서와 실전의 목표를 만들지 못한 아침(`no_policy`)에 | `rt:b:<달>:<돌아갈 장부 줄의 16자>:l` |

- 실전에 넣기는 다시 학습의 창구(14.8)도 켰을 때만 있다. 제안을 읽는 폴더를 그 창구가 준다.
- 서비스가 둔 글에는 `"live_button": {"action", "month", "fingerprint", "now", "next"}`가 있다(`now`와 `next`는 지금 것과 바꿀 것의 이름). 봇이 보내기 앞에 이것을 실전 텔레그램 폴더의 `buttons/shown-<동작>.json`에 적는다. 적지 못하면 보내지 않고 뒤에 다시 한다. [MARK_TRIES](../../../src/roboframework/services/telegram_service.py#MARK_TRIES)(3번) 적지 못하면 단추 없이 까닭을 붙여 글만 보낸다. 바뀐 것을 알리는 답이 단추 때문에 빠지지 않게 한다. 동작마다 하나라, 새 글이 가면 앞 글의 단추는 지난 단추가 된다.
- 값은 확인 단추(끝이 `:ly`, `:ln`)까지 32바이트로 텔레그램의 64바이트 안이다.

**두 걸음으로 묻는다.**

1. 단추를 누르면 봇이 **무엇이 무엇으로 바뀌는지**(지금 것, 바꿀 것)와 모의는 그대로라는 것을 보이고 `네, 실전에 넣어요`(또는 `네, 실전을 되돌려요`)와 `그만두기`를 단 글을 보낸다. `buttons/asking.json`에 무엇을 언제 물었는지 적는다.
2. `네`를 [CONFIRM_KEEP](../../../src/roboframework/services/telegram_live_buttons.py#CONFIRM_KEEP)(10분) 안에 누르면 요청을 쓰고, 맡겼다는 글을 보낸다. 넘으면 처음 글에서 다시 누른다. `네`를 누르기 앞의 `그만두기`는 물은 것을 지우고 아무것도 쓰지 않는다.

**`네` 뒤의 `그만두기`는 맡긴 요청을 지운다.** 서비스가 그 요청을 한 번도 다루지 않았음이 분명할 때만이다. 봇에는 서비스의 기록이 없으므로 때로 판정한다. 서비스는 07:00~18:10에 요청을 다루지 않는다(13.15). 그래서 **그날 07:00 뒤에 맡긴 것을 그날 17:55 앞에**([GIVE_UP_UNTIL](../../../src/roboframework/services/telegram_live_buttons.py#GIVE_UP_UNTIL)) 그만둘 때만 지운다. 누른 때가 아니라 봇이 다루는 때로 본다.

| `그만두기`를 누른 때 | 하는 일 | 답 |
| --- | --- | --- |
| 물었고 아직 `네`를 누르지 않음 | 물은 것을 지움 | 그만뒀다, 이 누름으로 바뀐 것은 없다 |
| 오늘 07:00 뒤에 맡겼고 지금이 17:55 앞 | 요청을 지우고 폴더를 디스크에 내린 뒤 없는 것을 확인 | 그만뒀다, 실전은 그대로. 앞의 "맡겼어요" 글이 남으므로 글로도 보냄 |
| 저녁과 밤, 또는 어제나 새벽에 맡겨 `failed`로 남았을 수 있음 | 지우지 않음 | 이미 맡겨서 여기서는 멈출 수 없다와 할 일. 요청마다 글로도 한 번 |
| 요청의 폴더나 파일을 읽을 수 없음, 지운 것을 확인하지 못함 | 더 하지 않음 | 멈췄는지 모른다, 저녁의 답을 보라 |
| 앞서 그만둔 것을 또 누름 | 없음 | 그만뒀다, 이 누름으로 바뀐 것은 없다 |
| 이미 바꾼 것 | 없음 | 이미 한 요청이다 |
| 그 밖(지난 물음, 서비스가 거절한 뒤) | 없음 | 이 누름으로 바뀐 것은 없다. 실전이 그대로라고는 말하지 않음 |

- 한 묶음에 `네`, `그만두기`의 차례로 오면 요청을 쓰고 지운다. `그만두기`, `네`의 차례면 `네`는 묻지 않은 것이라 듣지 않는다.
- 그만둔 뒤 처음 글의 단추를 다시 누르면 새로 묻는다. 옛 `네`만으로는 맡겨지지 않는다.
- **"실전은 그대로"는 맡긴 요청을 이 누름으로 지운 답에만 있다.** 봇은 실전의 장부를 보지 못하므로, 지난 단추와 늦은 `네`에도 이 누름으로 바뀐 것이 없다고만 한다.
- 그만둔 것은 `buttons/given_up.json`에 마지막 하나를 적는다. 봇이 요청을 새로 맡길 때와 서비스가 요청을 끝낼 때 지운다.

**이미 한 요청은 다시 묻지 않는다.** 서비스가 바꾼 뒤 답을 두기 앞에 같은 폴더의 `buttons/done-<동작>.json`에 그 단추의 셋을 적는다. 봇은 그 단추를 다시 누르면 이미 했다고만 답한다. 적지 못했으면 봇이 다시 묻고, 엔진이 장부를 보고 두 번 바꾸지 않는다.

**요청**은 `<실전 텔레그램 폴더>/live_requests/tg-<받은 번호 12자리>.json`이고 칸은 [실전 절차 설계 7.6](EngineLive.md#76-실전의-버튼)의 넷이다. `asked_at`은 봇이 `네`를 받은 때(시간대가 있음)다. 폴더가 없으면 봇이 만든다(700). 링크면 쓰지 않는다.

**듣지 않는 것.** 모두 요청을 쓰지 않는다.

| 누름 | 답 |
| --- | --- |
| 등록한 1:1 대화의 사용자가 아님 | 답하지 않음 |
| 값 끝에 `:l`이 없음 | 모의의 단추다. 실전의 요청이 되지 않는다(14.8.3이 다룬다) |
| 봇이 실전의 글로 보인 마지막 단추와 다름(옛 달, 앞 글), 제안이 닫혔거나 바뀜, 기한이 지남 | 지난 단추 |
| `네`를 두 번 누름, 같은 요청이 아직 있음 | 이미 맡겼다 |
| 이미 넣었거나 되돌린 단추 | 이미 한 요청이다 |
| 묻지 않았거나 10분이 지난 `네` | 처음 글에서 다시 누르라고 함 |

- 제안을 읽지 못하면 봇이 버리지 않는다. 서비스가 장부와 제안으로 다시 본다.
- 물은 글이 간 바로 뒤(1분) 같은 단추를 다시 누르면 글을 또 보내지 않는다.
- 늦게 간 확인 글(10분이 지남)에는 단추를 달지 않는다.

**긴급 정지가 먼저다.** 단추는 줄에 넣기만 하고([LiveButtons.take](../../../src/roboframework/services/telegram_live_buttons.py#LiveButtons.take)), 파일을 보고 쓰는 일은 그 묶음의 `/halt`와 승인을 모두 다루고 답까지 보낸 뒤에 한다. 한 고리에 [ROUND_BUDGET](../../../src/roboframework/services/telegram_retrain.py#ROUND_BUDGET)(0.5초)까지 하고 남은 것은 다음 고리에 한다. 줄은 100개까지다. 어떤 예외도 봇의 고리를 멈추지 않는다.

**시험**은 [test_live_requests](../../../tests/unit/roboframework/services/test_live_requests.py)다. 봇이 쓴 요청을 엔진의 진짜 함수로 처리해 장부가 바뀌는 데까지 잇는다.

## 15. 실시간 호가 서비스

실시간 호가 서비스는 거래일마다 장중에 [실시간 호가·체결 수집기](Data.md#136-수집기)(`RealtimeQuoteCollector.collect_day`)를 한 번 돌려 호가·체결·지수를 데이터 폴더에 쌓는다(사용자 결정 E862, E896). 무엇을 어떻게 받아 저장하는지는 수집기가 정하고([시세 저장 설계 13절](Data.md#13-실시간-호가체결지수)), 서비스는 언제 부르는지, 넘길 종목, 다시 켜짐과 알림만 맡는다. 시세만 받고 주문하지 않는다(S79).

```sh
uv run --env-file .env python -m roboframework.services run realtime   # 컨테이너 없이 켠다
docker compose --env-file .env -f deploy/compose.realtime.yaml -f deploy/compose.realtime.secrets.yaml up --build --detach --wait   # 15.6절
```

- **수집 서비스와 따로 둔 까닭**: 수집 서비스는 수집을 한 번에 하나씩 차례로 한다(8.4). 웹소켓을 7시간 쥐는 이 일을 그 차례에 넣으면 그동안 13시의 일봉, 12시의 테마·업종 파일과 ETF 구성이 막힌다. 수집 프로세스 안의 스레드로 두면 차례는 안 막지만, 실시간 세션이 죽거나 멈춰도 수집이 함께 다시 떠야 하고 반대도 같다. 그래서 따로 도는 서비스와 컨테이너로 둔다. 데이터 폴더는 같이 쓰지만 쓰는 파일이 겹치지 않는다(수집은 일봉 등, 이 서비스는 `marketdata/realtime*/`와 `services/realtime/`).
- **세션은 이 프로세스 하나가 쥔다.** 앱키 하나에 실시간 세션 하나라([시세 저장 설계 13.4절](Data.md#134-세션-나눠-쓰기)), 장중 감시(M3-T9)는 다른 프로세스로 띄우지 않고 이 서비스 안에서 수집기가 받은 체결·지수를 그대로 감시기에 넘긴다(15.7, [시세 저장 설계 15.9절](Data.md#159-수집-서비스가-쓰는-법)).

### 15.1 설정

[RealtimeServiceSettings](../../../src/roboframework/services/realtime.py#RealtimeServiceSettings)`.from_env(environ)`가 읽는다. 틀리면 변수 이름을 담은 `ValueError`이고 `run realtime`은 `2`로 끝난다.

| 환경 변수 | 기본값 | 뜻 |
| --- | --- | --- |
| `ROBOFRAMEWORK_DATA_DIR` | 없음(꼭 필요) | 데이터 폴더. 이미 있는 폴더의 절대 경로다. 실시간 파일을 쓰고 원주가(거래대금 순위)를 읽는다. |
| `ROBOFRAMEWORK_MARKET_HOLIDAYS` | 없음(꼭 필요. 컨테이너는 저장소의 잠정 파일) | 휴장일 파일(13.2) |
| `ROBOFRAMEWORK_REALTIME_SESSIONS` | `live,paper` | 열 세션. `live`(실전 키), `paper`(모의 키)를 쉼표로 잇는다. 모의 세션은 지수를 받지 못하고 종목만 더 받는다(Data.md 13.5). |
| `ROBOFRAMEWORK_TARGETS_DIR` | 없음 | 목표 폴더. 있으면 그날 목표 파일의 종목을 `targets`로 넘긴다. |
| `ROBOFRAMEWORK_TRADING_DIR` | 없음 | 계좌 폴더. 있으면 주문 기록이 아는 보유 종목(수량이 0보다 큰 것)을 `holdings`로 넘긴다. 증권사를 부르지 않는다. |
| `ROBOFRAMEWORK_TELEGRAM_DIR` | 없음 | 텔레그램 폴더. 있으면 15.4의 알림과 15.7의 장중 알림을 보낼 함에 둔다. 없으면 로그에만 남기고 장중 감시는 꺼진다. |
| `ROBOFRAMEWORK_INTRADAY_WATCH` | `on` | 장중 감시(15.7)를 켤지. `on`이나 `off`이고 그 밖은 설정 오류다. `off`면 수집만 하는 옛 동작이다. |
| `KIS_APP_KEY`, `KIS_APP_SECRET`, `KIS_PAPER_APP_KEY`, `KIS_PAPER_APP_SECRET` | 없음 | 연 세션의 키. 키 저장소나 환경 변수에서 읽는다(4.1.2). 켤 때 이름이 있는지 보고, 없으면 그 이름을 담은 설정 오류 `2`다. 값은 로그에 내지 않는다. |

- 목표 파일이나 주문 기록을 읽지 못하면 경고를 남기고 그 목록은 비운다. 거래대금 상위로 자리를 채우므로 수집은 한다.

### 15.2 때와 끝

모두 한국 시각이다. [RealtimeLoop](../../../src/roboframework/services/realtime.py#RealtimeLoop)가 길어야 30초마다 시계를 본다.

- **거래일만**: 휴장일 파일(13.2)로 거래일인 날만 한다. 휴장일과 주말에는 세션을 열지 않는다.
- **시작**: 그날 개장 시각 30분 전(보통 08:30, 동시호가 시작)부터다. 늦게 여는 날은 휴장일 파일의 개장 시각을 따라 옮긴다(10:00에 열면 09:30). 그때 그날의 세션(15.1의 `ROBOFRAMEWORK_REALTIME_SESSIONS`)을 만들고 `collect_day(holdings=…, targets=…)`를 부른다.
- **끝**: 수집기가 15:40(장 끝 10분 뒤)에 등록을 거두고 그날 조각을 하루 파일로 합친 뒤 그날 기록에 `finished_at`을 적고 돌아온다. 서비스는 그날 세션을 닫고 다음 거래일을 기다린다. 15:40 뒤에 켜지면 그날은 하지 않는다.
- 확인하지 못한 것: 장이 늦게 끝나는 날(수능일 등)은 수집기의 끝 시각이 15:40으로 정해져 있어 그 뒤를 받지 못한다. 수집기에 그날의 끝 시각을 넘기는 길이 생기면 서비스가 휴장일 파일로 넘긴다(데이터 쪽 일).

### 15.3 다시 켜짐

- 그날 기록([시세 저장 설계 13.3절](Data.md#133-저장소))에 `finished_at`이 있으면 그날은 끝난 것으로 보고 다시 하지 않는다. 그래서 장중에 다시 켜도, 장이 끝난 뒤 다시 켜도 하루 파일을 두 번 합치거나 빈 날을 새로 만들지 않는다.
- `finished_at`이 없는 채 15:40 전에 다시 켜지면 `collect_day`를 다시 부른다. 수집기가 앞 기록에 이어 적고 꺼져 있던 구간을 빈 구간(`restart`)으로 적으며 조각 번호를 이어 간다(Data.md 13.6).
- **멈춤 신호**: 수집기는 15:40까지 스스로 돌아오지 않으므로, 서비스는 멈춤 신호를 받으면 수집기의 시계를 그날 끝 뒤로 넘겨 받기를 끝내게 한다. 수집기는 메모리의 값을 조각으로 쓰고 합친 뒤 돌아온다. 서비스는 그날 기록의 `finished_at`을 지우고 `saved_at`을 실제 시각으로 다시 적는다. 그래서 다시 켜면 이어 받고 꺼진 구간을 빈 구간으로 적는다. Compose의 `stop_grace_period`(60초) 안에 끝나지 못하면 `SIGKILL`로 끝나고, 잃는 것은 마지막 저장 간격(60초)의 값뿐이다.
- 같은 데이터 폴더로 두 프로세스가 켜지면 세션이 둘 생기므로 막는다. `<데이터 폴더>/services/realtime/service.lock`을 `flock`으로 쥐고, 다른 서비스가 쥐고 있으면 `run realtime`은 `3`으로 끝난다.

### 15.4 실패와 알림

- **끊김**: 세션이 끊기면 연결이 다시 붙고 그 구간을 빈 구간으로 적는다(Data.md 13.4). 서비스는 따로 하지 않는다.
- **수집기가 예외를 냄**(저장 실패, 등록 실패, 키 오류 등): 그날 세션을 닫고 1분 뒤에 다시 부른다(15:40 전까지). 다시 부르면 15.3처럼 이어 적는다. 로그에는 예외의 종류와 난 곳만 남긴다(키가 들어 있을 수 있다).
- 알림(텔레그램 폴더가 있을 때, 15.1)은 아래 셋이고 하루에 종류마다 한 번이다. 서비스가 기억하므로 다시 켜면 한 번 더 갈 수 있다.

| 때 | 글 |
| --- | --- |
| 수집기가 예외를 냄 | `[실시간] <날짜> 호가 수집이 멈췄다: <예외 종류>. 1분 뒤 다시 붙는다.` |
| 휴장일 파일 문제 | `[실시간] <날짜> 휴장일을 알 수 없어 오늘은 받지 않는다: <까닭>` |
| 하루를 마쳤는데 받은 행이 없거나 빈 구간이 있음 | `[실시간] <날짜> 호가 수집을 마쳤다: 행 <종류별 수>, 빈 구간 <n>개` |

- 장중 감시의 알림(감시를 켜지 못함, 상태 조회 실패)과 장중 알림 글은 15.7에 있다.
- 디스크: 이 서비스는 수집 서비스와 같은 데이터 폴더를 쓰므로 남은 디스크 알림은 수집 서비스가 한다(8.7). 하루 0.2~0.35GB쯤 쌓인다(Data.md 13.7).

### 15.5 키

- 실전 세션은 실전 키(`KIS_APP_KEY`, `KIS_APP_SECRET`)로 시세만 받는다(S79). 주문 경로는 없다. 모의 세션은 모의 키로 종목을 더 받는다.
- 컨테이너에는 이 네 이름만 든 실시간용 저장 파일을 붙인다(4.1.2, S51). 수집과 같은 실전 키를 쓰지만, 웹소켓 접속키는 세션마다 따로 받으므로 수집의 REST 호출과 겹쳐도 된다(Connectors.md 6.4). 모의 세션을 끄려면 `ROBOFRAMEWORK_REALTIME_SESSIONS=live`로 두고 모의 키를 넣지 않는다.

### 15.6 컨테이너

[deploy/compose.realtime.yaml](../../../deploy/compose.realtime.yaml), 프로젝트 이름 `roboframework-realtime`에 서비스 `realtime` 하나를 둔다. `restart: unless-stopped`, `init`, `read_only`, `tmpfs`, `cap_drop`, `security_opt`, `healthcheck`, `logging`, `user`는 13.6과 같다. 수집 이미지를 쓰고 GPU를 요청하지 않는다. `stop_grace_period`는 `60s`다(15.3).

| 붙이는 것 | 컨테이너 경로 | 방법 |
| --- | --- | --- |
| 데이터 폴더(`ROBOFRAMEWORK_DATA_DIR`) | `/data` | 쓰기 |
| 휴장일 파일(정하지 않으면 저장소의 `deploy/market-days-kr.json`) | `/market_holidays.json` | 읽기 전용 |
| 목표 폴더(`ROBOFRAMEWORK_TARGETS_DIR`) | `/targets` | 읽기 전용 |
| 계좌 폴더(`ROBOFRAMEWORK_TRADING_DIR`) | `/trading` | 읽기 전용 |
| 텔레그램 폴더(`ROBOFRAMEWORK_TELEGRAM_DIR`) | `/telegram` | 쓰기(보낼 함) |
| 덧붙임 구성의 열쇠 파일과 실시간용 저장 파일 | `/run/roboframework/secrets.key`, `/run/roboframework/secrets.json` | 읽기 전용 |

- 위험 관리 폴더는 붙이지 않는다. 환경 변수로는 키 넷(비어도 됨, 저장소에 있으면), `ROBOFRAMEWORK_REALTIME_SESSIONS`(기본 `live,paper`), `ROBOFRAMEWORK_INTRADAY_WATCH`(기본 `on`, 15.7), 15.1의 컨테이너 경로를 넘긴다. 장중 감시를 위해 더하는 키나 폴더는 없다.
- 확인하지 못한 것: 실제로 띄워 하루를 받는 것(리드가 한다).

### 15.7 장중 감시 알림

수집기가 받은 보유 종목의 체결과 지수로 [장중 감시기](Data.md#15-장중-감시)(`IntradayWatcher`)를 함께 돌려 급락, 하한가, 거래정지, 시세 끊김을 텔레그램 보낼 함에 넣는다(E861, E1003). **알리기만 하고 주문하거나 매매를 멈추지 않는다.** 새 웹소켓을 열지 않고, 이 컨테이너에 매매 키나 계좌 키를 더하지 않으며, 텔레그램 토큰은 텔레그램 서비스에만 있다(S51). 구현은 [intraday_alerts](../../../src/roboframework/services/intraday_alerts.py)다.

**흐름(하루).** [RealtimeLoop](../../../src/roboframework/services/realtime.py#RealtimeLoop)가 그날 수집기를 만들기 바로 전(개장 30분 전)에 한다.

1. 보유 종목: 15.1처럼 주문 기록이 아는 보유 종목(수량이 0보다 큼)을 읽는다. 증권사를 부르지 않는다.
2. 감시기를 만들고 `set_holdings(보유, previous_closes=previous_closes(데이터 폴더, 보유, 오늘))`, `set_index_closes(previous_index_closes(데이터 폴더, 오늘))`로 전날 종가와 전날 지수 종가를 넣는다.
3. `RealtimeQuoteCollector(..., watcher=감시기, on_alerts=알림 넣기)`로 그날 수집을 돌린다. 수집기가 받은 사건마다 감시기에 넘기고 5초마다 `check`해 사건을 `on_alerts`에 넘긴다(Data.md 15.9).
4. 장중 확인([IntradayStatusWatch](../../../src/roboframework/services/intraday_alerts.py#IntradayStatusWatch)): 수집과 따로 도는 스레드가 개장 1분 뒤부터 15:30 전까지 10분(`STATUS_INTERVAL`)마다 보유 종목을 다시 읽어(주문 뒤 바뀐다) 바뀌었으면 `set_holdings`를 다시 부르고, 보유 종목마다 `KisMarketDataSource.get_trading_status`([StatusSource](../../../src/roboframework/services/intraday_alerts.py#StatusSource) 모양)로 거래정지와 그날 하한가를 확인한다. 거래정지면 `observe_halt(종목, 시각, True)`, 하한가는 `set_holdings(limit_downs=…)`로 넘긴다. 저장소에 전날 종가가 없던 종목은 조회의 전날 종가로 채운다. 개장 전에는 앞 거래일 값일 수 있어 묻지 않는다(E1006).

**알림 넣기**([AlertPoster](../../../src/roboframework/services/intraday_alerts.py#AlertPoster)).

- 사건 하나에 글 하나를 보낼 함에 넣기만 하고 바로 돌아온다(보내기는 텔레그램 서비스가 한다).
- **같은 `event_id`는 두 번 넣지 않는다.** 넣은 번호를 `<데이터 폴더>/services/realtime/alerts/<날짜>.txt`에 한 줄씩 덧붙여 적고(주인만 읽고 씀), 다시 오면 넣지 않고 넣은 것으로 친다. 차례는 ① 보낼 함의 글 파일을 쓰고 내용과 폴더 항목을 fsync한 뒤(14.3), ② 번호를 덧붙여 쓰고 fsync한다(파일을 새로 만들었으면 폴더도). 그래서 전원이 나가도 번호만 남고 글이 사라지는 일은 없고, ①과 ② 사이에 꺼지면 한 번 더 갈 수 있다(E1003: 잃지 않는 쪽).
- 보낼 함에 넣지 못하면(`OSError`) 예외를 내어 수집기가 그 묶음을 확인하지 않게 한다. 감시기가 1분(`resend_after`) 뒤에 같은 번호로 다시 내므로 그때 다시 넣는다. 이미 넣은 것은 번호로 걸러진다.

**글**([alert_text](../../../src/roboframework/services/intraday_alerts.py#alert_text)). 맨 앞은 계좌 종류의 머리말이다(13.5.1의 머리말 규칙: 주문 기록의 마지막 `adopted` 줄이 모의면 `[모의매매]`, 실계좌면 `[매매]`, 모르면 `[매매: 계좌 종류 모름]`). 종목은 `이름(코드)`(마스터 파일에 없으면 코드만, 13.5.1), 시각은 관측 시각(한국 시각 `HH:MM`)이고 마지막 줄은 늘 `알림만 보냈고 주문은 하지 않았다.`다. 사건 종류마다의 예(값은 예시, 둘째 줄까지만 적음):

| 사건 | 글 |
| --- | --- |
| `STOCK_DAY_DROP` | `[모의매매] 장중 알림 10:32`<br>`삼성전자(005930)가 오늘 7.2% 떨어졌다. 지금 64,960원, 기준가 70,000원(알림 기준 -7%).` |
| `STOCK_FAST_DROP` | `[모의매매] 장중 알림 10:32`<br>`삼성전자(005930)가 최근 5분 사이 3.4% 떨어졌다. 지금 67,600원, 5분 안 가장 높은 값 70,000원(알림 기준 -3%).` |
| `INDEX_DAY_DROP` | `[모의매매] 장중 알림 11:05`<br>`KOSPI 지수가 전날보다 2.1% 떨어졌다. 지금 2,448.5, 전날 종가 2,501(알림 기준 -2%).` |
| `LIMIT_DOWN` | `[모의매매] 장중 알림 13:20`<br>`삼성전자(005930)가 하한가에 닿았다. 지금 49,000원, 하한가 49,000원.`<br>하한가가 증권사에서 받은 값이 아니면(장중 확인 전이거나 조회 실패로 감시기가 기준가로 어림): `… 지금 49,000원, 어림한 하한가(기준가의 70%, 증권사에서 받은 값이 아님) 49,000원.` |
| `HALTED` | `[모의매매] 장중 알림 09:11`<br>`삼성전자(005930)의 거래가 정지되었다.` |
| `FEED_STALE` | `[모의매매] 장중 알림 10:02`<br>`실시간 시세가 10:00부터 오지 않는다. 그동안의 급락은 알 수 없다.` |
| `FEED_RESUMED` | `[모의매매] 장중 알림 10:07`<br>`실시간 시세가 다시 온다.` |
| `SESSION_STALE` | `[모의매매] 장중 알림 10:30`<br>실전 세션(`LIVE`): `실시간 시세 연결 둘 가운데 지수와 보유 종목을 먼저 받는 연결에서 10:20부터 시세가 오지 않는다. 지수 급락 알림과, 이 연결로 받는 보유 종목의 급락·하한가 알림이 늦거나 빠질 수 있다. 다른 연결은 받고 있다. 저절로 다시 붙으니 지금 할 일은 없고, 다시 받으면 알린다. 다음 거래일에도 같은 알림이 오면 실시간 시세의 키 설정을 확인해 보길 권한다.`<br>모의 세션(`PAPER`): `실시간 시세 연결 둘 가운데 첫 연결에 다 들어가지 않은 종목을 받는 연결에서 10:20부터 시세가 오지 않는다. 보유 종목이 많아 이 연결로 받는 종목이 있으면 그 종목의 급락·하한가 알림이 늦거나 빠질 수 있다. 지수와 첫 연결의 보유 종목은 그대로 본다. 저절로 다시 붙으니 지금 할 일은 없고, 다시 받으면 알린다. 다음 거래일에도 같은 알림이 오면 실시간 시세의 키 설정을 확인해 보길 권한다.`<br>그 연결에서 받은 때를 모르면(`since`가 없음) `10:20부터 시세가 오지 않는다` 대신 `감시를 켠 뒤로 아직 시세를 받지 못했다`다. 감시기는 받은 때를 메모리에만 두므로 그날 한 번도 못 받은 때와 장중에 서비스를 다시 켠 뒤 아직 못 받은 때가 같은 모양이라, 둘 다에 맞는 말로 적는다. |
| `SESSION_RESUMED` | `[모의매매] 장중 알림 10:40`<br>`LIVE`: `지수와 보유 종목을 먼저 받는 실시간 시세 연결이 다시 시세를 받는다. 급락 알림도 다시 제때 간다.`<br>`PAPER`: `첫 연결에 다 들어가지 않은 종목을 받는 실시간 시세 연결이 다시 시세를 받는다. 급락 알림도 다시 제때 간다.` |
| `SUBSCRIPTION_REJECTED` | `[모의매매] 장중 알림 09:00`<br>지수(`index`): `KOSPI, KOSPI200 지수의 실시간 시세 등록이 08:31에 거부되었다. 오늘은 다시 받지 않으므로 오늘 KOSPI, KOSPI200 지수의 급락 알림은 오지 않는다. 고칠 것은 없고 다음 거래일에 다시 등록한다. 오늘은 증권사 앱에서 직접 보길 권한다.`<br>보유 종목(`holdings`): `보유 종목 5개(삼성전자(005930), SK하이닉스(000660), 000270 외 2개)의 실시간 시세 등록이 08:31에 거부되었다. 오늘은 다시 받지 않으므로 이 종목의 급락·하한가 알림은 오늘 오지 않는다. 고칠 것은 없고 다음 거래일에 다시 등록한다. 오늘은 증권사 앱에서 직접 보길 권한다.`<br>같은 날 뒤늦게 거부된 지수는 그 이름만 담아 다시 오므로(Data.md 15.2) 글은 사건에 담긴 지수의 급락 알림만 오지 않는다고 적고, 다른 지수를 계속 본다고는 쓰지 않는다(앞서 거부되었을 수 있다). 예: `KOSPI200 지수의 실시간 시세 등록이 11:05에 거부되었다. 오늘은 다시 받지 않으므로 오늘 KOSPI200 지수의 급락 알림은 오지 않는다. …`. 시각은 사건에 담은 이름의 첫 거부 때(`since`)이고, 없으면 시각을 뺀다(`… 등록이 거부되었다.`). 종목은 `이름(코드)`(이름을 모르면 코드)로 처음 세 개(`REJECTED_SHOWN`)만 적고 나머지는 `외 N개`로 줄인다. 모르는 `key`면 `실시간 시세 등록 N건(…)이 … 이 등록의 급락 알림은 오늘 오지 않는다.`다. |
| `SYMBOL_STALE` | `[모의매매] 장중 알림 10:15`<br>`삼성전자(005930)의 체결이 10분 넘게 없다. 거래정지일 수 있으니 증권사 앱에서 종목 상태를 확인해 보길 권한다.` |
| `NO_REFERENCE` | `[모의매매] 장중 알림 09:00`<br>`삼성전자(005930)의 기준가를 몰라 오늘 등락은 볼 수 없다. 5분 급락과 거래정지는 보고, 하한가는 증권사에서 받은 값이 있을 때만 본다.` |

- 하한가를 어림인지 가르는 법: 알림 넣기가 장중 확인이 증권사에서 받은 종목별 하한가([IntradayStatusWatch](../../../src/roboframework/services/intraday_alerts.py#IntradayStatusWatch)`.received_limits()`)를 보고, 사건의 기준(`reference`)이 그 값과 같을 때만 `하한가`라 적는다. 받은 값이 없거나 다르면 감시기가 기준가로 어림한 것이다(Data.md 15.2). 받은 하한가는 장중 확인 스레드가 고친 사본을 한 번에 바꿔 끼우므로 받는 스레드가 읽는 중에 바뀌지 않는다.
- 비율은 소수 한 자리, 원은 천 단위 쉼표, 지수는 소수 둘째 자리까지(끝의 0은 뺌)다. 값이 없으면 그 부분을 `?`로 적는다. 5분은 감시 규칙의 `fast_window`, 10분은 `symbol_stale_after`에서 온다. 지수의 이름은 감시기의 열쇠(`KOSPI`, `KOSPI200`) 그대로다.
- 세션 사건(`SESSION_STALE`, `SESSION_RESUMED`)의 글에는 앱키 이름이나 `LIVE`, `PAPER` 같은 상수를 쓰지 않고 연결이 무엇을 받는지로 부른다. 실전 세션은 지수와 보유·목표 종목을 먼저 받고, 모의 세션은 실전에 다 들어가지 않은 종목을 받기 때문이다(Data.md 13.5). 모르는 `key`면 `실시간 시세 연결 하나`라고 쓰고 영향은 `이 연결로 받는 종목`으로 적는다. 연결은 수집 서비스가 저절로 다시 붙이므로(Data.md 13.4) 지금 할 일은 없다고 적고, 키가 거부되는 때처럼 저절로 낫지 않는 때를 위해 다음 거래일에도 같으면 키 설정을 보라고 적는다. 모든 연결이 조용하면 감시기가 `FEED_STALE`만 내므로 두 글이 겹치지 않는다.

**호출 한도.** 상태 확인은 실전 키의 REST 조회라 수집 서비스와 같은 앱키의 한도(초당 20건)를 함께 쓴다. 그래서 이 조회는 1초에 1건(`STATUS_CALL_INTERVAL`, 종목 하나에 2건이므로 2초)으로 늦추고, 하루 1,500종목 조회(`STATUS_DAILY_LIMIT`, REST 3,000건)를 넘으면 그날은 더 묻지 않는다. 수집의 REST 간격(60ms, 초당 약 16건)과 합쳐도 초당 18건 아래다. 보유 20종목이면 하루 39번 × 20 = 780종목 조회다. 접근 토큰은 수집 서비스의 토큰 파일(`<데이터 폴더>/services/collection/kis_token.json`, 8.5)을 함께 써 토큰을 따로 받지 않는다. 실전 세션을 열지 않으면(`ROBOFRAMEWORK_REALTIME_SESSIONS=paper`) 상태 확인은 하지 않고, 실시간 체결의 거래정지 표시와 시세 끊김만으로 본다.

**실패 처리.**

| 실패 | 처리 |
| --- | --- |
| 감시기를 만들거나 전날 값을 넣다 실패 | 로그와 `[실시간] <날짜> 장중 감시를 켜지 못했다: <예외 종류>. 호가 수집은 계속한다.`(하루 한 번). 그날은 감시 없이 수집한다. |
| 감시기나 `on_alerts`가 예외를 냄 | 수집기가 로그를 남기고 그날 기록의 오류 `watch`로 세며 계속한다(Data.md 15.9). 받기와 저장은 멈추지 않는다. |
| 보낼 함에 넣기 실패 | 위의 알림 넣기처럼 1분 뒤 다시 넣는다. |
| 상태 조회 실패(통신, 한도, 응답 모양) | 그 종목만 건너뛰고 다음 종목을 묻는다. `[실시간] <날짜> 보유 종목의 거래정지·하한가를 조회하지 못했다: <예외 종류>. 실시간 체결 감시는 계속한다.`(하루 한 번). 다음 확인 때 다시 묻는다. |
| 상태 확인 스레드 안의 그 밖의 예외 | 로그만 남기고 다음 확인 때 다시 한다. |
| 보유 종목 없음 | 감시기는 지수와 시세 끊김만 본다. 상태 조회를 하지 않는다. |
| 전날 값 없음 | 감시기가 `NO_REFERENCE`를 낸다(위의 글). 체결의 전일 대비로 기준가를 얻으면 하루 대비도 본다(Data.md 15.2). |
| 텔레그램 폴더 없음 | 감시를 켜지 않는다(로그 경고). |

- 감시를 끄면(`ROBOFRAMEWORK_INTRADAY_WATCH=off`) 감시기와 상태 확인 스레드를 만들지 않고 수집기를 전처럼 만든다.
- 확인하지 못한 것: 실제 장에서 감시와 알림이 오는 것, 두 컨테이너가 토큰 파일을 함께 쓸 때 만료 직후 두 쪽이 동시에 새 토큰을 받으려는 경우(하나는 한도 오류로 그 조회만 실패하고 다음 확인 때 다시 묻는다).

**띄우는 순서.** 2026-12-28의 첫 실시간 수집은 지금 떠 있는 판으로 한다. 이 판은 그날 수집이 끝난 뒤(15:40 뒤) 실시간 컨테이너만 다시 만든다. 장중에 다시 띄우면 수집은 15.3처럼 이어지지만 감시기는 그때부터 잰다.

```sh
docker compose --env-file .env -f deploy/compose.realtime.yaml -f deploy/compose.realtime.secrets.yaml up --build --detach --wait
docker compose --env-file .env -f deploy/compose.realtime.yaml logs --tail 50 realtime
```

## 16. Docker 정리

쓰지 않는 Docker 이미지와 오래된 빌드 캐시를 정한 때 정리하는 **호스트의 명령**이다(E628, E629). 컨테이너 안에서 돌지 않고, 어느 컨테이너에도 Docker 소켓을 붙이지 않는다(매매 컨테이너 포함). 구현은 [docker_cleanup](../../../src/roboframework/services/docker_cleanup.py)이고 docker CLI를 새 프로세스로 부른다. 이 컴퓨터의 crontab에 있는 옛 정리(이름 없는 이미지를 모두 지움)는 이 도구를 켠 뒤 사용자가 지운다(16.6).

```sh
uv run python -m roboframework.services docker-cleanup preview          # 무엇을 얼마나 지울지만 본다
uv run python -m roboframework.services docker-cleanup run              # 설정이 켜져 있으면 정리한다
uv run python -m roboframework.services docker-cleanup status --json    # 설정, 예약, 마지막 기록
uv run python -m roboframework.services docker-cleanup enable           # 설정을 켜고 예약을 건다
uv run python -m roboframework.services docker-cleanup disable          # 설정을 끄고 예약을 지운다
uv run python -m roboframework.services docker-cleanup apply            # 설정 파일대로 예약을 맞춘다(화면이 설정을 고친 뒤)
```

모든 명령은 `--json`이면 JSON 하나를 표준 출력에 쓴다(화면이 쓴다. 엔진 API와 화면은 다음 일이다). 종료 코드는 됨 `0`, docker나 systemctl이 없거나 실패함 `1`, 설정 파일이 틀렸거나 읽거나 쓸 수 없음(`OSError`) `2`다. 명령 해석은 [run_cli](../../../src/roboframework/services/docker_cleanup.py#run_cli)이고, docker와 systemctl은 [run_command](../../../src/roboframework/services/docker_cleanup.py#run_command)가 셸 없이 새 프로세스로 부른다. 결과는 [CommandResult](../../../src/roboframework/services/docker_cleanup.py#CommandResult), 실행 파일이 없으면 [CommandMissingError](../../../src/roboframework/services/docker_cleanup.py#CommandMissingError), 부를 수 없거나 실패하면 [CleanupError](../../../src/roboframework/services/docker_cleanup.py#CleanupError)(`1`)다. 글 출력의 크기는 [human_size](../../../src/roboframework/services/docker_cleanup.py#human_size)로 적는다(1000 단위, docker와 같은 표기).

### 16.1 지우는 것과 지우지 않는 것

| 지운다 | 조건 |
| --- | --- |
| RoboFramework가 만든 이름 없는 이미지 | 이름(저장소:태그)이 없고(`dangling`), 라벨 `org.roboframework.project=roboframework`가 있고, 어느 컨테이너도(멈춘 것 포함) 쓰지 않는 이미지. 다시 빌드해 이름을 잃은 옛 이미지가 이것이다. 라벨은 Dockerfile의 실행 단계(`runtime`)에 단다. `gpu`와 `collection` 단계는 `FROM runtime`으로 시작하므로 라벨이 그대로 물려져 두 이미지 모두 갖는다(3절). |
| 오래된 빌드 캐시 | 설정의 `build_cache.enabled`가 켜졌을 때만. `docker builder prune --force --filter until=<날수×24>h`로 정한 날수보다 오래 쓰지 않은 캐시만 지운다. **빌드 캐시는 프로젝트를 가릴 수 없어** 다른 프로젝트의 캐시도 함께 지워지므로 따로 켜야 한다. |

- **절대 지우지 않는 것**: 어느 컨테이너든(멈춘 것도) 쓰는 이미지, 이름 있는 이미지, 라벨이 없거나 다른 값인 이미지(다른 프로젝트), 볼륨, 컨테이너, 네트워크. `docker image prune`, `docker system prune`, 이미지 지우기의 `--force`를 쓰지 않는다.
- 고른 결과는 [CleanupPlan](../../../src/roboframework/services/docker_cleanup.py#CleanupPlan)(지울 [ImageEntry](../../../src/roboframework/services/docker_cleanup.py#ImageEntry)들과 쓰는 중이라 뺀 수)이다.
- 고르는 차례([plan_cleanup](../../../src/roboframework/services/docker_cleanup.py#plan_cleanup)): ① `docker image ls --all --no-trunc --quiet --filter dangling=true --filter label=org.roboframework.project=roboframework`로 후보를 받는다. ② `docker container ls --all --quiet --no-trunc`와 `docker container inspect --format '{{.Image}}' <ID>…`로 컨테이너가 쓰는 이미지를 뺀다. ③ `docker image inspect <ID>…`로 후보마다 이름(`RepoTags`)이 없고 라벨이 맞는지 다시 본다(필터가 틀려도 지우지 않게). ④ 정리할 때 `docker image rm <ID>`로 하나씩 지운다. `--force` 없이 지우므로 그 사이에 컨테이너가 쓰기 시작한 이미지는 Docker가 거절하고, 그 거절은 실패로 기록한다.
- 되찾은 크기: 이미지는 `docker image inspect`의 `Size` 합이라 층을 함께 쓰면 실제보다 클 수 있다(어림). 빌드 캐시는 `docker builder prune`이 마지막에 내는 `Total:` 줄(예: `Total:	1.2GB`)을 그대로 적는다. 미리 보기에서 빌드 캐시는 날수로 가린 크기를 알 수 없어 [build_cache_usage](../../../src/roboframework/services/docker_cleanup.py#build_cache_usage)가 `docker system df --format '{{json .}}'`의 전체 빌드 캐시 크기(`Size`)와 되찾을 수 있는 크기(`Reclaimable`)만 적는다.

### 16.2 설정 파일

[CleanupSettings](../../../src/roboframework/services/docker_cleanup.py#CleanupSettings), JSON 파일 `${XDG_CONFIG_HOME:-$HOME/.config}/roboframework/docker-cleanup.json`(바꾸려면 `ROBOFRAMEWORK_DOCKER_CLEANUP_SETTINGS`에 절대 경로). 자리는 [CleanupPaths](../../../src/roboframework/services/docker_cleanup.py#CleanupPaths)가 정한다. 파일이 없으면 기본값이다([load_settings](../../../src/roboframework/services/docker_cleanup.py#load_settings)). `enable`과 `disable`은 `enabled`만 바꿔 쓴다([save_settings](../../../src/roboframework/services/docker_cleanup.py#save_settings), 주인만 읽고 씀, 임시 파일에 써서 바꿈).

```json
{"enabled": false, "schedule": "weekly", "weekday": "sun", "time": "04:30", "build_cache": {"enabled": false, "older_than_days": 14}}
```

| 키 | 기본값 | 뜻 |
| --- | --- | --- |
| `enabled` | `false` | 정리를 켤지. 끄면 `run`은 docker를 부르지 않고 `꺼져 있어 정리하지 않았다`만 적고 `0`으로 끝난다. |
| `schedule` | `weekly` | `daily`나 `weekly` |
| `weekday` | `sun` | `weekly`일 때 요일(`mon`~`sun`) |
| `time` | `04:30` | 시각 `HH:MM`(컴퓨터의 시간대, 00:00~23:59). 숫자는 ASCII `0`~`9`만 받는다(`０５:３０`처럼 전각이나 다른 문자의 숫자는 systemd의 `OnCalendar`가 읽지 못하므로 틀린 값 `2`다). 수집과 매매가 쉬는 새벽이다. |
| `build_cache.enabled` | `false` | 빌드 캐시를 지울지(16.1) |
| `build_cache.older_than_days` | `14` | 이보다 오래 쓰지 않은 캐시만 지운다. 1 이상의 정수 |

- 모르는 키나 틀린 값은 그 키 이름을 담은 설정 오류(`2`)이고, 그때 예약을 바꾸지 않는다. 파일을 읽을 수 없거나(권한, 폴더) `enable`·`disable`이 쓰지 못해도 `2`다. `enable`이 설정을 쓰지 못하면 예약을 걸기 전으로 되돌린다(16.3).
- **설정이 깨져도 `disable`은 된다.** 깨진 파일은 고쳐 쓰지 않고(사람이 고친다) 예약만 지우며 `0`으로 끝난다. 출력의 `settings`는 `null`이고 `settings_error`에 까닭을 적는다. 설정이 깨져 있는 동안 `run`은 `2`로 끝나 정리하지 않는다.

### 16.3 예약: 사용자 권한의 systemd timer

예약은 **사용자 권한의 systemd timer**로 건다. crontab을 고르지 않은 까닭은, crontab은 한 파일에 모든 항목이 들어 있어 켜고 끌 때 남의 줄을 읽고 다시 써야 하기 때문이다. timer는 이 도구의 파일 두 개(`roboframework-docker-cleanup.service`, `roboframework-docker-cleanup.timer`)만 만들고 지우므로 남의 항목을 건드릴 일이 없다. 또 `Persistent=true`로 꺼져 있던 동안 놓친 정리를 켜질 때 한 번 하고, 출력이 사용자 저널(`journalctl --user -u roboframework-docker-cleanup`)에 남는다.

- 파일은 `${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/`에 쓴다([ScheduleFiles](../../../src/roboframework/services/docker_cleanup.py#ScheduleFiles)). 서비스는 `Type=oneshot`, `WorkingDirectory=<명령을 부른 폴더(저장소 루트)>`, `ExecStart=<이 가상 환경의 python> -m roboframework.services docker-cleanup run`이고, 켤 때의 설정 파일과 기록 파일 자리를 `Environment=`로 넘긴다(셸의 덮어쓰기 환경 변수가 timer에서도 같게). 타이머는 `OnCalendar=*-*-* HH:MM:00`(매일)이나 `OnCalendar=Sun *-*-* HH:MM:00`(매주)와 `Persistent=true`다.
- `enable`: 설정의 `enabled`를 켜고 두 파일을 쓴 뒤 `systemctl --user daemon-reload`, `systemctl --user enable --now roboframework-docker-cleanup.timer`를 부른다. 그 가운데 하나가 실패하면 아래처럼 예약을 되돌리고, 설정을 켜지 않고 `1`로 끝난다. `apply`는 설정이 켜져 있으면 같은 일(설정은 그대로)을, 꺼져 있으면 `disable`의 예약 지우기를 한다.
- **예약을 걸다 실패하면 되돌린다.** 쓰기 전에 두 파일의 내용을 바이트 그대로 읽어 두고(UTF-8이 아니어도 되돌린다, [UnitFiles](../../../src/roboframework/services/docker_cleanup.py#UnitFiles)), 파일 쓰기, `daemon-reload`, `enable --now` 가운데 하나가 실패하면 [Scheduler.restore](../../../src/roboframework/services/docker_cleanup.py#Scheduler.restore)로 그 전으로 돌린다. 종료 코드는 처음 실패의 것이다(systemctl이면 `1`, 파일을 쓰지 못한 `OSError`면 `2`). `enable`이 예약을 건 뒤 설정 파일을 쓰지 못했을 때(`2`)도 같이 돌린다.
  - 전에 예약이 없었으면: 이번에 쓴 두 파일을 지운다. 타이머 파일이 있으면 먼저 `systemctl --user disable --now roboframework-docker-cleanup.timer`를 부르고(`enable`은 되고 시작만 실패해 켜짐 링크가 남은 때를 치운다), 지운 뒤 `daemon-reload`를 부른다. 이 둘의 실패는 무시한다. 남는 것은 없다.
  - 전에 예약이 있었으면(`apply`로 시각을 바꾸거나 켜진 채 다시 `enable`): 두 파일을 전의 내용으로 다시 쓰고(전에 없던 쪽은 지운다) `daemon-reload`를 부른다. 켜짐 상태(`timers.target.wants`의 링크)는 건드리지 않으므로 전에 켜져 돌던 타이머는 전의 시각으로 계속 돈다. `apply`였으면 설정 파일은 이미 새 값이므로 설정과 예약이 다르고(`enable`이면 설정은 쓰지 않았으므로 전과 같다), `status`의 `installed`는 `true`다. 고친 뒤 `apply`를 다시 하면 맞는다.
  - 되돌리기도 실패하면(파일을 다시 쓰지 못함, `daemon-reload` 실패) 오류 글 끝에 `; rollback: <까닭>`을 붙인다. 그때 파일은 새 것이거나 반쯤 바뀌었을 수 있고, `daemon-reload`가 실패했으면 systemd는 마지막으로 읽은 정의를 쥐고 있다(다음 `daemon-reload`나 로그인 때 파일대로 읽는다). `disable`로 둘 다 치우고 다시 `enable`한다.
- `disable`: 설정의 `enabled`를 끄고, 타이머 파일이 있으면 `systemctl --user disable --now roboframework-docker-cleanup.timer`, 두 파일을 지우고 `systemctl --user daemon-reload`를 부른다.
- systemctl은 이 이름의 단위에만 부르고, 그 폴더의 다른 파일은 읽거나 바꾸지 않는다([Scheduler](../../../src/roboframework/services/docker_cleanup.py#Scheduler)).
- 로그아웃한 뒤에도 돌게 하려면 사용자가 한 번 `loginctl enable-linger $USER`를 한다(이 도구는 하지 않는다). Mac은 systemd가 없어 `enable`과 `apply`가 `1`로 끝난다(손으로 `run`을 부른다).

### 16.4 정리한 기록

[run_cleanup](../../../src/roboframework/services/docker_cleanup.py#run_cleanup)이 [CleanupLog](../../../src/roboframework/services/docker_cleanup.py#CleanupLog)에 적는다. `${XDG_STATE_HOME:-$HOME/.local/state}/roboframework/docker-cleanup.jsonl`에 `run` 한 번마다 한 줄을 덧붙인다(주인만 읽고 씀. 바꾸려면 `ROBOFRAMEWORK_DOCKER_CLEANUP_LOG`에 절대 경로).

```json
{"at": "2027-01-10T04:30:02+09:00", "status": "done", "images": [{"id": "sha256:…", "size": 6200000000}], "image_bytes": 6200000000, "build_cache": {"enabled": true, "older_than_days": 14, "reclaimed": "12.3GB"}, "failures": []}
```

- `status`: `done`(실패 없음), `partial`(일부 실패), `failed`(docker가 없거나 목록을 못 받음, 또는 다른 `run`이 돌고 있어 하지 않음), `disabled`(꺼져 있어 하지 않음).
- `failures`: `{"what": "image <ID>"|"build cache"|"docker"|"lock", "detail": <표준 오류의 마지막 줄>}`의 목록.
- 미리 보기는 기록하지 않는다. `status`는 마지막 줄을 함께 보인다.
- **`run`은 한 번에 하나만 돈다.** timer와 앱(엔진 API)이 같은 기록 파일로 `run`을 부르면 기록 파일 옆의 잠금 파일(`docker-cleanup.jsonl.lock`, 주인만 읽고 씀)에 `flock`을 건다([RunLock](../../../src/roboframework/services/docker_cleanup.py#RunLock)). 잠금은 기다리지 않는다. 이미 다른 `run`이 쥐고 있으면 docker를 부르지 않고(아무것도 지우지 않고) `status: "failed"`, `failures: [{"what": "lock", "detail": "another docker-cleanup run is in progress"}]`인 줄을 기록에 덧붙이고, 같은 줄을 출력하고 `1`로 끝난다(필드와 종료 코드의 뜻은 그대로다). 잠금은 커널이 프로세스와 함께 풀므로 쥔 프로세스가 죽어도 다음 `run`이 막히지 않고, 잠금 파일은 지우지 않고 다시 쓴다. 잠금 파일을 열 수 없으면 정리하지 않고 `{"error": <까닭>}`과 `1`이다. 꺼진 설정의 `run`도 잠금을 거친다. 설정이 깨져 `2`로 끝나는 `run`은 잠금 전에 끝난다.

### 16.5 상태와 설정 JSON

- `status --json`: `{"settings": <16.2의 모양>, "schedule": {"kind": "systemd-user", "installed": <두 파일이 있는지>, "unit": "roboframework-docker-cleanup.timer"}, "last": <16.4의 마지막 줄이나 null>, "settings_file", "log_file"}`. 설정이 깨진 채 `disable`했을 때만 `settings`가 `null`이고 `settings_error`가 붙는다(16.2).
- `preview --json`: `{"enabled", "images": [{"id", "size"}], "image_bytes", "skipped_in_use", "build_cache": {"enabled", "older_than_days", "total", "reclaimable"}}`. `enabled`는 설정의 켜짐이다. 꺼져 있으면 글 출력의 첫 줄이 `정리가 꺼져 있어 run은 아무것도 지우지 않는다(아래는 켰을 때 지울 것).`이다. `skipped_in_use`는 쓰는 중이라 뺀 수다. docker를 부를 수 없으면 `{"error": <까닭>}`과 `1`이다.
- `run --json`: 16.4의 그 줄.

### 16.6 리드가 돌리는 차례

1. 이미지를 다시 빌드해 라벨을 단다(라벨이 없는 옛 이미지는 이 도구가 지우지 않는다).
2. `docker-cleanup preview`로 지울 것을 본다.
3. 설정 파일에서 빌드 캐시를 켤지 정하고 `docker-cleanup enable`로 예약을 건다. `systemctl --user list-timers roboframework-docker-cleanup.timer`로 다음 때를 본다.
4. 옛 crontab 줄(이름 없는 이미지 정리)을 `crontab -e`로 지운다.

## 17. 엔진 API 띄우기

데스크톱 앱이 쓰는 엔진 API(EngineApi.md 4절, `python -m roboframework.api`)를 호스트에서 띄우는 방법이다. **앱이 띄우고 앱이 끈다.** 앱은 엔진 API를 직접 부르지 않고 [engine_api](../../../src/roboframework/services/engine_api.py)의 명령으로 띄운다. 이 명령이 띄우기 전에 엔진 API가 쓸 폴더가 매매 컨테이너의 폴더와 같은지 확인하고, 다르면 띄우지 않는다.

```sh
uv run --extra api python -m roboframework.services engine-api check [--env-file .env] [--port 8731] [--json]
uv run --extra api python -m roboframework.services engine-api run   [--env-file .env] [--port 8731] [--json]
```

### 17.1 사용자 권한의 systemd 서비스와 견주기

| | 앱이 띄움(고름) | 사용자 권한의 systemd 서비스 |
| --- | --- | --- |
| 떠 있는 때 | 앱을 켠 동안만. 화면이 없으면 부를 곳도 없다. | 늘. 쓰지 않는 동안에도 127.0.0.1의 포트와 토큰 파일이 열려 있다. |
| Mac | 같은 방법으로 된다. | systemd가 없어 따로 launchd를 만들어야 한다. |
| 설정 | 띄울 때마다 `.env`를 다시 읽고 매매 컨테이너와 견준다. | 단위 파일에 값을 박아 두므로 `.env`를 고치면 단위도 고쳐야 하고, 그 사이에 값이 어긋날 수 있다. |
| 토큰 | 띄울 때마다 새 토큰을 쓰고 끝낼 때 지운다(EngineApi.md 3.1절). | 서비스가 오래 살아 토큰이 오래 남는다. |
| 앱이 죽으면 | 앱이 정상으로 끝나면 `SIGTERM`으로 끈다. 갑자기 죽으면(강제 종료, 충돌) 엔진 API가 남고, 다음 실행의 `check`가 떠 있음(`0`, `running`)을 보고 새로 띄우지 않고 그것에 붙어 쓴다. | 남아 있다. |

이 표는 저장소에서 켠 앱의 것이다. 저장소가 없는 설치 앱은 엔진 API를 띄울 수 없어 따로 정한다([19절](#19-엔진-api를-앱과-따로-띄우기), 설계만).

앱을 끈 동안의 긴급 정지는 텔레그램 봇(14절)이 맡으므로, 엔진 API가 늘 떠 있을 까닭이 없다. 그래서 앱이 띄운다. 앱은 `engine-api run`을 자식 프로세스로 띄우고, 끌 때 `SIGTERM`을 보낸다. 엔진 API는 `SIGTERM`에 정상으로 끝나며 자기 토큰 파일을 지운다(EngineApi.md 4절). 이미 떠 있으면(`3`) 새로 띄우지 않고 그 API에 붙는다.

**사람이 끄는 방법.** 앱이 갑자기 죽어 남은 엔진 API는 번호를 보고 그 프로세스에만 `SIGTERM`을 보낸다. `pkill -f`는 같은 글이 든 다른 프로세스(그 명령을 친 셸 따위)까지 끌 수 있어 쓰지 않는다. `engine-api run`이 `exec`하므로 프로세스의 명령줄은 `python -m roboframework.api --host 127.0.0.1 --port <포트>`다. `SIGTERM`을 받으면 정상으로 끝나며 토큰 파일을 지운다. `SIGKILL`(`kill -9`)은 토큰 파일을 지우지 못하고 남기므로 쓰지 않는다.

```sh
pgrep -af 'roboframework.api --host 127.0.0.1'           # 남은 엔진 API의 번호와 명령줄을 본다(Mac은 pgrep -lf)
kill -TERM <번호>                                          # 위에서 본 엔진 API의 번호만 끈다
uv run --extra api python -m roboframework.services engine-api check   # 떠 있지 않음(ready)이면 꺼졌다
```

### 17.2 매매 컨테이너와 같은 폴더인지 확인

엔진 API의 계좌 폴더, 위험 관리 설정, 목표 폴더는 **매매 컨테이너가 붙인 바로 그 호스트 폴더**여야 한다. 다르면 화면의 긴급 정지가 매매 서비스가 보는 파일에 닿지 않는다. [plan_api](../../../src/roboframework/services/engine_api.py#plan_api)가 아래 차례로 정하고 확인한다.

1. **값을 읽는다.** Compose가 `--env-file .env`로 매매 컨테이너를 띄울 때와 같은 차례로, 셸의 환경 변수가 있으면 그것을, 없으면 환경 변수 파일([read_env_file](../../../src/roboframework/services/engine_api.py#read_env_file), 9절과 같은 읽기)의 값을 쓴다.

   | 엔진 API의 환경 변수 | 정하는 값 |
   | --- | --- |
   | `ROBOFRAMEWORK_TRADING_DIR`(꼭) | `ROBOFRAMEWORK_TRADING_DIR` |
   | `ROBOFRAMEWORK_RISK_SETTINGS` | `ROBOFRAMEWORK_RISK_DIR`/`ROBOFRAMEWORK_RISK_SETTINGS_NAME`(기본 `risk.toml`). 매매 컨테이너의 `/risk/<이름>`과 같은 파일 |
   | `ROBOFRAMEWORK_TARGETS_DIR` | `ROBOFRAMEWORK_TARGETS_DIR` |
   | `ROBOFRAMEWORK_DATA_DIR` | `ROBOFRAMEWORK_DATA_DIR` |
   | `SUPABASE_URL`, `ROBOFRAMEWORK_SECRETS_FILE`, `ROBOFRAMEWORK_SECRETS_KEY_FILE`, `ROBOFRAMEWORK_SUPABASE_SESSION` | 같은 이름의 값(있을 때만) |
   | `ROBOFRAMEWORK_JOURNAL_DIR`, `ROBOFRAMEWORK_ALLOCATION_DIR`, `ROBOFRAMEWORK_HOLDOUT_DIR`, `ROBOFRAMEWORK_ALLOCATION_TRIAL`, `ROBOFRAMEWORK_RESEARCH_SETTINGS`, `ROBOFRAMEWORK_CONFIRMATION_DIR`, `ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR`, `ROBOFRAMEWORK_AGENTS_DIR` | 같은 이름의 값(있을 때만). 끝의 `ROBOFRAMEWORK_AGENTS_DIR`은 에이전트 화면(EngineApi.md 2.26)이 읽는 에이전트 폴더이고, 없으면 그 화면만 설정 안 됨이다. 나머지는 모델 관리 화면이 실험 기록을 읽는 데 쓴다(EngineApi.md 2.17. 연구 설정과 확인 장부 둘은 후보의 한눈 보기 2.17.1만 읽는다. 장부 폴더를 만드는 차례는 17.4, [실험 설계 5.7](Experiments.md#57-모델-관리-화면이-읽을-자료)). 목표 폴더는 위의 `ROBOFRAMEWORK_TARGETS_DIR`로 이미 넘긴다. 없으면 넘기지 않고 멈추지도 않으며, 엔진 API가 기본값을 쓴다. 엔진 API가 꼭 쓰는 것은 `ROBOFRAMEWORK_JOURNAL_DIR`뿐이라 그것을 넘기지 않을 때 `warnings`에 모델 관리 화면이 실험 기록을 읽지 못한다고 적는다. 이 폴더들은 매매 컨테이너와 견주지 않는다(매매 컨테이너에 붙이지 않는다). **이 여덟은 틀려도 엔진 API를 막지 않는다**: 셸과 환경 변수 파일의 값이 다르거나, 폴더나 파일이 절대 경로가 아니거나 실제로 없거나, 운용 시도 번호가 양의 정수가 아니면 그 값만 빼고(셸에서 물려받은 값도 넘기지 않는다) `warnings`에 까닭을 적는다. 막으면 이 화면들 때문에 앱의 긴급 정지까지 못 쓰기 때문이다. 아래의 `2`와 `5`는 이 여덟에는 해당하지 않는다. |
   | `ROBOFRAMEWORK_COLLECTION_SECRETS_FILE`, `ROBOFRAMEWORK_TRADING_SECRETS_FILE`, `ROBOFRAMEWORK_TELEGRAM_SECRETS_FILE`, `ROBOFRAMEWORK_REALTIME_SECRETS_FILE` | 같은 이름의 값(있을 때만). 서비스마다 나눈 키 저장 파일의 **경로**다(4.1.2, 비밀 값이 아니다). 키 화면의 `split-secrets`가 서비스가 읽는 바로 그 자리에 파일을 만들게 넘긴다. 넘기지 않으면 엔진 API는 기본 경로를 쓴다. 파일은 아직 없어도 된다. 위의 여덟처럼 틀려도 막지 않는다: 셸과 값이 다르거나 절대 경로가 아니면 빼고 `warnings`에 적는다. |

   - 키의 값은 넘기지 않는다. 엔진 API는 키를 키 저장소에서 읽는다. 위 표 밖의 환경 변수 파일 줄은 읽기만 하고 넘기지 않는다.
   - 경로는 `~`를 홈 폴더로 바꾸고 절대 경로여야 한다. 계좌 폴더가 없거나 절대 경로가 아니거나 폴더가 없으면 설정 오류(`2`)다.
   - 셸과 환경 변수 파일에 같은 이름이 둘 다 있고 값이 다르면 멈춘다(`5`, 모델 화면과 에이전트 화면만 쓰는 여덟과 나눈 키 파일 경로 넷은 빼고 경고만). 사람이 셸에서 Compose를 부르면 셸의 값으로 컨테이너가 뜨므로, 어느 쪽이 매매 컨테이너의 값인지 알 수 없다. 셸에 `ROBOFRAMEWORK_RISK_SETTINGS`가 있는데 위에서 정한 파일과 다를 때도 같다.
   - 위험 관리 폴더를 정하지 않았으면 띄우되 경고한다. 긴급 정지가 듣지 않는다(매매를 돌리지 않는 개발용 컴퓨터).
2. **매매 컨테이너와 견준다.** 도는 것뿐 아니라 멈췄거나 만들어지기만 한 것도 견준다. `docker compose start`, 컨테이너의 재시작 정책(`unless-stopped`), Docker 데몬의 재시작은 컨테이너를 **만들 때의 폴더 그대로** 되살리기 때문이다. `docker container ls --all --quiet --no-trunc --filter label=com.docker.compose.project=roboframework-trading --filter label=com.docker.compose.service=trading`로 매매 컨테이너를 모두 찾고, 하나씩 `docker container inspect`로 상태(`State.Status`), 붙인 폴더(`Mounts`)와 경로를 담은 환경 변수 두 줄(`ROBOFRAMEWORK_TRADING_DIR`, `ROBOFRAMEWORK_RISK_SETTINGS`)만 읽는다(다른 환경 변수와 키는 읽지 않는다). 컨테이너의 `/trading`, `/targets`, `/risk`의 호스트 폴더와 위험 관리 파일 이름이 1의 값과 같은지 실제 경로(`realpath`)로 견준다. 하나라도 다르거나 1에 없으면 멈춘다(`5`). `/data`가 다르면 경고만 한다(긴급 정지와 상관없다). 경로가 같아도 정지가 닿지 않는 때가 있어 [17.5](#175-정지가-매매에-닿는지-끝까지-보기)까지 이어서 본다.

   | docker의 상태 | 처리 |
   | --- | --- |
   | 매매 컨테이너가 있고(돌든 멈췄든) 폴더가 같음 | 띄운다(`container`가 `running` 또는 `stopped`). |
   | 매매 컨테이너가 있는데 폴더가 다름(멈춘 것 포함) | 멈춘다(`5`). 멈춘 컨테이너도 되살아나면 옛 폴더를 본다. `compose up`으로 다시 만들거나 `compose down`으로 지운 뒤 다시 확인한다. |
   | 매매 컨테이너가 없음 | 띄운다. 컨테이너를 새로 만드는 것은 `compose up`뿐이고, 그때 같은 환경 변수 파일의 값으로 만든다. |
   | docker가 없음 | 띄운다. 매매 컨테이너가 있을 수 없다. |
   | Docker 데몬이 꺼짐(`Cannot connect to the Docker daemon`) | 띄우되 `warnings`에 견주지 못했다고 적는다. Docker가 켜지면 옛 폴더로 만든 매매 컨테이너가 재시작 정책으로 되살아날 수 있다. |
   | 그 밖에 docker가 실패함(권한 없음 등) | 멈춘다(`5`). 매매 컨테이너가 돌고 있을 수 있는데 견줄 수 없다. |

   - **확인은 이 명령을 부를 때만 한다.** 엔진 API가 떠 있는 동안 매매 컨테이너가 다시 만들어지거나 되살아나도 엔진 API는 모른다. 그래서 앱은 띄우기 전과, 엔진 API가 떠 있는 동안 5분마다 `engine-api check`를 다시 부른다(리드의 지시. 앱이 결과를 어떻게 보이는지는 desktop의 몫이다). 폴더를 견주는 것이 3보다 먼저이므로, 이미 떠 있어도 폴더가 다르면 `5`(`mismatch`)를 낸다.
3. **이미 떠 있는지 본다.** 토큰 파일(기본 `<계좌 폴더>/api/token`, EngineApi.md 4절)의 잠금 파일 `<토큰 파일>.lock`을 잠글 수 없으면 같은 토큰 파일의 엔진 API가 떠 있다. 잠금 파일이 없으면 만들지 않는다.
4. **포트를 본다.** 떠 있지 않은데 `127.0.0.1:<포트>`에 묶을 수 없으면 남이 쓰는 것이다(`4`).

### 17.3 명령과 종료 코드

[run_cli](../../../src/roboframework/services/engine_api.py#run_cli)가 해석한다.

| 종료 코드 | `check` | `run` |
| --- | --- | --- |
| `0` | 띄울 수 있음, 또는 이미 떠 있음 | 엔진 API가 정상으로 끝남(엔진 API의 종료 코드) |
| `2` | 설정 오류(계좌 폴더 없음, 절대 경로 아님, 환경 변수 파일을 읽을 수 없음) | 같음 |
| `3` | 쓰지 않음 | 이미 떠 있어 띄우지 않음 |
| `4` | 포트를 남이 씀 | 같음 |
| `5` | 매매 컨테이너(멈춘 것 포함)와 다르거나 견줄 수 없음. 이미 떠 있어도 폴더가 다르면 `3`이나 `0`보다 먼저 낸다. | 같음. 띄우지 않는다. |

- **실전의 자리는 아직 보지 않는다.** 실전을 켤 때(켜는 차례의 10단계) `check`가 실전의 자리가 모자라면 `5`로 알리되 `run`은 띄우게 만든다. 실전의 자리가 틀렸다고 모의를 보는 앱과 엔진의 정지까지 잃지 않게 하기 위해서다.
- `run`은 확인이 되면 1의 환경 변수를 더한 환경으로 `python -m roboframework.api --host 127.0.0.1 --port <포트>`를 같은 프로세스에서 실행한다(`exec`). 그래서 앱이 띄운 프로세스가 곧 엔진 API이고, `SIGTERM`이 바로 닿는다. `--extra api`의 묶음이 없으면 엔진 API가 오류로 끝난다.
- `--json`이면 띄우기 전에 아래의 JSON 한 줄을 쓴다. 글이면 첫 줄에 상태를, 할 일이 있으면 둘째 줄에 `-> <할 일>`을 쓴다(9절의 `engine_api`가 이 두 줄을 읽는다). `run`은 `.env`의 절대 경로를 `ROBOFRAMEWORK_ENGINE_ENV_FILE`로 넘기고, 자기 파이썬이 `current` 링크를 거친 것이면 그 링크만 푼다(19.2, 19.4).
- JSON에는 아래의 칸 말고도 `stop_reach`와 `findings`가 있다(17.5).
- `check --show-passed`는 JSON에 `passed`를 더한다. 엔진 API가 받을 환경 변수와, 넘기지 않아 기본 자리로 정해지는 경로(키 저장소, 열쇠, 세션, Docker 정리의 설정·기록, 단위 폴더)다. 까는 도구가 두 환경을 견줄 때 쓴다(19.3). 우리가 아는, 키가 아닌 이름(`KNOWN_NAMES`)만 값을 내고, 키나 모르는 이름은 있다는 것만 적는다.

```json
{"state": "ready", "port": 8731, "token_file": "/home/me/RoboFramework/private/trading/api/token",
 "settings": {"trading_dir": "…", "risk_settings": "…/risk.toml", "targets_dir": "…", "data_dir": "…"},
 "container": "running", "problems": [], "warnings": []}
```

- `state`: `ready`(띄울 수 있음), `running`(이미 떠 있음), `bad_settings`, `mismatch`, `port_in_use`.
- `container`: `running`(도는 컨테이너와 같음을 확인), `stopped`(멈췄거나 만들어지기만 한 컨테이너와 같음을 확인), `not_running`(컨테이너가 없음), `no_docker`, `daemon_off`, `unreachable`, `unverified`(컨테이너는 있으나 정지가 닿는지 끝까지 보지 못함, 17.5).
- `problems`는 멈춘 까닭, `warnings`는 띄우되 알릴 것(위험 관리 폴더 없음, 데이터 폴더가 다름, Docker가 꺼져 견주지 못함, 시도 기록 폴더 없음)이다. 키의 값은 넣지 않는다.

### 17.4 첫 확인 앞에 빈 장부 폴더 만들기

후보의 한눈 보기(EngineApi.md 2.17.1)는 폴더가 없는 장부를 "기록이 없음"이 아니라 "읽지 못함"으로 본다. 경로를 잘못 적은 것과 가릴 수 없기 때문이다. 그러면 그 장부에 기대는 할 일이 나오지 않는다. 그래서 첫 확인을 돌리기 앞에 사람이 빈 폴더 셋을 만든다. 명령이 저절로 만들지 않는다.

1. **이미 있는지 먼저 본다.** 확인이나 잠근 시험을 한 번이라도 돌렸으면 그때 준 폴더를 그대로 쓰고 새로 만들지 않는다. 새 빈 폴더를 주면 지난 기록과 쓴 횟수를 모르게 된다. 1층 확인 장부는 `ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR`(18.7의 6)과 같은 폴더다.
2. 없는 것만, 에이전트의 회차가 받는 폴더(18.4)들의 밖에 만든다. `-p`를 붙이지 않는다. 이미 있거나 앞 경로가 틀리면 멈추게 하기 위해서다.

   ```sh
   mkdir -m 700 <1층 확인 장부의 절대 경로>
   mkdir -m 700 <2층 확인 장부의 절대 경로>
   mkdir -m 700 <홀드아웃 장부의 절대 경로>
   ```

3. `.env`에 같은 경로를 적는다. 세 경로는 서로 달라야 한다.

   | 변수 | 장부 |
   | --- | --- |
   | `ROBOFRAMEWORK_CONFIRMATION_DIR` | 1층 확인 |
   | `ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR` | 2층 확인 |
   | `ROBOFRAMEWORK_HOLDOUT_DIR` | 모든 층의 홀드아웃(잠근 시험) |

4. `engine-api check`의 `warnings`에 이 이름들이 없는지 보고, 앱의 엔진 API를 껐다가 다시 띄운다. 떠 있는 엔진 API는 옛 값을 쓴다.
5. 확인과 잠근 시험의 명령에도 같은 폴더를 준다. 어느 장부든 빈 것에 처음 적는 명령에는 `--new-ledger`가 있어야 한다. 기록이 있는 줄 알았던 장부에서 이 말을 요구받으면 폴더가 틀린 것이니 멈춘다.

- 이 변수들이 `.env`에 있으면 에이전트의 회차를 손으로 부를 때 거절된다. 18.7처럼 `env -u`로 빼고 부른다. 예약된 회차에는 넘기지 않으므로(18.4) 상관없다.

### 17.5 정지가 매매에 닿는지 끝까지 보기

붙인 폴더의 경로와 위험 관리 파일의 이름만 견주면, 정지가 매매에 닿지 않는 다음 때에도 같다고 나온다. 그래서 코드 [mount_reach](../../../src/roboframework/services/mount_reach.py)가 끝까지 본다. 컨테이너에서 읽은 것([ContainerView](../../../src/roboframework/services/mount_reach.py#ContainerView), 틀은 [inspect_template](../../../src/roboframework/services/mount_reach.py#inspect_template), 읽기는 [parse_inspected](../../../src/roboframework/services/mount_reach.py#parse_inspected)이고 안 되면 [InspectError](../../../src/roboframework/services/mount_reach.py#InspectError))과 호스트의 것([HostView](../../../src/roboframework/services/mount_reach.py#HostView))을 [reach_problems](../../../src/roboframework/services/mount_reach.py#reach_problems)가 견준다.

| 경로만 보면 놓치는 때 | 왜 닿지 않나 | 결과(`code`) |
| --- | --- | --- |
| 매매 컨테이너에 `/risk`나 `/trading`이 붙어 있지 않음 | 견줄 것이 없어 넘어간다 | 다름(`risk_mount_missing`, `trading_mount_missing`) |
| 컨테이너의 `ROBOFRAMEWORK_RISK_SETTINGS`가 `/other/risk.toml` | 파일 이름만 같다 | 다름(`risk_settings_differs`) |
| `halt_file`이 절대 경로 | 호스트와 컨테이너에서 같은 글이 다른 자리를 가리킨다 | 다름(`halt_outside_risk`) |
| `halt_file`이 `../HALT` | 컨테이너에서는 `/HALT`라 호스트의 파일이 보이지 않는다 | 다름(`halt_outside_risk`) |
| `halt_file`이 `sub/HALT`인데 `/risk/sub`에 다른 것이 붙음 | 컨테이너는 붙인 쪽을 본다 | 다름(`halt_shadowed`) |
| 도는 동안 호스트의 폴더를 옮기고 같은 이름으로 새로 만듦 | 컨테이너는 옮겨 간 옛 폴더를 계속 본다. `docker inspect`의 경로는 그대로다 | 다름(`folder_replaced`) |

**같다고 하는 조건.** 매매 컨테이너마다 아래를 모두 확인해야 한다. 하나라도 어긋나면 다름, 볼 수 없으면 모름이다.

1. `/trading`과 `/risk`가 `bind`로 붙어 있고 호스트 폴더가 17.2의 1에서 정한 것과 실제 경로가 같다.
2. 컨테이너의 `ROBOFRAMEWORK_TRADING_DIR`은 `/trading`, `ROBOFRAMEWORK_RISK_SETTINGS`는 온 경로가 `/risk/<위험 관리 파일 이름>`이다. `inspect`에서 이 두 줄만 읽는다.
3. 호스트의 위험 관리 파일을 엔진과 같은 코드(`load_settings`가 쓰는 것)로 읽는다. `halt_file`은 없거나(기본 `HALT`) 상대 경로이고 `..`이 없어야 한다. 그래야 두 쪽 모두 `/risk` 안의 같은 자리다. 위험 관리 파일과, `/risk` 아래에서 정지 파일까지의 어느 이름도 심볼릭 링크가 아니어야 한다(`halt_symlink`). 링크는 호스트와 컨테이너에서 다른 곳으로 풀린다.
4. 컨테이너에서 위험 관리 파일과 정지 파일의 경로를 덮는 가장 깊은 붙임이 `/risk`다. `Mounts`뿐 아니라 `HostConfig.Tmpfs`도 본다. `tmpfs`로 붙인 것은 `Mounts`에 나오지 않는다(시험용 컨테이너로 확인).
5. `State.Pid`가 0이 아닌 컨테이너(도는 것과 잠시 멈춘 것)면 **실제로 붙은 것**을 본다. 상태의 이름으로 가르지 않는다. 잠시 멈춘(`paused`) 것도 풀리면 붙은 그대로 이어서 돈다. 먼저 `/proc/<번호>/cgroup`에 그 컨테이너의 번호가 있는지 본다. 없으면 다른 데몬의 프로세스 번호로 남의 프로세스를 보는 것이므로 모름이다. `State.Pid`로 `/proc/<번호>/root` 아래의 `/trading`, `/risk`, 위험 관리 파일, 정지 파일의 바로 위 폴더를 `stat`해 장치와 inode가 호스트의 것과 같은지 견준다. 정지 파일이 호스트에 있으면 그것도 같아야 한다. 읽기만 하고 컨테이너 안에서 명령을 돌리지 않는다. 앞뒤로 `State.Pid`와 `State.StartedAt`을 읽어 그 사이에 컨테이너가 바뀌었으면 처음부터 한 번 다시 하고, 또 바뀌면 모름이다.

5는 시험용 컨테이너로 확인했다: 폴더를 옮기고 새로 만들면 `inspect`의 경로는 같은데 inode가 달라지고, 안에 덮어 붙인 `tmpfs`도 드러난다. 컨테이너의 사용자가 이 명령의 사용자와 다르면 `/proc`을 볼 권한이 없다. 그때는 모름(`mounts_unreadable`)이다. 정지 파일은 그 사이에 걸리거나 풀릴 수 있어 다르면 한 번 더 본다. `.env`의 `ROBOFRAMEWORK_COLLECTION_USER`를 이 사용자의 번호로 맞추면(18.7의 1) 볼 수 있다. Docker 데몬이 이 컴퓨터의 것이 아니면(`DOCKER_HOST`가 다른 컴퓨터, 가상 머신 안의 데몬, Mac의 Docker Desktop) `cgroup`에 그 번호가 없거나 `/proc`이 없으므로 모름이다. 주소의 글로 짐작하지 않는다. 프로세스가 없는(`State.Pid`가 0) 컨테이너는 켜질 때 경로로 다시 붙으므로 1~4까지만 본다.

**남는 한계.** 확인한 뒤에 바뀐 것은 다음 확인까지 모른다. 그래서 앱은 정지를 보낸 뒤에 다시 묻고, 그때는 5가 정지 파일 자체를 견준다.

**출력.** 17.3의 JSON에 칸 둘이 더 있다. 있던 칸은 그대로다.

```json
{"state": "mismatch", "stop_reach": "no", "findings": [{"code": "halt_outside_risk", "reach": "no"}],
 "container": "running", "problems": ["…"], "warnings": []}
```

- `findings`는 까닭의 `code`와 그 뜻(`no` 다름, `unknown` 모름)이다. 글(`problems`)을 읽어 가르지 않게 하기 위해서다.
- `stop_reach`: 하나라도 `no`면 `no`, 아니고 하나라도 `unknown`이면 `unknown`, 매매 컨테이너가 하나 이상이고 모두 통과했을 때만 `yes`다.

| `reach` | `code` | 종료 코드 |
| --- | --- | --- |
| `no` | 위 표의 `code`, `halt_symlink`, 그리고 `trading_differs`, `risk_differs`(경로가 다름. 1에 값이 없는 것 포함) | `5` |
| `unknown` | `shell_conflict`(셸과 `.env`의 값이 다름), `docker_unreachable` | `5`(지금과 같음) |
| `unknown` | `risk_settings_unreadable`(망가진 동안에는 매매도 모든 주문을 거부한다. 정지 파일의 자리를 볼 권한이 없는 것 포함), `mounts_unreadable` | `0`, 경고. `container`는 `unverified`다 |
| `unknown` | `no_container`, `no_docker`, `daemon_off`, `no_risk_settings` | `0`(지금과 같음) |

- `/targets`가 다르면 지금처럼 `5`이고 `code`는 `targets_differs`다. 정지와 상관없으므로 `reach`는 바꾸지 않는다(`null`).
- `container`의 새 값 `unverified`는 컨테이너는 있으나 끝까지 보지 못했다는 뜻이다. 지금의 개발용 앱은 `running`과 `stopped`만 "같다"로 보므로, 앱을 고치지 않아도 "확인하지 못했다"로 보인다. 사람이 읽는 글에는 "긴급 정지가 매매 컨테이너에 닿는지 끝까지 확인하지 못함"이라고 쓰고, 9절의 확인은 이 글을 `warning`으로 옮긴다.
- 견줄 컨테이너가 없는데 `halt_file`이 조건 3을 어기면 경고한다. 컨테이너를 만들면 닿지 않을 설정이기 때문이다. 막지는 않는다.

## 18. 에이전트 예약

에이전트([에이전트 설계](EngineAgents.md))를 정한 때 저절로 돌리는 **호스트의 사용자 권한 systemd timer**다(M5-T4). 컨테이너 안에서 돌지 않고, Docker 소켓을 쓰지 않는다. 무엇을 언제 돌리는지는 에이전트 설계 7절과 10절의 7단계가 정하고, 이 절은 그것을 단위 파일과 부르는 명령으로 옮기는 infra 몫이다. 구현은 [agent_schedule](../../../src/roboframework/services/agent_schedule.py)이다.

- **켜는 것은 리드가 사용자에게 알린 뒤 한다(18.7).** 이 도구를 만든 것만으로는 아무것도 켜지지 않는다. `agents install --dry-run`은 쓸 파일과 부를 명령만 보이고 아무것도 쓰지 않는다.
- 에이전트마다의 멈춤 파일(`python -m roboframework.agents stop`, 에이전트 설계 2.7)은 그대로다. 이 절의 `agents stop`은 예약과 도는 프로세스를 멈추는 것이고, 둘은 함께 쓸 수 있다.

### 18.1 예약표

시각은 모두 한국 시각이다. 타이머의 `OnCalendar`에 시간대 `Asia/Seoul`을 붙이므로 컴퓨터의 시간대와 상관없다(systemd 241부터). 예약은 [AgentJob](../../../src/roboframework/services/agent_schedule.py#AgentJob)의 목록 [JOBS](../../../src/roboframework/services/agent_schedule.py#JOBS)이고, 단위 이름은 [UNIT_PREFIX](../../../src/roboframework/services/agent_schedule.py#UNIT_PREFIX)를 붙인 `roboframework-agent-<이름>.service`와 `.timer`다. 이름으로 예약을 찾는 것은 [job_named](../../../src/roboframework/services/agent_schedule.py#job_named)이고, 모르는 이름이면 `ValueError`다.

| 이름 | 부르는 모듈 | 때(한국 시각) | 한 번의 한도(`RuntimeMaxSec`) | 까닭 |
| --- | --- | --- | --- | --- |
| `collect` | `roboframework.agents.collect_run` | 매일 17:10, 19:10 | 1시간 | 무료 LLM의 하루 수가 새로 세지는 17시(태평양 시각 자정) 뒤 한 번, 두 시간 뒤 한 번. 둘째는 첫째가 하루 수나 오류로 멈춘 몫을 잇는다. |
| `convert` | `roboframework.agents.convert` | 매일 19:40 | 1시간 | 둘째 수집이 실행 하나의 한도(`wall_seconds` 30분) 안에 끝난 뒤 |
| `model` | `roboframework.agents.model_round` | 개장일 20:30, 휴장일(주말 포함) 09:30 | 1시간 | 개장일은 변환 뒤, 실행기의 밤 창(21:00) 앞. 휴장일은 아침에 돌려 그날 낮의 창(10:00)에 맞춘다. 두 때 모두 타이머는 매일 부르고, 부르는 명령이 휴장일 파일로 그날이 그 때의 날인지 보아([AgentJob.runs_on](../../../src/roboframework/services/agent_schedule.py#AgentJob.runs_on)) 아니면 `skipped: day`로 끝난다. 꺼져 있으면(`model_agent`) 회차가 스스로 건너뛰고 그 까닭을 적는다(에이전트 설계 17.10). |
| `execute` | `roboframework.agents.execute` | 매일 10:05부터 23:05까지 매시, 00:05 | 12시간 30분 | 제안 실행기는 계산 창(에이전트 설계 16.6) 밖이면 바로 끝나고, 이미 돌고 있으면(`locks/execute.lock`) `busy`로 끝난다. 그래서 창이 열리는 때(휴장일 10:00, 개장일 밤 21:00)와 그 뒤 매시에 부르면 창 안에서 새 제안이 생겨도 한 시간 안에 시작한다. 개장일 밤 4시간과 휴장일 12시간은 실행기가 설정(`compute_hours_trading_night`, `compute_hours_holiday`, S69)으로 지킨다. |
| `trade` | `roboframework.agents.trade_round` | **매주 월요일 18:25** | 40분 | 학습이 없는 운용 설정을 제안하는 회차([에이전트 설계 18.13](EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차)). 아래 "운용 제안 회차의 때". 처음에는 꺼져 있어(`trade_agent`) 회차가 `off`로 쉰다. |
| `retrain-evening` | `roboframework.agents.retrain evening` | 매일 18:10 | 2시간 35분 | 다시 학습의 저녁 살핌. 아래 `retrain`과 함께 깐다(18.9) |
| `retrain` | `roboframework.agents.retrain night` | 매일 20:55 | 5시간 5분 | **에이전트가 아니고, 폴더를 주었을 때만 까는 믿는 코드의 살핌**이다(18.9). 까지 않으면 이 표는 앞과 같다. |
| `quiet` | (멈춤만) | 매일 07:00 | — | 07:00에 이 표의 서비스들을 멈춘다(18.2). |

- **운용 제안 회차의 때.** LLM을 많아야 두 번 부르는 가벼운 일이지만, 기록을 읽어 보기를 만들므로 다른 회차나 무거운 계산과 겹치지 않는 자리에 둔다.
  - **월요일**: 한 주의 몫을 월요일부터 일요일까지로 센다. 첫날에 내면 그 주의 실행기의 밤 창(그날 21:00부터)과 주말 창이 모두 남아 제안이 그 주 안에 돈다. 주말은 숙제가 학습을 돌리는 창(토 01:00~일 22:00)이라 피했다.
  - **18:25**: 첫 수집이 한도까지 돌아도 끝난 뒤(18:10)이고, 이 회차가 한도(40분)까지 돌아도 끝내는 여유까지 19:07이라 둘째 수집(19:10) 앞에 끝난다. 모델 회차(20:30, 휴장일 09:30), 저녁 수집(20:30), 매매 준비(07:00~09:10), 장중과 장 마감 뒤의 일(16:00)과 떨어져 있다. 휴장일인 월요일에는 실행기의 낮 창(10:00~22:00)과 겹칠 수 있다. 회차는 계산 잠금을 쥐지 않고 무거운 계산도 하지 않는다.
  - **재학습의 18:10과 비키기**: [다시 학습 설계 3.1](EngineRetrain.md#31-차례의-표)이 매일 18:10의 살핌을 잡아 두었다. 개장일에는 함께 굴리기, 달의 첫 거래일에는 판정이 돌고 저마다 10여 분으로 어림한다. 예약은 `retrain-evening`이다(18.9). 그래서 이 회차를 18:20이 아니라 15분 뒤인 18:25에 둔다. 더 늦추면 둘째 수집과 겹친다. 살핌이 15분을 넘겨 겹쳐도 이 회차는 계산 잠금을 쥐지 않고 무거운 계산도 하지 않아 서로 막지 않는다. 켠 뒤 걸린 시간을 재고, 15분을 자주 넘으면 두 때를 다시 정한다. 20:55의 살핌과는 떨어져 있다.
  - 유료 등급의 LLM만 쓰므로 무료의 하루 수가 새로 세지는 17시와는 상관없다.
  - 놓친 주(컴퓨터가 꺼져 있음)는 건너뛰고 다음 월요일에 한다. 답을 받지 못한 주도 같다. 그 주에 다시 하려면 사람이 손으로 부른다(18.7의 7).
  - **쉬는 것은 실패가 아니다.** 꺼짐(`off`), 고정한 목록이 없음(`lists_missing`) 등으로 쉬면 회차가 종료 코드 `0`으로 끝나 단위가 실패로 남지 않는다. 까닭은 `runs/trade/skipped.jsonl`에 적히고, 주간 요약에는 `off`가 아닌 것만 `건너뛴 trade 회차: 고정한 목록이 없음 1번`처럼 보인다.
- 이 표의 때는 [fire_times](../../../src/roboframework/services/agent_schedule.py#fire_times)`(job, day)`가 셈하고, 단위 파일의 `OnCalendar`는 [AgentJob.on_calendar](../../../src/roboframework/services/agent_schedule.py#AgentJob.on_calendar)가 같은 목록에서 만든다(둘이 어긋나지 않게).
- 같은 이름의 서비스가 아직 돌고 있으면 타이머가 다시 시작하지 않는다(systemd는 이미 켜진 단위를 다시 띄우지 않음). 서로 다른 이름끼리는 겹칠 수 있다. 수집, 변환, 회차는 LLM을 부를 뿐 무거운 계산이 아니고, 무거운 계산은 실행기와 숙제뿐이며 둘은 18.3의 잠금 하나로 겹치지 않는다.
- GPU는 쓰지 않는다. 단위 파일에 GPU를 주는 설정이 없고, 실행기는 자식에게 `ROBOFRAMEWORK_DEVICE=cpu`, `CUDA_VISIBLE_DEVICES=`를 넘긴다(에이전트 설계 16.5).

### 18.2 놓친 회차와 막는 때

- **놓친 회차는 몰아 돌지 않는다.** 타이머는 `Persistent=false`라 컴퓨터가 꺼져 있던 동안의 회차를 켜진 뒤 돌리지 않는다. 잠자기에서 깨어날 때 systemd가 지난 회차를 한 번 부르는 일도 있으므로, 부르는 명령([run_job](../../../src/roboframework/services/agent_schedule.py#run_job))이 지금이 정한 때에서 [GRACE](../../../src/roboframework/services/agent_schedule.py#GRACE)(20분) 안인지 [due_slot](../../../src/roboframework/services/agent_schedule.py#due_slot)으로 다시 보고, 아니면 부르지 않고 `skipped: late`를 한 줄 적고 `0`으로 끝난다. 그래서 놓친 회차는 다음 정한 때에 한 번만 돈다(수집이면 19:10, 실행기면 다음 매시).
- **막는 때.** [blocked_reason](../../../src/roboframework/services/agent_schedule.py#blocked_reason)이 다음 때에는 정한 때여도 부르지 않는다(`skipped: blocked`, `0`).
  - 매일 07:00~09:10([MORNING_BLOCK](../../../src/roboframework/services/agent_schedule.py#MORNING_BLOCK)): 아침의 목표와 매매 준비(13.7절의 07:30 목표, 매매 서비스의 장전 일)와 겹치지 않게 한다.
  - 개장일의 09:10~15:30(장중, [MARKET_BLOCK](../../../src/roboframework/services/agent_schedule.py#MARKET_BLOCK)). 개장일은 휴장일 파일(`ROBOFRAMEWORK_MARKET_HOLIDAYS`, 13.2절과 같은 파일)로 알고, 파일이 없거나 그해를 모르면 평일을 개장일로 본다. 휴장일 파일은 `execute`와 `model`의 단위에만 넘기므로(18.4) 수집, 변환, 운용 회차는 평일을 늘 개장일로 본다. 그 셋은 장이 끝난 뒤에만 돌므로 달라지는 것이 없다.
- **07:00에 멈춘다.** `roboframework-agent-quiet.timer`가 07:00([QUIET_AT](../../../src/roboframework/services/agent_schedule.py#QUIET_AT))에 `quiet` 서비스를 켜고, 그 서비스가 부르는 [run_quiet](../../../src/roboframework/services/agent_schedule.py#run_quiet)가 `systemctl --user stop <서비스들>`로 돌고 있는 것을 멈춘다. 예약표대로면 07:00에 도는 것이 없지만(실행기의 밤 창은 01:00에 닫힘), 손으로 띄운 것이나 늦게 끝나는 것을 막는 안전장치다. **늦은 `quiet`는 아무것도 멈추지 않는다.** 07:00에서 `GRACE`(20분)를 넘겨 불리면(잠자기에서 깬 뒤 systemd가 지난 회차를 부른 것 등) `skipped: late`만 적고 `0`이다. 그래서 낮에 깨어나 도는 실행기나 휴장일의 모델 회차를 끊지 않는다. 이 까닭으로 `Conflicts=`를 쓰지 않는다(`Conflicts=`는 언제 켜지든 멈춘다).
- **멈추면 자식까지 끝난다.** 서비스는 `KillMode=control-group`이라 멈출 때(`agents stop`, `quiet`, `RuntimeMaxSec`) systemd가 그 서비스의 프로세스 묶음(cgroup) 전체에 `SIGTERM`을 보내고, `TimeoutStopSec=60s`가 지나도 남은 것에 `SIGKILL`을 보낸다(`SendSIGKILL=`은 기본값 `yes`). 실행기는 `SIGTERM`을 받으면 돌던 실험을 끝내고 잠금을 푼다(에이전트 설계 16.5). 부르는 명령([spawn_child](../../../src/roboframework/services/agent_schedule.py#spawn_child))은 받은 신호를 자식에게 넘기고 자식이 끝나기를 기다린다.
- **실행기만 죽어도 손자까지 끝난다.** 실행기(부르는 명령의 자식)가 `SIGKILL`이나 메모리 부족으로 죽으면 `spawn_child`가 그 종료 코드를 받아 부르는 명령이 끝난다. 부르는 명령이 서비스의 주 프로세스이고 `ExitType=`이 기본값 `main`이므로 systemd는 주 프로세스가 끝난 때 서비스를 멈추는 차례에 들어가고, 이때 `KillMode=control-group`이 묶음에 남은 프로세스(실행기가 띄운 실험이나 LLM 도구의 자식)에 `SIGTERM`, 60초 뒤 `SIGKILL`을 보낸다. 부르는 명령이 먼저 죽어도 같다. 그래서 남은 손자가 계산 잠금 없이 계속 돌지 않는다(잠금은 실행기의 열기였으므로 실행기가 죽을 때 커널이 푼다). 이것을 막는 설정(`KillMode=process`나 `none`, `ExitType=cgroup`, `RemainAfterExit=`, `SendSIGKILL=no`)은 단위에 넣지 않고 시험이 그것을 본다. 진짜 systemd에서 실행기만 죽여 보는 시험은 하지 않았다(설치하지 않는 규칙). 근거는 systemd의 [systemd.kill(5)](https://www.freedesktop.org/software/systemd/man/latest/systemd.kill.html)의 `control-group`(멈출 때 묶음에 남은 프로세스를 모두 끝냄)과 [systemd.service(5)](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html)의 `ExitType=main`(주 프로세스가 끝나면 멈춘 것으로 봄)이다.

### 18.3 계산 잠금

실행기와 [숙제 서비스](#12-숙제-서비스)는 계산 잠금 파일 하나 `<숙제 폴더>/compute.lock`([COMPUTE_LOCK_NAME](../../../src/roboframework/services/homework.py#COMPUTE_LOCK_NAME))을 함께 써서 겹치지 않는다. 잠금은 `flock`이고 기다리지 않으며, 쥔 프로세스가 죽으면 커널이 푼다([ComputeLock](../../../src/roboframework/services/homework.py#ComputeLock)). 리드의 정함(M5-T4 평가): **잠금은 실행기 혼자 쥔다.** 부르는 명령은 어느 요일에도 잠금을 쥐지도 만들지도 않는다.

| 누가 | 하는 것 |
| --- | --- |
| 숙제 서비스 | 뜰 때 잠금 파일이 **없을 때만** 만든다(주인만 읽고 씀). 있으면 그대로 두고 지우거나 바꿔치기하지 않는다. 그다음 60초마다(할 일 하나를 마친 뒤에도) 쥘지 다시 본다: 할 일이 남은 회차의 시간 안이면 **쉬는 때에도 쥔다**(주 회차는 주말 창 안에서 그 주의 할 일이 남은 동안 11:30~12:30의 점심과 끝 앞 6시간의 어림으로 쉬는 때도, 예약 회차는 예약의 끝까지). 실패한 뒤에는 아래의 때까지 돌리기 직전에만 쥔다. 창이 끝나거나 할 일을 다 마치면 할 일이 남아도 푼다. 꺼질 때 푼다. |
| 부르는 명령(`agents run execute`) | 잠금을 보지 않고 실행기를 띄운다. 쥐지도 만들지도 않는다(옛 숙제 컨테이너와 겹치지 않게). |
| 실행기 | 어느 창이든 열 때 기다리지 않고 쥔다. 쥐지 못하면(`homework_busy`) 창을 열지 않고, 파일이 없으면(`homework_lock_missing`, 숙제 서비스가 옛 판이거나 뜨지 않음) 열 수 없으면(`homework_lock_unusable`) 열지 않는다(에이전트 설계 16.6). 파일을 만들지 않는다. |

- **사람이 건 예약 숙제가 먼저다.** 숙제가 **지금 돌 수 있는데** 잠금을 기다리면 같은 폴더의 `compute.wanted`([COMPUTE_WANTED_NAME](../../../src/roboframework/services/homework.py#COMPUTE_WANTED_NAME))의 고친 시각을 60초마다 새로 고치고, 잠금을 얻거나 기다림을 그만두면 지운다. 실행기는 일 하나를 마칠 때마다 그것이 있고 10분 안에 고친 것이면 창을 닫는다(`homework_wanted`). 점심에 쉬는 때, 예약 시간 밖, 끝 앞 6시간의 어림으로 쉬는 때처럼 숙제가 돌 수 없을 때는 쓰지 않는다(늘 새로 고치면 실행기가 굶는다). 기다리는 동안 숙제를 버리지 않는다.
- **실패하는 숙제는 잠금을 붙들지 않는다.** 회차를 정하지 못하거나(`plan`) 돌리다가(`run`), 또는 잠금을 보기 전에 예외로 끝나면 잠금을 풀고 `compute.wanted`를 지운다. 그 뒤로는 아래의 때까지 `compute.wanted`를 쓰지 않고, 회차를 정한 다음 돌리기 직전에만 잠금을 쥔다. 60초마다 다시 해 보는 것은 같다. 그래서 늘 실패하는 숙제가 실행기의 창을 닫거나 막지 않는다.
  - `plan`에서 난 실패는 `plan`이 다시 성공하면 풀린다. 잠금을 쥘 수 있으면 바로 시작하고, 실행기가 쥐고 있으면 곧바로 `compute.wanted`를 쓴다. 자료를 잠깐 읽지 못한 것 같은 한 번의 실패로 예약 숙제가 실행기의 창 끝(휴장일은 12시간)까지 밀리지 않게 한다.
  - 그 밖의 실패(`run`, 잠금을 보기 전)는 회차를 한 번 예외 없이 돌릴 때까지 풀리지 않는다. `plan`이 성공해도 풀지 않으므로, `plan`은 되고 `run`이 늘 실패하는 숙제는 실행기를 비키게 하지 않는다.
- **결과.** 주말 창이나 예약 회차에 할 일이 남으면 숙제가 쥐고 있어 실행기의 창이 열리지 않는다(점심의 12:05에 오는 실행기도). 금 23:30에 건 예약은 토 00:05의 실행기보다 먼저 쥐고 끝까지 놓지 않는다. 실행기가 먼저 쥐었으면 숙제는 기다리며 `compute.wanted`를 쓰고, 실행기가 일 하나를 마친 뒤 비켜 준다.
- **잠금 파일을 열지 못할 때.** 잠금 없이 도는 것은 실행기도 열 수 없음이 분명한 때, 곧 파일이 없고 만들 수도 없는 때와 링크인 때뿐이다([executor_cannot_open](../../../src/roboframework/services/homework.py#executor_cannot_open)). 파일이 **있는데** 숙제만 열지 못하면(호스트 사용자의 600 파일을 다른 사용자 번호의 컨테이너가 보는 때, 권한, 그 밖의 오류) 실행기는 열 수 있으므로 할 일을 시작하지 않고 기다린다. `compute.wanted`도 쓰지 않는다. 까닭은 숙제의 상태 파일(12.4)의 `compute_problem`에 적어, 다른 사용자로 상태를 보아도 `숙제가 기다림: …` 줄에 보인다. 주인과 권한을 고치면 60초 안에 이어 돌고 까닭을 지운다.
- **컨테이너가 다른 사용자 번호로 파일을 만들면 실행기가 계속 쉰다.** 숙제 컨테이너의 번호(`ROBOFRAMEWORK_COLLECTION_USER`)가 실행기를 돌리는 호스트 사용자와 다른 채로 처음 뜨면, `compute.lock`이 그 번호의 600 파일로 생긴다. 숙제는 자기 파일이라 문제없이 돌고 숙제의 상태에도 까닭이 없지만, 실행기는 열지 못해 창마다 `homework_lock_unusable`로 쉰다. 숙제가 끝나도, 컨테이너를 내려도 저절로 풀리지 않는다. 있는 파일은 누구도 바꿔치기하지 않으므로 나중에 `ROBOFRAMEWORK_COLLECTION_USER`만 고쳐도 그대로이고, 그때는 숙제도 열지 못해 함께 기다린다. `agents status`의 이어서 쉰 까닭과 `ls -ln <숙제 폴더>/compute.lock`의 번호로 알아본다. 숙제 컨테이너를 내리고 실행기가 돌지 않는 때에, `.env`의 번호를 호스트 사용자의 것(`id -u`, `id -g`)으로 고치고 `sudo chown "$(id -u):$(id -g)" <숙제 폴더>/compute.lock`으로 주인을 바꾼 뒤 다시 띄운다. 그 컨테이너가 같은 폴더에 쓴 다른 파일(`compute.wanted`, 상태 파일, 회차 폴더)도 그 번호의 것이면 함께 바꾼다.
- **까닭을 보인다.** 어느 쪽이든 오류 로그는 까닭이 바뀔 때 한 번만 남긴다. 숙제의 상태 보기(12.4)와 `agents status`(18.5)가 `계산 잠금:` 줄에 비었는지, 쥐어 있는지, 파일이 없는지, 열 수 없으면 그 까닭을 보인다([compute_lock_text](../../../src/roboframework/services/homework.py#compute_lock_text)). 실행기가 숙제 때문에 이어서 쉬면(`homework_lock_missing` 등) `agents status`가 그 까닭과 이어진 수를 보인다(18.5).
- 실행기는 잠금 자리를 시도 기록 폴더에서 정한다(`<ROBOFRAMEWORK_JOURNAL_DIR>/../homework/compute.lock`). 그래서 숙제 폴더는 12.1의 기본값(시도 기록 폴더 옆의 `homework`)이어야 한다. `agents install`은 `ROBOFRAMEWORK_HOMEWORK_DIR`이 주어졌는데 그 자리와 다르면 `2`로 끝난다. 숙제를 컨테이너로 켰으면 호스트의 그 폴더를 `/homework`에 붙이므로 같은 파일이다(같은 커널의 `flock`). 파일은 주인만 읽고 쓰므로 숙제 컨테이너의 사용자 번호(`ROBOFRAMEWORK_COLLECTION_USER`)가 실행기를 돌리는 호스트 사용자와 같아야 한다(18.7).

### 18.4 환경과 키 보관소

단위 파일의 `Environment=`에는 에이전트 설계 2절이 허락한 변수만 든다. [allowed_names](../../../src/roboframework/services/agent_schedule.py#allowed_names)`(job)`가 정하고, 이름의 목록은 에이전트 코드의 것(`BASE_ENV`, `AGENT_ENV`)을 그대로 가져와 따로 적지 않는다.

| 이름 | 단위에 넣는 변수 |
| --- | --- |
| 모두 | `PATH`, `HOME`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TZ`, `TMPDIR`(있는 것만) |
| `collect`, `convert` | `ROBOFRAMEWORK_LLM_DIR`, `ROBOFRAMEWORK_AGENTS_DIR`, `ROBOFRAMEWORK_SCREENING_DIR`, 에이전트 키 보관소 두 변수 |
| `model` | `ROBOFRAMEWORK_LLM_DIR`, `ROBOFRAMEWORK_AGENTS_DIR`, 에이전트 키 보관소 두 변수, 회차가 읽는 `ROBOFRAMEWORK_JOURNAL_DIR`과 `ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR`(있으면), `ROBOFRAMEWORK_MARKET_HOLIDAYS`(있으면) |
| `trade` | `ROBOFRAMEWORK_LLM_DIR`, `ROBOFRAMEWORK_AGENTS_DIR`, 에이전트 키 보관소 두 변수, 회차가 읽는 `ROBOFRAMEWORK_JOURNAL_DIR`. **매매 관문의 폴더(`ROBOFRAMEWORK_TRADE_GATE_DIR`)와 확인 장부의 폴더(`ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR`)는 주지 않는다.** 회차가 통과나 확인을 알 길이 없어야 하기 때문이다(S64) |
| `execute` | `ROBOFRAMEWORK_AGENTS_DIR`, `ROBOFRAMEWORK_DATA_DIR`, `ROBOFRAMEWORK_JOURNAL_DIR`, `ROBOFRAMEWORK_SCREENING_DIR`, `ROBOFRAMEWORK_ALLOCATION_DIR`(있으면), `ROBOFRAMEWORK_RESEARCH_SETTINGS`, `ROBOFRAMEWORK_MARKET_HOLIDAYS`(있으면) |
| `retrain-evening`, `retrain` | 에이전트가 아니므로 허락 목록이 따로다(18.9). 위의 어느 단위에도 `ROBOFRAMEWORK_RETRAIN_DIR`과 `ROBOFRAMEWORK_RETRAIN_SWAP`은 들지 않는다 |

- **꼭 있어야 하는 것**: `ROBOFRAMEWORK_AGENTS_DIR`, 에이전트 키 보관소 두 변수(`ROBOFRAMEWORK_AGENTS_SECRETS_KEY_FILE`, `ROBOFRAMEWORK_AGENTS_SECRETS_FILE`), `ROBOFRAMEWORK_DATA_DIR`, `ROBOFRAMEWORK_JOURNAL_DIR`, `ROBOFRAMEWORK_SCREENING_DIR`, `ROBOFRAMEWORK_RESEARCH_SETTINGS`. 경로 변수는 모두 절대 경로여야 한다. 없거나 틀리면 그 이름을 담은 오류로 `2`다. 설치 때의 검사는 [check_environment](../../../src/roboframework/services/agent_schedule.py#check_environment)이고, 단위 파일에 넣을 값을 고르는 것은 [unit_environment](../../../src/roboframework/services/agent_schedule.py#unit_environment)다.
- **1층 확인 장부의 폴더.** `ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR`이 있으면 `install`이 그 폴더를 준비한다([prepare_confirmation_ledger](../../../src/roboframework/services/agent_schedule.py#prepare_confirmation_ledger)). 폴더가 없으면 모델 회차가 쉬고, 빈 폴더면 확인한 것이 없는 것으로 보고 돌기 때문이다([평가·진화 순환 6절](EngineEvolution.md#6-만드는-단계)). 이 변수는 `model` 단위에만 들고, 회차는 파일 이름만 읽으며 모델 에이전트에게 넘기지 않는다.
  - 없으면 권한 700의 빈 폴더로 만들고 알린다. 안에 아무 파일도 두지 않는다(장부가 모르는 파일을 거절한다). 바로 위 폴더는 이미 있어야 한다. 없으면 `2`다(잘못 적은 경로에 빈 장부가 생기지 않게).
  - 이미 있으면 내용도 권한도 바꾸지 않는다. 주인 밖에게 열려 있으면(권한이 700보다 넓음) `warning:` 줄로 지금 권한과 고치는 명령(`chmod 700`)을 알리고 설치는 이어 간다.
  - 있는 폴더의 목록을 설치하는 사용자가 읽지 못하면(다른 사용자 번호의 폴더, 읽기 권한 없음, 위 폴더에 들어갈 수 없음) `warning:` 줄로 까닭을 알리고 설치는 이어 간다. 그대로 두면 회차가 `confirmation_names_unreadable`로 쉰다. 만들거나 고치지 않는다.
  - 폴더가 아니면 `2`다. 에이전트의 회차가 받는 폴더(18.4 표의 `_DIR` 변수: 에이전트, LLM, 검사, 시도 기록, 자료, 운용 시도)와 같거나, 그 안에 들거나, 그것을 담아도 겹치는 변수의 이름과 함께 `2`다. 안에 두면 에이전트가 무엇을 확인했는지 볼 수 있고, 담으면 장부가 모르는 폴더라고 거절한다. 심볼릭 링크는 진짜 자리로 견준다. 나란히 둔 폴더(예: 시도 기록 폴더 옆의 `confirmations`)는 된다. 이 검사는 단위를 쓰기 앞에 한다.
  - 뒤의 systemctl이 실패해 단위를 되돌려도 만든 빈 폴더는 둔다. `uninstall`도 이 폴더를 지우지 않는다.
  - 변수가 없으면 아무것도 하지 않는다. 쓰는 파일과 출력이 이 기능 전과 같다.
- **1층을 굳히지 않은 채 모델 에이전트를 켜면 알린다**([layer1_notice](../../../src/roboframework/services/agent_schedule.py#layer1_notice)): `agents.toml`의 `model_agent`가 켜져 있거나 1층 확인 장부의 폴더를 주었는데(켤 준비) `ROBOFRAMEWORK_TARGETS_ATTEMPT`(13.7.3)가 없거나 틀리면, `install`(`--dry-run` 포함)과 `agents status`가 `warning:` 한 줄을 낸다. `--json`이면 `"layer1_notice"`다. 설치는 막지 않는다. 부르는 셸의 환경(`.env`)만 보므로, 목표 컨테이너가 그 번호로 도는지는 13.7.3의 5로 본다. 번호는 어느 단위에도 넣지 않고 회차에도 넘기지 않는다. 무엇이 배포됐는지 에이전트가 모르게 하기 위해서다.
- **넣지 않는 것**: 원래 키 저장소의 변수(`ROBOFRAMEWORK_SECRETS_KEY_FILE`, `ROBOFRAMEWORK_SECRETS_FILE`), 에이전트 설계 2.2의 금지한 변수(홀드아웃·확인 장부, 묶음의 순수익 견줌의 답, 계좌·매매·텔레그램·피드백 폴더, 운용 시도 번호, 굳힌 1층 번호, 모든 날로 다시 배우기, 목표 폴더), 그 밖의 모든 변수. 설치하는 셸의 환경(`.env`를 읽은 것)에 있어도 옮기지 않는다.
- **부를 때 다시 거른다.** systemd의 사용자 관리자는 자기 환경(`systemctl --user import-environment`로 들인 것 포함)도 서비스에 주므로, 부르는 명령이 [job_environment](../../../src/roboframework/services/agent_schedule.py#job_environment)로 허락한 이름만 골라 새 환경으로 에이전트를 띄운다. 금지한 변수가 보이면 이름만 로그에 남기고 넘기지 않는다.
- **키 보관소.** 에이전트의 키 보관소는 Gemini 키(`GEMINI_FREE_API_KEY`, 유료 등급이면 `GEMINI_API_KEY`)만 든 따로의 보관소이고, 원래 보관소와 다른 열쇠 파일을 쓴다(에이전트 설계 2.2, `check_agent_key_store`). `install`과 부르는 명령이 그 검사를 거친다(이름만 보고 값은 풀지 않음). 수집과 변환은 LLM을 자기 프로세스에서 열므로 부르는 명령이 이 보관소를 `ROBOFRAMEWORK_SECRETS_KEY_FILE`, `ROBOFRAMEWORK_SECRETS_FILE`로 바꿔 넘긴다(실행기의 `child_environment`와 같은 방식). 회차는 두 변수를 그대로 받아 모델 에이전트에게 바꿔 넘긴다. 만드는 명령(값은 숨긴 입력으로 받는다):

```sh
ROBOFRAMEWORK_SECRETS_KEY_FILE=$HOME/.config/roboframework/agents.key \
ROBOFRAMEWORK_SECRETS_FILE=$HOME/.local/share/roboframework/secrets-agents.json \
  uv run python -m roboframework.secrets set GEMINI_FREE_API_KEY     # 유료 등급이면 GEMINI_API_KEY도
ROBOFRAMEWORK_SECRETS_KEY_FILE=$HOME/.config/roboframework/agents.key \
ROBOFRAMEWORK_SECRETS_FILE=$HOME/.local/share/roboframework/secrets-agents.json \
  uv run python -m roboframework.secrets list                        # 이름만 보인다
```

  열쇠 파일이 없으면 `set`이 새로 만든다(원래 열쇠와 다름). `split-secrets`(4.1.2절)는 원래 열쇠를 함께 쓰므로 에이전트 보관소에는 쓰지 않는다. 그다음 `.env`에 `ROBOFRAMEWORK_AGENTS_SECRETS_KEY_FILE`과 `ROBOFRAMEWORK_AGENTS_SECRETS_FILE`을 위의 두 경로로 적는다. 두 자리는 에이전트 설계 2.2의 기본 자리(`~/.config/roboframework/agents.key`, `~/.local/share/roboframework/secrets-agents.json`)와 같다.

**`control/` 만들기.** `agents install`이 [prepare_control](../../../src/roboframework/services/agent_schedule.py#prepare_control)로 아직 쓴 적이 없는 에이전트 폴더에 `control/`과 그 밖의 하위 폴더를 이 사용자의 700으로 만든다. 준비의 차례에 손으로 만들라고 적는 대신 설치가 하는 까닭은 셋이다. 에이전트를 돌릴 사용자가 만들므로 주인이 맞고, 회차나 실패 기록(18.8)이 `runs/`를 먼저 만들어 멈춘 것으로 보이는 일이 없고, 봇을 띄우기(14.7.1) 앞에 늘 지나는 차례다. 미리 보기는 할 일만 적는다(`--json`이면 `"agents_control"`). 이미 있으면 그대로 두고, 주인이나 권한이 다르면 `warning:`과 고치는 명령을 낸다. 쓰던 폴더에 없으면 만들지 않고 `warning:`을 낸다(사람이 멈춘 것이 풀리지 않게). 링크거나 폴더가 아니면 `2`다.

### 18.5 명령

```sh
uv run --env-file .env python -m roboframework.services agents install --dry-run   # 쓸 파일과 부를 명령만 본다
uv run --env-file .env python -m roboframework.services agents install             # 단위를 쓰고 타이머를 켠다
uv run --env-file .env python -m roboframework.services agents status [--json]     # 단위, 다음 때, 도는지, 계산 잠금, 실행기가 쉰 까닭
uv run --env-file .env python -m roboframework.services agents check retrain [--json]   # 다시 학습을 켜기 앞의 점검(18.9)
uv run python -m roboframework.services agents stop                                # 타이머와 도는 서비스를 모두 멈춘다
uv run python -m roboframework.services agents uninstall                           # 끄고 이 도구의 단위 파일을 지운다
```

명령 해석은 [run_cli](../../../src/roboframework/services/agent_schedule.py#run_cli)다. 단위 파일을 쓰고 systemctl을 부르는 것은 [AgentScheduler](../../../src/roboframework/services/agent_schedule.py#AgentScheduler)이고(이 도구의 단위 이름 [unit_names](../../../src/roboframework/services/agent_schedule.py#unit_names)와 타이머 [timer_names](../../../src/roboframework/services/agent_schedule.py#timer_names)에만), 폴더는 [unit_dir](../../../src/roboframework/services/agent_schedule.py#unit_dir), systemctl이 없거나 실패하면 [ScheduleError](../../../src/roboframework/services/agent_schedule.py#ScheduleError)(`1`)다. 종료 코드는 됨 `0`, systemctl이 없거나 실패 `1`, 환경이 틀림(18.4, 18.3의 숙제 폴더) `2`다.

- `install --dry-run`: 18.4의 검사를 다 하고, 쓸 단위 파일마다 자리와 내용, 그다음 부를 systemctl 명령을 적는다. 파일을 쓰지 않고 systemctl을 부르지 않는다. `--json`이면 `{"unit_dir", "files": {<이름>: <내용>}, "commands": [[…]]}` 하나다. 1층 확인 장부의 폴더를 주었으면(18.4) 그 폴더에 할 일도 적고(`--json`이면 `"confirmation_ledger"`의 글 목록), 만들지는 않는다.
- `install`: 단위 파일(18.6)을 `${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/`에 쓰고(주인만 읽고 씀) `systemctl --user daemon-reload`, `systemctl --user enable --now <타이머 여섯>`을 부른다. 하나가 실패하면 쓰기 전의 내용으로 되돌리고(없던 파일은 그 타이머를 끄고 지움) `daemon-reload`를 다시 부른 뒤 `1`이다. 다시 부르면 같은 내용으로 덮어쓴다(시각이나 환경을 바꾼 뒤).
- `status`: 단위 파일이 있는지, 이름마다 정한 때와 그 다음 세 번(한국 시각, [next_fires](../../../src/roboframework/services/agent_schedule.py#next_fires)가 셈함), systemd가 아는 타이머의 다음·마지막 때와 서비스의 상태(`systemctl --user show`의 `ActiveState`, `NextElapseUSecRealtime`, `LastTriggerUSec`, `Result`, `ExecMainStatus`), 계산 잠금의 줄(18.3의 [compute_lock_text](../../../src/roboframework/services/homework.py#compute_lock_text), 시도 기록 폴더를 모르면 `null`), 실행기가 숙제 때문에 창을 열지 못한 기록(`<에이전트 폴더>/runs/execute/closed.jsonl`)의 끝에서 마지막 까닭과 이어진 수와 마지막 시각([executor_closed](../../../src/roboframework/services/agent_schedule.py#executor_closed), 기록이 없으면 `null`)을 적는다. 글로 보일 때는 `실행기가 숙제 때문에 쉼: 숙제 잠금 파일이 없음 (3번 이어서, 마지막 …)`처럼 쓴다. systemctl이 없으면 systemd 칸을 비우고 `0`이다. 아무것도 바꾸지 않는다.
- `stop`: `systemctl --user stop <타이머 여섯> <서비스 다섯>`. 도는 에이전트는 18.2대로 자식까지 끝난다. 타이머는 켜짐(`enable`)으로 남아 다음 로그인이나 재부팅 때 다시 돈다. 그 전에 다시 돌리려면 `install`을 다시 부른다. 아주 끄려면 `uninstall`이다.
- `uninstall`: `systemctl --user disable --now <타이머 여섯>`, `systemctl --user stop <서비스 다섯>`, 이 도구의 단위 파일 열두 개를 지우고 `daemon-reload`. 그 폴더의 다른 파일은 읽거나 바꾸지 않는다. systemctl이 실패해도 파일은 지우고 `1`이다.
- 위의 여섯과 다섯은 늘 까는 것의 수다. 다시 학습의 두 살핌(18.9)을 깔았으면 `install`, `stop`, `quiet`, `uninstall`이 그 타이머와 서비스도 같은 길로 다루고, `status`에 `retrain-evening`과 `retrain` 줄이 더해진다.
- **운용 회차의 단위가 없는 컴퓨터**(이 예약을 더하기 앞에 설치했거나 설치하지 않음)는 앞과 같다. `stop`, `quiet`, `uninstall`은 `trade`의 단위 파일이 단위 폴더에 있을 때만 그 이름을 systemctl에 준다([AgentScheduler.known](../../../src/roboframework/services/agent_schedule.py#AgentScheduler.known)). 없는 단위의 이름이 섞이면 systemctl이 실패하기 때문이다. `status`는 `설치됨`으로 두고 그 줄에 `단위 파일이 없음(agents install을 다시 부른다)`을 붙인다. 새 판의 `install`을 부르기 전에는 이 회차가 돌지 않는다.
- `run <이름>`: 단위가 부르는 명령이다([run_job](../../../src/roboframework/services/agent_schedule.py#run_job), 사람이 부르지 않는다). 18.2의 늦음, 그 때의 날(18.1의 `model`), 막는 때를 보고, 18.4의 새 환경으로 `python -m <모듈>`을 자식으로 띄워 그 종료 코드로 끝난다. 계산 잠금은 쥐지도 만들지도 않는다(18.3). 건너뛰면 `skipped: <late|day|blocked>`를 한 줄 적고 `0`이다. 환경이 틀리면 `2`다. 손으로 에이전트를 한 번 돌릴 때는 그 모듈을 바로 부른다.
- `ended <이름>`: 서비스의 `ExecStopPost=`가 부르는 명령이다(사람이 부르지 않는다). 실패로 끝났으면 갈래를 기록에 남긴다(18.8, 다시 학습의 두 단위는 18.9). `0`, 남기지 못하면 `1`이다.
- `quiet`: `quiet` 서비스가 부르는 명령이다([run_quiet](../../../src/roboframework/services/agent_schedule.py#run_quiet)). 07:00에서 20분 안이면 `systemctl --user stop <서비스 다섯>`([AgentScheduler.stop_services](../../../src/roboframework/services/agent_schedule.py#AgentScheduler.stop_services))을 부르고 `stopped the agents for the morning`을 적고 `0`, 늦었으면 아무것도 멈추지 않고 `skipped: late`와 `0`, systemctl이 없거나 실패하면 `1`이다.
- 로그는 사용자 저널에 남는다: `journalctl --user -u 'roboframework-agent-*'`. 로그아웃한 뒤에도 돌게 하려면 사용자가 한 번 `loginctl enable-linger $USER`를 한다(이 도구는 하지 않는다). Mac은 systemd가 없어 `install`이 `1`이다.

### 18.6 단위 파일

[build_units](../../../src/roboframework/services/agent_schedule.py#build_units)`(environ, *, python, working_dir)`가 단위 파일 열두 개의 내용을 만든다(이름마다 `.service`와 `.timer`). 다시 학습의 폴더를 주었으면 그 두 살핌의 넷을 뒤에 더한다(18.9).

- 서비스(다섯 에이전트): `Type=exec`, `WorkingDirectory=<저장소 루트>`, `ExecStart="<이 가상 환경의 python>" -m roboframework.services agents run <이름>`, `ExecStopPost=-"<python>" -m roboframework.services agents ended <이름>`(18.8), 18.4의 `Environment=`, `KillMode=control-group`, `TimeoutStopSec=60s`, `RuntimeMaxSec=`(18.1), `Nice=10`, `NoNewPrivileges=yes`, `Conflicts=` 없음. `ExitType=`, `SendSIGKILL=`, `RemainAfterExit=`는 적지 않아 기본값(주 프로세스가 끝나면 멈추고 남은 것을 끝냄, 18.2)이다. `quiet` 서비스는 `Type=oneshot`, `ExecStart=… agents quiet`이고 `Conflicts=`가 없다(늦게 켜져도 멈추지 않게, 18.2).
- 타이머: 정한 때마다 `OnCalendar=*-*-* HH:MM:00 Asia/Seoul` 한 줄(한 주에 한 번인 `trade`는 앞에 `Mon `), `Persistent=false`, `AccuracySec=1min`, `Unit=<그 서비스>`, `[Install] WantedBy=timers.target`.
- `Environment=` 값은 `"NAME=값"`으로 따옴표로 싸고 `%`를 `%%`로 쓴다. 값에 줄바꿈, 따옴표(`"`), 역빗금이 있으면 그 이름을 담은 오류로 `2`다(경로에는 쓰지 않는 글자다).
- 시험은 `systemd-analyze calendar`가 있으면 그것으로 `OnCalendar` 값을 읽혀 본다(설치하지 않음).

### 18.7 켜는 차례

리드가 사용자에게 알린 뒤 한다. 차례가 바뀌면 실행기가 창을 열지 못하거나(잠금 파일 없음) 숙제와 겹친다.

`ROBOFRAMEWORK_TARGETS_ATTEMPT`처럼 금지한 변수(18.4)가 있는 셸에서는 손으로 부른 회차와 `--check`가 `2`로 거절되니, 아래처럼 `env -u`로 그 변수를 빼고 부른다.

1. **새 판의 숙제 서비스를 먼저 띄운다.** 실행기는 잠금 파일이 없으면 창을 열지 않고, 파일은 새 판의 숙제 서비스가 뜰 때 만든다(18.3). 숙제를 컨테이너로 켜면 `.env`의 `ROBOFRAMEWORK_COLLECTION_USER`를 실행기를 돌릴 호스트 사용자의 번호(`echo "$(id -u):$(id -g)"`)로 적는다. 다르면 잠금 파일(주인만 읽고 씀)을 실행기가 열지 못해 `homework_lock_unusable`로 쉰다. 띄운 뒤 `ls -l <숙제 폴더>/compute.lock`으로 파일과 주인을 보고, `python -m roboframework.services status`의 `계산 잠금:` 줄이 `비었음`이나 `쥐어 있음`인지 본다. 옛 판의 숙제 컨테이너가 돌고 있으면 먼저 내리고 새 이미지로 띄운다(옛 판은 잠금을 모른다).
2. **`model_round`가 들어간 판인지 본다.** `uv run python -c "import roboframework.agents.model_round"`가 오류 없이 끝나야 한다. 없으면 `model` 단위가 날마다 실패한다.
3. 18.4대로 에이전트 키 보관소를 만들고 `.env`에 두 변수와 18.4의 꼭 있어야 하는 폴더, 휴장일 파일(`ROBOFRAMEWORK_MARKET_HOLIDAYS`)을 적는다. 에이전트 폴더에 설정 파일(`agents.toml`)을 둔다(에이전트 설계 2.3).
4. `agents install --dry-run`으로 파일과 명령을 보고, 환경에 금지한 변수나 원래 키 저장소가 들지 않았는지 본다.
5. (에이전트 폴더의 `control/`도 이때 생긴다. 봇의 창구(14.7.1)는 이 뒤에 켠다.) `agents install`로 켜고 `systemctl --user list-timers 'roboframework-agent-*'`로 다음 때를 본다.
6. **모델 에이전트를 켤 때만.** 위의 예약은 `agents.toml`의 `model_agent`가 꺼져 있으면 회차가 `off`로 건너뛰므로 먼저 켜 두어도 된다. 켜는 차례는 [평가·진화 순환 6절](EngineEvolution.md#6-만드는-단계)이 정하고, 여기의 몫은 다음이다. **먼저 13.7.3의 차례로 아침 목표의 1층을 시도 33으로 굳힌다.** 굳히지 않으면 모델 에이전트의 실험이 순위 1위가 된 다음 날부터 모의 계좌를 운용한다. 아래 2의 설치에 1층 번호의 `warning:`이 없어야 한다.
   1. `.env`에 `ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR=<1층 확인 장부의 절대 경로>`를 적는다. 이미 1층 확인을 돌렸으면 그때 `--confirmation-dir`로 준 폴더다. 아직이면 새 자리를 정하고(에이전트의 회차가 받는 폴더(18.4)들의 밖, 바로 위 폴더는 이미 있는 곳), 뒤에 `confirm`의 `--confirmation-dir`에도 같은 폴더를 준다. 빈 폴더이므로 첫 `confirm`에는 `--new-ledger`가 있어야 한다.
   2. `agents install --dry-run`으로 폴더에 할 일을 보고 `agents install`을 부른다(18.4). 이미 설치했어도 다시 부른다. 단위 파일에 새 변수가 들어가야 한다.
   3. `model_agent`를 켜기 앞에 점검한다. 아무것도 쓰지 않는다. 이 명령은 받은 환경에 금지한 변수(18.4)가 있으면 `2`로 거절하므로, `.env`에 있을 수 있는 것을 `env -u`로 빼고 부른다.

      ```sh
      uv run --env-file .env env -u ROBOFRAMEWORK_HOLDOUT_DIR -u ROBOFRAMEWORK_CONFIRMATION_DIR \
        -u ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR -u ROBOFRAMEWORK_BUNDLE_ANSWERS_DIR \
        -u ROBOFRAMEWORK_TRADING_DIR -u ROBOFRAMEWORK_SUPABASE_SESSION -u ROBOFRAMEWORK_TELEGRAM_DIR \
        -u ROBOFRAMEWORK_FEEDBACK_DIR -u ROBOFRAMEWORK_ALLOCATION_TRIAL -u ROBOFRAMEWORK_TARGETS_DIR \
        -u ROBOFRAMEWORK_TARGETS_ATTEMPT -u ROBOFRAMEWORK_TARGETS_FULL_HISTORY -u ROBOFRAMEWORK_POLICY_POINTER \
        -u ROBOFRAMEWORK_LIVE_TRADING_DIR -u ROBOFRAMEWORK_LIVE_PERMIT_DIR \
        -u ROBOFRAMEWORK_LIVE_LEDGER_DIR -u ROBOFRAMEWORK_LIVE_TARGETS_DIR \
        -u ROBOFRAMEWORK_LIVE_POLICY_POINTER \
        python -m roboframework.agents.model_round --check
      ```

      `ready`가 `true`(종료 코드 `0`)이고 `confirmed`가 지금까지 돌린 1층 확인의 수와 같아야 한다. 아직 확인한 것이 없으면 `confirmation_names`가 `empty`, `confirmed`가 0이다. **이미 확인한 것이 있는데 `empty`이거나 `confirmed_in_journal`이 0이면 폴더가 틀린 것이다.** 켜지 말고 경로를 고친다. `not_given`·`missing`·`unreadable`(종료 코드 `1`)이면 변수, 폴더, 권한을 본다. 읽지 못하는 폴더는 2의 설치도 `warning:`으로 알린다.
   4. 맞으면 `agents.toml`의 `model_agent`를 켠다. 켠 뒤의 확인 명령은 에이전트의 계산 창에 돌리지 않는다(평가·진화 순환 6절).
7. **운용 에이전트를 켤 때만.** `agents.toml`의 `trade_agent`가 꺼져 있으면(처음 값) 회차가 LLM을 부르지 않고 `off`로 쉬므로, 예약은 먼저 두어도 된다. 켜는 것은 리드가 사용자에게 알린 뒤 한다. 한도와 뜻은 [에이전트 설계 18.13](EngineAgents.md#1813-학습이-없는-운용-설정의-보기와-회차)이 정한다.
   1. 에이전트 키 보관소에 유료 등급의 키(`GEMINI_API_KEY`)가 있는지 18.4의 `list`로 본다. 이 회차는 유료 등급만 쓴다.
   2. `<에이전트 폴더>/trade_lists.json`을 적는다. 견줄 포트폴리오와 예측을 빌릴 시도 번호이고 모양은 에이전트 설계 18.13이 정한다. 한 번 고정하면 합격, 배포, 탐색 자리에 맞춰 바꾸지 않는다. 없으면 회차가 `lists_missing`으로 쉰다.
   3. 점검한다. 아무것도 쓰지 않고 LLM도 부르지 않으며, 꺼진 채로 된다. 금지한 변수는 `env -u`로 빼고 부른다.

      ```sh
      uv run --env-file .env env -u ROBOFRAMEWORK_HOLDOUT_DIR -u ROBOFRAMEWORK_CONFIRMATION_DIR \
        -u ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR -u ROBOFRAMEWORK_BUNDLE_ANSWERS_DIR \
        -u ROBOFRAMEWORK_TRADING_DIR -u ROBOFRAMEWORK_SUPABASE_SESSION -u ROBOFRAMEWORK_TELEGRAM_DIR \
        -u ROBOFRAMEWORK_FEEDBACK_DIR -u ROBOFRAMEWORK_ALLOCATION_TRIAL -u ROBOFRAMEWORK_TARGETS_DIR \
        -u ROBOFRAMEWORK_TARGETS_ATTEMPT -u ROBOFRAMEWORK_TARGETS_FULL_HISTORY \
        -u ROBOFRAMEWORK_TRADE_GATE_DIR -u ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR \
        -u ROBOFRAMEWORK_POLICY_POINTER -u ROBOFRAMEWORK_RETRAIN_DIR -u ROBOFRAMEWORK_RETRAIN_SWAP \
        -u ROBOFRAMEWORK_LIVE_TRADING_DIR -u ROBOFRAMEWORK_LIVE_PERMIT_DIR \
        -u ROBOFRAMEWORK_LIVE_LEDGER_DIR -u ROBOFRAMEWORK_LIVE_TARGETS_DIR \
        -u ROBOFRAMEWORK_LIVE_POLICY_POINTER \
        python -m roboframework.agents.trade_round --check
      ```

      `ready`가 `true`(종료 코드 `0`)이고 `portfolios`와 `predictions`가 적은 것과 맞아야 한다. `false`(종료 코드 `1`)면 `reason`을 본다. `no_predictions`면 이번 분기에 다시 돌린 실험의 번호를 목록에 넣는다.
   4. `agents install --dry-run`으로 `roboframework-agent-trade.service`에 매매 관문과 확인 장부의 폴더가 없는지 보고, `agents install`을 부른다. 이 예약이 없던 판으로 이미 설치했어도 다시 불러야 타이머가 생긴다.
   5. `agents.toml`의 `[enable] trade_agent`를 `true`로 켠다. 다음 월요일 18:25부터 돈다. 그 주에 바로 돌리려면 3의 명령에서 `--check`를 빼고 부른다. 이번 주에 이미 답을 받았으면 `weekly_calls`로 쉰다.
   6. 첫 월요일의 회차가 낸 제안은 그날 21:00부터의 밤 창에 돈다. 다음 날 `python -m roboframework.agents status`의 `trade`에서 `proposals.failed`(까닭마다의 수)를 본다. 비어 있어야 한다. 있으면 까닭과 `journalctl --user -u roboframework-agent-execute.service --since yesterday`를 본다. 회차 자체는 `last_runs.trade`로 본다. `null`이면 돌지 않았거나 쉰 것이고, 쉰 까닭은 `runs/trade/skipped.jsonl`에 있다.
   7. 분기가 바뀌면 2의 예측 번호를 새 분기의 것으로 바꾸고 3을 다시 본다. 그 전에는 `no_predictions`로 쉰다.
   8. 끄려면 `trade_agent`를 `false`로 되돌린다. 예약은 두어도 된다.
8. **다시 학습을 켤 때만.** 18.9의 "켜는 차례"를 따른다.
9. 첫 저녁 뒤 `journalctl --user -u 'roboframework-agent-*' --since today`, `python -m roboframework.agents status`, `agents status`로 수집·변환·회차·실행기가 돌았는지, 실행기가 숙제 때문에 이어서 쉬지 않는지 본다.

### 18.8 실패로 끝난 단위의 기록

시간 한도로 죽거나 `agents.toml`이나 환경이 틀려 시작하지 못한 회차는 자기 까닭을 적을 수 없다. 그래서 회차 밖의 믿는 명령이 단위가 끝난 뒤 적는다. 다섯 서비스(다시 학습은 빼고, 18.9)의 `ExecStopPost=`가 `agents ended <이름>`([run_ended](../../../src/roboframework/services/agent_schedule.py#run_ended))을 부르고, 이 명령이 systemd가 넘긴 `$SERVICE_RESULT`와 `$EXIT_STATUS`만 본다([note_ended](../../../src/roboframework/services/agent_failures.py#note_ended)). `ExecStopPost=`는 시작하지 못한 때와 시간 한도로 끝난 때에도 불린다.

기록은 `<에이전트 폴더>/runs/<이름>/unit_failures.json`([FAILURES_FILE](../../../src/roboframework/services/agent_failures.py#FAILURES_FILE))이고 주인만 읽고 쓴다. 끝의 200개만 남긴다. 깨져 있으면 새로 시작한다.

```json
{"failures": [{"at": "2027-01-05T21:00:03+00:00", "kind": "timeout", "detail": ""}]}
```

갈래는 [failure_kind](../../../src/roboframework/services/agent_failures.py#failure_kind)가 정한다.

| `$SERVICE_RESULT` | `kind` | `detail` |
| --- | --- | --- |
| `timeout` | `timeout`(시간 한도) | 없음 |
| `exit-code` | `exit`(종료 코드). 코드가 128+신호면 `signal` | 코드(`2`는 거절이나 틀린 환경, `203`은 실행 파일이 없음), 신호 이름 |
| `signal`, `core-dump` | `signal`(신호) | 신호 이름 |
| `oom-kill` | `memory`(메모리 부족) | 없음 |
| `success` | 적지 않음 | |
| 그 밖(`resources` 등) | `other`(그 밖의 실패) | 없음 |

- **정상인 쉼은 적지 않는다.** 늦음, 막는 때, 꺼짐, 밀림 같은 쉼은 `0`으로 끝나 `success`다.
- **멈춘 것은 적지 않는다.** 사람의 `agents stop`이나 `systemctl --user stop`, 07:00의 `quiet`, 컴퓨터 끄기는 부르는 명령에 `SIGTERM`을 보낸다. [spawn_child](../../../src/roboframework/services/agent_schedule.py#spawn_child)는 신호를 받아 멈춘 것이면 자식이 어떤 실패 코드로 끝나든 `143`(`SIGINT`면 `130`)으로 끝나고, 이 두 코드는 적지 않는다. 시간 한도도 `SIGTERM`으로 오지만 systemd가 `timeout`을 먼저 적고 뒤의 코드로 바꾸지 않으므로 가려진다.
- **멈추는 데 오래 걸려도 시간 한도로 적히지 않는다.** 자식이 [STOP_WAIT](../../../src/roboframework/services/agent_schedule.py#STOP_WAIT)(50초) 안에 끝나지 않으면 부르는 명령이 `SIGKILL`로 끝내고 `143`으로 끝난다. `TimeoutStopSec`(60초)을 넘기면 systemd가 사람의 멈춤도 `timeout`으로 적기 때문이다. 묶음에 남은 손자는 앞과 같이 systemd가 끝낸다(18.2).
- **적지 못하는 것.** 가상 환경의 python이나 저장소 폴더가 없어 `agents ended`도 뜨지 못하는 때, 에이전트 폴더가 없거나 틀린 때(폴더를 새로 만들지 않음), 그 폴더에 쓸 수 없는 때(디스크가 참, 읽기 전용, 권한), 전원이 갑자기 나간 때, 누가 자식에게만 `SIGTERM`을 보낸 때다. 타이머가 부르지 않은 것도 실패가 아니라 적지 않는다. 이런 때는 `agents status`의 마지막 때와 저널로 본다. 적지 못해도 `ExecStopPost=`의 앞에 `-`가 있어 단위의 결과는 바뀌지 않는다.
- **첫 회차 앞의 실패.** 기록하기 앞에 엔진의 `keep_control`을 부른다. 아직 쓴 적이 없는 폴더에는 `control/`이 먼저 생긴다. `runs/`만 생기면 `control/`이 사라진 것으로 보여 모든 에이전트가 멈추기 때문이다. 쓰던 폴더에서 사라졌으면 `STOP`과 함께 생겨 멈춘 채로 남는다.
- **이미 설치한 컴퓨터**는 `agents install`을 다시 불러야 단위에 이 명령이 들어간다. 설치하지 않은 컴퓨터는 기록이 없어 알림도 없다.
- 세는 것은 [failures_since](../../../src/roboframework/services/agent_failures.py#failures_since)이고 봇의 자식이 읽기만 한다. 알리는 때와 글은 [14.7.6](#1476-실패로-끝난-회차의-알림)이다. 창구를 켜지 않았으면 기록만 남는다.
- 근거: [systemd.exec(5)](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html)의 `$SERVICE_RESULT`·`$EXIT_STATUS`, [systemd.service(5)](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html)의 `ExecStopPost=`, 먼저 적힌 결과를 바꾸지 않는 것은 systemd v255의 [service.c](https://github.com/systemd/systemd/blob/v255/src/core/service.c)(`if (s->result == SERVICE_SUCCESS) s->result = f`). 진짜 systemd에서 돌려 보지는 않았다(설치하지 않는 규칙).

### 18.9 다시 학습의 밤

한 달마다의 다시 학습([다시 학습 설계](EngineRetrain.md))의 두 살핌, 저녁(18:10)과 밤(20:55)을 정한 때 부르는 예약이다(그 설계 9절의 단계 6). 둘은 늘 함께 깔고 함께 뺀다. 무엇을 배우고 언제 그만두는지는 부르는 코드가 정하고([9.4](EngineRetrain.md#94-단계-4의-코드)), 여기는 부르는 때, 환경, 멈춤, 켜기 앞의 점검만 정한다. 예약은 저녁의 [RETRAIN_EVENING](../../../src/roboframework/services/agent_schedule.py#RETRAIN_EVENING)과 밤의 [RETRAIN_JOB](../../../src/roboframework/services/agent_schedule.py#RETRAIN_JOB)이고, 인자와 때와 한도 말고는 같다.

- **처음에는 없다.** `ROBOFRAMEWORK_RETRAIN_DIR`이 있을 때만([retrain_wanted](../../../src/roboframework/services/agent_schedule.py#retrain_wanted)) `agents install`이 `roboframework-agent-retrain-evening`과 `roboframework-agent-retrain`의 `.service`와 `.timer`를 더한다. 없으면 쓰는 파일과 부르는 명령이 이 기능 앞과 같다. 자리가 틀리면(상대 경로, 링크, 에이전트가 쓰는 폴더와 겹침) `2`이고 아무것도 쓰지 않는다. **`.env`에 이 변수를 적은 뒤의 `agents install`은 다시 학습의 두 살핌도 켠다.** 켜지 않은 채 다른 예약만 다시 깔려면 변수를 적지 않는다.
- **에이전트의 예약표(`JOBS`)에는 넣지 않는다.** 그 표는 에이전트의 환경을 정하고, 봇이 실패를 알릴 이름을 정한다. 다시 학습은 믿는 코드라 둘 다 아니다.

**때.**

- 밤의 타이머는 매일 20:55에 한 번 부른다(`Persistent=false`). 정한 밤(달의 첫 네 거래일)인지는 코드가 본다. 날을 타이머에 적지 않는 까닭은 거래일을 systemd가 모르고, 정한 밤이 아닌 날에도 20:55에 바꾸기를 살피기 때문이다. 정한 밤이 아니면 곧 끝난다.
- **늦은 밤은 부르지 않는다.** 꺼져 있던 컴퓨터는 타이머가 돌리지 않고, 잠자기에서 깬 뒤의 늦은 부름은 20분(18.2)을 넘으면 `skipped: late`로 끝난다. 그 밤은 잃고 다음 정한 밤이 잇는다. 정한 밤을 넷 두고 둘만 쓰므로 하루는 괜찮다. 자정 뒤에 불려도 앞날의 밤으로 이어 부르지 않는다.
- 같은 밤에 겹쳐 돌지 않는다. 서비스가 도는 동안 systemd가 다시 띄우지 않고, 손으로 겹쳐 불러도 코드의 `run.lock`이 `busy`로 끝낸다.
- **저녁의 타이머**는 매일 18:10에 부른다. 와 있는 요청의 처리, 지난달의 판정, 밤에 못 한 검사를 하고, 할 것이 없으면 곧 끝난다([9.4](EngineRetrain.md#94-단계-4의-코드)). 늦은 부름은 **5분**까지만 한다. 밤과 같은 `run.lock`을 쥐므로, 20:55에 아직 돌고 있으면 밤의 부름이 `busy`로 끝나 그 밤을 통째로 잃기 때문이다. 놓치면 20:55의 살핌이 바꾸기를 하고 정한 밤이면 판정도 하므로, 바꾸기가 그다음 살핌으로 밀릴 뿐이다.
- **18:10의 다른 일과 함께 돌아도 된다.**

| 다른 일 | 왜 되나 |
| --- | --- |
| 지난달의 묶음 굳히기(13.13, 18:10) | 보통 둘째 거래일부터라 판정이 끝나는 첫 거래일과 날이 다르다. 겹쳐도 둘 다 계좌의 기록과 장부를 읽기만 하고, 굳히기는 `<계좌 폴더>/service/bundle/`과 계좌의 굳힌 줄에, 판정은 다시 학습 폴더에만 쓴다. 견줌의 답 폴더도 서로 다르다. 굳히기는 무거운 계산을 하지 않는다 |
| 에이전트의 첫 수집(17:10, 한도 18:10), 운용 회차(월 18:25), 둘째 수집(19:10), 변환(19:40), 모델 회차(20:30) | LLM을 부르는 가벼운 일이고 계산 잠금을 쥐지 않는다 |
| 숙제와 휴장일의 실행기 창 | 판정과 검사는 계산 잠금을 쥔 뒤에만 계산한다. 숙제가 먼저이고, 20:25까지 못 쥐면 다음 살핌에 한다 |
| 저녁 일봉(20:30) | 코드가 저녁의 계산을 20:25에 그친다. 시세 파일을 쓰기 앞이다 |

**멈춤과 한도.**

| 때 | 누가 | 무엇 |
| --- | --- | --- |
| 20:25 | 코드 | 저녁의 계산을 새로 시작하지 않는다. 판정하는 자식은 이때 끊는다 |
| 20:45(늦게 불렸으면 20:50까지) | systemd | 저녁의 `RuntimeMaxSec`(2시간 35분). 멈추는 여유 1분까지 20:51이라 밤의 20:55 앞에 `run.lock`이 풀린다 |
| 01:00 | 코드 | 창의 끝. 걸음을 새로 시작하지 않는다 |
| 01:30 | 코드 | 그때까지 도는 자식을 세션째 끊는다 |
| 02:00(늦게 불렸으면 02:20까지) | systemd | 밤의 `RuntimeMaxSec`(5시간 5분). 코드가 언 때의 안전장치라 01:30보다 뒤다. 묶음 전체에 `SIGTERM`, 60초 뒤 `SIGKILL` |
| 07:00 | `quiet` | 남아 있으면 멈춘다(18.2). 07:30의 목표 앞이다 |

- 멈추라는 신호는 18.2와 같은 길로 간다. 부르는 명령이 `SIGTERM`을 넘기면 코드가 자식의 세션을 끝내고 `143`으로 끝나고, 배우다 멈춘 것은 다음 밤이 잇는다. 자식은 새 세션이지만 같은 묶음(cgroup)이라 `KillMode=control-group`이 씨앗의 프로세스까지 거둔다.
- 도는 가운데 컴퓨터가 잠들면 한도(`RuntimeMaxSec`)는 잠든 동안 세지 않는다. 그래서 저녁의 것이 20:55를 넘겨 남을 수 있고, 그때의 밤은 `busy`로 끝나 그 밤을 잃는다. 밤에 깨어나면 코드가 시계를 보고 01:30이 지났으면 곧 자식을 끊는다.

**환경.** 두 단위에는 기본 변수(18.4)와 다음만 든다. 부를 때도 같은 목록으로 다시 거른다. 단위 파일은 주인만 읽는다.

| 변수 | 까닭 |
| --- | --- |
| `ROBOFRAMEWORK_RETRAIN_DIR`, `ROBOFRAMEWORK_RETRAIN_SWAP`(없으면 `off`) | 다시 학습의 폴더와 모의 계좌를 바꿀지 |
| `ROBOFRAMEWORK_DATA_DIR`, `ROBOFRAMEWORK_JOURNAL_DIR`, `ROBOFRAMEWORK_ALLOCATION_DIR`, `ROBOFRAMEWORK_RESEARCH_SETTINGS`, `ROBOFRAMEWORK_MARKET_HOLIDAYS`, `ROBOFRAMEWORK_TRADE_GATE_DIR` | 배울 자료, 등록의 확인, 정한 밤, 관문 |
| `ROBOFRAMEWORK_AGENTS_DIR`, `ROBOFRAMEWORK_SCREENING_DIR`, `ROBOFRAMEWORK_LLM_DIR` | 다시 학습 폴더가 에이전트가 쓰는 폴더와 겹치는지 보는 데만 |
| `ROBOFRAMEWORK_TRADING_DIR`, `ROBOFRAMEWORK_CONFIRMATION_DIR`, `ROBOFRAMEWORK_HOLDOUT_DIR` | 달의 판정. 계좌의 기록과, 1층을 모든 날로 배웠을 때 자격을 볼 장부 |
| `ROBOFRAMEWORK_LIVE_LEDGER_DIR`, `ROBOFRAMEWORK_LIVE_POLICY_POINTER` | 실전이 있을 때만. 실전 장부와 실전의 가리키는 파일을 읽기만 한다([9.8](EngineRetrain.md#98-실전과-함께-도는-달의-코드)). 둘 다 없으면 단위 파일이 앞과 같다. 실전을 처음 연 뒤에 둘을 함께 적고 예약을 다시 깐다 |

- 마지막 두 줄의 다섯은 에이전트에게 금지한 변수(18.4)다. 믿는 코드인 이 두 단위만 예외로 받는다. 에이전트의 다섯 단위와 그 자식에는 이 다섯도, 다시 학습의 두 변수도 들지 않는다. 키 보관소의 변수는 이 둘에도 넣지 않는다.
- **실패는 다시 학습 폴더에만 적고, 사람은 한 번 안다.** 두 서비스의 `ExecStopPost=`도 `agents ended <이름>`(18.8)을 부르지만, 적는 곳이 다르다. 실패로 끝났으면([note_retrain_ended](../../../src/roboframework/services/agent_failures.py#note_retrain_ended)) 다시 학습 폴더의 `unit_failures.jsonl`([RETRAIN_FAILURES_FILE](../../../src/roboframework/services/agent_failures.py#RETRAIN_FAILURES_FILE))에 `{"key": "unit:<이름>:<한국 날짜>", "code": "<갈래>:<값>", "at"}` 한 줄을 더하고, 봇이 읽어 보낸다(14.8.2, 글은 [retrain_failure_text](../../../src/roboframework/services/agent_failures.py#retrain_failure_text)). 같은 단위는 하루에 한 번만 적는다. 멈추라는 말을 듣고 끝난 것(`143`)과 늦어서 건너뛴 것은 실패가 아니다.
  - 에이전트 폴더에는 적지 않는다. 에이전트가 읽는 폴더에 다시 학습이 돌았다는 흔적이 남기 때문이다([잠금의 차례 6.2](EngineRetrain.md#62-retrainlock은-정한-길이로-쥔다)와 같은 까닭).
  - 코드가 쓰는 `notices.jsonl`에 섞지 않는다. 그 파일은 `run.lock`을 쥔 코드만 쓴다.
  - 디스크가 가득 차거나 자리가 틀려 적지 못하면 봇도 모른다. 저널에만 남는다. 봇의 창구(14.8)를 켜지 않았어도 같다. 그때는 `agents status`와 `journalctl --user -u 'roboframework-agent-retrain*'`으로 본다.
  - 컴퓨터가 꺼져 있어 타이머가 돌지 않은 것은 실패로 적히지 않는다. 정한 밤을 모두 놓치면 다음에 돈 살핌이 그달을 건너뛰었다고 알린다.

**켜기 앞의 점검.** `agents check retrain`이 부르고 두 살핌에 함께 쓴다(환경과 폴더가 같음)([run_check](../../../src/roboframework/services/retrain_ready.py#run_check)). 단위가 받을 환경과 같은 것으로([check_retrain](../../../src/roboframework/services/retrain_ready.py#check_retrain)) 아래를 본다. 배우지 않고, 파일을 만들거나 고치지 않고, 잠금을 쥐지 않는다. 줄([Found](../../../src/roboframework/services/retrain_ready.py#Found))마다 됨, 알림, 문제이고, 문제가 없으면 `0`, 있으면 `1`, 변수가 없거나 자리가 틀리면 `2`다.

- **폴더와 권한**: 다시 학습 폴더와 잠금의 폴더는 이 사용자의 700이거나, 아직 없으면 만들 수 있어야 한다. 시세, 시도 기록, 운용 시도, 에이전트 폴더는 읽을 수 있어야 한다. 시세 폴더는 안의 종류와 파일까지 본다(배울 때 읽지 않는 분봉과 실시간 자료는 빼고). 연구 설정 파일은 연구 설정으로 읽어 본다. 매매 계좌와 두 장부의 폴더는 주지 않아도 배우지만 판정을 못 하므로 알림이다. 다시 학습 폴더 안의 `requests/`(14.8.6)는 없으면 알리기만 하고, 링크나 파일이거나 쓸 수 없으면 문제다.
- **휴장일 파일**: 지난달, 이번 달, 다음 달의 해가 모두 있어야 한다. 모르는 해가 끼면 그 밤에는 배우지 않는다.
- **관문**: 닫혔으면 알림이다. 켜도 되지만 정한 밤에 잠금만 쥐고 배우지 않는다.
- **잠금 파일**: `compute.lock`이 있고 읽고 쓰기로 열려야 한다(만드는 것은 숙제 서비스, 18.3). `retrain.lock`은 없으면 첫 밤에 만든다. 쥐어 보지는 않는다. 그 순간의 숙제나 실행기를 막지 않기 위해서다.
- **남은 디스크**: 코드는 사본의 두 배가 없으면 그달을 건너뛴다. 셀 파일과 넉넉함의 기준은 사본을 뜨는 코드의 `copy_size`와 `disk_is_enough`([9.4](EngineRetrain.md#94-단계-4의-코드))를 그대로 쓴다. 시세 밖의 자료(투자자별 매매 따위) 가운데 무엇을 뜨는지는 등록된 정책의 1층이 정한다. 아직 등록하지 않았거나 등록을 읽지 못하면 있을 수 있는 모두를 센 위 한도이고, 줄에 그렇다고 적는다.
- **GPU**: [seen_gpus](../../../src/roboframework/services/retrain_ready.py#seen_gpus)가 `nvidia-smi -L`로 보이는 것만 적는다. 다시 학습은 CPU로만 배우므로([3.3](EngineRetrain.md#33-학습과-창)) 없어도 켤 수 있고, 줄에도 그렇게 적는다. 정말 계산하는지는 `gpu-check`(6.1)로 본다.

**켜는 차례.** 리드가 사용자에게 알린 뒤 한다. 18.7의 1(숙제 서비스를 띄움)과 3(폴더와 휴장일 파일)이 끝난 컴퓨터에서 한다.

1. `.env`에 `ROBOFRAMEWORK_RETRAIN_DIR`(절대 경로)과 `ROBOFRAMEWORK_TRADE_GATE_DIR`을 적는다. `ROBOFRAMEWORK_RETRAIN_SWAP`은 적지 않는다(`off`).
2. `agents check retrain`이 `0`인지 본다.
3. `agents install --dry-run`에서 `roboframework-agent-retrain-evening`과 `roboframework-agent-retrain`의 네 파일을 보고, 다른 다섯 서비스에 `ROBOFRAMEWORK_RETRAIN_DIR`이 없는지 본다.
4. `agents install`로 켠다. 로그아웃한 밤에도 돌려면 `loginctl enable-linger`가 있어야 한다(18.5).

**끄기.** `agents uninstall`로 모두 뺀 뒤 `.env`에서 변수를 지우고 `agents install`을 다시 부른다. 단위 파일이 하나라도 남은 채(까는 도중에 죽어 서비스의 파일만 있는 것도) 변수만 지우고 `install`을 부르면 `2`로 거절한다. 옛 환경을 담은 단위가 남아 계속 도는 것을 막기 위해서다. 다시 학습 폴더는 지우지 않는다.

시험([test_retrain_night](../../../tests/unit/roboframework/services/test_retrain_night.py))은 가짜 systemctl과 임시 폴더로 하고, `systemd-analyze verify`가 있으면 임시 폴더에 쓴 단위 파일을 읽혀 본다. 진짜 systemd에 깔아 보지는 않았다(설치하지 않는 규칙).

## 19. 엔진 API를 앱과 따로 띄우기

**19.6의 차례 1~4까지 코드가 있고, 진짜 컴퓨터에는 아직 깔지 않았다(차례 5).** 까는 도구는 [engine_service](../../../src/roboframework/services/engine_service.py)다. 17절의 방법은 앱이 저장소에서 `uv run … engine-api run`을 부른다. 설치한 앱(M7-T5)은 저장소도 `uv`도 모르므로 그렇게 띄울 수 없고, 이미 떠 있는 엔진 API에 붙기만 한다. 여기서는 그 엔진 API를 누가 어떻게 띄우는지 정한다. 저장소에서 켠 개발용 앱은 17절 그대로다.

저장소와 `uv`가 없는 것은 **앱**이지 엔진이 도는 컴퓨터가 아니다. 매매 컨테이너를 띄우는 Ubuntu 컴퓨터에는 `.env`와 저장소가 이미 있다. 그래서 그 컴퓨터에 서비스 하나를 까는 것으로 충분하다.

### 19.1 세 방법과 고른 것

**사용자 권한의 systemd 서비스를 권한다.** 지금의 확인(17.2)과 토큰, 키 저장소, Docker 정리를 하나도 바꾸지 않고 쓸 수 있고, 새로 주는 권한이 없다.

| | 사용자 권한의 systemd 서비스(권함) | Docker 컨테이너(호스트 네트워크) | 사람이 명령으로 띄움 |
| --- | --- | --- | --- |
| 루프백 | `127.0.0.1`에만 묶는다(지금과 같음) | Linux에서는 호스트의 네트워크를 그대로 써 `127.0.0.1`에 묶으면 같은 효과다. 기본 네트워크로 띄우고 포트를 여는 방법은 컨테이너 안에서 밖 주소에 묶어야 해 엔진 API가 거절한다 | 지금과 같음 |
| 토큰 파일 | 사용자의 것, 권한 600. 같은 사용자의 앱이 읽는다 | 컨테이너의 사용자가 주인이다. 앱을 켜는 사용자와 번호가 다르면(기본 10001) 앱이 읽지 못한다. 권한을 넓히면 안 되므로 번호를 맞춰야 한다 | 지금과 같음 |
| 토큰 파일의 잠금 | 그대로 듣는다. 앱이나 사람이 하나 더 띄워도 `3`이다 | 같은 Linux 커널에서 같은 폴더를 붙이면 듣는다. Mac의 Docker Desktop은 가상 머신이라 믿지 않는다 | 그대로 듣는다 |
| 매매 서비스와 같은 폴더 | 켤 때마다 `.env`를 다시 읽고 17.2와 17.5로 견준다 | 만들 때의 값으로 굳는다. 견주려면 docker 소켓이 있어야 한다(아래) | 켤 때 견준다 |
| 경로 | 호스트 경로 하나뿐이다 | 호스트와 컨테이너의 경로가 달라 화면의 경로, 설정 파일 안의 절대 경로(`halt_file` 따위), 견줌이 어긋난다. 모든 폴더를 호스트와 같은 경로에 붙여야 한다 | 호스트 경로 하나 |
| 키 저장소에 쓰기 | 사용자의 파일을 그대로 쓴다 | 새 파일에 써서 이름을 바꾸므로 파일이 아니라 **폴더째** 쓰기로 붙여야 하고, 열쇠 파일도 줘야 한다. 모든 키가 컨테이너에 보인다 | 그대로 |
| Docker 정리(16절) | `docker`와 `systemctl --user`가 그대로 된다 | 소켓에 더해 사용자의 systemd 버스와 단위 폴더까지 붙여야 한다. 빼면 그 화면은 못 쓴다 | 그대로 |
| 자동 시작, 되살리기 | 로그인하면 켜지고 죽으면 다시 띄운다 | 재시작 정책으로 로그인하지 않아도 켜진다 | 없다. 터미널을 닫으면 꺼질 수 있다 |
| 새로 만들 것 | 단위 파일, 따로 둔 파이썬 환경(19.3) | 새 이미지(지금의 둘에는 `api` 묶음이 없다), 구성 파일, 사용자·경로·견줌의 다른 길 | 없다 |

**docker 소켓을 컨테이너에 주지 않는다.** Docker 데몬은 보통 root로 돌고, 컨테이너를 만들 수 있으면 호스트의 `/`를 붙인 컨테이너로 호스트의 모든 파일을 고칠 수 있다. Docker 문서도 믿는 사용자만 데몬을 다루게 하라고 한다([Docker 보안](https://docs.docker.com/engine/security/)). 소켓 파일을 읽기 전용으로 붙여도 그 소켓으로 보내는 요청은 막지 못한다. 엔진 API에 구멍이 하나 있으면 그대로 컴퓨터 전체가 넘어간다. 소켓을 주지 않으면 17.2의 견줌을 할 수 없어, 긴급 정지가 매매에 닿는지 모르게 된다. 이것이 컨테이너를 고르지 않은 가장 큰 까닭이다.

systemd 서비스가 이 위험을 새로 만들지는 않지만 없애지도 않는다. 사용자가 `docker` 그룹에 있으면(9절) 그 사용자의 모든 프로그램이 같은 힘을 갖고, 지금 앱이 띄우는 엔진 API도 그렇다.

사람이 띄우는 방법(17절의 명령)은 버리지 않는다. 서비스를 깔지 않은 컴퓨터, 개발, 고장을 살필 때 쓴다. 설치한 앱은 누가 띄웠는지 가리지 않고 주소와 토큰 파일로만 붙는다.

17.1에서 systemd를 고르지 않은 까닭은 이렇게 풀린다.

| 17.1의 까닭 | 여기서 |
| --- | --- |
| 단위 파일에 값을 박아 `.env`와 어긋난다 | 단위에는 `.env`의 값 대신 **경로**를 적고 `engine-api run`이 켤 때마다 읽는다. 켜 둔 동안 바뀐 것은 19.4가 찾는다 |
| 토큰이 오래 남는다 | 사실이다. 켤 때마다 바뀌지만 며칠씩 같은 토큰일 수 있다. 권한 600과 루프백은 그대로이고, `restart`로 바꾼다. 날마다 저절로 다시 띄우지는 않는다. 그 순간의 긴급 정지를 놓칠 수 있어서다 |
| 쓰지 않는 동안에도 떠 있다 | 설치한 앱에는 띄울 다른 길이 없어 받아들인다. 까는 것은 사람이 고르고, 저절로 깔지 않는다 |
| Mac에 systemd가 없다 | Mac에는 깔지 않는다(19.5) |

### 19.2 단위 파일

`${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/roboframework-engine-api.service` 하나다. 타이머는 없다.

```ini
[Unit]
Description=RoboFramework engine API (127.0.0.1)
StartLimitIntervalSec=0

[Service]
Type=exec
WorkingDirectory=<엔진 폴더>
Environment="PATH=<docker와 systemctl이 있는 폴더들>"
Environment="PYTHONSAFEPATH=1"
UnsetEnvironment=PYTHONPATH PYTHONHOME VIRTUAL_ENV <엔진 API가 읽는 ROBOFRAMEWORK_*와 SUPABASE_URL의 이름들>
ExecStart="<엔진 폴더>/current/bin/python" -m roboframework.services engine-api run --env-file "<저장소 루트>/.env" --port 8731 --json
Restart=on-failure
RestartSec=60s
KillMode=process
TimeoutStopSec=20s
NoNewPrivileges=yes

[Install]
WantedBy=default.target
```

- **실행은 `engine-api run`이다.** `python -m roboframework.api`를 바로 부르지 않는다. 그러면 폴더를 견주지 않고 뜬다. `run`은 `exec`하므로 서비스의 주 프로세스가 곧 엔진 API이고 `SIGTERM`이 바로 닿는다(17.3).
- **`run`은 링크를 푼 자리로 엔진 API를 띄운다.** 자기 파이썬이 `<엔진 폴더>/current/bin/python`이면 `current`만 풀어 `<엔진 폴더>/a/bin/python`(또는 `b`)으로 `exec`한다. 그 안의 파이썬 링크까지 풀면 가상 환경을 잃으므로 풀지 않는다. 그래서 떠 있는 엔진 API와 그 자식은 `current`가 바뀌어도 처음의 환경을 끝까지 쓴다(19.3).
- **저장소의 폴더에서 돌지 않는다.** `python -m`은 작업 폴더를 모듈을 찾는 첫 자리로 삼는다. 작업 폴더가 저장소면 거기 생긴 파일이 엔진의 모듈을 가릴 수 있다. 엔진 폴더에는 우리 것만 있고 주인만 쓴다. 엔진 API의 자식은 걸러진 환경만 받아 `PYTHONSAFEPATH`를 모르므로, 작업 폴더를 옮기는 것이 자식까지 막는 길이다. `.env`는 절대 경로로 준다.
- **셸의 값을 넘긴다.** 깔 때 셸에 `DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_CONFIG`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`이 있으면 `Environment=`로 적는다. 다른 Docker 데몬, 키 저장소(기본 자리는 `XDG_DATA_HOME`을 따른다), 열쇠, 정리 기록을 보지 않게 하기 위해서다. 키의 값과 `.env`의 값은 적지 않는다.
- **`PATH`를 적는 까닭.** 17.2는 `docker` 명령을 찾지 못하면 "docker가 없으니 매매 컨테이너도 없다"고 보고 띄운다. 서비스의 `PATH`가 셸과 달라 못 찾은 것이면 **견주지 않고 뜬다**. 그래서 깔 때 셸에서 찾은 `docker`의 폴더를 적는다.
- **`UnsetEnvironment`인 까닭.** 사용자의 systemd가 `import-environment`로 옛 `ROBOFRAMEWORK_*`를 물려받았으면 서비스에도 들어온다. `.env`와 다르면 `5`로 막히고, `.env`에 없으면 옛 값으로 조용히 뜬다. 서비스의 값은 `.env`에서만 온다.
- **다시 띄우기.** 실패로 끝나면 종료 코드를 가리지 않고 60초마다 다시 해 본다. 저절로 풀리는 때가 많아서다: `.env`나 계좌 폴더가 있는 디스크가 늦게 붙음(`2`, 저장소가 아직 없음), 개발용 앱이 먼저 띄운 엔진 API가 꺼짐(`3`, `4`), 켜는 때에 Docker가 늦게 뜨거나 매매 컨테이너를 새로 만들어 폴더가 맞음(`5`). `5`인 동안에는 뜨지 않는다. 정지가 닿지 않는 화면보다 붙지 않는 화면이 낫다. 정말 틀린 설정이면 저널에 1분마다 몇 줄(systemd의 시작, 끝남, 다시 띄우기의 줄과 `run`의 JSON 한 줄)이 쌓인다. 하루에 몇천 줄이고 저널의 크기 한도가 막는다. 까닭은 `status`가 말한다.
- **`KillMode=process`인 까닭.** 기본값은 서비스를 멈출 때 자식까지 끝낸다([systemd.kill](https://www.freedesktop.org/software/systemd/man/latest/systemd.kill.html)). 그러면 화면에서 시작한 Docker 정리가 지우다 멈춘다. 엔진 API는 꺼져도 정리 자식은 끝까지 돌게 정해져 있다(EngineApi.md 2.24). systemd 문서는 이 값을 권하지 않으므로 대가를 적는다: 엔진 API가 갑자기 죽으면 자료를 읽던 자식이 잠시 남을 수 있다. 정상으로 끌 때는 엔진 API가 그 자식들을 먼저 끝낸다.
- **`NoNewPrivileges`와 snap의 docker.** snap으로 깐 `docker`는 켤 때 권한을 올리므로 이 속성 아래에서 돌지 않을 수 있다. 9절은 snap의 Docker를 이미 받지 않는다. 짐작하지 않고, 깔 때 같은 속성으로 돌려 본다(19.3의 2). 안 되면 속성을 빼지 않고 까는 것을 멈춘다.
- `UMask=`는 정하지 않는다. 정지 파일처럼 매매 컨테이너가 읽는 파일의 권한이 앱이 띄운 때와 달라질 수 있어서다. 만들 때 두 방법의 파일 권한을 견주어 본다.
- 값의 따옴표와 `%`는 18.6의 규칙을 따른다. 따옴표, 역빗금, `$`, 줄바꿈이 든 경로는 받지 않는다.
- 글은 [UnitValues](../../../src/roboframework/services/engine_service.py#UnitValues)가 만들고, 깔린 단위에서 폴더·`.env`의 자리·포트·셸에서 온 값을 다시 읽는다. 지우는 이름에는 키의 이름도 넣는다. systemd가 물려받은 키가 엔진 API에 들어가지 않게 하기 위해서다.

### 19.3 명령, 업데이트, 로그, 끄기

**저장소의 `.venv`를 쓰지 않고 따로 둔 파이썬 환경에서 돌린다.** 저장소는 날마다 고치는 중이고, `.venv`는 그 소스를 바로 가리킨다. 엔진 API는 요청마다 자식을 새로 띄우므로, 떠 있는 옛 코드와 고치다 만 새 코드가 섞인다. 켜는 때에 소스가 깨져 있으면 화면의 긴급 정지도 없다.

- 자리: `${XDG_DATA_HOME:-$HOME/.local/share}/roboframework/engine/`(권한 700)에 환경 둘(`a`, `b`)과 지금 것을 가리키는 링크 `current`, 환경마다 만든 기록(커밋, 시각), 업데이트의 진행 기록 `update.json`, 바꾸기 전의 단위 파일 `unit.previous`, 잠금 파일 `update.lock`, 이 도구의 폴더라는 표 `roboframework-engine-folder`를 둔다. 단위 파일은 셸에서 정해진 이 폴더의 절대 경로를 적으므로 뒤에 `XDG_DATA_HOME`이 바뀌어도 같은 자리를 본다.
- **남의 것을 지우지 않는다.** `install`(`--dry-run`도), `update`, `uninstall`은 무엇이든 바꾸거나 끄기 앞에 엔진 폴더를 본다. 폴더가 비어 있지 않은데 표가 없거나, 이름이 `roboframework/engine`이 아니거나, 가는 길에 링크가 있어 정해진 자리와 실제 자리가 다르거나, 다른 사용자의 것이면 멈춘다. 링크를 막는 까닭은 둘이다. 프로세스의 경로로 누가 이 폴더를 쓰는지 다 찾지 못하고, 지울 때 링크 너머의 폴더를 지운다. 깔린 채 멈췄으면 서비스만 끄는 명령도 알린다. `uninstall`은 표를 맨 뒤에 지운다. 도중에 끊겨도 다시 지울 수 있다.
- 만들기: 작업 폴더의 고치던 파일이 섞이지 않게 `git archive <커밋>`(기본 `HEAD`)을 임시 폴더에 풀고, 거기서 `uv sync --locked --no-dev --no-editable --extra api`를 쉬는 쪽에 한다. Rust 확장은 넣지 않는다. 없으면 엔진이 파이썬 코드로 돈다. 커밋되지 않은 고침과 새 파일이 있으면 들어가지 않는 파일이 몇 개인지 말하고 그대로 한다. 이름은 말하지 않는다.
- Docker 정리의 예약(16.3)은 부른 파이썬의 경로를 단위 파일에 적는다. 엔진 API가 `a`나 `b`로 뜨므로 그대로 적으면 다음 업데이트 뒤 옛 환경을 가리킨다. 그래서 `docker-cleanup enable`은 자기 파이썬이 엔진 폴더의 `a`나 `b`이면 `current`의 경로를 적는다(infra의 코드).

| 명령 | 하는 일 |
| --- | --- |
| `engine-api install [--env-file] [--port] [--dry-run]` | 아래의 "까는 차례" |
| `engine-api update [--ref <커밋>]` | 아래의 "업데이트하는 차례" |
| `engine-api update --recover` | 도중에 끊긴 업데이트를 마무리한다 |
| `engine-api status [--json]` | 단위가 있는지, 켜짐, 도는지, 마지막 종료 코드와 뜻, 커밋, 주소, 토큰 파일의 경로와 있는지, 토큰 파일의 잠금을 쥔 것이 이 단위인지, 끊긴 업데이트. 토큰은 읽지 않는다 |
| `engine-api uninstall` | 끄고 단위와 엔진 폴더만 지운다. 엔진 폴더를 쓰는 프로세스가 있거나 Docker 정리의 예약이 이 파이썬을 쓰면 지우지 않고, 먼저 할 일을 알린다 |

`install`, `update`, `uninstall`은 시작할 때 `update.lock`을 쥔다. 다른 것이 쥐고 있으면 기다리지 않고 아무것도 바꾸지 않은 채 끝난다. 둘이 함께 쉬는 쪽을 고쳐 쓰지 않게 하기 위해서다.

- [run_cli](../../../src/roboframework/services/engine_service.py#run_cli)가 해석하고 [EngineTool](../../../src/roboframework/services/engine_service.py#EngineTool)이 한다. 실패는 [ToolError](../../../src/roboframework/services/engine_service.py#ToolError)의 까닭 한 줄과 종료 코드(확인이 막은 것은 17.3의 코드, 그 밖은 `1`)로 끝난다. 자리는 [Places](../../../src/roboframework/services/engine_service.py#Places)가 정한다. 바깥의 명령은 모두 [Runner](../../../src/roboframework/services/engine_service.py#Runner)([run_command](../../../src/roboframework/services/engine_service.py#run_command))로 부르고 셸을 쓰지 않는다. 떴는지 볼 때의 `/v1/health`는 [fetch_health](../../../src/roboframework/services/engine_service.py#fetch_health)가 프록시 없이 부른다.
- 이 명령들은 **저장소에서, 저장소의 파이썬으로** 부른다(`uv run --extra api python -m roboframework.services engine-api install`). 부른 폴더의 저장소에서 커밋을 꺼내고 그 폴더의 `.env`를 쓴다. 엔진 폴더의 파이썬으로 부르면 자기가 쓰는 환경을 고치게 되므로 멈춘다.
- 새 판의 단위 파일은 새 환경의 파이썬이 만든다(안에서만 쓰는 `engine-api unit`). 그래서 이 도구가 없는 옛 커밋으로는 깔거나 바꿀 수 없다. 만든 글의 폴더, 포트, 셸에서 온 값이 지금 것과 다르면 바꾸지 않는다.
- `docker-cleanup enable`이 적을 파이썬은 [steady_python](../../../src/roboframework/services/engine_service.py#steady_python)이 정한다.

**까는 차례**

1. **토큰 파일의 잠금을 다른 엔진 API가 쥐고 있으면 멈춘다**(앱이나 사람이 띄운 것). 그대로 깔면 서비스는 `3`으로 되풀이만 하고, 확인할 때 남의 것이 답한다. 먼저 그것을 끄라고 알린다. 포트를 다른 프로그램이 쓰는 때도 여기서 멈춘다. 포트는 1024~65535만 받는다. 그 아래는 보통의 사용자가 열지 못한다.
2. 환경을 만든다. 그다음 새 환경의 `check`를 두 번 돌린다: 지금 셸에서, 그리고 단위와 같은 환경과 속성의 일회용 서비스(`systemd-run --user --wait --pipe --collect`에 `NoNewPrivileges=yes`, `Environment=`, `UnsetEnvironment=`, `WorkingDirectory=`를 똑같이 줌)에서.
3. **두 결과를 통째로 견준다.** `state`, `container`, `stop_reach`, `settings`뿐 아니라 엔진 API에 넘길 환경 변수 전체, 그리고 넘기지 않아 기본 자리로 정해지는 것(키 저장소, 열쇠 파일, 세션 파일, Docker 정리의 설정과 기록)의 경로를 본다. `check`에 이것을 내는 선택(`--show-passed`)을 더한다. 다르면 다른 **이름**을 알리고 깔지 않는다. 같아도 종료 코드가 `0`이 아니면 깔지 않는다. 셸에만 있는 옛 값이 여기서 걸린다.
4. 단위를 쓰고 `daemon-reload`, `enable --now`를 한 뒤 아래의 "떴는지 보기"를 한다. 실패하면 16.3처럼 되돌리고, 엔진은 깔기 전처럼 없다고 말한다. 되돌리다 `disable`까지 실패하면 단위 파일을 남기고 끄는 명령을 알린다. 파일이 없으면 켜진 채의 서비스를 `status`가 깔려 있지 않다고 한다.
5. 앱에 넣을 주소와 토큰 파일의 경로를 쓴다(토큰은 쓰지 않는다).

**업데이트하는 차례**

1. 잠금을 쥔다. `update.json`에 끝나지 않은 업데이트가 있으면 멈추고 `--recover`를 먼저 하라고 한다. 토큰 파일의 잠금을 이 단위가 아닌 엔진 API가 쥐고 있으면 까는 차례의 1처럼 멈춘다.
2. **쉬는 쪽을 쓰는 프로세스가 없는지 본다.** 이 사용자의 `/proc/*/cmdline`에서 첫 인자가 쉬는 쪽의 파이썬인 것과, `/proc/*/maps`에서 쉬는 쪽의 파일을 물고 있는 것을 찾는다. 엔진 API가 꺼진 뒤에도 30분까지 도는 정리 자식이 여기 걸린다. 있으면 그 번호를 알리고 아무것도 바꾸지 않은 채 끝난다. 끄지 않는다.
3. 쉬는 쪽을 비우고 새로 만든 뒤, 까는 차례의 2와 3을 새 환경으로 한다. 여기까지 실패하면 돌던 것은 그대로다.
4. `current`를 거쳐 뜬 프로세스(예약이 돌린 정리)가 있으면 같은 말로 멈춘다. 링크가 바뀌면 그 프로세스가 뒤늦게 읽는 모듈이 새 것이 되기 때문이다. 이 확인과 5 사이에 예약이 막 시작되는 틈은 남는다. 그때는 그 정리 한 번이 실패할 수 있고 다음 예약에서 다시 한다.
5. **단위의 모양이 달라졌는지 본다.** 새 환경의 코드가 만들 단위 파일과 깔린 것을 견준다. 다르면(새 판이 속성이나 지울 이름을 더한 때) 깔린 것을 `unit.previous`로 남긴다. 셸에서 온 값(`PATH`, `XDG_*`, `DOCKER_*`)과 포트, `.env`의 자리는 깔린 단위의 것을 그대로 쓴다. 3의 일회용 서비스도 이 새 모양으로 돌린다. `update.json`에 앞의 쪽, 새 쪽, 커밋, 단위를 바꾸는지를 쓰고 디스크에 내린 다음, 바꿀 때면 새 단위를 이름 바꾸기로 놓고 `daemon-reload`를 한 뒤, 새 링크를 만들어 이름 바꾸기로 `current`를 한 번에 바꾼다. 돌던 엔진 API는 풀린 자리로 떠 있어 영향이 없다.
6. `systemctl --user restart` 한 번으로 끄고 켠다. 끄기와 켜기를 따로 부르지 않는다. 그 사이에 이 도구가 죽으면 엔진이 꺼진 채 남는다. 바로 앞에 "지금부터 앱의 긴급 정지가 닿지 않는다. 보통 몇 초이고, 새 판이 뜨지 않으면 1~2분이다. 그 사이에 멈춰야 하면 텔레그램 `/halt`"라고 말한다.
7. "떴는지 보기"를 통과하면 `update.json`과 `unit.previous`를 지우고 끝낸다. 앞의 쪽은 다음 업데이트까지 남긴다.
8. 통과하지 못하면 링크를 앞의 쪽으로, 단위를 바꿨으면 `unit.previous`로 함께 되돌리고(`daemon-reload`) 다시 `restart`해 같은 확인을 한다. 다시 띄우기 앞에 6과 같은 말을 하되 1~2분은 "앞의 판도 뜨지 않으면"이다. 통과하면 "업데이트하지 못했고 앞의 것이 돈다"며 실패로 끝난다.
9. **6 앞에서 실패하면 도는 것을 끄지 않는다.** 디스크가 찼거나 `daemon-reload`가 실패한 때다. 앞의 것이 그대로 돌면 링크와 단위만 제자리로 돌리고 다시 띄우지 않는다. 그 되돌리기도 실패했으면 프로세스와 소켓, 토큰, `/v1/health`를 systemd에 묻지 않고 바로 본다. 돌고 있으면 "뜨지 않는다"거나 끄라고 하지 않고, 지금 돌고 앱의 긴급 정지도 되니 까닭을 고친 뒤 `--recover`를 하라고 말한다. 우리 쪽의 프로세스가 포트를 듣지만 지금의 토큰으로 답하지 않으면(`.env`의 계좌 폴더를 바꿔 토큰 파일의 자리가 달라진 때) 돌지만 답을 확인하지 못했다고 하고 텔레그램 `/halt`를 말한다. 이때도 끄라고 하지 않는다. `--recover`도 같다.

**떴는지 보기.** `/v1/health`가 답하는 것만으로는 모자란다. 앞의 것이나 남의 엔진 API가 답했을 수 있다. 60초 안에 아래가 모두 맞고, 10초 뒤에도 같은 프로세스여야 한다.

- 단위가 `active`이고 주 프로세스 번호(`MainPID`)가 바꾸기 전과 다르며, 그 명령줄의 파이썬이 새 쪽이다.
- `127.0.0.1:<포트>`를 듣는 소켓의 주인이 그 프로세스다(`/proc/net/tcp`의 소켓 번호가 `/proc/<번호>/fd`에 있음). 포트가 다른 주소에 열리지 않았다.
- 토큰 파일이 다시 띄운 뒤에 새로 쓰였고, 그 토큰으로 부른 `/v1/health`가 `ok`다.

**도중에 끝나는 때**

| 때 | 남는 모습 | 할 일 |
| --- | --- | --- |
| 5 앞에서 도구가 죽음 | 돌던 것과 링크가 그대로. 쉬는 쪽만 반쯤 만들어짐 | 다시 `update`. 쉬는 쪽은 처음부터 만든다 |
| 링크를 바꾼 직후(6 앞) 죽음 | 앞의 엔진 API가 계속 돌고 긴급 정지도 된다. 다시 뜨면 새 것이다 | `status`가 끊겼다고 알린다. `update --recover` |
| 6 앞이나 되돌리는 도중에 디스크, systemd가 실패했고 엔진 API는 돎 | 도는 것과 긴급 정지는 그대로. 링크나 단위가 새 것일 수 있어 다시 뜨면 어느 판일지 모른다 | 도구가 돌고 있다고 말한다. 까닭을 고치고 `update --recover` |
| 6 뒤에 죽음 | systemd가 새 것을 띄운다. 뜨지 않으면 60초마다 되풀이하고, 되돌릴 도구가 없다 | `update --recover` |
| 8에서 되돌려도 뜨지 않음 | 링크는 앞의 쪽, 단위는 켜진 채 60초마다 되풀이. **화면과 화면의 긴급 정지가 없다** | 도구가 크게 알린다: 정지는 텔레그램 `/halt`로 한다, 까닭은 저널에 있다, 급하면 단위를 끄고 저장소에서 17절의 명령으로 띄운다. `update.json`은 남긴다. 다음은 `update --recover`이고, 그래도 안 뜨면 아래의 길로 빠져나온다 |

`--recover`는 새 쪽으로 이미 떠 있으면 "떴는지 보기"를 하고, 통과하면 기록을 지운다. 그 밖에는 앞의 쪽으로 되돌리고, 앞의 것이 이미 돌고 있으면 그대로 두고 아니면 8을 한다. 앞의 쪽은 5를 지난 뒤로 고치지 않으므로 늘 온전하다. 단위 파일도 `unit.previous`가 있으면 함께 되돌린다.

**앞의 쪽도 뜨지 않을 때 빠져나오는 길.** 까닭이 코드가 아니라 `.env`, 디스크, Docker이면 어느 쪽으로도 뜨지 않는다. 그때 `--recover`가 늘 실패하고 `update.json`이 `update`를 막으면 갇힌다. 그래서 `--recover`는 앞의 쪽으로 되돌리는 데까지 하고 뜨지 않으면, 앞의 쪽과 단위가 제자리인지만 확인하고 `update.json`과 `unit.previous`를 지운 뒤(systemd가 답하지 않아 띄워 보지도 못했으면 기록을 남겨 다시 할 수 있게 한다) "되돌리기는 끝났고 엔진 API는 뜨지 않는다"와 마지막 종료 코드의 뜻을 말하며 실패로 끝난다. 그 뒤로는 끊긴 업데이트가 아니라 보통의 뜨지 않는 서비스다. 까닭을 고치면 60초 안에 저절로 뜨고, 코드가 까닭이면 `update --ref <고친 커밋>`을 할 수 있다. `update`는 돌던 것이 없어도 한다.

- **자동 시작**: `default.target`에 걸려 사용자가 로그인하면 켜지고 마지막 로그인이 끝나면 꺼진다. 앱을 쓰는 동안에는 늘 로그인해 있으므로 이것으로 충분하다. 로그인 없이 켜 두는 `loginctl enable-linger`([설명](https://www.freedesktop.org/software/systemd/man/latest/loginctl.html))는 이 사용자의 다른 예약(18절)까지 바꾸므로 하지 않는다(리드 결정).
- **업데이트하는 동안**: 보통 몇 초 동안 엔진 API가 없고 토큰이 바뀐다. 새 판이 뜨지 않아 되돌리면 1~2분이다. 그동안 앱의 긴급 정지가 닿지 않는다. 앱은 부를 때마다 토큰 파일을 새로 읽으므로(Desktop.md 4.3) 다시 붙는다. 그 사이의 정지는 텔레그램으로 한다. 매매 컨테이너는 건드리지 않는다. `api_version`이 올라가는 업데이트는 앱을 먼저 맞춘다.
- **`.env`를 고친 뒤**: `systemctl --user restart roboframework-engine-api`. 떠 있는 것은 옛 값을 쓴다.
- **로그**: `journalctl --user -u roboframework-engine-api`. 켤 때의 JSON 한 줄(17.3)과 오류가 남는다. 폴더 경로는 있고 키와 토큰은 없다. 접근 로그는 끈 그대로다. 서비스가 뜨지 않은 까닭(`2`~`5`)도 여기와 `status`에 있다. 앱은 연결되지 않는다는 것만 안다.
- **끄기**: `systemctl --user stop roboframework-engine-api`(이번만), `disable --now`(다음 로그인에도). 정상으로 끝나 토큰 파일을 지우고, 종료 코드가 `0`이라 저절로 되살아나지 않는다. 17.1의 `kill -TERM <번호>`도 같다. 앱을 닫아도 꺼지지 않는다.

### 19.4 폴더가 같은지 앱이 묻는 길

지금 앱은 5분마다, 그리고 긴급 정지 뒤에 `engine-api check` 명령을 돌려 견준다(17.2). 설치한 앱은 그 명령을 부를 수 없다. **엔진 API에 읽기 경로 하나를 더한다**(engine의 코드, 아래는 제안).

```text
GET /v1/engine-check
```

```json
{
  "status": "same",
  "reason": null,
  "checked_at": "2027-01-10T04:30:02+00:00",
  "container": "running",
  "settings": {"trading_dir": "/home/me/rf/trading", "risk_settings": "/home/me/rf/risk/risk.toml",
               "targets_dir": "/home/me/rf/targets", "data_dir": "/home/me/rf/data"},
  "findings": [],
  "problems": [],
  "warnings": []
}
```

다를 때와 모를 때는 이렇게 바뀐다(나머지 칸은 같은 모양이다).

```json
{"status": "different", "reason": "risk_differs", "container": "running",
 "findings": [{"code": "risk_differs", "reach": "no"}],
 "problems": ["매매 컨테이너의 /risk는 /home/me/old/risk인데 엔진 API의 ROBOFRAMEWORK_RISK_DIR는 /home/me/rf/risk다."]}
```

```json
{"status": "unknown", "reason": "daemon_off", "container": "daemon_off",
 "findings": [{"code": "daemon_off", "reach": "unknown"}],
 "warnings": ["Docker가 꺼져 있어 매매 컨테이너와 폴더를 견주지 못했다. …"]}
```

| `status` | 때 | 앱이 할 말 |
| --- | --- | --- |
| `same` | 아래를 **모두** 확인했을 때만: `check`가 `0`이고 `state`가 `running`, `stop_reach`가 `yes`([17.5](#175-정지가-매매에-닿는지-끝까지-보기)의 조건 모두), `check`가 읽은 네 경로와 떠 있는 엔진 API가 쓰는 네 경로가 같음 | 같은 폴더라고 확인했다 |
| `different` | `stop_reach`가 `no`(`reason`은 `findings`에서 처음 나온 `no`의 `code`), 또는 떠 있는 엔진 API의 경로가 지금 `.env`와 다름(`stale_settings`) | 정지가 닿지 않을 수 있다. 텔레그램으로 멈춘다 |
| `unknown` | 그 밖 모두. `reason`은 17.5의 `unknown`인 `code`이거나 `not_started_by_run`, `timeout`, `check_failed`(`2`로 끝남, 답이 없음, `stop_reach`가 없는 옛 `check`) | 확인하지 못했다. 텔레그램으로 멈춘다 |

- **종료 코드 `5`를 그대로 `different`로 옮기지 않는다.** `5`에는 정말 다른 것과, 견주지 못한 것(`docker_unreachable`)과, 목표 폴더만 다른 것이 섞여 있다. `findings`의 `code`로 가르고 글은 읽지 않는다. `targets_differs`만 있으면 `state`가 `mismatch`이므로 `same`은 아니고, `unknown`에 그 `code`를 적는다.
- **떠 있는 엔진 API의 값과 꼭 견준다.** `check`는 지금의 `.env`를 본다. 위험 관리 폴더 없이 뜬 엔진 API는 뒤에 `.env`를 채우면 자기는 여전히 정지를 걸 수 없는데 `check`는 맞다고 한다. 그래서 엔진 API가 자기 설정의 네 경로를 `check`의 `settings`와 실제 경로로 견준 뒤에만 `same`이라고 한다. 한쪽만 비어 있어도 다른 것이다.
- 엔진 API는 docker를 직접 부르지 않고 Docker 정리(EngineApi.md 2.21)처럼 `engine-api check --json --env-file <그 .env>`를 자식으로 부른다. **자식에는 `ROBOFRAMEWORK_*`를 하나도 넘기지 않는다.** 넘기면 `check`가 그것을 셸의 값으로 읽어, 떠 있는 엔진 API의 옛 값이 `.env`의 빈칸을 메우고 같다고 나올 수 있다. 넘기는 것은 `PATH`, `HOME`, `LANG`류, `XDG_*`의 셋(`CONFIG`, `DATA`, `STATE`), `XDG_RUNTIME_DIR`, `DOCKER_*`의 셋뿐이다.
- 어느 `.env`인지는 `run`이 띄울 때 그 절대 경로를 `ROBOFRAMEWORK_ENGINE_ENV_FILE`로 엔진 API에 넘긴다(infra의 코드). 셸에서 물려받은 같은 이름은 덮고, `--env-file`이 없으면 지운다. `run`을 거치지 않고 뜬 엔진 API에는 없으므로 `not_started_by_run`이다.
- 셸의 값으로 뜬 엔진 API(사람이 띄운 때)는 `.env`에 그 값이 없으면 `stale_settings`가 된다. 어느 값이 맞는지 알 수 없으므로 `same`보다 낫다.
- 자식의 제한 시간은 60초다. 도는 중에 또 물으면 새로 띄우지 않고 같은 답을 함께 기다린다. 결과를 담아 두었다가 다시 주지 않는다. 앱의 요청 제한 5초(Desktop.md 4.3)로는 모자라 이 경로만 길게 잡아야 한다.
- 긴급 정지는 이 확인을 기다리지 않는다. 정지를 먼저 보내고 그 뒤에 묻는다. 정지의 응답(EngineApi.md 2.7)은 바꾸지 않는다.
- **무엇이 바뀌나**: 경로가 하나 늘 뿐이라 `api_version`은 1 그대로이고 지금 앱은 아무 영향이 없다. 새 앱이 옛 엔진 API에 물으면 404이고, 앱은 이를 "확인하지 못함"으로 보인다. "같다"로 보이면 안 된다.
- 응답에 폴더 경로가 있다. 지금 `check`가 앱에 주는 것과 같고 토큰이 있어야 볼 수 있다. 키, 계좌번호, `.env`의 다른 값은 싣지 않는다.
- 여기서 견주는 것은 모의투자의 매매 컨테이너 하나다. 실전의 매매 서비스는 폴더가 다르므로 `same`을 실전의 정지가 닿는다는 뜻으로 쓰지 않는다. 실전을 켤 때 따로 정한다(13.15).

### 19.5 Mac의 설치 앱이 붙을 수 있는 것

매매와 그 폴더는 Ubuntu 컴퓨터에 있다. **Mac에 앱만 깔면 붙을 엔진이 없다.** 길은 둘이다. LAN에는 열지 않는다.

| 붙는 곳 | 되는 것과 안 되는 것 |
| --- | --- |
| 같은 Mac에서 띄운 엔진 API | Mac에 저장소와 `uv`를 두고 17절의 명령으로 사람이 띄운다. 보이는 것은 Mac의 폴더이고 **긴급 정지는 Ubuntu의 매매에 닿지 않는다**. 개발과 화면 확인용이다. 폴더를 물으면 `unknown`이다 |
| SSH로 이은 Ubuntu의 엔진 API | Mac의 루프백 포트를 SSH로 Ubuntu의 루프백에 잇는다. 진짜 계좌와 정지를 쓴다. Ubuntu에 SSH 서버와 그 사용자의 로그인이 있어야 한다. 엔진 API는 여전히 `127.0.0.1`에만 묶이지만, SSH 서버의 포트를 LAN에 여는 것은 사용자가 정할 일이다 |
| Mac의 Docker Desktop | 쓰지 않는다. 호스트 네트워크는 4.34부터 따로 켜야 하고([Docker 문서](https://docs.docker.com/engine/network/drivers/host/)), 매매 컨테이너는 Ubuntu에 있어 견줄 것도 없다 |

SSH로 잇는 차례(시험하지 않았다. 19.6의 5에서 확인한다). Mac의 포트는 `18731`로 달리해 Mac에서 띄운 엔진 API와 헷갈리지 않게 한다.

```sh
# 1. 먼저 잇고 그대로 둔다
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18731:127.0.0.1:8731 <사용자>@<Ubuntu 컴퓨터>
# 2. 다른 터미널에서 토큰을 Mac의 파일로 옮긴다(화면에 찍지 않는다)
mkdir -p -m 700 ~/.roboframework
(umask 077; ssh <사용자>@<Ubuntu 컴퓨터> 'cat <토큰 파일의 절대 경로>' > ~/.roboframework/engine-token.new) \
  && mv ~/.roboframework/engine-token.new ~/.roboframework/engine-token
```

앱의 연결 설정에는 `http://127.0.0.1:18731`과 `~/.roboframework/engine-token`의 절대 경로를 넣는다.

- **차례가 중요하다.** Ubuntu에 아무도 로그인해 있지 않으면 엔진 API는 1의 SSH 로그인으로 켜지고 그것이 끊기면 꺼진다. 토큰부터 옮기면 그 사이에 엔진 API가 다시 떠 토큰이 바뀔 수 있다.
- 엔진 API가 다시 뜰 때마다 토큰이 바뀌므로 2를 다시 한다. 그 전에는 앱이 토큰이 틀렸다고(401) 알린다. 저절로 옮기지는 않는다.
- 이 토큰으로 긴급 정지뿐 아니라 자동 투자 스위치와 키 저장까지 할 수 있다. 다 쓰면 Mac의 파일을 지운다.
- SSH가 끊기면 정지도 보낼 수 없다. Mac에서는 텔레그램 정지를 늘 함께 쓴다.

### 19.6 만드는 차례와 시험

앞의 것이 끝나야 다음을 한다. 운영 컴퓨터의 systemd에 까는 것은 5뿐이고, 사용자에게 승인받은 뒤에 한다.

| 차례 | 맡는 역할 | 하는 일 | 시험 |
| --- | --- | --- | --- |
| 1 | infra | 17.5의 `check`(`stop_reach`, `findings`), `run`이 `.env`의 경로를 넘기고 링크를 푼 자리로 띄움 | 아래의 17.5 시험. 넘기는 환경에 그 이름만 늘었는지, 셸에서 물려받은 옛 값을 덮거나 지우는지, `current`만 풀고 파이썬 링크는 풀지 않는지 |
| 2 | engine | `GET /v1/engine-check` | 가짜 `check`로 상태마다의 답. 조건이 하나라도 모자라면 `same`이 아닌지, `5`인데 견주지 못한 것과 목표 폴더만 다른 것이 `different`가 아닌지, `stop_reach`가 없는 옛 답, 위험 관리 폴더 없이 뜬 뒤 `.env`를 채운 때, 셸의 옛 값으로 뜬 때, 시간 초과, 답 없이 죽음, 함께 물음, 자식의 환경에 `ROBOFRAMEWORK_*`와 키가 없는지 |
| 3 | infra | 따로 둔 환경, `install`·`update`·`status`·`uninstall`, 단위 파일, `docker-cleanup enable`의 `current` | 아래의 까는 도구 시험. `systemd-analyze verify` |
| 4 | infra | 따로 둔 환경으로 엔진 API를 임시 폴더와 빈 포트에 띄워 본다 | `api` 묶음만으로, 작업 폴더가 엔진 폴더인 채 모든 읽기 경로와 자식이 도는지(작업 폴더에 `roboframework.py`를 둔 저장소에서도), 토큰 600과 켤 때마다 바뀜, 둘째는 `3`, LAN 주소로는 닿지 않음, `SIGTERM` 뒤 토큰 파일이 없음, 정지 파일의 권한이 앱이 띄운 때와 같음 |
| 5 | 리드, 사용자 | 운영 컴퓨터에 루프백 엔진 API와 앱을 처음 깐다. SSH로 Mac에서도 붙어 본다 | 첫 설치에서 연결, 조회, 앱 재실행, AppArmor 적용을 확인한다. 정지·해제, 다시 로그인, API 업데이트와 되돌리기는 별도 운영 시험에서 확인한다 |
| 6 | 앱 담당 | 설치 앱이 19.4의 경로로 폴더를 묻는다 | 404와 `unknown`을 "같다"로 보이지 않는지 |

**17.5의 시험.** 가짜 docker와 가짜 `/proc`으로 표의 여섯이 저마다 `no`와 `5`인지, 심볼릭 링크, `tmpfs`로 덮음, 위험 관리 파일만 덮어 붙임, `bind`가 아닌 붙임, 컨테이너 둘 가운데 하나만 어긋남을 본다. `/proc`을 볼 수 없음, 보는 사이에 컨테이너가 바뀜, 데몬이 다른 컴퓨터, 망가진 위험 관리 파일은 `unknown`이어야 한다. 바른 기본 구성은 `yes`여야 한다. 통합 시험([test_mount_reach](../../../tests/integration/test_mount_reach.py))은 네트워크 없는 시험용 컨테이너로 바른 구성, 잠시 멈춤, 폴더를 옮기고 새로 만든 때, `tmpfs`, 다른 사용자의 컨테이너를 진짜로 보고 그 컨테이너만 지운다. 매매 컨테이너의 이름표를 붙이지 않는다. 붙이면 도는 앱의 확인이 시험용을 매매 컨테이너로 센다.

**차례 4의 시험.** [test_engine_service](../../../tests/integration/test_engine_service.py)가 지금 작업 트리의 코드를 임시 저장소에 커밋하고 도구가 하는 그대로 환경을 만들어([Engine](../../../tests/integration/test_engine_service.py#Engine), [engine](../../../tests/integration/test_engine_service.py#engine), [started](../../../tests/integration/test_engine_service.py#started) 픽스처) 빈 포트에 띄운다. `ROBOFRAMEWORK_DOCKER_TESTS=1`일 때만 돈다. docker가 없는 `PATH`로 띄워 도는 매매 컨테이너와 견주지 않는다. 패키지는 이 컴퓨터의 `uv` 보관함에서 먼저 찾는다. systemd는 부르지 않으므로 단위의 속성 아래에서 도는지는 차례 5에서 본다.

**까는 도구의 시험.** 가짜 systemctl, 임시 폴더, 지어낸 프로세스로 한다.

- 다른 엔진 API가 잠금을 쥔 채의 `install`과 `update`: 아무것도 바꾸지 않고 멈춘다.
- `update` 둘을 함께: 하나만 하고 다른 하나는 바로 끝난다. `install`과 `update`를 함께 해도 같다.
- 셸에만 있는 옛 `ROBOFRAMEWORK_*`, systemd가 물려받은 옛 값, 셸에만 있는 `XDG_DATA_HOME`: 셸과 단위의 값이 다르면 이름을 말하고 깔지 않는다. `docker`가 단위의 `PATH`에 없는 때와 일회용 서비스에서 `docker`가 돌지 않는 때(snap)도 같다.
- 쉬는 쪽을 쓰는 정리 자식, `current`로 도는 예약된 정리가 있는 때: 바꾸지 않고, 그 프로세스를 끄지도 않는다.
- 남의 엔진 API가 `/v1/health`에 답함, 옛 토큰 파일이 남음, 새 것이 떴다가 10초 안에 죽음: 떴다고 하지 않는다.
- 새 것이 뜨지 않으면 앞의 것으로 돌아간다. 되돌려도 뜨지 않으면 표의 넷째 줄대로 끝난다.
- 차례의 단계마다 도구를 죽인 뒤: `current`가 늘 온전한 환경을 가리키고, `status`가 끊긴 것을 말하며, `--recover`가 끝낸다.
- 고치던 파일이 새 환경에 들어가지 않는다. 까는 도중의 실패마다 단위 파일이 앞으로 돌아간다.
- 다시 띄우기와 되돌리기의 바로 앞에 정지가 닿지 않는 동안을 말한다. 그 앞에서 디스크가 차거나 `daemon-reload`가 실패하면 도는 프로세스가 그대로이고, 뜨지 않는다고 하지 않는다.
- 표 없는 폴더, 링크, 틀린 이름: 아무것도 지우거나 끄지 않는다. 커밋되지 않은 파일의 수, 포트의 양 끝, `disable`까지 실패한 깔기도 본다.
- 단위의 모양이 달라진 업데이트: 새 단위로 뜨고, 실패하면 링크와 단위가 함께 돌아간다. 앞의 쪽도 뜨지 않으면 `--recover`가 기록을 지우고 끝나 다음 `update`를 할 수 있다.

**최초 설치와 읽기 확인(차례 5).** 패키지와 엔진 후보를 검증하고 사용자에게 첫 설치와 조회 범위를 승인받으면 바로 진행할 수 있다. 별도 시간대를 잡을 필요가 없다. 적용 범위는 데스크톱 앱과 새 루프백 엔진 API이며 설치 확인은 조회로 끝낸다. 아래의 `engine-api`는 저장소에서 `uv run --extra api python -m roboframework.services engine-api`로 실행한다. 각 단계의 확인을 마친 뒤 다음으로 간다.

1. `git status`와 `git log -1`로 설치에 쓸 저장소의 `HEAD`가 승인된 엔진 커밋인지 확인하고 검증한 Ubuntu 패키지의 SHA-256을 대조한다.
2. `engine-api install --dry-run`으로 단위 파일의 `.env` 경로, 포트, `PATH`를 확인한다. 사용자 승인 범위에서 같은 `.env`와 포트로 `engine-api check --json`을 실행해 `state: ready`, `stop_reach: yes`와 경고 유무를 확인한다. `stop_reach`는 정지 파일의 경로를 대조한 결과다.
3. 기존 엔진 API의 실행 여부와 포트가 비어 있는지 확인한다. 엔진 API가 이미 실행 중이면 기존 서비스의 업데이트 또는 전환 절차로 다룬다.
4. `engine-api install`을 실행하고 출력된 루프백 주소와 토큰 파일 경로를 기록한다. `engine-api status`에서 서비스가 `active`이고 로그인 시 자동 시작하도록 등록됐으며 승인된 커밋이 실행 중인지 확인한다. `journalctl --user -u roboframework-engine-api`에서 시작 오류와 키·토큰 노출 여부를 확인한다.
5. 검증한 데스크톱 패키지를 설치한다. 일반 사용자로 앱을 열어 AppArmor 프로필 적용을 확인하고 위 주소와 토큰 파일로 연결한다. `GET /v1/engine-check`에서 승인 범위의 정지 파일이 일치(`same`)하는지와 현재 정지 상태 조회를 확인한다. 앱을 닫았다 다시 열어 연결과 서비스 상태를 확인하고 종료한다.

**운영 정지·해제와 API 재시작·복구 시험(차례 5).** 상태를 바꾸는 이 시험은 별도로 승인받아 매매가 없는 때에 진행한다. 다음 매매까지 정지 해제와 복구를 확인할 시간을 둔다.

1. 텔레그램 `/halt`로 정지한 뒤 텔레그램 `/resume`(실전 창구를 켰으면 `/resume 모의`)으로 해제하고 `/status`로 확인한다. 앱에서 정지를 해제할 때도 텔레그램을 쓴다. 텔레그램 해제에 실패하면 저장소에서 `uv run python -m roboframework.risk --settings <한도 파일> resume`을 실행한다. 한도 파일은 `.env`의 `ROBOFRAMEWORK_RISK_DIR` 폴더 안의 `ROBOFRAMEWORK_RISK_SETTINGS_NAME`(비면 `risk.toml`)이다. `resumed`가 나와야 해제된 것이고, `not halted`가 나오면 한도 파일 경로를 확인한다.
2. 앱에서 긴급 정지를 누르고 1의 절차로 해제한다. 텔레그램과 앱에서 정지와 해제 상태를 확인한다.
3. 로그아웃했다 다시 로그인해 `status`를 확인한다. 디스크나 Docker가 늦게 준비되면 1분쯤 뒤에 다시 확인한다. 서비스를 명시적으로 중지했을 때 자동으로 되살아나지 않는지 확인하고 다시 시작한다.
4. `engine-api update`를 한 번 한다. 커밋이 같아도 된다. 다시 띄우기 전의 안내, 쪽(`a`, `b`) 전환, 앱의 자동 재연결을 확인한다.
5. **되돌리기를 시험한다.** 확인은 통과하고 기동에는 실패하는 커밋을 임시 작업 폴더에서 만든다. 1~2분 뒤 "업데이트하지 못했고 앞의 것이 돈다"로 끝나고 `status`가 4에서 확인한 커밋을 가리키며 앱이 다시 연결되는지 본다. 도중에 끊겼으면 바로 `engine-api update --recover`를 실행한다.

    ```bash
    folder=$(mktemp -d)
    git worktree add --detach "$folder/broken" HEAD
    echo 'raise SystemExit(1)' > "$folder/broken/src/roboframework/api/__main__.py"
    git -C "$folder/broken" commit --no-verify -am "되돌리기 시험(버린다)"
    uv run --extra api python -m roboframework.services engine-api update --ref "$(git -C "$folder/broken" rev-parse HEAD)"
    git worktree remove --force "$folder/broken"
    ```

6. 마지막으로 텔레그램 `/status`로 정지가 해제됐는지 확인하고 매매 컨테이너 상태를 대조한다.

그만두려면 어디서든 `engine-api uninstall`을 하고 앱에서 전처럼 엔진 API를 띄운다. `uninstall`이 멈추면 `systemctl --user disable --now roboframework-engine-api.service`로 서비스만 끈다. `.env`, 계좌 폴더, 키 저장소, 매매 컨테이너는 어느 쪽에서도 바뀌지 않는다.

표의 차례 1과 2는 앱 패키지 검증보다 먼저 끝낸다. 차례 3이 늦어지면 앱을 17절의 명령으로 띄운 엔진 API에 연결해 검증할 수 있다.
