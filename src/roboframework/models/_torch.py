"""PyTorch를 부르는 곳. 라이브러리가 없어도 패키지는 가져올 수 있다.

@doc: knowledge/semantic/design/Models.md#124-작은-cnn
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import ModuleType
from typing import Any

_PATIENCE = 2
_BATCH_ROWS = 1_024
_PREDICT_ROWS = 8_192
_LARGEST_INPUT = 5.0
# 합성곱 둘과 마지막 층의 이름. 파일에서도 이 이름을 쓴다.
_WEIGHTS = ("first.weight", "first.bias", "second.weight", "second.bias", "last.weight", "last.bias")


@dataclass(frozen=True, slots=True, kw_only=True)
class NetworkShape:
    """그물의 크기. 채널마다 days일의 흐름을 받는다.

    @doc: knowledge/semantic/design/Models.md#124-작은-cnn
    """

    channels: int
    days: int
    filters: int
    width: int
    # 채널마다의 (가운데, 퍼진 정도). 크기를 맞추지 않는 채널은 None이고, 모두 그러면 비어 있다.
    scales: tuple[tuple[float, float] | None, ...] = ()

    def __post_init__(self) -> None:
        # 첫 합성곱과 절반 줄이기 뒤에도 둘째 합성곱이 한 번은 들어가야 한다.
        if (self.days - self.width + 1) // 2 < self.width:
            raise ValueError(
                f"sequences of {self.days} days are too short for a width of {self.width}; "
                f"need at least {3 * self.width - 1}"
            )

    def weights(self) -> dict[str, tuple[int, ...]]:
        """숫자 묶음마다의 모양."""
        second = 2 * self.filters
        shapes = (
            (self.filters, self.channels, self.width),
            (self.filters,),
            (second, self.filters, self.width),
            (second,),
            (1, second),
            (1,),
        )
        return dict(zip(_WEIGHTS, shapes, strict=True))


class Network:
    """학습된 그물 하나. 숫자는 장치 위에 있다.

    @doc: knowledge/semantic/design/Models.md#124-작은-cnn
    """

    def __init__(self, shape: NetworkShape, weights: Mapping[str, Any], device: str) -> None:
        torch = _load_library()
        self.shape = shape
        self.device = device
        self.weights = {name: tensor.detach().cpu().float() for name, tensor in weights.items()}
        # 단정밀도로 더하면 줄의 자리에 따라 끝자리가 달라진다. Mac GPU에는 배정밀도가 없다.
        precision = torch.float32 if device == "mps" else torch.float64
        self._ready = {
            name: tensor.to(device=device, dtype=precision) for name, tensor in self.weights.items()
        }

    def predict(self, rows: bytes) -> list[float]:
        """줄마다의 값. rows는 줄, 채널, 날의 순서로 이은 단정밀도 실수다."""
        torch = _load_library()
        # 크기를 맞추면 받은 값이 바뀌므로 그물마다 따로 복사한다.
        inputs = _to_tensor(torch, bytearray(rows), self.shape).to(
            device=self.device, dtype=self._ready[_WEIGHTS[0]].dtype
        )
        with torch.no_grad():
            parts = [
                _forward(torch, self._ready, part).cpu() for part in inputs.split(_PREDICT_ROWS)
            ]
        return torch.cat(parts).double().tolist()


def train_network(
    learning: tuple[bytearray, Sequence[float]],
    stopping: tuple[bytearray, Sequence[float]],
    *,
    shape: NetworkShape,
    dropout: float,
    learning_rate: float,
    weight_decay: float,
    max_epochs: int,
    seed: int,
    device: str,
) -> tuple[Network, int]:
    """learning으로 배우고, stopping의 오차가 줄지 않으면 가장 좋았던 때의 그물과 그 횟수를 준다.

    메모리를 아끼려고 받은 줄을 복사하지 않고 그 자리에서 크기를 맞춘다.

    @doc: knowledge/semantic/design/Models.md#124-작은-cnn
    """
    torch = _load_library()
    # 무작위 값은 모두 CPU에서 뽑아, 장치가 달라도 같은 자료를 같은 순서로 배운다.
    random = torch.Generator().manual_seed(seed)
    weights = {
        name: _start(torch, size, random).to(device).requires_grad_()
        for name, size in shape.weights().items()
    }
    inputs, answers = _to_pair(torch, learning, shape, device)
    checks, check_answers = _to_pair(torch, stopping, shape, device)
    optimizer = torch.optim.AdamW(
        list(weights.values()), lr=learning_rate, weight_decay=weight_decay, foreach=False
    )
    best_error, best_epoch, best = math.inf, 0, weights
    for epoch in range(1, max_epochs + 1):
        for batch in torch.randperm(len(inputs), generator=random).split(_BATCH_ROWS):
            kept = torch.rand((len(batch), 2 * shape.filters), generator=random) >= dropout
            mask = (kept / (1 - dropout)).to(device)
            chosen = batch.to(device)
            optimizer.zero_grad()
            values = _forward(torch, weights, inputs[chosen], mask)
            torch.mean((values - answers[chosen]) ** 2).backward()
            optimizer.step()
        with torch.no_grad():
            parts = [_forward(torch, weights, part) for part in checks.split(_PREDICT_ROWS)]
            error = torch.mean((torch.cat(parts) - check_answers) ** 2).item()
        if not math.isfinite(error):
            raise ValueError("the network did not learn; lower learning_rate")
        if error < best_error:
            best_error, best_epoch = error, epoch
            best = {name: tensor.detach().clone() for name, tensor in weights.items()}
        elif epoch - best_epoch >= _PATIENCE:
            break
    return Network(shape, best, device), best_epoch


def save_networks(networks: Sequence[Network]) -> bytes:
    """그물들의 숫자를 safetensors 하나로 묶는다.

    @doc: knowledge/semantic/design/Models.md#124-작은-cnn
    """
    from safetensors.torch import save

    return save(
        {
            f"{number}.{name}": tensor.contiguous()
            for number, network in enumerate(networks)
            for name, tensor in network.weights.items()
        }
    )


def load_networks(content: bytes, shape: NetworkShape, count: int, device: str) -> list[Network]:
    """save_networks가 준 바이트에서 다시 만든다. 틀리면 ValueError.

    @doc: knowledge/semantic/design/Models.md#124-작은-cnn
    """
    torch = _load_library()
    from safetensors import SafetensorError
    from safetensors.torch import load

    try:
        tensors = load(content)
    except SafetensorError as error:
        raise ValueError(f"not a safetensors file: {error}") from error
    expected = {
        f"{number}.{name}": size
        for number in range(count)
        for name, size in shape.weights().items()
    }
    found = {name: tuple(tensor.shape) for name, tensor in tensors.items()}
    if found != expected:
        raise ValueError("the weights do not have the shape of this network")
    if not all(
        tensor.dtype == torch.float32 and bool(torch.isfinite(tensor).all())
        for tensor in tensors.values()
    ):
        raise ValueError("the weights must be finite single precision numbers")
    return [
        Network(shape, {name: tensors[f"{number}.{name}"] for name in _WEIGHTS}, device)
        for number in range(count)
    ]


def library_version() -> str:
    """PyTorch의 버전.

    @doc: knowledge/semantic/design/Models.md#124-작은-cnn
    """
    return str(_open_library().__version__)


def check_library() -> None:
    """PyTorch와 safetensors를 열어 본다. 설치되지 않았으면 ImportError.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """
    _open_library()


def find_gpu_problems() -> dict[str, str]:
    """쓸 수 없는 GPU의 종류와 그 까닭. 쓸 수 있는 것은 들어 있지 않다.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """
    torch = _open_library()
    problems = {}
    # 계산은 시켜 보지 않는다. 실험을 시작하는 프로세스는 XGBoost에도 묻는데, 둘을 가져온 채로 계산하면
    # 프로그램이 죽는다. PyTorch는 묻기만 해도 드라이버가 맞는지까지 본다.
    for name, is_built, is_available in (
        ("cuda", torch.backends.cuda.is_built, torch.cuda.is_available),
        ("mps", torch.backends.mps.is_built, torch.backends.mps.is_available),
    ):
        if not is_built():
            problems[name] = f"this PyTorch is built without {name}"
        elif not is_available():
            problems[name] = "PyTorch found no GPU that it can use"
    return problems


def _open_library() -> ModuleType:
    """가져오기만 한다. 스레드 수를 정하는 것도 XGBoost가 계산한 프로세스에서는 하지 않는다."""
    try:
        import safetensors
        import torch
    except ModuleNotFoundError as error:
        raise ImportError(
            "the neural network needs PyTorch and safetensors; "
            "install them with `uv sync --extra cnn`, or --extra cnn-cpu on Linux without a GPU"
        ) from error
    del safetensors
    return torch


def _load_library() -> ModuleType:
    """계산하기 전의 설정까지 마친 PyTorch."""
    torch = _open_library()
    # 여러 스레드는 더하는 순서가 달라 같은 모델이 나온다고 할 수 없다.
    if torch.get_num_threads() != 1:
        torch.set_num_threads(1)
    torch.backends.cudnn.deterministic = True
    torch.backends.cudnn.benchmark = False
    return torch


def _start(torch: ModuleType, size: tuple[int, ...], random: Any) -> Any:
    """처음 숫자. 치우침은 0, 나머지는 들어오는 수에 맞춘 고른 분포다."""
    if len(size) == 1:
        return torch.zeros(size)
    limit = 1 / math.sqrt(math.prod(size[1:]))
    return (torch.rand(size, generator=random) * 2 - 1) * limit


def _to_tensor(torch: ModuleType, rows: bytearray, shape: NetworkShape) -> Any:
    """rows와 메모리를 함께 쓰는 값. 크기를 맞추면 rows도 바뀐다."""
    values = torch.frombuffer(rows, dtype=torch.float32)
    inputs = values.view(-1, shape.channels, shape.days)
    for channel, scale in enumerate(shape.scales):
        if scale is not None:
            middle, spread = scale
            # 드문 극단값 하나가 오차를 끌고 가지 않게 자른다.
            inputs[:, channel].sub_(middle).div_(spread).clamp_(-_LARGEST_INPUT, _LARGEST_INPUT)
    return inputs


def _to_pair(
    torch: ModuleType, data: tuple[bytearray, Sequence[float]], shape: NetworkShape, device: str
) -> tuple[Any, Any]:
    rows, answers = data
    return (
        _to_tensor(torch, rows, shape).to(device),
        torch.tensor(answers, dtype=torch.float32, device=device),
    )


def _forward(torch: ModuleType, weights: Mapping[str, Any], inputs: Any, mask: Any = None) -> Any:
    first = _slide(torch, inputs.transpose(1, 2), weights["first.weight"], weights["first.bias"])
    # 이웃한 두 날 가운데 큰 값만 남겨 길이를 절반으로 줄인다. 홀수로 남는 마지막 날은 버린다.
    pairs = first[:, : first.shape[1] // 2 * 2].unflatten(1, (-1, 2))
    half = torch.maximum(pairs[:, :, 0], pairs[:, :, 1])
    summary = _slide(torch, half, weights["second.weight"], weights["second.bias"]).mean(dim=1)
    if mask is not None:
        summary = summary * mask
    last = torch.nn.functional.linear(summary, weights["last.weight"], weights["last.bias"])
    return last.squeeze(1)


def _slide(torch: ModuleType, values: Any, weight: Any, bias: Any) -> Any:
    """(줄, 날, 채널)의 값에 폭만큼의 창을 하루씩 밀며 곱한다. 합성곱과 같은 계산이다."""
    # conv1d는 CPU에서 이 크기의 그물에 세 배쯤 느리다.
    windows = values.unfold(1, weight.shape[2], 1).flatten(2)
    return torch.relu(torch.nn.functional.linear(windows, weight.flatten(1), bias))
