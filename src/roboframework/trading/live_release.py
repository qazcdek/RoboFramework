"""실전 주문을 푸는 상수와, 주문하는 길의 코드의 번호. 이 모듈은 아무것도 가져오지 않는다.

@doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
"""

# 실전 주문과 취소를 보내도 되는가. 사용자의 결정 나 앞에는 바꾸지 않는다. broker/kis_live.py가 요청마다 본다.
# @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
LIVE_ORDERS_RELEASED = False
# 주문하는 길의 코드를 고칠 때마다 1씩 올린다. 허가의 release가 이 번호와 다르면 허가가 없는 것이다.
# 허가를 만들 수 있게 되기 앞(연습을 짓기 앞)의 고침은 세지 않는다. 낡을 허가가 없기 때문이다.
# @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
LIVE_RELEASE = 1
