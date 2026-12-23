# 사건 기록 M3

이 문서는 M3 진행 중에 생긴 사용자·에이전트 사이의 사건을 적는다. 형식은 [작업 관리 규칙의 사건 기록](../procedural/TaskRule.md#610-사건-기록)을 따른다. 전체 문서 목록은 [문서 인덱스](../index.md)에서 확인한다.

- E824 사용자 요청: PR #2(M2)를 병합했다고 알리고 M3로 넘어가게 했다.
  - 날짜: 2026-12-23
  - 작업: M3-T3
  - 주체: 사용자 → 리드
- E825 사용자 결정: M3도 끝까지 스스로 이어 간다(S39와 같은 방식, PR 하나). 한국투자증권 주문·잔고 API는 모의투자 전용 키와 계좌로만 부르고 실전 계좌의 주문·계좌 API는 계속 부르지 않으며 코드가 실전 주소로 주문하지 못하게 막는다. Supabase 프로젝트와 텔레그램 봇은 사용자가 지금 만들어 `.env`에 넣는다(`KIS_PAPER_APP_KEY`, `KIS_PAPER_APP_SECRET`, `KIS_PAPER_ACCOUNT_NO`, `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `TELEGRAM_BOT_TOKEN`).
  - 날짜: 2026-12-23
  - 작업: M3-T3
  - 주체: 사용자 → 리드
- E826 맡김: 팀 구성을 넓혔다(engine에 위험 관리·주문 구성 요소·키 보관, connectors에 알림·회원 계정 연결). M3-T3(안전장치)을 engine에, M3-T7(한국투자증권 수수료·세금 비용 모델)을 backtest에 맡겼다.
  - 날짜: 2026-12-23
  - 작업: M3-T3
  - 주체: 리드 → engine, backtest
