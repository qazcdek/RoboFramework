# 에이전트가 쓴 코드를 돌리는 격리 실행 이미지. 설계: knowledge/semantic/design/Isolation.md 3.7절
# 우리 패키지, 키, ENV를 넣지 않는다. 서비스의 이미지(deploy/Dockerfile)와 단계도 바탕도 나누지 않는다.
# 만들기(저장소 루트에서): docker build -f deploy/sandbox.Dockerfile -t roboframework-sandbox:2 .

# 바탕은 다이제스트로 고정한다(amd64와 arm64가 함께 든 목록).
FROM python:3.12.16-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS files
COPY deploy/sandbox-requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --no-deps --only-binary :all: --require-hashes --root-user-action ignore \
        --disable-pip-version-check -r /tmp/requirements.txt \
    && pip uninstall --yes --root-user-action ignore pip \
    && rm -rf /tmp/* /root/.cache /usr/local/lib/python3.12/ensurepip \
    && mkdir --mode=755 /opt/sandbox \
    && find / -xdev ! -type l -perm /6000 -exec chmod ug-s {} +
# 위의 끝 줄은 su, mount 따위의 setuid와 setgid를 지운다. 격리 도구의 no-new-privileges가 이미 막지만 남겨 둘 까닭이 없다.
# 폴더를 먼저 만든다. COPY가 만들면 폴더도 644가 되어 65534가 들어가지 못한다.
COPY --chmod=644 src/roboframework/isolation/session_helper.py /opt/sandbox/session_helper.py

# 바탕 이미지의 ENV(GPG_KEY 등)는 지울 수 없으므로 빈 이미지에 파일만 옮긴다. PATH는 Docker의 기본값에 /usr/local/bin이 있다.
FROM scratch
COPY --from=files / /
# 이름을 잃은 옛 이미지를 정리 도구가 알아보게 한다(Deploy.md 16절).
LABEL org.roboframework.project="roboframework"
USER 65534:65534
