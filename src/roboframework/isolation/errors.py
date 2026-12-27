"""격리 실행의 실패 종류.

@doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
"""


class SandboxError(Exception):
    """격리 실행의 모든 실패. 이 예외가 나면 컨테이너는 지워져 있다.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """


class SandboxUnavailable(SandboxError):
    """docker나 systemd 사용자 단위를 쓸 수 없거나, 이미지가 없거나, 컨테이너 안에서 불렀다.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """


class SandboxRefused(SandboxError, ValueError):
    """경로, 한도, 요청의 검사에 걸렸다. docker를 부르기 전에 낸다. `ValueError`이기도 하다.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """


class SandboxTimeout(SandboxError):
    """벽시계 한도를 넘어 죽였다.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """


class SandboxMemoryExceeded(SandboxError):
    """메모리 한도를 넘어 커널이 죽였다(`State.OOMKilled`나 커널 기록).

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """


class SandboxOutputTooLarge(SandboxError):
    """표준 출력, 출력 볼륨(크기와 파일 수), 파일 하나의 한도를 넘었다.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """


class SandboxProtocolError(SandboxError):
    """답이 정한 모양이 아니다.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """


class SandboxCrashed(SandboxError):
    """그 밖의 0이 아닌 종료. 종료 코드와 표준 오류의 끝을 담는다. 137은 까닭을 모른다고 적는다.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """

    def __init__(self, exit_code: int, stderr_tail: str) -> None:
        unknown = " (killed, or it chose this code; the cause is unknown)" if exit_code == 137 else ""
        super().__init__(f"sandbox exited with {exit_code}{unknown}")
        self.exit_code = exit_code
        self.stderr_tail = stderr_tail
