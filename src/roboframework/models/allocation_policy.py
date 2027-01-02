"""3층 운용 층의 GRPO 정책: 포트폴리오마다 같은 작은 망으로 비중과 하이퍼파라미터를 뽑고, 그룹으로 갱신한다.

PyTorch는 정책을 만들 때 가져온다. 라이브러리가 없어도 패키지는 가져올 수 있다.

@doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
"""

import enum
import json
import math
import random as _random
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from . import _torch
from .allocation_layer import AllocationDecision, AllocationInputs, AllocationRule, PortfolioInput
from .allocation_state import (
    STATE_VERSIONS,
    PORTFOLIO_SIZE,
    VOCABULARY,
    AllocationState,
    allocation_state,
    overall_size,
)
from .devices import Device, Library, choose_device
from .hyperparameters import ChoiceHyperparameter, Hyperparameter, RangeHyperparameter

FORMAT_VERSION = 1
POLICY_FILE = "policy.json"
WEIGHTS_FILE = "weights.safetensors"
_CELLS = (0.0, 0.25, 0.5, 0.75, 1.0)
_LAST_SCALE = 0.1
# 학습 상태의 이름 앞과, Adam이 가중치마다 두는 칸.
_ADAM = "adam"
_ADAM_PARTS = ("step", "exp_avg", "exp_avg_sq")
# 학습 바퀴의 시작 금액을 내리는 단위(원).
_EQUITY_STEP = 10_000


class AdvantageMode(enum.StrEnum):
    """그룹의 보상에서 어드밴티지를 내는 방식(I74). 평균은 규칙의 보상까지 넣어 잰다.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    # B0: (보상 − 평균) ÷ 모표준편차. 지금까지의 방식이고 기본이다.
    GROUP_STD = "group_std"
    # B1: 보상 − 평균. 나누지 않는다.
    GROUP_MEAN = "group_mean"
    # B2: 보상 − 자기를 뺀 나머지의 평균. 나누지 않는다.
    LEAVE_ONE_OUT = "leave_one_out"


@dataclass(frozen=True, slots=True, kw_only=True)
class GrpoSettings:
    """GRPO의 값(11.5의 권장 값). 운용 시도의 설정에 든다.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    group_size: int = 16
    clip: float = 0.2
    kl: float = 0.02
    entropy: float = 0.01
    steps: int = 4
    learning_rate: float = 3e-4
    hidden: int = 32
    choose_settings: bool = False
    advantage: AdvantageMode = AdvantageMode.GROUP_STD
    state_version: int = 1
    # 바퀴마다의 시작 금액(원)의 (낮은 값, 높은 값). None이면 굴리는 쪽의 시작 현금이다(11.12).
    starting_equity: tuple[int, int] | None = None

    def __post_init__(self) -> None:
        for name, low in (("group_size", 2), ("steps", 1), ("hidden", 1)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be int, got {type(value).__name__}")
            if value < low:
                raise ValueError(f"{name} must be at least {low}, got {value}")
        for name in ("clip", "kl", "entropy", "learning_rate"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
                raise TypeError(f"{name} must be a finite number, got {value!r}")
            object.__setattr__(self, name, float(value))
        if not 0 < self.clip < 1:
            raise ValueError(f"clip must be in (0, 1), got {self.clip}")
        if self.kl < 0 or self.entropy < 0 or self.learning_rate <= 0:
            raise ValueError("kl and entropy must not be negative, and learning_rate must be positive")
        if not isinstance(self.choose_settings, bool):
            raise TypeError(f"choose_settings must be bool, got {type(self.choose_settings).__name__}")
        if not isinstance(self.advantage, str):
            raise TypeError(f"advantage must be a str, got {type(self.advantage).__name__}")
        object.__setattr__(self, "advantage", AdvantageMode(self.advantage))
        version = self.state_version
        if isinstance(version, bool) or not isinstance(version, int):
            raise TypeError(f"state_version must be int, got {type(version).__name__}")
        if version not in STATE_VERSIONS:
            raise ValueError(f"state_version must be one of {list(STATE_VERSIONS)}, got {version}")
        if self.starting_equity is not None:
            object.__setattr__(self, "starting_equity", _starting_equity(self.starting_equity))
            if version < 2:
                raise ValueError("starting_equity needs state_version 2, which reads the account size")

    def draw_starting_equity(self, seed: int | str) -> int | None:
        """이 바퀴의 시작 금액. 같은 씨앗이면 같고, 로그로 고르게 뽑아 만 원 단위로 내린다.

        @doc: knowledge/semantic/design/Portfolio.md#1112-실제-계좌-크기에-맞춘-학습과-새-후보의-몫
        """
        if isinstance(seed, bool) or not isinstance(seed, int | str):
            raise TypeError(f"seed must be int or str, got {type(seed).__name__}")
        if self.starting_equity is None:
            return None
        low, high = self.starting_equity
        if low == high:
            return low
        draw = _random.Random(f"starting_equity:{seed}").uniform(math.log(low), math.log(high))
        amount = int(math.exp(draw)) // _EQUITY_STEP * _EQUITY_STEP
        return min(max(amount, low), high)


@dataclass(frozen=True, slots=True, kw_only=True)
class PolicySample:
    """정책이 뽑은 조합 하나와, 뽑을 때의 정책으로 잰 로그 확률.

    `logits`는 names의 순서에 현금을 끝에 둔 z이고, `choices`는 (포트폴리오, 하이퍼파라미터, 선택지 번호)다.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    inputs: AllocationInputs
    decision: AllocationDecision
    names: tuple[str, ...]
    logits: tuple[float, ...]
    choices: tuple[tuple[str, str, int], ...]
    chooses_settings: bool
    log_prob: float


@dataclass(frozen=True, slots=True, kw_only=True)
class GroupOutcome:
    """한 결정 시점의 그룹: 정책이 뽑은 것과 그 보상(같은 순서), 단순 규칙 둘의 보상.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    samples: tuple[PolicySample, ...]
    rewards: tuple[float, ...]
    rule_rewards: tuple[float, ...]

    def __post_init__(self) -> None:
        samples, rewards, rules = tuple(self.samples), tuple(self.rewards), tuple(self.rule_rewards)
        if not samples or any(not isinstance(item, PolicySample) for item in samples):
            raise TypeError("samples must hold at least one PolicySample")
        if len(rewards) != len(samples):
            raise ValueError(f"need one reward per sample, got {len(rewards)} for {len(samples)}")
        for value in (*rewards, *rules):
            if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
                raise ValueError(f"rewards must be finite numbers, got {value!r}")
        object.__setattr__(self, "samples", samples)
        object.__setattr__(self, "rewards", tuple(map(float, rewards)))
        object.__setattr__(self, "rule_rewards", tuple(map(float, rules)))

    def advantages(self, mode: AdvantageMode | str = AdvantageMode.GROUP_STD) -> tuple[float, ...]:
        """정책이 뽑은 것마다의 어드밴티지. 평균은 규칙을 포함한 모두로 잰다.

        group_std: (보상 − 평균) ÷ 모표준편차(0이면 모두 0). group_mean: 보상 − 평균.
        leave_one_out: 보상 − 자기를 뺀 나머지의 평균. 모두에 같은 수를 더해도 셋 다 그대로다.
        """
        mode = AdvantageMode(mode)
        everything = (*self.rewards, *self.rule_rewards)
        total = math.fsum(everything)
        mean = total / len(everything)
        if mode is AdvantageMode.GROUP_MEAN:
            return tuple(value - mean for value in self.rewards)
        if mode is AdvantageMode.LEAVE_ONE_OUT:
            if len(everything) == 1:
                return (0.0,)
            rest = len(everything) - 1
            return tuple(value - (total - value) / rest for value in self.rewards)
        spread = math.sqrt(math.fsum((value - mean) ** 2 for value in everything) / len(everything))
        if spread <= 1e-12 * max(1.0, abs(mean)):
            return tuple(0.0 for _ in self.rewards)
        return tuple((value - mean) / spread for value in self.rewards)


@dataclass(frozen=True, slots=True, kw_only=True)
class UpdateReport:
    """갱신의 마지막 단계에서 잰 값.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    loss: float
    kl: float
    entropy: float
    clipped_share: float


def _head_size(word: Hyperparameter) -> int:
    return len(word.options) if isinstance(word, ChoiceHyperparameter) else len(_CELLS) + 1


def _options(item: PortfolioInput) -> dict[str, list[tuple[int, str | float]]]:
    """포트폴리오가 고를 수 있는 어휘 이름마다 (머리의 칸, 값). 잠겼으면 비어 있다."""
    if item.settings_locked_days:
        return {}
    declared = {entry.name: entry for entry in item.hyperparameters}
    found: dict[str, list[tuple[int, str | float]]] = {}
    for word in VOCABULARY:
        entry = declared.get(word.name)
        if isinstance(word, ChoiceHyperparameter) and isinstance(entry, ChoiceHyperparameter):
            slots: list[tuple[int, str | float]] = [
                (slot, option) for slot, option in enumerate(word.options) if option in entry.options
            ]
        elif isinstance(word, RangeHyperparameter) and isinstance(entry, RangeHyperparameter):
            values = [entry.check(entry.low + cell * (entry.high - entry.low)) for cell in _CELLS]
            values.append(entry.default)
            slots, seen = [], set()
            for slot, value in enumerate(values):
                if value not in seen:
                    seen.add(value)
                    slots.append((slot, value))
        else:
            continue
        if slots:
            found[word.name] = slots
    return found


class AllocationPolicy:
    """포트폴리오마다 같은 망으로 비중 점수와 현금 점수, 하이퍼파라미터 점수를 내는 정책.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    def __init__(
        self, settings: GrpoSettings | None = None, *, seed: int = 0, device: str | None = None
    ) -> None:
        if settings is None:
            settings = GrpoSettings()
        if not isinstance(settings, GrpoSettings):
            raise TypeError(f"settings must be GrpoSettings, got {type(settings).__name__}")
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise TypeError(f"seed must be int, got {type(seed).__name__}")
        self.settings = settings
        torch = _torch._load_library()
        self.device = str(choose_device(Library.TORCH, device).device)
        self._dtype = torch.float32 if self.device == Device.MPS else torch.float64
        random = torch.Generator().manual_seed(seed)
        self._parameters = {
            name: self._ready(_start(torch, shape, random, name))
            for name, shape in self._shapes().items()
        }
        self._optimizer = torch.optim.Adam(
            list(self._parameters.values()), lr=settings.learning_rate
        )
        self.begin_round()

    def _shapes(self) -> dict[str, tuple[int, ...]]:
        hidden = self.settings.hidden
        context = 2 * hidden + overall_size(self.settings.state_version)
        shapes = {
            "read_1.weight": (hidden, PORTFOLIO_SIZE),
            "read_1.bias": (hidden,),
            "read_2.weight": (hidden, hidden),
            "read_2.bias": (hidden,),
            "score_1.weight": (hidden, hidden + context),
            "score_1.bias": (hidden,),
            "score_2.weight": (1, hidden),
            "score_2.bias": (1,),
            "cash_1.weight": (hidden, context),
            "cash_1.bias": (hidden,),
            "cash_2.weight": (1, hidden),
            "cash_2.bias": (1,),
            "log_sigma": (1,),
            "head_1.weight": (hidden, hidden + context),
            "head_1.bias": (hidden,),
        }
        for word in VOCABULARY:
            shapes[f"head.{word.name}.weight"] = (_head_size(word), hidden)
            shapes[f"head.{word.name}.bias"] = (_head_size(word),)
        return shapes

    def _ready(self, tensor: Any) -> Any:
        return tensor.to(device=self.device, dtype=self._dtype).requires_grad_(True)

    def begin_round(self) -> None:
        """지금 정책을 KL의 기준 정책으로 삼는다(바퀴마다 부른다)."""
        self._reference = {name: value.detach().clone() for name, value in self._parameters.items()}

    def _forward(self, state: AllocationState, parameters: Mapping[str, Any]) -> dict[str, Any]:
        torch = _torch._load_library()
        functional = torch.nn.functional
        rows = torch.tensor(state.portfolios, dtype=self._dtype, device=self.device)
        overall = torch.tensor(state.overall, dtype=self._dtype, device=self.device)

        def layer(name: str, values: Any) -> Any:
            return functional.linear(values, parameters[f"{name}.weight"], parameters[f"{name}.bias"])

        read = torch.tanh(layer("read_2", torch.tanh(layer("read_1", rows))))
        context = torch.cat([read.mean(dim=0), read.max(dim=0).values, overall])
        joined = torch.cat([read, context.expand(len(state.names), -1)], dim=1)
        scores = layer("score_2", torch.tanh(layer("score_1", joined))).squeeze(1)
        cash = layer("cash_2", torch.tanh(layer("cash_1", context)))
        heads = torch.tanh(layer("head_1", joined))
        return {
            "mean": torch.cat([scores, cash]),
            "log_sigma": parameters["log_sigma"][0],
            "heads": {word.name: layer(f"head.{word.name}", heads) for word in VOCABULARY},
        }

    def _masked(self, out: Mapping[str, Any], number: int, word: str, slots: Sequence[int]) -> Any:
        """그 포트폴리오와 이름의 고를 수 있는 칸만 남긴 로그 확률."""
        torch = _torch._load_library()
        logits = out["heads"][word][number]
        mask = torch.full_like(logits, -math.inf)
        mask[list(slots)] = 0.0
        return torch.log_softmax(logits + mask, dim=0)

    def _log_prob(
        self,
        out: Mapping[str, Any],
        state: AllocationState,
        inputs: AllocationInputs,
        logits: Any,
        choices: Sequence[tuple[str, str, int]],
    ) -> Any:
        sigma = out["log_sigma"].exp()
        value = (
            -((logits - out["mean"]) ** 2) / (2 * sigma**2)
            - out["log_sigma"]
            - 0.5 * math.log(2 * math.pi)
        ).sum()
        place = {name: number for number, name in enumerate(state.names)}
        for name, word, slot in choices:
            slots = [cell for cell, _ in _options(inputs.portfolios[name])[word]]
            value = value + self._masked(out, place[name], word, slots)[slot]
        return value

    def _heads(self, state: AllocationState, inputs: AllocationInputs) -> list[tuple[int, str, list]]:
        """고를 수 있는 머리: (묶음의 자리, 이름, [(칸, 값)])."""
        return [
            (number, word, slots)
            for number, name in enumerate(state.names)
            for word, slots in _options(inputs.portfolios[name]).items()
        ]

    def _decision(
        self, inputs: AllocationInputs, state: AllocationState, shares: Sequence[float], chosen: Mapping
    ) -> AllocationDecision:
        return AllocationDecision.from_shares(
            {name: float(shares[number]) for number, name in enumerate(state.names)},
            {name: dict(values) for name, values in chosen.items()},
        )

    def sample_group(self, inputs: AllocationInputs, *, seed: int) -> tuple[PolicySample, ...]:
        """G개를 뽑는다. choose_settings면 뒤의 G // 2개가 하이퍼파라미터도 뽑는다. 같은 씨앗이면 같다."""
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise TypeError(f"seed must be int, got {type(seed).__name__}")
        torch = _torch._load_library()
        state = allocation_state(inputs, version=self.settings.state_version)
        random = torch.Generator().manual_seed(seed)
        size = self.settings.group_size
        with torch.no_grad():
            out = self._forward(state, self._parameters)
            sigma = float(out["log_sigma"].exp())
            mean = out["mean"].detach().cpu().double()
            heads = self._heads(state, inputs)
            samples = []
            for index in range(size):
                logits = mean + sigma * torch.randn(mean.shape, generator=random, dtype=torch.float64)
                chooses = self.settings.choose_settings and index >= size - size // 2
                choices: list[tuple[str, str, int]] = []
                chosen: dict[str, dict[str, str | float]] = {}
                if chooses:
                    for number, word, slots in heads:
                        probabilities = self._masked(out, number, word, [s for s, _ in slots]).exp()
                        slot = int(torch.multinomial(probabilities.cpu().double(), 1, generator=random))
                        name = state.names[number]
                        choices.append((name, word, slot))
                        chosen.setdefault(name, {})[word] = dict(slots)[slot]
                shares = torch.softmax(logits, dim=0)
                log_prob = self._log_prob(
                    out, state, inputs, logits.to(device=self.device, dtype=self._dtype), choices
                )
                samples.append(
                    PolicySample(
                        inputs=inputs,
                        decision=self._decision(inputs, state, shares[:-1].tolist(), chosen),
                        names=state.names,
                        logits=tuple(logits.tolist()),
                        choices=tuple(choices),
                        chooses_settings=chooses,
                        log_prob=float(log_prob),
                    )
                )
        return tuple(samples)

    def most_likely(self, inputs: AllocationInputs) -> AllocationDecision:
        """잡음 없는 배분과, 머리를 켰으면 점수가 가장 큰 하이퍼파라미터 값."""
        torch = _torch._load_library()
        state = allocation_state(inputs, version=self.settings.state_version)
        with torch.no_grad():
            out = self._forward(state, self._parameters)
            shares = torch.softmax(out["mean"].cpu().double(), dim=0)
            chosen: dict[str, dict[str, str | float]] = {}
            if self.settings.choose_settings:
                for number, word, slots in self._heads(state, inputs):
                    scores = self._masked(out, number, word, [s for s, _ in slots])
                    best = max(slots, key=lambda pair: (float(scores[pair[0]]), -pair[0]))
                    chosen.setdefault(state.names[number], {})[word] = best[1]
        return self._decision(inputs, state, shares[:-1].tolist(), chosen)

    def _divergence(self, out: Mapping[str, Any], reference: Mapping[str, Any], heads: list) -> Any:
        """KL(정책 ‖ 기준 정책): 정규분포 칸마다와, 켠 머리마다의 범주 분포."""
        mine, theirs = out["log_sigma"], reference["log_sigma"]
        value = (
            theirs
            - mine
            + ((2 * mine).exp() + (out["mean"] - reference["mean"]) ** 2) / (2 * (2 * theirs).exp())
            - 0.5
        ).sum()
        if self.settings.choose_settings:
            for number, word, slots in heads:
                cells = [s for s, _ in slots]
                own = self._masked(out, number, word, cells)[cells]
                other = self._masked(reference, number, word, cells)[cells]
                value = value + (own.exp() * (own - other)).sum()
        return value

    def _entropy(self, out: Mapping[str, Any], heads: list) -> Any:
        count = out["mean"].shape[0]
        value = count * (0.5 * math.log(2 * math.pi * math.e) + out["log_sigma"])
        if self.settings.choose_settings:
            for number, word, slots in heads:
                cells = [s for s, _ in slots]
                own = self._masked(out, number, word, cells)[cells]
                value = value - (own.exp() * own).sum()
        return value

    def update(self, groups: Sequence[GroupOutcome]) -> UpdateReport:
        """그룹들로 steps번 내린다: 잘린 정책 경사 − β KL + 엔트로피. 가치망은 없다."""
        torch = _torch._load_library()
        groups = list(groups)
        if not groups or any(not isinstance(group, GroupOutcome) for group in groups):
            raise TypeError("groups must hold at least one GroupOutcome")
        prepared = []
        for group in groups:
            inputs = group.samples[0].inputs
            state = allocation_state(inputs, version=self.settings.state_version)
            for sample in group.samples:
                if sample.inputs is not inputs and sample.inputs != inputs:
                    raise ValueError("a group must share one decision point")
                if sample.names != state.names:
                    raise ValueError("a sample does not match its inputs")
            with torch.no_grad():
                reference = self._forward(state, self._reference)
            logits = [
                torch.tensor(sample.logits, dtype=self._dtype, device=self.device)
                for sample in group.samples
            ]
            prepared.append(
                (group, inputs, state, reference, logits, self._heads(state, inputs), group.advantages(self.settings.advantage))
            )
        clip = self.settings.clip
        report = None
        for _ in range(self.settings.steps):
            self._optimizer.zero_grad()
            surrogate, divergence, entropy, clipped, count = [], [], [], 0, 0
            for group, inputs, state, reference, logits, heads, advantages in prepared:
                out = self._forward(state, self._parameters)
                for sample, values, advantage in zip(group.samples, logits, advantages, strict=True):
                    new = self._log_prob(out, state, inputs, values, sample.choices)
                    ratio = (new - sample.log_prob).exp()
                    bounded = ratio.clamp(1 - clip, 1 + clip)
                    surrogate.append(torch.minimum(ratio * advantage, bounded * advantage))
                    clipped += int(abs(float(ratio.detach()) - 1) > clip)
                    count += 1
                divergence.append(self._divergence(out, reference, heads))
                entropy.append(self._entropy(out, heads))
            objective = torch.stack(surrogate).mean()
            kl = torch.stack(divergence).mean()
            spread = torch.stack(entropy).mean()
            loss = -objective + self.settings.kl * kl - self.settings.entropy * spread
            loss.backward()
            self._optimizer.step()
            report = UpdateReport(
                loss=float(loss.detach()),
                kl=float(kl.detach()),
                entropy=float(spread.detach()),
                clipped_share=clipped / count,
            )
        assert report is not None
        return report

    def to_files(self) -> Mapping[str, bytes]:
        """policy.json과 weights.safetensors(배정밀도)."""
        from safetensors.torch import save

        document = {
            "format_version": FORMAT_VERSION,
            "settings": _settings_document(self.settings),
            **_policy_state(self.settings),
            "torch_version": _torch.library_version(),
        }
        weights = save(
            {
                name: value.detach().cpu().double().contiguous()
                for name, value in self._parameters.items()
            }
        )
        return {
            POLICY_FILE: json.dumps(document, ensure_ascii=False, sort_keys=True).encode(),
            WEIGHTS_FILE: weights,
        }

    @classmethod
    def from_files(cls, files: Mapping[str, bytes], *, device: str | None = None) -> "AllocationPolicy":
        """to_files가 준 것에서 다시 만든다. 기준 정책은 읽은 정책이고 Adam은 새로 시작한다(load_training_state로 잇는다)."""
        torch = _torch._load_library()
        from safetensors import SafetensorError
        from safetensors.torch import load

        try:
            metadata = files[POLICY_FILE]
            tensors = load(files[WEIGHTS_FILE])
        except (KeyError, ValueError, SafetensorError) as error:
            raise ValueError(f"not a saved allocation policy: {error}") from error
        settings = read_policy_settings(metadata)
        policy = cls(settings, device=device)
        shapes = policy._shapes()
        if {name: tuple(value.shape) for name, value in tensors.items()} != shapes:
            raise ValueError("the weights do not have the shape of this policy")
        if not all(
            value.dtype == torch.float64 and bool(torch.isfinite(value).all())
            for value in tensors.values()
        ):
            raise ValueError("the weights must be finite double precision numbers")
        with torch.no_grad():
            for name, value in tensors.items():
                policy._parameters[name].copy_(value.to(device=policy.device, dtype=policy._dtype))
        policy.begin_round()
        return policy

    def training_state(self) -> dict[str, Any]:
        """Adam의 상태: adam.<가중치의 번호>.<칸> → CPU 텐서의 복사본. 배운 적이 없으면 비어 있다."""
        return {
            f"{_ADAM}.{number}.{part}": value.detach().cpu().contiguous().clone()
            for number, values in self._optimizer.state_dict()["state"].items()
            for part, value in values.items()
        }

    def load_training_state(self, state: Mapping[str, Any]) -> None:
        """training_state가 준 것으로 Adam을 되돌린다. 이 정책의 것이 아니면 ValueError이고 Adam은 그대로다."""
        if not isinstance(state, Mapping):
            raise TypeError(f"state must be a mapping, got {type(state).__name__}")
        self._check_training_state(state)
        # Adam은 받은 텐서를 그 자리에서 고친다. 부른 쪽의 값이 바뀌지 않게 복사한다.
        found = {
            number: {part: state[f"{_ADAM}.{number}.{part}"].detach().clone() for part in _ADAM_PARTS}
            for number in range(len(self._parameters))
            if f"{_ADAM}.{number}.step" in state
        }
        groups = self._optimizer.state_dict()["param_groups"]
        self._optimizer.load_state_dict({"state": found, "param_groups": groups})

    def _check_training_state(self, state: Mapping[str, Any]) -> None:
        torch = _torch._load_library()
        places = {
            f"{_ADAM}.{number}.{part}": (name, part)
            for number, name in enumerate(self._parameters)
            for part in _ADAM_PARTS
        }
        unknown = sorted(str(key) for key in state if key not in places)
        if unknown:
            raise ValueError(f"the training state has names this policy does not have: {unknown}")
        layers = {places[key][0].rpartition(".")[0] for key in state}
        if layers:
            # 머리는 하이퍼파라미터를 뽑은 학습에만 상태가 있다. 나머지는 한 번 배우면 모두 생긴다.
            layers |= {
                name.rpartition(".")[0] for name in self._parameters if not name.startswith("head")
            }
        missing = sorted(
            key
            for key, (name, _) in places.items()
            if name.rpartition(".")[0] in layers and key not in state
        )
        if missing:
            raise ValueError(f"the training state misses {missing}")
        for key, value in state.items():
            name, part = places[key]
            if not isinstance(value, torch.Tensor):
                raise TypeError(f"{key} must be a tensor, got {type(value).__name__}")
            shape = () if part == "step" else tuple(self._parameters[name].shape)
            if tuple(value.shape) != shape:
                raise ValueError(f"{key} must have shape {shape}, got {tuple(value.shape)}")
            if not value.is_floating_point() or not bool(torch.isfinite(value).all()):
                raise ValueError(f"{key} must hold finite real numbers")
            if part == "exp_avg_sq" and bool((value < 0).any()):
                raise ValueError(f"{key} must not be negative")
            if part == "step" and (float(value) < 1 or not float(value).is_integer()):
                raise ValueError(f"{key} must be a whole number of at least 1, got {float(value)}")


def _starting_equity(value: Any) -> tuple[int, int]:
    if not isinstance(value, tuple | list) or len(value) != 2:
        raise TypeError(f"starting_equity must be a pair of ints, got {value!r}")
    low, high = value
    for item in (low, high):
        if isinstance(item, bool) or not isinstance(item, int):
            raise TypeError(f"starting_equity must be a pair of ints, got {value!r}")
    if not 0 < low <= high:
        raise ValueError(f"starting_equity must satisfy 0 < low <= high, got {value!r}")
    return (low, high)


def read_policy_settings(metadata: bytes) -> GrpoSettings:
    """가중치를 열지 않고 저장한 정책의 형식과 입력 상태 및 설정을 읽는다.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """
    try:
        document = json.loads(metadata)
    except ValueError as error:
        raise ValueError(f"not a saved allocation policy: {error}") from error
    if not isinstance(document, dict) or document.get("format_version") != FORMAT_VERSION:
        raise ValueError("unknown allocation policy format")
    # advantage와 state_version이 없는 옛 파일(운용 시도 3)은 기본값으로 읽는다.
    try:
        settings = GrpoSettings(**document["settings"])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"bad policy settings: {error}") from error
    if any(document.get(key) != value for key, value in _policy_state(settings).items()):
        raise ValueError("the saved policy reads a different state")
    return settings


def _policy_state(settings: GrpoSettings) -> dict[str, Any]:
    return {
        "portfolio_size": PORTFOLIO_SIZE,
        "overall_size": overall_size(settings.state_version),
        "vocabulary": [[word.name, _head_size(word)] for word in VOCABULARY],
    }


def _settings_document(settings: GrpoSettings) -> dict[str, Any]:
    # starting_equity가 없으면 칸을 쓰지 않는다. 앞의 정책(운용 시도 3)을 다시 저장해도 바이트까지 같다.
    document = asdict(settings)
    if settings.starting_equity is None:
        del document["starting_equity"]
    else:
        document["starting_equity"] = list(settings.starting_equity)
    return document


class GrpoRule(AllocationRule):
    """학습된 GRPO 정책으로 결정한다. 결정할 때는 가장 그럴듯한 배분을 낸다.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    def __init__(self, policy: AllocationPolicy) -> None:
        if not isinstance(policy, AllocationPolicy):
            raise TypeError(f"policy must be AllocationPolicy, got {type(policy).__name__}")
        self.policy = policy

    @property
    def name(self) -> str:
        """규칙의 이름."""
        return "grpo"

    def _decide(self, inputs: AllocationInputs) -> AllocationDecision:
        return self.policy.most_likely(inputs)


def _start(torch: Any, shape: tuple[int, ...], random: Any, name: str) -> Any:
    """처음 숫자. 치우침과 log σ는 0, 마지막 층은 작게 두어 처음에는 고르게 나눈다."""
    if len(shape) == 1:
        return torch.zeros(shape, dtype=torch.float64)
    limit = 1 / math.sqrt(shape[1])
    values = (torch.rand(shape, generator=random, dtype=torch.float64) * 2 - 1) * limit
    last = name.startswith(("score_2", "cash_2", "head."))
    return values * _LAST_SCALE if last else values
