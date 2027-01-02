"""에이전트 틀의 예외.

@doc: knowledge/semantic/design/EngineAgents.md#13-공통-틀의-코드1단계
"""


class AgentError(Exception):
    """에이전트 틀의 모든 예외의 뿌리.

    @doc: knowledge/semantic/design/EngineAgents.md#13-공통-틀의-코드1단계
    """


class AgentRefused(AgentError):
    """시작하지 않는다: 금지한 변수, 저장소와 겹치는 폴더, 틀린 키 보관소, 틀린 설정.

    @doc: knowledge/semantic/design/EngineAgents.md#132-폴더와-환경
    """


class AgentFileError(AgentError):
    """에이전트 폴더의 파일을 읽거나 쓸 수 없거나 모양이 틀림. 메시지에는 파일 이름과 까닭만 넣는다.

    @doc: knowledge/semantic/design/EngineAgents.md#131-파일-읽고-쓰기
    """


class TransitionRefused(AgentError):
    """카드의 상태를 그렇게 바꿀 수 없음(허락하지 않은 차례, 사람의 결정이 막음).

    @doc: knowledge/semantic/design/EngineAgents.md#134-카드와-사람의-결정
    """
