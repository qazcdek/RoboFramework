"""실험 환경의 식별과 재현 전에 달라진 조건을 거절하는 검사.

@doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
"""

import json
import tarfile
from pathlib import Path
from typing import BinaryIO

import pytest

from roboframework.experiments import replay_runtime


def test_records_only_computation_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """필요한 실행 변수만 저장하고 비교한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    monkeypatch.setenv("EXPERIMENT_TEST_SECRET", "not for the manifest")
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "2")
    monkeypatch.delenv("ROBOFRAMEWORK_DEVICE", raising=False)
    recorded = json.loads(json.dumps(replay_runtime.capture_runtime({"prediction": "cpu"})))
    assert recorded["environment"]["OPENBLAS_NUM_THREADS"] == "2"
    assert "EXPERIMENT_TEST_SECRET" not in recorded["environment"]
    assert "not for the manifest" not in json.dumps(recorded)

    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "7")
    restored = replay_runtime.replay_environment(recorded)
    assert restored["OPENBLAS_NUM_THREADS"] == "2"
    assert restored["ROBOFRAMEWORK_DEVICE"] == "cpu"
    assert restored["EXPERIMENT_TEST_SECRET"] == "not for the manifest"
    with pytest.raises(ValueError, match="environment variables"):
        replay_runtime.verify_runtime(recorded)

    monkeypatch.setenv("OPENBLAS_NUM_THREADS", restored["OPENBLAS_NUM_THREADS"])
    monkeypatch.setenv("ROBOFRAMEWORK_DEVICE", restored["ROBOFRAMEWORK_DEVICE"])
    replay_runtime.verify_runtime(recorded)
    recorded["code"]["engine_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="code"):
        replay_runtime.verify_runtime(recorded)


def test_uses_immutable_identity_of_cuda_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """CUDA 장치는 식별자와 드라이버로 확인한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    monkeypatch.setattr(replay_runtime, "_command", lambda *args, **kwargs: None)
    with pytest.raises(ValueError, match="cannot identify the CUDA devices"):
        replay_runtime.capture_runtime({"allocation": "cuda"})

    visible = "0, GPU-before, Example GPU, 595.99.02"

    def command(arguments: list[str], **kwargs: object) -> str | None:
        return visible if arguments[0] == "nvidia-smi" else None

    monkeypatch.setattr(replay_runtime, "_command", command)
    recorded = replay_runtime.capture_runtime({"allocation": "cuda"})
    assert recorded["cuda"][0]["uuid"] == "GPU-before"
    replay_runtime.verify_runtime(recorded)
    visible = "0, GPU-after, Example GPU, 595.99.02"
    with pytest.raises(ValueError, match="cuda"):
        replay_runtime.verify_runtime(recorded)


def test_hashes_source_without_git_and_changes_on_source_edit(tmp_path: Path) -> None:
    """Git이 없어도 실제 코드의 지문이 소스 편집을 감지한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    engine = tmp_path / "roboframework"
    engine.mkdir()
    source = engine / "train.py"
    source.write_text("epochs = 2\n", encoding="utf-8")
    identity = replay_runtime._code_identity(engine)
    assert identity["git_commit"] is None

    cache = engine / "__pycache__"
    cache.mkdir()
    (cache / "train.pyc").write_bytes(b"compiled")
    assert identity == replay_runtime._code_identity(engine)

    source.write_text("epochs = 3\n", encoding="utf-8")
    assert identity["engine_sha256"] != replay_runtime._code_identity(engine)["engine_sha256"]


def test_refuses_to_apply_arbitrary_environment_variables() -> None:
    """명세에 임의의 환경 변수가 들어 있으면 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    with pytest.raises(ValueError, match="invalid environment"):
        replay_runtime.replay_environment({"environment": {"LD_PRELOAD": "arbitrary.so"}, "devices": {}})


def test_prepares_and_verifies_locally_archived_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """로컬 커밋의 코드를 확인하고 잘못된 내용과 링크를 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    project = tmp_path / "checkout"
    current = project / "src" / "roboframework"
    current.mkdir(parents=True)
    (project / ".git").mkdir()
    (current / "model.py").write_text("rounds = 3\n", encoding="utf-8")
    (project / "uv.lock").write_text("active lock\n", encoding="utf-8")
    historical = tmp_path / "original"
    source = historical / "src" / "roboframework"
    source.mkdir(parents=True)
    (source / "model.py").write_text("rounds = 2\n", encoding="utf-8")
    lock = historical / "uv.lock"
    lock.write_text("recorded lock\n", encoding="utf-8")

    commit = "1" * 40
    monkeypatch.setattr(replay_runtime, "_ENGINE", current)

    def command(arguments: list[str], *, directory: Path) -> str:
        assert directory == project
        return "commit" if arguments[1] == "cat-file" else "2" * 40

    unsafe = False

    def archive(arguments: list[str], *, stdout: BinaryIO, **kwargs: object) -> None:
        assert arguments == ["git", "archive", "--format=tar", commit, "--", "src/roboframework", "uv.lock"]
        assert kwargs["cwd"] == project
        assert kwargs["env"]["GIT_ALLOW_PROTOCOL"] == ""
        with tarfile.open(fileobj=stdout, mode="w:") as output:
            output.add(source, arcname="src/roboframework")
            output.add(lock, arcname="uv.lock")
            if unsafe:
                item = tarfile.TarInfo("src/roboframework/unsafe")
                item.type = tarfile.SYMTYPE
                item.linkname = "../../../unexpected"
                output.addfile(item)

    monkeypatch.setattr(replay_runtime, "_command", command)
    monkeypatch.setattr(replay_runtime.subprocess, "run", archive)
    identity = {
        "git_commit": commit,
        "engine_sha256": replay_runtime._tree_digest(source),
        "uv_lock_sha256": replay_runtime._file_digest(lock),
    }
    destination = tmp_path / "replay"
    destination.mkdir()
    restored = replay_runtime.prepare_replay_code({"code": identity}, destination)
    assert restored["PYTHONPATH"].split(replay_runtime.os.pathsep)[0] == str(destination / "src")
    assert restored["ROBOFRAMEWORK_REPLAY_GIT_COMMIT"] == commit
    archived = destination / "src" / "roboframework"
    assert (archived / "model.py").read_bytes() == (source / "model.py").read_bytes()
    assert (destination / "uv.lock").read_bytes() == lock.read_bytes()
    monkeypatch.setenv("ROBOFRAMEWORK_REPLAY_GIT_COMMIT", commit)
    assert replay_runtime._code_identity(archived)["git_commit"] == commit
    assert replay_runtime._code_identity(current)["git_commit"] == "2" * 40

    mismatched = tmp_path / "mismatched"
    mismatched.mkdir()
    with pytest.raises(ValueError, match="does not match the source fingerprints"):
        replay_runtime.prepare_replay_code({"code": identity | {"engine_sha256": "0" * 64}}, mismatched)

    unsafe = True
    rejected = tmp_path / "rejected"
    rejected.mkdir()
    with pytest.raises(ValueError, match="unexpected file or link"):
        replay_runtime.prepare_replay_code({"code": identity}, rejected)
    assert not any(rejected.iterdir())
