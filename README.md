# RoboFramework

머신러닝·딥러닝으로 자동 투자하고, 투자 전략이 스스로 진화하는 오픈소스 로보어드바이저 프레임워크다. 내려받아 자기 컴퓨터에서 실행하고, 자기 키로 자기 계좌만 운용한다.

> **지금은 개발 중이다. 시세 수집 서비스는 켤 수 있고, 자동 투자는 아직 할 수 없다.**

## 무엇을 하나

- 에이전트가 투자 전략을 모으고, 통계량을 계산하는 툴로 바꾼다.
- 통계량으로 예측 모델과 강화학습 매매 모델을 만들고 백테스트한다.
- 결과를 평가해 에이전트와 전략을 개선한다.
- 데스크톱 앱에서 모델, 키, 계좌, 투자 이력을 관리하고 자동 투자를 켜고 끈다.

국내 주식, 미국 주식, ETF로 시작하며 증권사는 한국투자증권을 쓴다. 투자 모델, LLM, 증권사, 시장 데이터는 갈아 끼울 수 있게 만든다.

## 투자 책임

이 프로그램은 투자 조언이 아니며 수익을 보장하지 않는다. 손실을 볼 수 있고, 이 프로그램으로 하는 투자의 책임은 사용하는 본인에게 있다.

## 설치와 실행

지금 쓸 수 있는 기능은 시세 수집이고, 데스크톱 앱은 뼈대만 있다. 개발에는 [uv](https://docs.astral.sh/uv/)와 Node.js 22.12 이상이 필요하다. 저장소 루트에서 실행한다.

```sh
uv run pytest            # 엔진 단위 테스트
npm install              # 데스크톱 앱 의존성 설치
npm test                 # 데스크톱 앱 단위 테스트
npm run build            # 데스크톱 앱 타입 검사와 빌드
npm start                # 빌드한 데스크톱 앱 실행 (처음에 Electron 실행 파일을 받는다)
```

### 새 컴퓨터 준비

NVIDIA GPU가 있는 Ubuntu와 Mac(애플 칩)을 지원한다. 아래 명령은 아무것도 설치하지 않고, 빠진 것과 설치 명령을 차례로 보여 준다.

```sh
bash deploy/setup.sh
```

### 시세 수집 서비스

한국 주식의 일봉, 테마·업종 파일, ETF가 담은 종목을 날마다 받아 자기 컴퓨터에 저장한다. 한국투자증권과 공공데이터포털의 키가 필요하다. `.env.example`을 `.env`로 복사해 키와 데이터 폴더를 채우고 켠다.

```sh
uv run --env-file .env python -m roboframework.services run collection   # 켠다. Ctrl+C로 끈다
uv run --env-file .env python -m roboframework.services status           # 상태를 본다
```

켜 둔 동안만 받는다. 설정과 받는 시각은 [배포 설계](knowledge/semantic/design/Deploy.md)에 있다.

## 더 읽기

- [제품 비전](knowledge/semantic/ProductVision.md): 목적, 범위, 설계 원칙
- [시스템 구조](knowledge/semantic/Architecture.md): 구성 요소와 기술 스택
- [로드맵](knowledge/prospective/Roadmap.md): 할 일과 상태
- [문서 인덱스](knowledge/index.md): 개발 규칙을 포함한 모든 문서

## 라이선스

아직 정하지 않았다.
