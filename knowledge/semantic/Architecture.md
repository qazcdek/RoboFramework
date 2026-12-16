# 시스템 구조

이 문서는 [제품 비전](ProductVision.md)을 어떤 구성 요소와 기술로 만드는지, 코드를 어디에 두고 어떻게 테스트하는지 정한다. 구성 요소의 상세 동작은 상세 설계 문서(`knowledge/semantic/design/`)에 따로 적는다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

## 1. 전체 구조

화면과 엔진을 나눈다. 화면을 닫아도 엔진은 계속 돈다.

```text
사용자 컴퓨터                                        클라우드
┌──────────────┐     ┌───────────────────────┐      ┌──────────────┐
│ 데스크톱 앱   │────▶│ 엔진 (역할별 컨테이너)  │─────▶│ Supabase      │
│ Vue, Electron│     │ Python                │      │ 계정, 이력     │
└──────────────┘     └───────────────────────┘      └──────────────┘
                        │            │
                  Parquet 시세    증권사·데이터·LLM API
```

데스크톱 앱은 엔진 주소를 설정으로 받는다. 엔진을 서버로 옮기면 주소만 바꾼다.

## 2. 엔진의 구성 요소

| 구성 요소 | 하는 일 | 증권사 키 |
| --- | --- | --- |
| API | 데스크톱 앱의 요청을 받는다 | 없음 |
| 데이터 수집 | 시세를 받아 Parquet로 쌓는다 | 시세 조회에 필요하면 읽기용으로만 쓴다 |
| 학습 | 예측 모델과 강화학습 모델을 학습한다 | 없음 |
| 추론 | 학습한 모델로 예측값과 목표 비중을 낸다 | 없음 |
| 백테스트 | 과거 데이터로 모델을 평가한다 | 없음 |
| 에이전트 | LLM으로 전략과 코드를 만들고 진화시킨다 | 없음 |
| 격리 실행 | 에이전트와 외부 모델의 코드를 실행한다 | 없음 |
| 위험 관리 | 손실·주문 한도를 검사하고 긴급 정지를 건다 | 없음 |
| 주문 | 위험 관리를 통과한 주문만 증권사에 낸다 | 있음 |

- 주문은 `추론 → 자금 배분 → 위험 관리 → 주문` 순서로만 흐른다. 위험 관리를 건너뛰는 길을 두지 않는다.
- 자금 배분은 보유 주기별 전략 묶음에 자금을 나누고, 같은 종목의 엇갈린 주문을 조정한다.
- 엔진이 다시 켜지면 새 주문을 내기 전에 증권사의 실제 잔고와 주문을 먼저 맞춰 본다.

## 3. 모듈 인터페이스

갈아 끼우는 부분은 추상 클래스를 상속해 만든다. 다른 코드는 추상 클래스만 안다.

| 추상 클래스 | 맡는 것 | 첫 구현 |
| --- | --- | --- |
| `LLMClient` | LLM 호출 | Gemini |
| `BrokerClient` | 계좌 조회와 주문 | 한국투자증권 |
| `MarketDataSource` | 시세와 종목 정보 | 국내는 KRX와 한국투자증권, 미국은 FMP |
| `PredictionModel` | 통계량을 받아 예측값과 확신도를 낸다 | 기본 제공 모델 |
| `TradingPolicy` | 통계량과 예측값을 받아 목표 비중을 낸다 | 기본 제공 모델 |

엔진 패키지 안의 자리는 다음과 같다. 구성 요소의 하위 패키지는 그 구성 요소를 만드는 태스크에서 더한다.

| 모듈 | 담는 것 |
| --- | --- |
| `roboframework.market` | 시장, 종목, 시세처럼 여러 구성 요소가 함께 쓰는 시장 타입 |
| `roboframework.llm` | `LLMClient`와 그 구현 |
| `roboframework.broker` | `BrokerClient`와 그 구현 |
| `roboframework.marketdata` | `MarketDataSource`와 그 구현 |
| `roboframework.models` | `PredictionModel`, `TradingPolicy`와 투자 모델 설명서 |
| `roboframework.services` | 컨테이너마다 도는 서비스의 실행기 |
| `roboframework.storage` | 시세를 Parquet로 쌓고 읽는 저장소 (M2에서 만든다) |
| `roboframework.collector` | 정해진 때 시세를 받아 저장소에 쌓는 수집기 (M2에서 만든다) |
| `roboframework.features` | 시세에서 통계량을 계산하는 툴 (M2에서 만든다) |
| `roboframework.backtest` | 진화가 볼 수 없는 검증 구간을 둔 백테스트 (M2에서 만든다) |
| `roboframework.allocation` | 목표 비중을 주식 수로 바꾸는 자금 배분 (M2에서 만든다) |

투자 모델에는 입출력 형식, 대상 시장, 보유 주기, 학습 기간, 필요한 데이터, 버전, 백테스트 결과를 적은 설명서를 붙인다. 정확한 형식은 상세 설계에서 정한다.

## 4. 데이터 저장

| 데이터 | 위치 |
| --- | --- |
| 회원 계정, 설정, 투자 이력, 모델 정보 | Supabase 클라우드(PostgreSQL). 회원마다 자기 행만 읽고 쓰게 행 수준 보안을 건다. |
| 시세와 학습 데이터 | 사용자 컴퓨터의 Parquet 파일 |
| 증권사·데이터·LLM 키 | 사용자 컴퓨터에 암호화해 둔다. 클라우드, 로그, 저장소에 남기지 않는다. |
| 주문 기록 | 사용자 컴퓨터에 먼저 적고 Supabase에 맞춘다. 연결이 끊겨도 기록이 남게 하기 위해서다. |

## 5. 기술 스택

| 부분 | 기술 |
| --- | --- |
| 엔진 | Python 3.12 이상, PyTorch. 의존성과 실행은 uv로 관리한다. |
| 화면 | Vue, TypeScript, Vite, Electron |
| 저장소 | Supabase 클라우드(PostgreSQL, 로그인), Parquet |
| 컨테이너 | Docker Compose. 컴퓨터 여러 대로 넓힐 때 k8s로 옮긴다. |
| 테스트 | pytest(엔진), Vitest(화면) |

## 6. 디렉터리 구조

| 경로 | 용도 |
| --- | --- |
| `src/roboframework/` | 엔진 Python 패키지. 구성 요소마다 하위 패키지를 둔다. |
| `src/desktop/` | 데스크톱 앱(Vue, Electron) |
| `tests/unit/` | 단위 테스트. 안에서 `roboframework/`와 `desktop/`으로 나눈다. |
| `tests/integration/` | 통합 테스트 |
| `tests/e2e/` | 종단 테스트 |
| `deploy/` | Dockerfile과 Docker Compose 설정 |
| `supabase/` | 데이터베이스 마이그레이션과 행 수준 보안 정책 |
| `pyproject.toml`, `uv.lock`, `.python-version` | 엔진의 Python 프로젝트 설정. uv가 읽는다. |
| `package.json`, `package-lock.json` | 데스크톱 앱의 npm 프로젝트 설정. 앱의 빌드·테스트 설정 파일은 `src/desktop/`에 두고, 이 파일의 스크립트가 그것을 부른다. |

엔진과 데스크톱 앱의 뼈대, 단위 테스트 폴더는 M1-T1에서 만들었다. 각 구조는 [엔진 설계](design/Engine.md)와 [데스크톱 앱 설계](design/Desktop.md)에 있다. `tests/integration/`, `tests/e2e/`, `deploy/`, `supabase/`는 그 일을 시작하는 태스크에서 만든다.

npm 프로젝트 설정을 `src/desktop/`이 아니라 루트에 두는 것은 `node_modules/`를 코드 루트(`src/`, `tests/`) 밖에 만들기 위해서다. [검증 도구](../procedural/VerificationTools.md#2-공통-모듈)는 `.gitignore`와 상관없이 코드 루트 아래의 모든 코드 파일을 검사한다.

## 7. 언어와 스타일

- Python은 `snake_case`(함수·변수)와 `PascalCase`(클래스)를 쓰고, 공개 함수에 타입을 적는다.
- TypeScript는 `camelCase`(함수·변수)와 `PascalCase`(컴포넌트·타입)를 쓴다.
- 화면의 로직은 `.ts` 파일에 두고 `.vue` 파일은 표시만 맡긴다. `.vue`는 [포인터 규약](../procedural/Traceability.md#7-언어별-심볼-규칙)의 검사 대상이 아니기 때문이다.
- 금액과 수량 계산에는 부동소수점을 쓰지 않는다. 모델의 학습과 추론은 예외다.

## 8. 테스트

| 종류 | 폴더 | 실행하는 것 |
| --- | --- | --- |
| 단위 | `tests/unit/` | 통계량, 위험 관리, 자금 배분 같은 함수와 클래스. 외부 API는 대신한다. |
| 통합 | `tests/integration/` | 컨테이너 사이의 약속, 저장소 읽기와 쓰기, 행 수준 보안 |
| 종단 | `tests/e2e/` | 화면에서 모의투자를 켜고 이력을 보는 흐름 |

- 테스트는 실전 계좌에 주문을 내지 않는다.
- 백테스트 테스트는 미래 데이터를 미리 보는 실수가 없는지 확인한다.
- 실행 명령은 엔진 `uv run pytest`, 화면 `npm test`(Vitest)이고, 화면의 타입 검사는 `npm run typecheck`다. 루트에서 실행한다.
- [설정](../procedural/VerificationTools.md#11-설정)의 `check.commands`에는 엔진 `uv run pytest`와 화면 `npm install --no-audit --no-fund && npm test && npm run typecheck`를 적는다. CI는 일괄 검사만 실행하고 의존성을 따로 설치하지 않으므로 화면 명령이 설치부터 한다. 이미 설치되어 있으면 설치는 곧 끝난다. `uv run`은 스스로 의존성을 맞춘다.
- 컨테이너를 실제로 띄우는 통합 테스트는 이미지를 만들어 느리므로 일괄 검사에서 돌리지 않는다. 기본 `uv run pytest`에서는 건너뛰고, `ROBOFRAMEWORK_DOCKER_TESTS=1 uv run pytest tests/integration`처럼 환경 변수를 켤 때만 돈다. Docker 설정을 바꾸는 작업은 끝내기 전에 이 명령을 돌린다.
- 화면 명령은 Node.js 22.12 이상이 필요하다. Electron 실행 파일은 설치 때 받지 않고 앱을 처음 띄울 때 받으므로 테스트에는 필요 없다.

## 9. 미결정 사항

- 컨테이너 사이의 통신과 작업 대기열
- 키를 암호화하는 열쇠의 위치. 화면이 닫혀도 엔진이 다시 켜질 수 있어야 한다.
- 투자 모델의 파일 형식과 격리 실행 방식
- 엔진을 설치하고 켜는 방법. Docker를 사용자가 따로 설치하게 할지 정해야 한다.
