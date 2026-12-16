# 참고 자료 목록

이 문서는 참고 자료 폴더 `reference/`의 자료가 무엇이고 어디에 쓰는지 적는다. 규칙은 [자료 폴더 규칙](../procedural/MaterialRule.md)을, 전체 문서 목록은 [문서 인덱스](../index.md)를 따른다.

- [KRX OPEN API 이용약관](../../reference/api/krx/이용약관.md): 호출 한도(하루 10,000회), 비상업 조건, 제3자 제공 금지, 화면 표시 조건. 쓰는 곳: [시스템 구조의 시세 출처](Architecture.md#41-시세-출처), R10. 출처: https://openapi.krx.co.kr/contents/OPP/INFO/OPPINFO002.jsp. 넣은 날짜: 2026-12-16.
- [KRX OPEN API 서비스 목록](../../reference/api/krx/서비스목록.md): API별 데이터 시작일. 쓰는 곳: 시세 출처, M2-T3. 출처: https://openapi.krx.co.kr/contents/OPP/INFO/service/OPPINFO004.cmd. 넣은 날짜: 2026-12-16.
- [KRX OPEN API 서비스 이용방법](../../reference/api/krx/이용방법.md): 인증키와 API별 활용 신청 절차. 쓰는 곳: 시세 출처, 사용자 안내. 출처: https://openapi.krx.co.kr/contents/OPP/INFO/OPPINFO003.jsp. 넣은 날짜: 2026-12-16.
- [KRX OPEN API 주식 명세](../../reference/api/krx/주식명세.md): 유가증권·코스닥 일별매매정보와 유가증권 종목기본정보의 요청·응답 필드. 쓰는 곳: M2-T3 일봉 수집기. 출처: 각 API 화면의 개발 명세서. 넣은 날짜: 2026-12-16.
- [한국투자증권 국내 주식 시세 API](../../reference/api/kis/국내주식시세.md): 분봉·일봉 API의 건수, 보관 기간, 호출 간격, 토큰 규칙. 쓰는 곳: 시세 출처, M2-T2·M2-T3. 출처: https://github.com/koreainvestment/open-trading-api (커밋 f098dc7). 넣은 날짜: 2026-12-16.
