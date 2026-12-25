"""LLM에게 주는 식의 문법 글(통계량 설계 9절, 9.8). 수집의 시스템 글과 변환의 시스템 글이 이 한곳의 글을 쓴다.

글을 바꾸면 두 시스템 글의 해시(`run.json`의 프롬프트 해시)가 함께 바뀐다. 이 글에 기대지 않고 답의 식은 코드가
다시 본다(`check_formula`).

@doc: knowledge/semantic/design/EngineAgents.md#142-시스템-글과-답의-검사
"""

# 식의 문법과 공개 지표를 적는 법. 줄 앞의 들여쓰기는 시스템 글의 규칙 번호 아래에 넣기 위한 것이다.
# @doc: knowledge/semantic/design/EngineAgents.md#142-시스템-글과-답의-검사
FORMULA_GRAMMAR = """\
   입력: open, high, low, close, volume. 줄임말: returns, value, delta(x, d).
   연산자: abs, log, sign, max(x, y, ...), min(x, y, ...), delay(x, d), rank(x), mean, sum, stddev, ts_max,
   ts_min, ts_rank, decay_linear, ema (x, d), correlation, covariance (x, y, d). 사칙연산과 괄호. d는 정수.
   비교는 max(sign(y-x), 0)처럼, 조건은 c*a + (1-c)*b처럼 적는다. 변수는 없으니 줄임말은 풀어 적는다.
   ema(x, d)는 지수 평균이다: 오늘에 1, k일 전에 (1-2/(d+1))^k의 무게를 준 평균을 3d거래일에서 자른 것.
   창은 안쪽 창 + 3d - 1이다. ema(close, 12)처럼 가격 그대로는 쓸 수 없고 비율로 적는다.
   Wilder의 n일 평균은 ema(x, 2n-1)이다.
   맨 바깥의 ×100, -1 같은 숫자는 떨어지므로 적지 않아도 된다. 마디 수 한도 64는 서로 다른 마디로 센다.
   이름난 지표도 정의를 위 연산자로 풀어 적는다:
   - RSI(14): ema(max(delta(close,1),0),27)/ema(abs(delta(close,1)),27). RSI(2)는 27 대신 3.
   - MACD는 비율(PPO)로: ema(close,12)/ema(close,26)-1. 신호선은 ema(ema(close,12)/ema(close,26)-1,9),
     막대는 PPO에서 신호선을 뺀 것.
   - ADX(14): PDM = max(sign((high-delay(high,1))-(delay(low,1)-low)),0)*max(high-delay(high,1),0),
     MDM = max(sign((delay(low,1)-low)-(high-delay(high,1))),0)*max(delay(low,1)-low,0)일 때
     ema(abs(ema(PDM,27)-ema(MDM,27))/(ema(PDM,27)+ema(MDM,27)),27). PDM과 MDM은 식 안에 풀어 적는다.
   - MFI(14): TP=(high+low+close), UP=max(sign(TP-delay(TP,1)),0), DN=max(sign(delay(TP,1)-TP),0)일 때
     sum(TP*volume*UP,14)/sum(TP*volume*(UP+DN),14). TP, UP, DN도 풀어 적는다.
   - 볼린저 %b(20일, 2배): (close-mean(close,20))/stddev(close,20). 띠의 폭은 stddev(close,20)/mean(close,20).
"""
