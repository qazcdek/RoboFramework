"""에이전트가 쓴 코드를 파일, 네트워크, 키, 시간, 메모리를 막은 채 돌리는 격리 실행.

호스트의 믿는 코드(엔진, 실험 실행기, 에이전트 실행기)가 부른다. 이 패키지는 그것들을 가져오지 않는다.

@doc: knowledge/semantic/design/Isolation.md#4-공개-인터페이스초안
"""

from .docker import (
    CommandHost,
    CommandResult,
    SandboxProcess,
    SandboxResult,
    clean_text,
    docker_create_args,
    holder_create_args,
    image_id,
    run_once,
    sandbox_labels,
    volume_create_args,
)
from .errors import (
    SandboxCrashed,
    SandboxError,
    SandboxMemoryExceeded,
    SandboxOutputTooLarge,
    SandboxProtocolError,
    SandboxRefused,
    SandboxTimeout,
    SandboxUnavailable,
)
from .folders import OutputArchive, RunFolder, claim_work_root, unpack_outputs
from .holder import OUTPUT_NAME, pack_outputs
from .limits import (
    SANDBOX_IMAGE,
    SandboxLimits,
    SandboxSpec,
    check_work_root,
    default_work_root,
    protected_paths,
    require_host,
)
from .owners import hold_work_root, owner_alive, owner_mark, read_owner, reserve_run
from .reaper import ReapResult, reap_sandboxes
from .session import ANSWER_BYTES, SandboxSession, open_session, session_command

__all__ = [
    "ANSWER_BYTES",
    "OUTPUT_NAME",
    "SANDBOX_IMAGE",
    "CommandHost",
    "CommandResult",
    "OutputArchive",
    "ReapResult",
    "RunFolder",
    "SandboxCrashed",
    "SandboxError",
    "SandboxLimits",
    "SandboxMemoryExceeded",
    "SandboxOutputTooLarge",
    "SandboxProcess",
    "SandboxProtocolError",
    "SandboxRefused",
    "SandboxResult",
    "SandboxSession",
    "SandboxSpec",
    "SandboxTimeout",
    "SandboxUnavailable",
    "check_work_root",
    "claim_work_root",
    "clean_text",
    "default_work_root",
    "docker_create_args",
    "hold_work_root",
    "holder_create_args",
    "image_id",
    "open_session",
    "owner_alive",
    "owner_mark",
    "pack_outputs",
    "protected_paths",
    "read_owner",
    "reap_sandboxes",
    "require_host",
    "reserve_run",
    "run_once",
    "sandbox_labels",
    "session_command",
    "unpack_outputs",
    "volume_create_args",
]
