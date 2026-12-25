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
    owner_mark,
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
from .holder import pack_outputs
from .limits import (
    SandboxLimits,
    SandboxSpec,
    check_work_root,
    default_work_root,
    protected_paths,
    require_host,
)

__all__ = [
    "CommandHost",
    "CommandResult",
    "OutputArchive",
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
    "SandboxSpec",
    "SandboxTimeout",
    "SandboxUnavailable",
    "check_work_root",
    "claim_work_root",
    "clean_text",
    "default_work_root",
    "docker_create_args",
    "holder_create_args",
    "owner_mark",
    "pack_outputs",
    "protected_paths",
    "require_host",
    "run_once",
    "sandbox_labels",
    "unpack_outputs",
    "volume_create_args",
]
