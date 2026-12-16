# 참고 자료 목록

이 문서는 참고 자료 폴더 `reference/`의 자료가 무엇이고 어디에 쓰는지 적는다. 규칙은 [자료 폴더 규칙](../procedural/MaterialRule.md)을, 전체 문서 목록은 [문서 인덱스](../index.md)를 따른다.

- [KRX OPEN API 이용약관](../../reference/api/krx/이용약관.md): 호출 한도(하루 10,000회), 비상업 조건, 제3자 제공 금지, 화면 표시 조건. 쓰는 곳: [시스템 구조의 시세 출처](Architecture.md#41-시세-출처), R10. 출처: https://openapi.krx.co.kr/contents/OPP/INFO/OPPINFO002.jsp. 넣은 날짜: 2026-12-16.
- [KRX OPEN API 서비스 목록](../../reference/api/krx/서비스목록.md): API별 데이터 시작일. 쓰는 곳: 시세 출처, M2-T3. 출처: https://openapi.krx.co.kr/contents/OPP/INFO/service/OPPINFO004.cmd. 넣은 날짜: 2026-12-16.
- [KRX OPEN API 서비스 이용방법](../../reference/api/krx/이용방법.md): 인증키와 API별 활용 신청 절차. 쓰는 곳: 시세 출처, 사용자 안내. 출처: https://openapi.krx.co.kr/contents/OPP/INFO/OPPINFO003.jsp. 넣은 날짜: 2026-12-16.
- [KRX OPEN API 주식 명세](../../reference/api/krx/주식명세.md): 유가증권·코스닥 일별매매정보와 유가증권 종목기본정보의 요청·응답 필드. 쓰는 곳: M2-T3 일봉 수집기. 출처: 각 API 화면의 개발 명세서. 넣은 날짜: 2026-12-16.
- [KRX OPEN API 호출 주소와 샘플 응답](../../reference/api/krx/호출주소와샘플응답.md): 유가증권·코스닥·ETF 일별매매정보의 주소, 응답 예, ETF 필드. 쓰는 곳: 시세 출처, M2-T3 일봉 수집기. 출처: 각 API 화면의 샘플 URL을 불러 본 결과. 넣은 날짜: 2026-12-16.
- [공공데이터포털 금융위원회 시세정보 API](../../reference/api/data-go-kr/금융위원회_시세정보.md): 주식·ETF·지수·종목정보의 주소, 요청과 응답 필드, 한도, 갱신 시점, 이용허락, 오류, KRX Open API 종료 일정. 쓰는 곳: 시세 출처, M2-T3 일봉 수집기. 출처: 공공데이터포털 상세 페이지와 활용자가이드, KRX 공지. 넣은 날짜: 2026-12-16.
- [공공데이터포털 오픈API 이용 안내](<../../reference/api/krx/공공데이터포털 오픈API 이용 안내.pdf>): KRX Open API와 공공데이터포털 데이터셋의 비교표와 이용 방법. 쓰는 곳: 시세 출처. 출처: KRX Data Marketplace 공지의 첨부를 사용자가 받아 준 파일. 넣은 날짜: 2026-12-16.
- [한국투자증권 오픈API 전체문서 발췌](../../reference/api/kis/전체문서_국내주식시세발췌.md): 접근 토큰, 기간별 시세, 일별·당일 분봉, 현재가 일자별, 기본 조회의 요청·응답 필드와 개요. 원본 [전체문서](../../reference/api/kis/한국투자증권_오픈API_전체문서_20261216.xlsx)와 [API 목록](../../reference/api/kis/API목록.csv)(실전·모의 TR_ID, 모의 지원 여부)이 같은 폴더에 있다. 발췌와 CSV를 먼저 읽는다. 쓰는 곳: 시세 출처, M2-T2·M2-T3, M3 주문. 출처: 한국투자증권 KIS Developers 포털에서 사용자가 받아 준 파일. 넣은 날짜: 2026-12-16.
- [한국투자증권 API 호출 유량 안내](../../reference/api/kis/호출유량안내.md): 실전·모의·새 앱키의 초당 호출 한도, 토큰 발급과 웹소켓 한도. 쓰는 곳: 시세 출처, 호출 간격 기본값, M3 주문. 출처: KIS Developers 포털 공지(2026-04-20 기준). 넣은 날짜: 2026-12-16.
- [한국투자증권 시세 API 실제 응답 확인](../../reference/api/kis/실제응답확인.md): 분봉 시각의 뜻, 20시까지 오는 애프터마켓 분봉, 액면분할이 락 구분과 분할 비율에 나오지 않는 것, 수정주가의 조정 비율, 상장폐지 종목의 시세, 리츠를 가리는 증권그룹, KOSPI 일별 종가, 오류 응답. 쓰는 곳: 시세 출처, M2-T2·M2-T3·M2-T4, I24, I27. 출처: 사용자의 실전 앱키로 부른 시세 조회. 넣은 날짜: 2026-12-16.
- [FMP API 실제 응답 확인](../../reference/api/fmp/실제응답확인.md): 지금 키로 받을 수 있는 미국 일봉·분봉의 기간과 종목, 못 받는 것. 쓰는 곳: M7-T1 미국 주식. 출처: 사용자의 FMP 키로 부른 시세 조회. 넣은 날짜: 2026-12-16.
- [한국투자증권 오픈 API 고객 이용약관](../../reference/api/kis/이용약관_고객.md): 시세의 이용 범위, 앱키 관리, 이용 중지와 해지 조건. 쓰는 곳: 시세 출처, 배포(M7) 검토. 출처: KIS Developers 포털. 넣은 날짜: 2026-12-16.
- [한국투자증권 국내 주식 시세 API](../../reference/api/kis/국내주식시세.md): 분봉·일봉 API의 건수, 보관 기간, 호출 간격, 토큰 규칙. 쓰는 곳: 시세 출처, M2-T2·M2-T3. 출처: https://github.com/koreainvestment/open-trading-api (커밋 f098dc7). 넣은 날짜: 2026-12-16.
- [한국투자증권 종목 마스터 파일 형식](../../reference/api/kis/종목마스터파일.md): 코스피·코스닥 마스터 파일(`*.mst.zip`)의 칸 위치와 그룹 코드, 코스피200 섹터·코스닥150 여부 칸. 공식 예제 코드를 그대로 옮겼다. 쓰는 곳: [외부 연결 설계의 한국투자증권 구현](design/Connectors.md#6-시장-데이터-연결), M2-T2 종목 목록과 지수 구성. 출처: https://github.com/koreainvestment/open-trading-api (커밋 f098dc7). 넣은 날짜: 2026-12-16.
