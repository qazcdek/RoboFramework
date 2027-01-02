"""Rust 확장 모듈을 가져오고, 없으면 같은 결과를 내는 Python 구현으로 돌아간다.

엔진 코드는 확장 모듈 roboframework_native를 이 모듈에서만 가져온다.

@doc: knowledge/semantic/design/Native.md#4-확장-모듈과-대체-구현
"""

import warnings

try:
    from roboframework_native import QuoteColumns, align_columns, allocate_shares
except ImportError:
    from roboframework._native_fallback import QuoteColumns, align_columns, allocate_shares

    NATIVE = False
    warnings.warn(
        "the Rust extension roboframework_native is not installed, so the engine uses its "
        "slower Python implementation. Install Rust (https://rustup.rs) and run `uv sync`; "
        "containers installed with --no-dev also need `--extra native`.",
        RuntimeWarning,
        stacklevel=2,
    )
else:
    NATIVE = True

try:
    from roboframework_native import quote_window_labels
except ImportError:
    from roboframework._native_fallback import quote_window_labels

__all__ = ["NATIVE", "QuoteColumns", "align_columns", "allocate_shares", "quote_window_labels"]
