# 키 보관 설계

이 문서는 증권사·데이터·LLM·텔레그램 키를 사용자 컴퓨터에 암호화해 두는 키 보관 `roboframework.secrets`의 상세 설계다. 암호화 열쇠를 둘 곳의 비교와 잠정안, 저장 파일 형식, 키를 읽는 한 곳, 명령, 서비스와 Docker에 붙이는 계약, 테스트를 정한다. 엔진 패키지 전체의 구성과 테스트 실행 방법은 [엔진 설계](Engine.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

## 1. 원칙

- 키 값은 사용자 컴퓨터에만 둔다. 클라우드, 로그, 저장소(git)에 남기지 않는다.
- 키 값은 화면, 로그, 예외 메시지, `repr`에 내지 않는다. 오류에는 키 **이름**만 담는다. 이름은 비밀이 아니다.
- 저장 파일에는 값을 암호화해 둔다. 암호화 열쇠는 저장 파일과 다른 파일에 둔다([2. 열쇠를 둘 곳](#2-열쇠를-둘-곳)).
- 엔진과 서비스는 사람 손 없이 다시 켜져도 키를 읽을 수 있어야 한다. 그래서 시작할 때 사람이 무엇을 넣어야 하는 방식은 쓰지 않는다.
- 실전 주문용 키의 이름은 `KIS_LIVE_ORDER_APP_KEY`, `KIS_LIVE_ORDER_APP_SECRET`, `KIS_LIVE_ORDER_ACCOUNT_NO`다([실전 투자를 켜는 절차 설계 4.5](EngineLive.md#45-키)). 저장 파일에서만 읽는다([5](#5-키를-읽는-한-곳)). 아직 이 키를 읽는 코드(실전 구현)는 없다.
- 엔진 코드는 키를 한 곳([get_secret](#5-키를-읽는-한-곳))에서만 읽는다. 옮기는 동안에는 저장 파일에 없으면 지금처럼 환경 변수를 읽는다.

## 2. 열쇠를 둘 곳

### 2.1 견준 선택지

기준은 셋이다. (가) Ubuntu 서버에서 화면 없이, 재부팅 뒤 사람이 로그인하지 않아도 Docker 서비스가 읽을 수 있는가. (나) Mac에서도 되는가. (다) 무엇을 막는가.

| 선택지 | (가) Ubuntu, 화면 없음·재부팅·Docker | (나) Mac | (다) 막는 것과 못 막는 것 |
| --- | --- | --- | --- |
| OS 키링(GNOME Keyring, macOS 키체인. Python `keyring`) | 안 됨. Secret Service는 D-Bus 세션과 열린 키링이 있어야 한다. 화면 없이 쓰려면 D-Bus 세션을 띄우고 `gnome-keyring-daemon --unlock`에 표준 입력으로 암호를 넣어야 하고, 컨테이너에서는 `--privileged`가 필요하다고 `keyring` 문서가 적는다. 재부팅 뒤 누군가 암호를 넣어야 한다. | 로그인한 사용자의 앱에서는 된다. Docker Desktop의 컨테이너(리눅스 VM)는 호스트 키체인에 닿지 않는다. | 디스크를 통째로 가져가도 키링 암호 없이는 못 읽는다. 사용자 계정으로 도는 프로그램은 열린 키링을 읽을 수 있다. |
| 저장소 밖 열쇠 파일(권한 600) | 된다. 파일이라 재부팅 뒤에도 그대로이고, 컨테이너에는 파일 하나를 읽기 전용으로 붙이면 된다(Compose `secrets`는 `/run/secrets/<이름>`에 파일 하나를 bind mount한다). | 된다. 같은 코드와 같은 파일이다. | 저장 파일만 새는 경우(백업, 클라우드 동기화, 실수로 커밋, 화면 공유)를 막는다. 사용자 계정이나 root를 얻은 사람은 둘 다 읽는다. |
| 사람이 넣는 암호문에서 만든 열쇠(KDF) | 안 됨. 켤 때마다 사람이 암호문을 넣어야 한다. 암호문을 파일에 두면 열쇠 파일과 같아진다. | 같은 이유로 자동 재시작이 안 된다. | 디스크를 가져가도 암호문 없이는 못 읽는다. 사람 손 없이 다시 켜지는 것과 맞지 않는다. |
| systemd credentials(`systemd-creds`, `LoadCredentialEncrypted=`) | 된다. systemd 250부터 있고(Ubuntu 22.04 이상), TPM2나 root만 읽는 호스트 열쇠 `/var/lib/systemd/credential.secret`로 AES256-GCM 암호화한다. 서비스는 `$CREDENTIALS_DIRECTORY`의 파일로 받는다. 컨테이너에 넘기려면 그 서비스가 `docker compose`를 띄우며 파일을 붙여야 한다. | 안 됨. macOS에는 systemd가 없다. | TPM2를 쓰면 디스크를 다른 기계로 옮겨도 못 읽는다. 열쇠가 사용자 계정 밖(root, TPM)에 있다. 리눅스 전용이고 설치 절차가 길다. |

### 2.2 같은 곳에 두면

열쇠와 저장 파일이 같은 사용자 계정의 디스크에 있으면, 그 계정을 얻은 사람에게서는 막지 못한다. 그래도 얻는 것은 셋이다.

- 저장 파일만 새는 흔한 사고(데이터 폴더 백업, 클라우드 동기화, 저장소에 실수로 넣음, 화면에 `cat`)에서 값이 보이지 않는다. 그래서 열쇠는 저장 파일과 **다른 폴더**에 두고, 백업·동기화에서 빼라고 안내한다.
- 값이 평문 `.env`처럼 `grep`이나 로그 수집에 걸리지 않는다.
- 나중에 열쇠만 systemd credentials나 키링으로 옮겨도 저장 파일 형식은 그대로다. 열쇠를 어디서 얻는지만 바뀐다.

### 2.3 잠정안

**저장소 밖 열쇠 파일(권한 600)** 을 잠정안으로 한다. Ubuntu 서버와 Mac에서 같은 코드로, 화면 없이, 재부팅 뒤에도, Docker 안에서도 된다. 사용자 검토에 올린다. 더 강한 보호가 필요해지면 Ubuntu에서는 열쇠 파일을 systemd credentials로 감싸는 것을 다음 단계로 둔다(열쇠 파일의 경로만 `$CREDENTIALS_DIRECTORY` 아래로 바뀐다).

## 3. 파일과 경로

### 3.1 경로

| 파일 | 환경 변수 | 기본 경로 |
| --- | --- | --- |
| 열쇠 파일 | `ROBOFRAMEWORK_SECRETS_KEY_FILE`([KEY_FILE_ENV](../../../src/roboframework/secrets/store.py#KEY_FILE_ENV)) | `$XDG_CONFIG_HOME/roboframework/secrets.key`, 없으면 `~/.config/roboframework/secrets.key` |
| 저장 파일 | `ROBOFRAMEWORK_SECRETS_FILE`([STORE_FILE_ENV](../../../src/roboframework/secrets/store.py#STORE_FILE_ENV)) | `$XDG_DATA_HOME/roboframework/secrets.json`, 없으면 `~/.local/share/roboframework/secrets.json` |

- [SecretPaths](../../../src/roboframework/secrets/store.py#SecretPaths)는 두 경로(`key_file`, `store_file`)다. [SecretPaths.from_env](../../../src/roboframework/secrets/store.py#SecretPaths.from_env)`(environ: Mapping[str, str]) -> SecretPaths`가 위 표대로 정한다. 환경 변수가 비었으면 없는 것으로 본다. 상대 경로는 받지 않는다(`ValueError`). 어느 폴더에서 켜느냐에 따라 다른 파일을 읽지 않게 하기 위해서다.
- 두 파일은 저장소 밖에 둔다. 기본 경로가 서로 다른 폴더인 것은 [2.2](#22-같은-곳에-두면)의 이유다.

### 3.2 열쇠 파일

- 무작위 32바이트(AES-256 열쇠)를 base64로 적은 한 줄이다.
- [create_key](../../../src/roboframework/secrets/store.py#create_key)`(path: Path) -> None`은 열쇠를 만든다. 폴더가 없으면 권한 700으로 만들고, 파일은 권한 600으로 새로 만든다(`O_EXCL`). 이미 있으면 `FileExistsError`다. 있는 열쇠를 덮어써 저장 파일을 못 읽게 되는 일을 막는다.
- [load_key](../../../src/roboframework/secrets/store.py#load_key)`(path: Path) -> bytes`는 열쇠를 읽는다. 다음은 모두 [SecretKeyError](../../../src/roboframework/secrets/store.py#SecretKeyError)다. 파일이 없거나 읽을 수 없음, 그룹이나 다른 사용자에게 권한이 있음(`mode & 0o077`이 0이 아님. ssh의 개인 키와 같은 규칙), base64가 아니거나 32바이트가 아님. POSIX가 아닌 곳에서는 권한을 보지 않는다.

### 3.3 저장 파일

UTF-8 JSON 하나다. 권한 600으로, 같은 폴더의 임시 파일에 쓰고 이름을 바꿔 저장한다.

```json
{
  "version": 1,
  "key_id": "<열쇠 확인값, 16진수 32자>",
  "entries": {
    "KIS_APP_KEY": {"nonce": "<base64 12바이트>", "ciphertext": "<base64>"}
  }
}
```

- 값마다 AES-256-GCM으로 암호화한다(`cryptography`의 `AESGCM`). 논스는 값마다 무작위 12바이트이고, 키 이름을 연관 데이터로 넣는다. 그래서 저장 파일을 손으로 고쳐 두 키의 암호문을 맞바꾸면 복호화가 실패한다.
- `key_id`는 `SHA-256("roboframework-secrets-key-id" ‖ 열쇠)`의 앞 16바이트다. 열쇠를 드러내지 않고, 다른 열쇠로 연 것을 값 하나하나를 풀기 전에 알려 준다.
- 키 이름은 평문이다. 이름을 보는 `list`가 열쇠 없이 되게 하기 위해서다.
- 버전이 1이 아니거나, 모양이 다르거나, JSON이 아니면 [SecretStoreError](../../../src/roboframework/secrets/store.py#SecretStoreError)다.

## 4. 저장소

[roboframework.secrets](../../../src/roboframework/secrets/__init__.py)는 이 절과 [3](#3-파일과-경로)·[5](#5-키를-읽는-한-곳)절의 공개 심볼을 다시 내보낸다.

[SecretStore](../../../src/roboframework/secrets/store.py#SecretStore)`(paths: SecretPaths)`는 저장 파일 하나다. 부를 때마다 파일을 새로 읽는다. `repr`에는 경로만 담는다.

- 키 이름은 `[A-Z][A-Z0-9_]*`이어야 한다. [require_name](../../../src/roboframework/secrets/store.py#require_name)`(name: object) -> str`이 검사해, 문자열이 아니면 `TypeError`, 모양이 틀리면 `ValueError`(이름은 메시지에 담는다)를 낸다. `.env`의 이름을 그대로 쓴다. 지금 쓰거나 쓸 이름은 `KIS_APP_KEY`, `KIS_APP_SECRET`, `KIS_PAPER_*`, `DATA_GO_KR_API_KEY`, `GEMINI_API_KEY`(유료), `GEMINI_FREE_API_KEY`(무료 등급), `TELEGRAM_BOT_TOKEN` 등이다. 목록을 코드에 고정하지 않는다.
- 값은 비지 않은 문자열이다. 아니면 `TypeError`나 `ValueError`이고, 메시지에 값을 담지 않는다.
- [SecretStore.names](../../../src/roboframework/secrets/store.py#SecretStore.names)`() -> tuple[str, ...]`: 저장된 이름을 정렬해 돌려준다. 저장 파일이 없으면 빈 튜플이다. 열쇠를 읽지 않는다.
- [SecretStore.get](../../../src/roboframework/secrets/store.py#SecretStore.get)`(name: str) -> str | None`: 값을 풀어 돌려준다. 이름이 없으면 `None`이다. 열쇠가 없거나 틀리면(`key_id`가 다르거나 복호화 실패) 이름을 담은 `SecretKeyError`다.
- [SecretStore.get_together](../../../src/roboframework/secrets/store.py#SecretStore.get_together)`(names) -> dict[str, str]`: 이름 여럿을 **파일을 한 번만 읽어** 푼다. 없는 이름은 빠진다. 부를 때마다 새로 읽는 `get`을 여러 번 부르면 그 사이에 바뀐 파일의 옛것과 새것이 섞일 수 있어, 짝이 맞아야 하는 키에 쓴다. 오류는 `get`과 같다.
- [SecretStore.set](../../../src/roboframework/secrets/store.py#SecretStore.set)`(name: str, value: str) -> None`: 값을 넣거나 바꾼다. 저장 파일과 열쇠가 모두 없으면 열쇠를 새로 만든다(`create_key`). 저장 파일이 있는데 열쇠가 없으면 새로 만들지 않고 `SecretKeyError`다. 새 열쇠로는 있는 값을 풀 수 없기 때문이다. 열쇠가 저장 파일의 `key_id`와 다르면 `SecretKeyError`다.
- [SecretStore.delete](../../../src/roboframework/secrets/store.py#SecretStore.delete)`(name: str) -> bool`: 지우고 참을, 없었으면 거짓을 돌려준다. 열쇠를 읽지 않는다.
- [SecretStore.replace_all](../../../src/roboframework/secrets/store.py#SecretStore.replace_all)`(values: Mapping[str, str]) -> None`: 든 것을 모두 `values`로 바꾼다. 비었으면 모두 지운다. 파일을 한 번만 바꾸므로 끊겨도 옛것과 새것이 섞이지 않는다. 짝이 맞아야 하는 키를 서비스마다의 파일로 나눌 때 쓴다([배포 설계 4.1.2](Deploy.md#412-서비스마다-나눈-키-저장소)).
- **쓰기 잠금**: `set`, `replace_all`, `delete`는 읽고 고쳐 쓰는 동안 저장 파일 옆의 잠금 파일 `<저장 파일>.lock`(권한 600)에 배타적 `flock`을 건다. 명령줄(`python -m roboframework.secrets`)과 엔진 API가 겹쳐 써도 앞서 쓴 이름이 사라지지 않는다. 잠금을 30초 안에 얻지 못하면 `SecretStoreError`다. 읽기(`names`, `get`)는 잠그지 않는다(이름 바꾸기로 저장하므로 반쯤 쓴 파일을 읽지 않는다).
- 오류의 바탕 클래스는 [SecretError](../../../src/roboframework/secrets/store.py#SecretError)다. `SecretKeyError`, `SecretStoreError`, `SecretEnvironmentError`, [SecretNotFoundError](../../../src/roboframework/secrets/store.py#SecretNotFoundError)가 이것을 상속한다. 다른 라이브러리의 예외를 감쌀 때 원래 예외를 잇지 않는다(`from None`). 원래 예외의 메시지에 파일 내용이 섞일 수 있기 때문이다.

## 5. 키를 읽는 한 곳

[get_secret](../../../src/roboframework/secrets/access.py#get_secret)`(name: str, *, environ: Mapping[str, str] | None = None) -> str`는 엔진 코드가 키를 읽는 한 곳이다. `environ`을 주지 않으면 `os.environ`이다.

1. `environ`으로 [SecretPaths.from_env](#31-경로)를 정하고, 저장 파일에 그 이름이 있으면 그 값을 돌려준다. 열쇠가 없거나 틀리면 `SecretKeyError`를 그대로 낸다. 환경 변수로 넘어가지 않는다. 저장 파일에 넣었는데 다른 값이 쓰이는 것을 감추지 않기 위해서다.
2. 저장 파일이 없거나 그 이름이 없으면 같은 이름의 환경 변수를 읽는다. 비지 않았으면 그 값이다.
3. 둘 다 없으면 이름을 담은 `SecretNotFoundError`다.

**실전 주문용 키는 환경 변수에서 읽지 않는다.** 이름이 [LIVE_ORDER_PREFIX](../../../src/roboframework/secrets/envfile.py#LIVE_ORDER_PREFIX)(`KIS_LIVE_ORDER_`)로 시작하면 1의 저장 파일만 보고, 없으면 바로 3이다. 읽기 앞에 환경을 보아 그 말로 시작하는 이름이 비지 않은 값으로 **하나라도** 있으면, 저장 파일에 값이 있어도 [SecretEnvironmentError](../../../src/roboframework/secrets/store.py#SecretEnvironmentError)로 거절한다(메시지에는 이름만). `.env`에 남은 줄이나 컨테이너의 환경으로 샌 것을 그대로 쓰지 않기 위해서다. 다른 이름의 읽기는 이 검사를 하지 않고 앞과 같다.

**실전 주문용 키 셋은 함께 얻는다.** [read_live_order_keys](../../../src/roboframework/secrets/live_order.py#read_live_order_keys)`(environ) -> LiveOrderKeys`가 [LIVE_ORDER_NAMES](../../../src/roboframework/secrets/live_order.py#LIVE_ORDER_NAMES)의 셋을 `get_together`로 읽는다. 환경의 검사는 위와 같고([refuse_live_order_environment](../../../src/roboframework/secrets/access.py#refuse_live_order_environment)), 하나라도 없거나 비었으면 없는 이름을 담은 `SecretNotFoundError`다. [LiveOrderKeys](../../../src/roboframework/secrets/live_order.py#LiveOrderKeys)의 `repr`에는 값이 없다. 실전 연결을 만드는 자리([실전 절차 설계 3.4](EngineLive.md#34-허가와-실전-연결의-코드))와 허가를 만드는 명령만 쓴다.

- 지금 키를 읽는 곳(수집 서비스의 설정 등)을 `get_secret`으로 바꾸는 일은 그 코드의 범위(서비스)에서 한다([7. 서비스와 Docker에 붙이는 계약](#7-서비스와-docker에-붙이는-계약)).

## 6. 명령

[main](../../../src/roboframework/secrets/cli.py#main)`(argv=None, *, environ=None, stdin=None) -> int`는 `python -m roboframework.secrets`([진입점](../../../src/roboframework/secrets/__main__.py))의 명령을 실행하고 종료 코드를 돌려준다. 경로는 [3.1](#31-경로)대로 환경 변수에서 정한다. 값을 출력하는 명령은 없다.

| 명령 | 하는 일 |
| --- | --- |
| `set NAME` | 값을 넣는다. 표준 입력이 터미널이면 화면에 보이지 않게 묻고(`getpass`), 아니면 표준 입력을 끝까지 읽고 끝의 줄바꿈 하나를 뗀다. 명령줄 인자로는 받지 않는다(셸 기록과 프로세스 목록에 남기 때문이다). `stored NAME`을 출력한다. |
| `list` | 저장된 이름만 한 줄에 하나씩 출력한다. |
| `delete NAME` | 지운다. 없었으면 그렇다고 알린다. |
| `import-env [PATH]` | `.env`(기본 `./.env`)의 키를 옮긴다([6.1](#61-import-env)). |

- 종료 코드는 성공 0, 오류([SecretError](#4-저장소), 잘못된 이름, 빈 값, 읽을 수 없는 파일) 1([EXIT_ERROR](../../../src/roboframework/secrets/cli.py#EXIT_ERROR))이다. 오류 메시지는 표준 오류로 내고 값을 담지 않는다.

### 6.1 import-env

- [parse_env_file](../../../src/roboframework/secrets/envfile.py#parse_env_file)`(text: str) -> dict[str, str]`는 `.env` 내용을 읽는다. 빈 줄과 `#`로 시작하는 줄은 건너뛴다. 줄은 `NAME=value`이고 앞에 `export `가 붙어도 된다. 값이 작은따옴표나 큰따옴표로 감싸였으면 따옴표를 뗀다(안쪽은 그대로). 따옴표가 없으면 ` #` 뒤를 주석으로 보고 떼며, 앞뒤 공백을 뗀다. 모양이 틀린 줄은 **줄 번호만** 담은 `ValueError`다. 같은 이름이 다시 나오면 뒤의 것이 이긴다.
- 옮기는 이름은 [is_secret_name](../../../src/roboframework/secrets/envfile.py#is_secret_name)`(name: str) -> bool`이 참인 것이다. `_KEY`, `_SECRET`, `_TOKEN`, `_PASSWORD`, `_ACCOUNT`로 끝나거나 `KIS_PAPER_`나 `KIS_LIVE_ORDER_`로 시작하는 이름이다. 실전 주문용 키는 옮긴 뒤 `.env`에서 줄을 지워야 읽힌다([5](#5-키를-읽는-한-곳)). `ROBOFRAMEWORK_`로 시작하는 이름(엔진 설정)은 옮기지 않는다. `--name NAME`(여러 번 줄 수 있다)을 주면 규칙 대신 그 이름만 옮기고, `.env`에 없는 이름이면 오류다.
- 값이 빈 이름은 옮기지 않는다.
- 출력은 이름뿐이다. 옮긴 이름마다 `imported NAME`, 규칙에 맞지 않거나 값이 비어 남긴 이름마다 `skipped NAME`을 출력한다. 끝에 `.env`는 지우지 않았으며, 옮긴 이름의 줄을 `.env`에서 지우면 된다는 안내와 그 이름 목록을 출력한다. 엔진은 옮기는 동안 두 곳을 모두 읽는다([5](#5-키를-읽는-한-곳)).

## 7. 서비스와 Docker에 붙이는 계약

서비스와 Docker 설정을 고치는 일은 이 작업이 아니라 infra 범위다. 붙일 때 지킬 것만 정한다.

- 컨테이너에는 열쇠 파일과 저장 파일을 **읽기 전용**으로 붙인다. Compose의 파일 `secrets`(컨테이너의 `/run/secrets/<이름>`에 bind mount)나 읽기 전용 볼륨을 쓴다. 그리고 `ROBOFRAMEWORK_SECRETS_KEY_FILE`, `ROBOFRAMEWORK_SECRETS_FILE`에 컨테이너 안 경로를 준다.
- 컨테이너는 열쇠 파일의 주인과 같은 uid로 돈다. 열쇠 파일은 권한 600이라 다른 uid는 읽을 수 없고, 권한을 넓히면 `load_key`가 거부한다.
- 이미지에는 두 파일을 넣지 않는다(`.dockerignore`, `COPY` 금지). 저장소에도 넣지 않는다.
- 서비스 코드는 키를 `get_secret`으로 읽는다. 옮기는 동안은 `env_file: .env`도 둘 수 있다.
- 키를 넣고 바꾸는 명령(`set`, `import-env`)은 호스트에서 사람이 돌린다. 컨테이너 안에서는 읽기만 한다.

## 8. 잠정 결정

- 열쇠를 둘 곳은 저장소 밖 열쇠 파일(권한 600)이다([2.3](#23-잠정안)).
- 기본 경로는 열쇠가 `~/.config/roboframework/`, 저장 파일이 `~/.local/share/roboframework/`다(Mac도 같다).
- `import-env`가 옮기는 이름의 규칙([6.1](#61-import-env)).
- 암호화 라이브러리로 `cryptography`를 실행 의존성에 더한다. 표준 라이브러리에는 인증 암호화가 없다.

## 9. 테스트

`tests/unit/roboframework/secrets/`에 둔다. 진짜 키와 외부 API를 쓰지 않고, 파일은 pytest의 임시 폴더에만 만든다. 홈 폴더의 기본 경로를 쓰지 않도록 테스트는 경로를 늘 환경 변수로 준다. 임시 경로를 담은 환경 변수는 [secrets/conftest](../../../tests/unit/roboframework/secrets/conftest.py)의 `environ`이 만든다.

| 테스트 모듈 | 검증하는 동작 |
| --- | --- |
| [secrets/test_store](../../../tests/unit/roboframework/secrets/test_store.py) | [3. 파일과 경로](#3-파일과-경로), [4. 저장소](#4-저장소): 넣고 읽기·바꾸기·지우기·이름 목록, 두 프로세스가 겹쳐 써도 모두 남음과 잠금을 얻지 못하면 `SecretStoreError`, 열쇠 자동 생성과 파일 권한(열쇠·저장 파일 600, 폴더 700), 권한이 넓은 열쇠 거부, 틀린 열쇠·없는 열쇠·망가진 열쇠, 저장 파일이 있는데 열쇠가 없으면 새로 만들지 않음, 암호문 맞바꾸기 실패, 망가진 저장 파일, 저장 파일에 평문 값이 없음, 잘못된 이름·값, 값이 `repr`·예외 메시지에 없음, 경로 정하기 |
| [secrets/test_access](../../../tests/unit/roboframework/secrets/test_access.py) | [5. 키를 읽는 한 곳](#5-키를-읽는-한-곳): 저장 파일 우선, 환경 변수 대체, 둘 다 없으면 이름을 담은 오류, 열쇠가 틀리면 환경 변수로 넘어가지 않음, 실전 주문용 키는 저장 파일에서만 읽고 환경에 하나라도 있으면 거절(오류에 값이 없음) |
| [secrets/test_envfile](../../../tests/unit/roboframework/secrets/test_envfile.py) | [6.1 import-env](#61-import-env): `.env` 읽기(주석, `export`, 따옴표, 공백), 틀린 줄의 오류에 값이 없음, 옮길 이름의 규칙 |
| [secrets/test_cli](../../../tests/unit/roboframework/secrets/test_cli.py) | [6. 명령](#6-명령): `set`(표준 입력)·`list`·`delete`·`import-env`(규칙과 `--name`), 값이 출력·로그에 나오지 않음, 오류의 종료 코드 |
