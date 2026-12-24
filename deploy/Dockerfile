# syntax=docker/dockerfile:1
# 엔진 이미지 둘. 설계: knowledge/semantic/design/Deploy.md 3절
# 빌드 컨텍스트는 저장소 루트다.
#   수집(GPU와 학습 라이브러리 없음): docker build -f deploy/Dockerfile --target collection .
#   학습·추론·실험(NVIDIA GPU, cnn과 trees 묶음): docker build -f deploy/Dockerfile --target gpu .
# 두 이미지 모두 Rust 확장 모듈(native 묶음)을 빌드해 넣는다.

ARG PYTHON_IMAGE=python:3.12-slim

FROM astral/uv:0.11.32 AS uv

# Rust 확장 모듈(rust/)을 빌드하려고 빌드 단계에만 C 링커와 Rust를 둔다. 실행 단계에는 없다.
FROM ${PYTHON_IMAGE} AS build-base
ARG RUST_TOOLCHAIN=stable
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*
ENV RUSTUP_HOME=/opt/rustup \
    CARGO_HOME=/opt/cargo \
    PATH=/opt/cargo/bin:$PATH
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \
    | sh -s -- -y --no-modify-path --profile minimal --default-toolchain "${RUST_TOOLCHAIN}"
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /build
COPY pyproject.toml uv.lock .python-version ./
COPY rust ./rust

# 의존성 층을 소스 층과 나눠, 소스만 바뀌면 의존성 층을 캐시에서 쓴다.
FROM build-base AS collection-build
RUN uv sync --locked --no-dev --no-install-project --extra native
COPY src ./src
RUN uv sync --locked --no-dev --no-editable --extra native

FROM build-base AS gpu-build
RUN uv sync --locked --no-dev --no-install-project --extra native --extra cnn --extra trees
COPY src ./src
RUN uv sync --locked --no-dev --no-editable --extra native --extra cnn --extra trees

FROM ${PYTHON_IMAGE} AS runtime
# 정리 도구가 이름을 잃은 옛 이미지를 이 프로젝트의 것으로 알아보게 한다(Deploy.md 16절).
LABEL org.roboframework.project="roboframework"
RUN groupadd --system --gid 10001 roboframework \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent \
       --shell /usr/sbin/nologin roboframework
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1
USER 10001:10001
ENTRYPOINT ["python", "-m", "roboframework.services"]

FROM runtime AS gpu
COPY --from=gpu-build /opt/venv /opt/venv
# NVIDIA Container Toolkit이 드라이버의 계산 라이브러리와 nvidia-smi를 넣게 한다.
# 루트 파일 시스템이 읽기 전용이라 CUDA의 커널 캐시는 /tmp에 둔다.
ENV NVIDIA_DRIVER_CAPABILITIES=compute,utility \
    CUDA_CACHE_PATH=/tmp/cuda-cache

# 마지막 단계라 --target을 주지 않으면 수집 이미지가 된다.
FROM runtime AS collection
COPY --from=collection-build /opt/venv /opt/venv
