# syntax=docker/dockerfile:1
# 엔진 이미지. 설계: knowledge/semantic/design/Deploy.md 3절
# 빌드 컨텍스트는 저장소 루트다: docker compose -f deploy/compose.yaml build

ARG PYTHON_IMAGE=python:3.12-slim

FROM astral/uv:0.11.32 AS uv

FROM ${PYTHON_IMAGE} AS builder
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /build
# 의존성 층을 소스 층과 나눠, 소스만 바뀌면 의존성 층을 캐시에서 쓴다.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM ${PYTHON_IMAGE}
RUN groupadd --system --gid 10001 roboframework \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent \
       --shell /usr/sbin/nologin roboframework
COPY --from=builder /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1
USER 10001:10001
ENTRYPOINT ["python", "-m", "roboframework.services"]
