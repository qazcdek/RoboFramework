# syntax=docker/dockerfile:1
# 엔진 이미지 둘. 설계: knowledge/semantic/design/Deploy.md 3절
# 빌드 컨텍스트는 저장소 루트다.
#   수집(GPU와 학습 라이브러리 없음): docker build -f deploy/Dockerfile --target collection .
#   학습·추론·실험(NVIDIA GPU, cnn과 trees 묶음): docker build -f deploy/Dockerfile --target gpu .

ARG PYTHON_IMAGE=python:3.12-slim

FROM astral/uv:0.11.32 AS uv

FROM ${PYTHON_IMAGE} AS build-base
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /build
COPY pyproject.toml uv.lock .python-version ./

# 의존성 층을 소스 층과 나눠, 소스만 바뀌면 의존성 층을 캐시에서 쓴다.
FROM build-base AS collection-build
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM build-base AS gpu-build
RUN uv sync --locked --no-dev --no-install-project --extra cnn --extra trees
COPY src ./src
RUN uv sync --locked --no-dev --no-editable --extra cnn --extra trees

FROM ${PYTHON_IMAGE} AS runtime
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
