# 격리 실행 설계

이 문서는 에이전트가 쓴 코드(전략을 바꾼 통계량 툴, 예측 모델, 강화학습 운용)를 파일, 네트워크, 키, 시간, 메모리를 막은 채 돌리는 구성 도구의 설계다(M5-T2). 방법을 견준 자료는 [격리 방법 조사](../../../reference/research/격리방법조사.md)에, 컨테이너의 공통 규칙은 [배포 설계](Deploy.md)에, 전체 문서 목록은 [문서 인덱스](../../index.md)에 있다.

상태: 7절의 1~4단계(한도와 경로 검사, 작업 폴더와 출력 볼륨, docker 인자, 한 번 돌리기와 출력 꺼내기)를 구현했다. 코드의 자리는 [4.7](#47-코드와-시험의-자리)에 있다. 세션(4.3), 남은 것 치우기(4.4), 샌드박스 이미지는 아직 설계이고, 그 이름은 초안이다.

## 1. 범위와 원칙

- 에이전트 코드는 **믿지 않는다.** LLM이 쓴 코드이고, 에이전트가 읽은 웹 자료의 지시를 따랐을 수도 있다. 그래서 그 코드가 무엇을 하든 막힌 것 밖으로 닿지 못해야 한다.
- 에이전트 코드가 내는 것도 믿지 않는다. 돌려받은 값은 형식과 크기를 검사한 뒤에만 쓰고, 실행할 수 있는 모양(pickle, 파이썬 코드, `torch.load`의 객체)으로 받지 않는다.
- 격리 도구는 호스트에서 도는 **믿는 코드**(엔진, 실험 실행기)가 부른다. 에이전트 코드가 격리 도구를 부를 수는 없다.
- **격리 도구는 호스트 프로세스에서만 부른다.** `--mount`에 넘기는 경로는 Docker daemon이 읽는 **호스트의 경로**이므로, 컨테이너 안에서 부르면 경로가 맞지 않고 Docker 소켓을 그 컨테이너에 붙여야 한다(붙이지 않는다, Deploy.md 1절). 그래서 컨테이너 안이면(`/.dockerenv`나 `/run/.containerenv`가 있거나 환경 변수 `container`가 있으면) docker를 부르기 전에 `SandboxUnavailable`로 거부한다. M5의 에이전트 실행기(M5-T3~T6)도 엔진처럼 **호스트에서 돈다.** 수집·매매 컨테이너처럼 Compose로 띄우지 않는다.
- 이번 마일스톤은 틀을 끝까지 잇는 것이 먼저다(S64). 그래서 지금 이 컴퓨터에서 관리자 권한 없이 되는 방법으로 시작하고, 더 강한 격리(gVisor)는 사용자가 정하면 런타임만 바꿔 끼우게 한다(6절).

## 2. 방법의 비교와 권하는 것

| | Docker(runc)를 잠근 구성 | Docker + gVisor(`runsc`) | bubblewrap | 단순 자식 프로세스(+`setrlimit`, systemd 사용자 단위) |
| --- | --- | --- | --- | --- |
| 이 컴퓨터에서 지금 | **된다**(확인함) | 설치되어 있지 않다 | **안 된다**: AppArmor의 사용자 이름공간 막기로 `setting up uid map: Permission denied` | 돌지만 네트워크·파일 이름공간을 못 만든다(`PrivateNetwork`가 무시됨) |
| 시작에 드는 시간(확인) | 약 0.18~0.22초, GPU를 붙여도 0.2~0.3초 | 재지 못함 | 재지 못함 | 약 0.014초 |
| 새 의존성 | 없다(Docker, nvidia 런타임이 이미 있음) | `runsc` 꾸러미 | 프로필 꾸러미(`apparmor-profiles`) | 없다 |
| 관리자 권한 | 필요 없다(사용자가 `docker` 그룹) | 설치와 Docker 다시 읽기에 필요 | 프로필을 넣거나 커널 설정을 끄는 데 필요 | 필요 없다 |
| 호스트 커널과의 거리 | 이름공간, cgroup, seccomp, AppArmor, 능력 모두 버림. 커널을 함께 쓴다 | 사용자 공간 커널이 시스템 호출을 받아 호스트 커널에 닿는 면이 좁다 | 이름공간과 seccomp. 커널을 함께 쓴다 | 없다. **Docker 소켓이 보여** 호스트의 root와 같다 |
| GPU | 된다(확인함: `torch.cuda.is_available()` 참) | nvproxy. 공식 지원은 데이터센터 GPU뿐이고 드라이버 판을 엄격히 맞춘다. RTX 5070 Ti와 드라이버 595.99.02는 모른다 | 장치 파일을 붙이면 되나 막기가 약하다 | 된다 |
| 시간·메모리·프로세스 수 | cgroup으로 막힘(확인: OOM 137, fork 63에서 멈춤) | 같다 | cgroup을 따로 만들어야 한다 | `setrlimit`만(메모리는 주소 공간 한도라 부정확) |

**권한다: Docker(runc)를 잠근 구성.** 이 컴퓨터에서 관리자 권한과 새 의존성 없이 되고, 확인한 막기(네트워크, 파일, 프로세스, 메모리, 프로세스 수, 디스크)가 모두 들었으며, GPU도 된다. 시작에 드는 0.2초는 하루치씩 묻는 세션을 한 번만 띄우면(4.3) 문제가 되지 않는다. 런타임은 설정 하나(`runtime`)로 두어, 사용자가 gVisor를 설치하기로 하면 `runsc`로 바꾼다(6절 선택 A).

단순 자식 프로세스는 쓰지 않는다. 이 사용자가 `docker` 그룹에 들어 있어 자식 프로세스가 Docker 소켓으로 호스트를 다룰 수 있기 때문이다(조사 2.4).

## 3. 막을 것과 믿는 것

### 3.1 믿는 것

- 호스트 커널, Docker daemon과 runc, NVIDIA 드라이버와 nvidia 런타임. 이들의 취약점은 이 설계로 막지 못한다(gVisor는 커널 쪽을 줄이지만 NVIDIA 드라이버는 막지 못한다).
- 격리 도구를 부르는 호스트의 코드(엔진, 실험 실행기)와 그것이 만든 입력 폴더의 내용.
- 샌드박스 이미지를 만드는 Dockerfile과 그 바탕 이미지(우리가 고정한 판).

컨테이너 **안**의 어떤 것도 믿지 않는다. 안에서 도는 우리 도우미(4.3의 세션 도우미)도 에이전트 코드와 같은 프로세스 공간에 있으므로, 그것이 낸 값도 바깥에서 다시 검사한다.

### 3.2 막을 것과 막는 법

| 막을 것 | 막는 법 | 확인(조사 2절) |
| --- | --- | --- |
| 호스트 파일 | 호스트 폴더로 붙이는 것은 그 실행의 입력 폴더와 코드 폴더(둘 다 읽기 전용)뿐이고 3.4의 작업 폴더 안에 실행마다 새로 만든다. 출력은 호스트 폴더가 아니라 그 실행의 tmpfs 볼륨(3.4)에 쓴다. 붙이기 전에 진짜 경로(`realpath`)가 그 실행 폴더 바로 아래의 `in`, `code`인지 본다(링크로 바꿔치기한 것은 거부). 두 폴더를 **하나씩** `--mount type=bind,…,readonly`로 붙이고 그 위 폴더는 붙이지 않는다. `--mount`의 값은 쉼표로 나뉘므로 쉼표, 쌍점, 제어 문자가 든 경로는 거부한다. 루트 파일 시스템은 `--read-only` | 루트 쓰기 `OSError` |
| 저장소와 `private/` | 붙이지 않는다. 검사하는 것은 붙이는 경로(`in`, `code`)와 `work_root` 자신이다. 붙이는 경로는 그 실행 폴더 안이어야 하고, `work_root`는 홈 폴더 자신이나 `/`이면 안 되며 저장소, `private/`, 데이터 폴더, 키와 계좌 폴더와 어느 쪽으로도 겹치면 안 된다(`SandboxRefused`). 또 `work_root`는 이 도구가 만든 폴더(표시 파일, 3.4)여야 한다. 홈 아래의 정한 자리(3.4의 기본값)는 받는다. 복사 원본(`code_source`, `inputs`)은 붙이지 않으므로 이 검사를 하지 않고, 링크를 따르지 않은 채 일반 파일만 복사한다. 이미지는 저장소를 담지 않고, 우리 패키지도 담지 않는다(도우미 한 파일만) | |
| 키 보관소 | 키 파일, 키 저장 파일, 계좌 폴더를 붙이지 않는다. 환경 변수는 비운 채(`--env`를 정한 몇 개만) 넘기고, 샌드박스 이미지는 `ENV`를 두지 않는다(파이썬 공식 이미지의 `GPG_KEY`가 보였다) | 이미지 ENV가 보임을 확인 |
| 네트워크 | `--network none`(장치는 `lo`뿐). LLM 부르기는 호스트의 에이전트가 하고, 샌드박스는 부르지 않는다 | 연결 `OSError` |
| Docker 소켓 | 붙이지 않는다. 붙일 목록에 `docker.sock`이나 `/var/run`, `/run`이 있으면 거부한다 | 없음 |
| 다른 프로세스 | 자기 PID 이름공간(보이는 프로세스 1개), IPC 이름공간(기본), `--cap-drop ALL`, `--security-opt no-new-privileges`, Docker 기본 seccomp와 AppArmor(`docker-default`), 사용자 `65534:65534` | 보이는 프로세스 1 |
| GPU | 기본은 붙이지 않는다. 요청이 `gpu=True`일 때만 `--gpus device=0`과 `NVIDIA_DRIVER_CAPABILITIES=compute`(계산만, `utility`도 주지 않음). VRAM은 Docker가 막지 못하므로 GPU 샌드박스는 한 번에 하나만 돌린다(파일 잠금) | `device=0`과 `compute`만으로 torch가 GPU에 2GB를 잡음 |
| 시간 | 벽시계 한도는 두 겹이다. ① 격리 도구가 1초마다 보다가 넘으면 **컨테이너 ID로** `docker kill`한다(docker CLI만 죽이면 컨테이너가 남는다). ② 부른 쪽이 죽어도 듣도록, 시작하기 전에 호스트의 systemd 사용자 단위로 마감 시각에 `docker kill <ID>`를 부르는 일회 타이머를 건다(3.5). 둘 다 컨테이너 밖에 있어 안의 코드가 풀 수 없다. `--init`을 넣어 신호를 받게 한다 | CLI만 죽이면 30초 / `Up`으로 남음. 부른 쪽을 SIGKILL해도 타이머가 6.3초에 죽임 |
| 메모리 | `--memory`와 `--memory-swap`을 같게(스왑 없음). 넘으면 커널이 죽이고, `docker inspect`의 `State.OOMKilled`로 가른다 | 137 |
| 디스크 | 루트는 읽기 전용, `/tmp`는 크기가 정해진 tmpfs(메모리 한도에 든다). 출력은 크기(`size=<output_mb>m`)와 inode 수(`nr_inodes=<max_files+1>`)를 정한 **tmpfs 볼륨**에 쓰므로 커널이 막는다. 호스트 디스크에는 쓰지 않는다. 그래서 `fallocate(FALLOC_FL_KEEP_SIZE)`(크기 0인 채 블록만 잡기), 빈 폴더, 많은 파일, 읽지 못하는 하위 폴더, 호스트의 다른 쓰기가 한도를 속이거나 잘못 죽이지 못한다. 파일 하나는 `--ulimit fsize`로도 막는다. 볼륨의 쪽은 쓴 컨테이너의 메모리로 세어지므로 `tmp_mb + output_mb < memory_mb`여야 한다(3.3) | ENOSPC(크기, inode), EFBIG. 평가자의 `fallocate` 300MB가 한도 20MB 볼륨에서 ENOSPC |
| 프로세스 수 | `--pids-limit` | 63에서 멈춤 |
| CPU | `--cpus` | |
| 출력 크기 | 표준 출력과 표준 오류는 격리 도구가 읽으며 센다. 한도를 넘으면 죽이고 `SandboxOutputTooLarge`. `--log-driver none`으로 Docker 로그 파일을 남기지 않는다. 볼륨이 찼으면(남은 자리 64KB 미만이거나 inode가 없음) 출력이 잘렸을 수 있으므로 종료 코드와 상관없이 `SandboxOutputTooLarge`. 출력은 4.6의 도우미로만 꺼낸다 | attach는 됨 |
| 남은 컨테이너 | 라벨과 마감 시각을 달고, 격리 도구가 시작할 때와 정해진 때 마감이 지났거나 주인이 없는 것만 지운다(3.5) | |

### 3.3 처음 값(초안)

| 한도 | 처음 값 | 까닭 |
| --- | --- | --- |
| `wall_seconds` | 1,800 | 실험 하나의 학습이 지금 수십 분이다(Experiments.md). 세션의 하루치 답은 따로 `answer_seconds` 60 |
| `memory_mb` | 8,192 | 학습에 필요한 만큼. 호스트의 다른 서비스를 남긴다 |
| `cpus` | 4 | |
| `pids` | 256 | torch와 BLAS의 스레드 |
| `tmp_mb` | 1,024 | 메모리 한도에 든다 |
| `output_mb` | 2,048, 파일 하나(`file_mb`) 1,024, 파일 수(`max_files`) 16 | 모델 가중치. 볼륨의 크기와 inode 수가 되고, 메모리 한도에 든다(`tmp_mb + output_mb < memory_mb`) |
| `stdout_kb` | 1,024(세션은 답 한 줄 16MB) | |
| `gpu` | `False` | |

### 3.4 작업 폴더와 출력 폴더의 권한

샌드박스의 사용자는 늘 `65534:65534`(nobody)다. 호스트 사용자의 uid(1000)로 돌리지 않는다. 호스트 사용자는 `docker` 그룹이라, 같은 uid로 돌면 붙인 폴더 안에서 호스트 사용자의 파일과 구별되지 않기 때문이다.

```text
<work_root>/                 0700, 호스트 사용자   예: ${XDG_STATE_HOME:-~/.local/state}/roboframework/sandbox
├── .roboframework-sandbox   0600, 표시 파일       이 도구가 만든 폴더라는 표시
└── <실행 이름>/              0700, 호스트 사용자   실행마다 새로(이름은 컨테이너 이름과 같음)
    ├── owner.json           0600                 이름, ID, 볼륨, 마감, 주인. 붙이지 않음
    ├── in/                  0755, 파일 0644      호스트가 쓴 입력. 읽기 전용으로 붙임
    └── code/                0755, 파일 0644      에이전트 코드의 사본. 실행마다 새로 복사. 읽기 전용으로 붙임

볼륨 <실행 이름>-out          tmpfs, size=<output_mb>m, nr_inodes=<max_files+1>, uid=65534, mode=0700   /out에 붙임
```

- **작업 폴더는 이 도구가 만든 것만 받는다**(`claim_work_root`). 없으면 0700으로 만들고 표시 파일을 둔다. 있으면 링크가 아닌 이 사용자의 폴더이고, 이 사용자의 표시 파일이 있으며, 다른 사용자에게 열려 있지 않아야 한다(아니면 `SandboxRefused`). 이미 있는 남의 폴더의 권한을 바꾸지 않는다.
- 위 두 폴더가 0700이라 호스트의 다른 사용자는 `in`, `code`에 닿지 못한다. 컨테이너 안의 65534는 붙인 폴더 자체의 권한만 보므로(위 폴더는 보지 않는다) `in`·`code`를 읽을 수 있다.
- **출력 볼륨**: 실행마다 `docker volume create --driver local --opt type=tmpfs --opt device=tmpfs --opt o=size=<output_mb>m,nr_inodes=<max_files+1>,uid=65534,gid=65534,mode=0700`과 3.5의 라벨로 만든다. 관리자 권한이 들지 않는다(`docker` 그룹이면 된다, 확인함). 크기와 파일·폴더 수를 커널이 막고, 쪽은 쓴 컨테이너의 메모리 cgroup에 든다(메모리 64MB인 컨테이너가 볼륨에 58MB를 쓰고 OOM으로 죽음, 확인함). 호스트 디스크에는 아무것도 남지 않는다.
- **도우미가 붙잡고 꺼낸다**: tmpfs 볼륨은 붙인 컨테이너가 모두 끝나면 내용이 사라진다(확인함). 그래서 샌드박스보다 **먼저** 도우미 컨테이너 `<실행 이름>-hold`를 시작해 볼륨을 읽기 전용으로 붙잡게 하고, 도우미가 준비 바이트를 쓴 뒤에야 샌드박스를 시작한다. 샌드박스가 끝나면 도우미의 표준 입력을 닫고, 도우미가 4.6의 방법으로 정한 일반 파일만 tar로 표준 출력에 쓴다. 도우미는 같은 샌드박스 이미지에서 `--user 65534:65534 --network none --read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit 16 --memory 256m --log-driver none --workdir /`, 3.5의 라벨, `--mount type=volume,source=<볼륨>,target=/out,readonly`로 `python -I -c <holder.py의 글>`을 돈다. 도우미의 코드는 우리가 쓴 것이고 볼륨의 내용은 자료로만 읽는다. 지금은 시험용 이미지의 파이썬을 쓰고, 7단계의 샌드박스 이미지에 도우미 파일을 넣는다.
- **치우기**: 성공이든 실패든 두 컨테이너를 ID로 `docker rm --force`하고, 타이머를 거두고, `docker volume rm --force <볼륨>`, 실행 폴더를 지운다. 실행 폴더에는 호스트 사용자의 파일만 있으므로 청소 컨테이너가 필요 없다. 볼륨을 지우지 못하면 남기고 3.5의 정리가 다시 한다(컨테이너가 없으면 tmpfs가 풀려 메모리를 쓰지 않는다).
- **메모리의 여유**: 시작하기 전에 호스트의 `MemAvailable`이 `memory_mb`와 도우미의 256MB를 합친 것보다 작으면 `SandboxUnavailable`이다.

### 3.5 남은 컨테이너를 치우기

부른 프로세스가 죽거나 컴퓨터가 꺼졌다 켜지면 `with`의 정리가 돌지 않는다. 그래도 컨테이너와 작업 폴더가 한도 없이 남지 않게 한다.

- **라벨**: 샌드박스, 도우미, 출력 볼륨에 `org.roboframework.sandbox=1`, `org.roboframework.sandbox.deadline=<마감 시각, 유닉스 초>`, `org.roboframework.sandbox.owner=<부른 프로세스의 pid>:<부팅 ID>:<그 프로세스의 시작 시각(/proc/<pid>/stat의 22번째)>`을 단다. 주인은 pid만이 아니라 부팅 ID와 시작 시각으로 가른다(pid가 다시 쓰여도 틀리지 않게). 마감은 `wall_seconds`, 여유 30초, 꺼내기 120초를 더한 시각이다.
- **바깥의 시간 한도**: `docker create`로 두 ID를 얻은 뒤, 시작하기 전에 `systemd-run --user --quiet --collect --unit sandbox-kill-<이름> --on-active=<wall_seconds+여유 30초+꺼내기 120초, 올림>s --timer-property=AccuracySec=1s <docker의 절대 경로> kill <샌드박스 ID> <도우미 ID>`로 일회 타이머를 건다. 걸지 못하면 시작하지 않고 만든 컨테이너와 볼륨을 지운 뒤 `SandboxUnavailable`이다. 이 타이머는 사용자 systemd가 갖고 있으므로 부른 쪽이 죽어도 듣고, 컨테이너 안의 코드는 닿지 못한다. 정상으로 끝나면 격리 도구가 `systemctl --user stop sandbox-kill-<이름>.timer`로 거둔다. `AccuracySec`을 주지 않으면 systemd가 몰아서 늦게 부른다(6초로 건 것이 10초에 들었다, 조사 2.6). systemd 사용자 단위를 쓸 수 없으면(Linux가 아님 등) `SandboxUnavailable`이다.
- **정리**(`reap_sandboxes`): 격리 도구가 `run_once`와 `open_session`을 시작할 때마다, 그리고 systemd 사용자 타이머(`roboframework-sandbox-reap.timer`, 15분마다와 로그인 뒤 1분)가 부른다. `docker ps -a --filter label=org.roboframework.sandbox=1`로 **우리 라벨이 있는 것만** 보고, 마감이 지났거나 주인이 없으면(부팅 ID가 다르거나, 그 pid가 없거나 시작 시각이 다름) ID로 `docker kill`, `docker rm`한 뒤 그 실행의 볼륨(`docker volume ls --filter label=org.roboframework.sandbox=1`)과 실행 폴더를 지운다. 실행 폴더나 볼륨만 남은 것(컨테이너가 없음)도 주인이 없거나 마감이 지났으면 지운다.
- **로그아웃**: 이 컴퓨터는 linger가 꺼져 있다(`loginctl show-user $USER -p Linger`가 `no`). 그러면 로그아웃할 때 사용자 systemd가 멈춰 일회 타이머도 사라지고, 컨테이너는 마감 없이 남을 수 있다. 다음 로그인 뒤 1분의 정리가 지우지만 그 사이는 막지 못한다. 그래서 에이전트 실행기는 시작할 때 linger를 보고, 꺼져 있으면 경고를 남기고 `wall_seconds`를 짧게(처음 600초) 쓴다. 사용자가 `loginctl enable-linger $USER`를 한 번 하면 이 문제가 없다. Docker 정리 도구와 같은 안내다(Deploy.md 16.3).
- 껐다 켜면 일회 타이머는 사라지지만, 샌드박스 컨테이너에는 재시작 정책을 두지 않으므로 다시 돌지 않고 멈춘 채 남는다. 로그인 뒤 1분의 정리가 그것을 지운다.
- **이미지 라벨 주의**: 지금의 `roboframework-collection:local`로 띄운 시험 컨테이너에 `com.docker.compose.project=roboframework-trading`, `com.docker.compose.service=telegram` 라벨이 붙어 있었다(이미지의 라벨을 물려받음, 조사 2.6). 그러면 Compose가 그 컨테이너를 매매 프로젝트의 것으로 볼 수 있다. 샌드박스 이미지에는 Compose 라벨을 두지 않고(선택 C), 정리는 Compose 라벨이 아니라 우리 라벨로만 고른다.

## 4. 공개 인터페이스(초안)

패키지는 `roboframework.isolation`(새 패키지)로 둔다. 실험 실행기, 홀드아웃 평가, 에이전트가 가져다 쓰고, 이 패키지는 그것들을 가져오지 않는다. docker CLI는 셸 없이 새 프로세스로 부른다(Docker 정리 도구와 같다).

### 4.1 값

- `SandboxLimits(wall_seconds=1800.0, answer_seconds=60.0, memory_mb=8192, cpus=4.0, pids=256, tmp_mb=1024, output_mb=2048, file_mb=1024, max_files=16, stdout_kb=1024, gpu=False)`: 모두 양수(유한한 수, 정수 칸은 `bool`이 아닌 정수)이고, `answer_seconds ≤ wall_seconds`, `file_mb ≤ output_mb`, `tmp_mb + output_mb < memory_mb`(`/tmp`와 출력 볼륨은 메모리 한도에 든다)여야 한다. 틀리면 `ValueError`.
- `SandboxSpec(image: str, command: tuple[str, ...], code_source: Path, work_root: Path, inputs: Mapping[str, Path] | None = None, limits: SandboxLimits = SandboxLimits(), runtime: str = "runc", name_prefix: str = "rf-sandbox", outputs: tuple[str, ...] = ("result.json", "*.safetensors", "*.npy"))`: 만들 때 모양을 검사하고 틀리면 `SandboxRefused`다. `image`는 샌드박스 이미지의 고정한 이름(다이제스트 권장)이고 `-`로 시작하거나 공백이 들면 거부한다. `command`는 컨테이너 안에서 부를 명령 전체이고, 첫 칸은 `--entrypoint`로, 나머지는 이미지 이름 뒤에 넘긴다(이미지의 진입점을 쓰지 않는다). `runtime`은 `runc`나 `runsc`뿐이다. `name_prefix`는 실행 이름의 앞말(소문자, 숫자, `-`)이다. `code_source`는 에이전트 코드가 있는 곳(폴더나 파일 하나)이고, 격리 도구가 실행마다 `<실행>/code`로 새로 복사한다(일반 파일과 폴더만, 링크와 FIFO는 따르지도 복사하지도 않음). `inputs`는 이름(영문자, 숫자, `._-`, 점으로 시작하지 않음)에서 호스트 파일로, 격리 도구가 `<실행>/in`에 복사한다(일반 파일이 아니면 `SandboxRefused`). `outputs`는 4.6에서 읽을 이름의 무늬다. `work_root`는 3.4의 폴더이고 `run_once`가 `check_work_root`로 검사한 뒤 `claim_work_root`로 받는다(이 도구가 만든 폴더만).
- `default_work_root(environ)`, `protected_paths(environ)`, `check_work_root(work_root, environ) -> Path`, `require_host(environ, markers=(Path("/.dockerenv"), Path("/run/.containerenv")))`: 3.4의 기본 자리, 3.2의 보호할 자리, 작업 폴더 검사(진짜 경로를 돌려줌), 1절의 컨테이너 안 거부. 보호할 자리는 저장소와 그 `private/`, `ROBOFRAMEWORK_DATA_DIR`, `ROBOFRAMEWORK_TRADING_DIR`, `ROBOFRAMEWORK_SUPABASE_SESSION`, `ROBOFRAMEWORK_SECRETS_KEY_FILE`, `ROBOFRAMEWORK_SECRETS_FILE`과 키의 기본 자리(`~/.config/secrets.key`, `~/.local/share/secrets.json`)다. 환경은 인자로 받아 테스트가 임시 홈 폴더를 쓴다.
- `SandboxResult(status, exit_code, elapsed_seconds, outputs: Mapping[str, bytes], skipped: tuple[str, ...], stdout_tail: str, stderr_tail: str)`: `outputs`는 4.6의 방법으로 읽은 파일, `skipped`는 읽지 않은 항목의 이름이다. `status`는 `done`뿐이다(실패는 예외). `stdout_tail`과 `stderr_tail`은 마지막 4KB에서 줄바꿈과 탭을 뺀 제어 문자와 형식 문자(방향 바꾸기 등)를 지운 것이고(`clean_text`), 그래도 믿지 않는 글이므로 부르는 쪽이 다룬다.

### 4.2 한 번 돌리기

`run_once(spec, request: Mapping[str, JsonValue], *, environ=None, host=None, clock=time.monotonic, poll_seconds=1.0) -> SandboxResult`: 학습처럼 한 번 돌고 끝나는 일. `request`를 JSON 한 줄(`allow_nan=False`)로 표준 입력에 쓰고, 끝나기를 기다리며 한도를 지킨다. 결과 파일은 도우미가 꺼낸 뒤(4.6) 볼륨과 함께 사라진다(3.4). 부르는 쪽에는 꺼낸 내용을 돌려준다. `environ`(기본 `os.environ`)은 1절과 3.2의 검사에만 쓰고 컨테이너에 넘기지 않는다. `host`(기본 `CommandHost()`)는 docker와 systemd를 부르는 것이고, 테스트는 같은 메서드(`run`, `spawn`, `memory_available`)를 가진 가짜를 넘긴다.

차례는 다음과 같다.

1. 요청이 JSON이 아니면(NaN 포함) `SandboxRefused`. `require_host`, `check_work_root`, `claim_work_root`. 호스트의 메모리가 모자라면 `SandboxUnavailable`(3.4).
2. 실행 이름 `<name_prefix>-<uuid4의 32자리>`로 실행 폴더를 만들고 주인 파일을 쓴다(3.4).
3. `volume_create_args`로 출력 볼륨을 만든다.
4. `holder_create_args`로 도우미를, `docker_create_args`로 샌드박스를 `docker create`(라벨은 `sandbox_labels(마감, owner_mark())`). 실패하면(이미지가 없음 등) `SandboxUnavailable`. 받은 두 ID를 주인 파일에 적는다.
5. 두 ID로 바깥 타이머를 건다(3.5).
6. 도우미를 `docker start --attach --interactive <도우미 ID>`로 띄우고 준비 바이트를 60초 안에 받지 못하면 `SandboxUnavailable`.
7. 샌드박스를 `docker start --attach --interactive <ID>`로 띄워 요청 줄을 쓰고 표준 입력을 닫는다. 표준 출력과 표준 오류는 따로 읽으며 세고 끝의 4KB만 남긴다. `poll_seconds`마다 벽시계와 두 줄기의 크기를 보고, 넘으면 ID로 `docker kill`한다. 출력의 크기는 볼륨이 막으므로 재지 않는다.
8. 끝나면: 시간 → `SandboxTimeout`, 표준 출력 → `SandboxOutputTooLarge`. 아니면 `docker inspect`의 `State`에서 `OOMKilled` → `SandboxMemoryExceeded`. 그다음 도우미의 표준 입력을 닫고 tar를 읽는다(`unpack_outputs`, 120초가 넘으면 도우미를 죽임). 볼륨이 찼으면 `SandboxOutputTooLarge`, 0이 아닌 `ExitCode` → `SandboxCrashed`, 0이면 결과.
9. 성공이든 실패든: 두 컨테이너를 ID로 `docker rm --force`, `systemctl --user stop sandbox-kill-<이름>.timer`, `docker volume rm --force`, 실행 폴더 지우기. 정리의 실패는 경고 로그만 남기고 원래의 결과나 예외를 바꾸지 않는다(남은 것은 6단계의 정리가 지운다).

어떤 실패도 `SandboxError`의 하위 예외로 나간다. 호스트 쪽의 `OSError`는 `SandboxUnavailable`, 원본을 복사하지 못하면 `SandboxRefused`, 도우미의 tar가 틀리면 `SandboxProtocolError`다.

docker 인자는 순수 함수가 만든다: `volume_create_args(volume, limits, labels)`, `docker_create_args(spec, folder, labels, volume)`(3.2의 표 그대로, `--interactive --init --network none --read-only --cap-drop ALL --security-opt no-new-privileges --user 65534:65534`, 한도, `--tmpfs /tmp:rw,nosuid,nodev,size=<tmp_mb>m,mode=1777`, `--log-driver none`, `--runtime`, `--workdir /code`, `--env HOME=/tmp`, 라벨, `in`·`code`의 읽기 전용 붙임과 `--mount type=volume,source=<볼륨>,target=/out`, GPU를 요청했을 때만 `--gpus device=0 --env NVIDIA_DRIVER_CAPABILITIES=compute`, `--entrypoint <command[0]> <image> <command[1:]…>`), `holder_create_args(spec, name, volume, labels)`(3.4). 볼륨 이름은 소문자, 숫자, `_.-`만 받는다. 실행 폴더는 `RunFolder`(`create`, `write_owner`, `input_dir`, `code_dir`, `owner_file`)가 다룬다.

### 4.3 하루치씩 묻는 세션

`open_session(spec) -> SandboxSession`(context manager). 컨테이너를 한 번 띄우고 표준 입출력으로 JSON 줄을 주고받는다.

- `session.ask(message: Mapping[str, JsonValue]) -> dict[str, JsonValue]`: 한 줄을 보내고 **답 한 줄을 받은 뒤에야** 돌아온다. 앞의 `ask`가 끝나기 전에 다음 `ask`를 부를 수 없다(잠금, 부르면 `RuntimeError`). 답이 `answer_seconds` 안에 오지 않으면 죽이고 `SandboxTimeout`.
- `session.close()`: 표준 입력을 닫고 `answer_seconds` 기다린 뒤 이름으로 `docker kill`, `docker rm`. `with`를 나갈 때 늘 부른다. 예외가 나도 컨테이너를 남기지 않는다.
- 안의 세션 도우미(이미지에 든 한 파일)가 줄을 읽어 에이전트 코드의 정한 함수(예: `predict(as_of, features) -> dict`)를 부르고 답을 한 줄로 쓴다. 에이전트 코드가 표준 출력에 다른 것을 쓰면 줄의 형식이 깨져 `SandboxProtocolError`가 된다. 그래서 도우미는 시작할 때 `sys.stdout`을 표준 오류로 돌리고, 답은 처음에 열어 둔 파일 기술자로만 쓴다.

### 4.4 남은 것 치우기

`reap_sandboxes(*, now: datetime | None = None) -> tuple[str, ...]`: 3.5의 정리. 지운 컨테이너 이름을 돌려준다. `run_once`와 `open_session`이 시작할 때 부르고, 명령줄 `python -m roboframework.isolation reap`을 3.5의 타이머가 부른다.

### 4.5 실패의 종류

모두 `SandboxError`를 잇는다. `run_once`의 어떤 실패도 이 예외로 나가고, 그때 컨테이너는 늘 지워져 있다.

| 예외 | 언제 |
| --- | --- |
| `SandboxUnavailable` | docker가 없거나 daemon에 닿지 않음, 이미지가 없음, `runsc`를 골랐는데 런타임이 없음, 컨테이너 안에서 부름(1절), systemd 사용자 단위를 쓸 수 없음(3.5) |
| `SandboxRefused` | 3.2의 경로 검사, 남의 작업 폴더, 실행 요청의 모양, JSON이 아닌 요청, 복사하지 못한 원본. docker를 부르기 전에 낸다. `ValueError`이기도 하다 |
| `SandboxTimeout` | 벽시계 한도나 답 한도를 넘음 |
| `SandboxMemoryExceeded` | `State.OOMKilled`가 참 |
| `SandboxOutputTooLarge` | 표준 출력의 한도를 넘음, 출력 볼륨이 참(크기나 파일 수), 꺼낼 파일 하나나 합계나 항목 수의 한도를 넘음 |
| `SandboxProtocolError` | 답이 JSON 한 줄이 아님, 정한 모양이 아님, NaN·무한대, 크기 초과, 도우미의 tar가 틀림 |
| `SandboxCrashed` | 그 밖의 0이 아닌 종료. 종료 코드와 표준 오류의 끝을 담는다 |

### 4.6 자료를 넘기고 받는 형식

pickle은 어느 쪽으로도 쓰지 않는다. 받는 쪽이 실행할 수 있는 모양을 쓰지 않기 위해서다.

| 무엇 | 형식 |
| --- | --- |
| 요청과 답(세션의 줄) | UTF-8 JSON 한 줄. `{"v": 1, "id": <정수>, "type": "predict", "as_of": "2027-01-05", "features": {"<종목>": {"<이름>": <수>…}}}` → `{"v": 1, "id": <같은 수>, "predictions": {"<종목>": <수>}}`. 수는 유한한 실수만(NaN은 `null`이 아니라 거부) |
| 큰 표(학습 자료) | 입력 폴더의 Parquet(`pyarrow`, 이미 의존성) 또는 `numpy.save`(`allow_pickle=False`로만 읽음) |
| 학습한 가중치 | 출력 폴더의 `safetensors`(이미 의존성) 또는 `.npy`. 호스트는 `torch.load`를 쓰지 않는다 |
| 설명과 수치 | 출력 폴더의 `result.json`(정한 스키마, 크기 한도) |

**출력을 꺼내는 법.** 도우미([holder](../../../src/roboframework/isolation/holder.py)의 `pack_outputs`)가 볼륨(`/out`) **바로 아래의 일반 파일만** 꺼낸다.

1. `/out`을 `O_RDONLY | O_DIRECTORY | O_NOFOLLOW`로 연다. 항목 수가 `max_files`를 넘으면 아무것도 꺼내지 않고 넘었다고 적는다.
2. 이름이 정한 목록(`outputs`, 처음 `result.json`, `*.safetensors`, `*.npy`)에 없으면 꺼내지 않는다.
3. 항목마다 `lstat`(`dir_fd`로, 링크를 따르지 않음)하고 `S_ISREG`가 아니면(하위 폴더, 심볼릭 링크, FIFO, 장치) 건너뛴 목록에 적는다. 하위 폴더 안으로 들어가지 않으므로 깊고 긴 경로도 문제가 되지 않는다.
4. `O_RDONLY | O_NOFOLLOW | O_NONBLOCK`으로 연다(FIFO에서 막히지 않게). 연 뒤 `fstat`으로 다시 `S_ISREG`이고 inode가 같은지 본다. 항목마다의 `OSError`(사라짐, 권한)는 그 항목만 건너뛴다.
5. 파일 하나가 `file_mb`를, 합이 `output_mb`를 넘으면 멈추고 넘었다고 적는다.
6. 꺼낸 파일을 tar(PAX)로 쓰고, 맨 끝에 `meta/volume.json`(항목 수, 건너뛴 이름, 넘음, 볼륨의 남은 바이트와 inode)을 쓴다.

호스트는 `unpack_outputs`로 tar를 **풀어 쓰지 않고** 읽는다. 도우미도 믿지 않으므로 다시 본다: 일반 파일이 아니거나, 이름에 `/`가 있거나, 목록 밖이거나, 겹치거나, 메타가 없거나, 메타 뒤에 항목이 오면 `SandboxProtocolError`. 항목 수, 파일 하나, 합계의 한도를 넘으면 `SandboxOutputTooLarge`. 결과는 `OutputArchive(outputs, skipped, full)`이다. 읽은 것은 4.6의 형식으로만 푼다. 실행하거나 import하지 않고, 경로를 다른 프로그램에 넘기지 않는다.

### 4.7 코드와 시험의 자리

| 코드 | 담은 것 |
| --- | --- |
| [errors](../../../src/roboframework/isolation/errors.py) | 4.5의 예외 |
| [limits](../../../src/roboframework/isolation/limits.py) | `SandboxLimits`, `SandboxSpec`, `default_work_root`, `protected_paths`, `check_work_root`, `require_host` |
| [folders](../../../src/roboframework/isolation/folders.py) | `RunFolder`, `claim_work_root`, `OutputArchive`, `unpack_outputs` |
| [holder](../../../src/roboframework/isolation/holder.py) | 도우미: `pack_outputs`, `main`(샌드박스 이미지 안에서 표준 라이브러리만으로 돎) |
| [docker](../../../src/roboframework/isolation/docker.py) | `CommandResult`, `SandboxProcess`, `CommandHost`, `SandboxResult`, `sandbox_labels`, `owner_mark`, `clean_text`, `volume_create_args`, `docker_create_args`, `holder_create_args`, `run_once` |
| [패키지](../../../src/roboframework/isolation/__init__.py) | 위의 공개 이름을 다시 내보냄 |

| 시험 | 보는 것 |
| --- | --- |
| [test_limits](../../../tests/unit/roboframework/isolation/test_limits.py) | 7절 1단계: 0·음수·NaN·서로 맞지 않는 한도(`/tmp`와 출력이 메모리 한도를 넘음 포함), 처음 값, 옵션처럼 보이는 이미지·명령·런타임·앞말·입력 이름, 기본 작업 폴더, 홈·`/`·상대 경로, 저장소·`private/`·데이터·계좌·키와 겹침(링크로 가리킨 것 포함), 붙일 수 없는 글자, 컨테이너 안 거부 |
| [test_folders](../../../tests/unit/roboframework/isolation/test_folders.py) | 7절 2단계와 4.6: 실행 폴더의 권한, 코드 사본이 링크와 FIFO를 빼고 실행마다 새것, 링크 입력 거부, 작업 폴더는 도구가 만든 것만(남의 폴더의 권한을 바꾸지 않음), 도우미의 꺼내기(FIFO에서 막히지 않음, 링크·하위 폴더·목록 밖 이름 건너뜀, 긴 이름, 수·하나·합계 한도), 호스트가 tar를 믿지 않음(링크, 하위 경로, 목록 밖, 겹침, 메타 없음, 깨진 tar), 찬 볼륨 |
| [test_docker_args](../../../tests/unit/roboframework/isolation/test_docker_args.py) | 7절 3단계: 늘 담는 잠금, GPU는 요청할 때만 `compute`, 볼륨 인자(tmpfs, 크기, inode, 라벨, 이름 검사), 도우미 인자(볼륨만 읽기 전용, `python -I`), 제어 문자 지우기, 실행 폴더 밖 붙임 거부, 무작위 입력 500개의 속성 시험(특권, Docker 소켓, 호스트 네트워크·PID, `-v`, 저장소와 `private/`의 붙임이 나오지 않음) |
| [test_run_once](../../../tests/unit/roboframework/isolation/test_run_once.py) | 7절 4단계를 가짜([FakeHost](../../../tests/unit/roboframework/isolation/test_run_once.py#FakeHost), [FakeProcess](../../../tests/unit/roboframework/isolation/test_run_once.py#FakeProcess))로: 차례(도우미가 먼저), 이름·라벨·ID로 죽이기, 도우미가 준비되지 않음, 시간·표준 출력 한도, 찬 볼륨, OOM과 종료 코드(제어 문자를 지운 끝), 깨진 tar, docker나 이미지 없음, 타이머 실패, docker 앞의 거부(남의 작업 폴더, 메모리, JSON 아닌 요청), 모든 실패가 `SandboxError`, 정리 실패 |
| [test_isolation](../../../tests/integration/test_isolation.py) | 진짜 docker(`ROBOFRAMEWORK_DOCKER_TESTS=1`, docker·`systemd-run`·이미지가 없으면 건너뜀). 이미 있는 이미지(`roboframework-collection:local`, `ROBOFRAMEWORK_SANDBOX_TEST_IMAGE`로 바꿈)를 진입점만 바꿔 쓴다. 네트워크·루트·코드 쓰기·소켓·사용자·보이는 프로세스·입력, OOM, fork, tmpfs, 시간 한도, FIFO·링크·0000 폴더, 종료 코드, `fsize`. 평가자의 적대 코드: `fallocate(KEEP_SIZE)`가 볼륨을 넘게 잡지 못함, 빈 폴더·많은 파일·큰 파일로 채우면 `SandboxOutputTooLarge`, 깊고 긴 경로, 숨긴 폴더와 호스트의 40MB 쓰기에도 죽이지 않음, 표준 오류의 제어 문자. 고정물 [sandbox](../../../tests/integration/test_isolation.py#sandbox)가 `iso-test` 컨테이너, 볼륨, 타이머가 남지 않았는지 보고 남은 자기 것만 지운다 |

## 5. 미래 자료 막기와 잠긴 구간

[투자 모델 설계 11.5절](Models.md#115-미래-자료를-막는-방법)의 순서를 격리 안에서 지키는 방법이다. 코드는 `predict_days`(`src/roboframework/backtest/predictions.py`), `PastMarketData`(`src/roboframework/backtest/market_data.py`), `holdout`(`src/roboframework/backtest/holdout.py`)이다.

- **단계마다 새 컨테이너**: 구간 하나의 학습은 `run_once` 한 번, 예측은 새 `open_session` 하나다. 학습이 남긴 것 가운데 호스트가 검사한 모델 파일(4.6의 형식)만 예측 컨테이너에 읽기 전용으로 넘긴다. 다른 출력 파일, `/tmp`, 메모리는 넘어가지 않는다.
- **구간의 차례**: 이른 구간부터 학습과 예측을 모두 마친 뒤 다음 구간을 학습한다. 뒤 구간의 학습이 낸 파일을 앞 구간의 예측에 넘기지 않는다. 백테스트와 채점은 모든 구간의 예측이 끝난 뒤 호스트가 한다.
- **학습 구간의 순위 상관**은 맨 끝에 모델을 새 세션에서 다시 읽어 잰다.
- **하루치씩**: 예측은 4.3의 세션으로 한다. 호스트가 그날까지만 보이는 `PastMarketData`로 그날의 특성을 만들어 한 줄로 보내고, 답을 받아야 다음 날을 보낸다(`ask`는 답을 받기 전에 돌아오지 않고 겹쳐 부를 수 없다). 에이전트 코드는 앞 날들을 기억할 수 있지만(과거라 괜찮다) 아직 보내지 않은 날은 볼 길이 없다.
- **입력 폴더에는 허락된 구간만**: 학습의 입력 폴더는 호스트가 실행마다 학습 구간의 끝날까지만 잘라 새로 쓴다. 데이터 폴더(`ROBOFRAMEWORK_DATA_DIR`)를 통째로 붙이지 않는다(3.2가 거부한다). 그래서 잠긴 구간(홀드아웃)의 파일은 샌드박스 안에 없다.
- **잠긴 구간의 평가**: 평가도 세션으로 하루치씩 하고, 정답(앞으로의 수익률)은 보내지 않는다. 채점은 호스트가 한다. 지금 홀드아웃 평가는 믿는 코드끼리 `multiprocessing`의 pickle로 결과를 넘기는데(`holdout.py`), 에이전트 코드가 낸 값에는 이 길을 쓰지 않고 4.6의 형식만 쓴다.
- 세션 하나는 한 구간에만 쓴다. 열린 구간을 마친 세션을 잠긴 구간에 다시 쓰지 않는다(메모리에 남긴 값이 섞이지 않게, Experiments.md 1절의 "실험마다 새 프로세스"와 같은 까닭).

## 6. 사용자가 정할 것

잠정으로 셋 모두 추천(가)대로 정했다(검토 대기 R74). 뒤에 바꿔도 런타임, 한도, 이미지 이름만 달라진다.

- **선택 A: 더 강한 격리(gVisor)를 설치할까.**
  - (가) 지금은 하지 않는다. **추천.** 지금 구성으로도 네트워크·파일·키·프로세스는 막히고, 틀을 먼저 끝내기로 했다(S64).
  - (나) 지금 설치한다. 관리자 권한으로 `runsc`를 깔고 Docker를 다시 읽어야 한다. 커널을 노리는 공격에 강해지지만, 이 GPU와 드라이버가 gVisor에서 되는지는 깔아 봐야 안다. 안 되면 GPU 일만 지금 구성으로 돌린다.
- **선택 B: 에이전트 코드에 GPU를 줄까.**
  - (가) 학습에서만, 요청할 때만, 한 번에 하나만 준다. **추천.** GPU가 없으면 모델 학습이 너무 느리다. 다만 GPU 드라이버는 컨테이너가 호스트와 함께 쓰므로 막기가 조금 약해지고, GPU 메모리는 막을 수 없어 같은 때 도는 다른 GPU 일(연구 실험, 숙제)과 겹치면 느려지거나 메모리가 모자라 실패할 수 있다. 그래서 GPU 샌드박스는 한 번에 하나만 띄운다(매매 목표는 GPU를 쓰지 않으므로 매매에는 영향이 없다).
  - (나) 주지 않는다. 가장 안전하지만 학습이 CPU로만 돈다.
- **선택 C: 샌드박스 이미지를 따로 만들까.**
  - (가) 따로 만든다(`roboframework-sandbox`, 키·엔진 코드·ENV 없이 계산 꾸러미만). **추천.**
  - (나) 지금의 GPU 이미지를 쓴다. 바로 쓸 수 있지만 우리 패키지와 서비스 코드가 들어 있어 에이전트 코드가 그것을 읽고 부를 수 있다(키는 없다).

## 7. 구현 단계와 시험

각 단계는 앞 단계 없이 시험할 수 있게 나눈다. 1~4단계의 단위 테스트는 docker를 부르지 않는다(가짜 `CommandHost`). 진짜 docker를 쓰는 시험은 `tests/integration/`에 두고, 컨테이너 이름에 `iso-test`를 붙이며 끝나면 자기 것만 지운다.

1. **한도와 경로 검사, 호스트에서만**(`SandboxLimits`, `SandboxSpec`, `SandboxRefused`, `SandboxUnavailable`). 시험: 0과 음수 한도, 저장소·`private/`·데이터 폴더와 겹치거나 홈 자신인 `work_root`를 거부, `docker.sock`이나 심볼릭 링크로 실행 폴더 바깥을 가리키는 붙임을 거부, 기본 `work_root`와 그 안의 실행 폴더는 받음. 임시 폴더에 `/.dockerenv`에 해당하는 표시를 흉내 내면(검사할 경로를 인자로 받게 함) docker를 부르지 않고 `SandboxUnavailable`.
2. **작업 폴더와 출력 볼륨**(3.4). 시험(임시 폴더): 실행 폴더가 0700, `in`·`code`가 0755와 0644, 코드 사본이 실행마다 새것(앞 실행이 남긴 파일이 없음, 원본의 링크는 따르지 않음), 작업 폴더는 도구가 만든 것만. 통합 시험: 65534가 볼륨에 FIFO, `/etc/passwd`로의 링크, 0000 하위 폴더를 만들어도 정한 일반 파일만 꺼내고 볼륨과 함께 모두 사라짐, `fallocate`·빈 폴더·많은 파일이 볼륨의 한도에서 멈춤.
3. **docker 인자 만들기**(순수 함수). 시험: 만든 인자 목록이 `--network none`, `--read-only`, `--cap-drop ALL`, `no-new-privileges`, `--init`, `--log-driver none`, 한도, 사용자 65534를 늘 담고, 붙임(`--mount`)은 `in`·`code`·`out` 셋뿐이며(위 폴더를 붙이지 않음) `--privileged`, `--pid host`, `--network host`, `docker.sock`이 어떤 입력에서도 나오지 않음(속성 시험). GPU는 `gpu=True`일 때만이고 그때 `NVIDIA_DRIVER_CAPABILITIES=compute`. 라벨 셋이 늘 붙음.
4. **한 번 돌리기와 출력 읽기**(`run_once`, 4.6). 가짜 `CommandHost`로 시험: 시간 한도에서 ID로 `docker kill`을 부름, OOM 가르기, 출력 크기에서 죽임, 실패해도 `docker rm`, docker 없음은 `SandboxUnavailable`. 통합 시험(진짜 docker): 조사 2.1의 확인(네트워크, 루트 쓰기, 소켓, 프로세스, 메모리, fork, tmpfs, fsize, 시간 한도 뒤 컨테이너가 남지 않음)을 그대로 테스트로 옮긴다. 출력 읽기는 임시 폴더에 일반 파일, FIFO, 링크, 하위 폴더, 너무 많은 파일, 너무 큰 파일을 만들어 일반 파일만 읽고 FIFO에서 막히지 않음을 본다.
5. **세션과 줄 형식**(`open_session`, `ask`). 시험: 답 전에 다음 날을 보내지 않음(가짜 도우미가 받은 차례를 적음), 겹친 `ask` 거부, 답 한도, 깨진 줄·NaN·큰 줄 거부, 에이전트 코드의 `print`가 답 줄을 깨지 않음, `with`에서 예외가 나도 컨테이너가 지워짐.
6. **남은 것 치우기**(3.5, `reap_sandboxes`). 가짜 runner로 시험: 우리 라벨이 없는 컨테이너는 보지도 지우지도 않음, 마감이 지난 것과 주인이 없는 것(다른 부팅 ID, 없는 pid, 같은 pid에 다른 시작 시각)만 지움, 주인이 살아 있고 마감 전이면 둠, 작업 폴더만 남은 것. 통합 시험: 부른 프로세스(docker CLI)를 SIGKILL해도 일회 타이머가 마감에 컨테이너를 죽임(조사 2.6의 확인을 옮김), 정상으로 끝나면 타이머를 거둠.
7. **샌드박스 이미지와 도우미**(선택 C). 시험: 이미지에 `ENV`의 키 이름이 없음, Compose 라벨이 없음, 우리 패키지가 없음, 도우미 한 파일과 정한 꾸러미만 있음, 사용자 65534로 돎.
8. **GPU**(선택 B). 통합 시험: `gpu=True`이면 `torch.cuda.is_available()`이 참, `False`면 장치가 없음, 두 GPU 샌드박스가 겹치지 않음(잠금).
9. **실험 실행기에 잇기**(M5-T5에서). 시험: 같은 실험을 격리 안과 밖에서 돌려 예측이 같음, 입력 폴더에 학습 구간 뒤의 날이 없음.

### 7.1 구현 때 볼 것

설계에서 정했지만 구현과 시험에서 다시 확인할 것이다.

- **이름과 죽이는 대상**: 실행 이름은 정한 앞말에 무작위 값(uuid)을 붙여 타이머 단위의 이름까지 겹치지 않게 한다. `docker create`로 ID를 얻고, 그 ID로 타이머를 건 뒤 `docker start`한다. 타이머와 정리는 ID로 죽인다. 옛 타이머가 같은 이름의 새 컨테이너를 죽이지 않게 하기 위해서다. 다른 절의 "이름으로 `docker kill`"은 모두 이 ID를 뜻한다.
- **남은 실행 폴더**: 실행 폴더에 마감과 주인을 적은 파일을 두어, 컨테이너가 이미 없는 폴더도 가려 지운다. 이 파일은 컨테이너에 붙이지 않는다.
- **도우미와 볼륨**에도 같은 라벨을 준다. 마감 라벨을 읽지 못하는 우리 컨테이너와 볼륨은 마감이 지난 것으로 본다.
- **정리 타이머의 설치**: 정리를 부르는 systemd 사용자 단위를 만드는 일과 쓰는 파이썬의 경로(가상 환경)를 6단계에 넣는다.
- **GPU 능력은 `compute`만**: `NVIDIA_DRIVER_CAPABILITIES=compute`로 torch가 GPU를 쓰는 것은 확인했다(조사 2.2). 이미지에 `nvidia-smi` 파일이 있어도 `utility`를 주지 않으면 무엇이 되고 안 되는지 구현 때 다시 본다. GPU 샌드박스를 `device=0`으로 다시 시험한다(`all`이 아니라).
- **앞 컨테이너의 VRAM**: 2GB를 잡은 컨테이너가 끝난 뒤 GPU 사용량이 557MiB로 돌아왔다(조사 2.2). 죽인 컨테이너(`docker kill`, OOM)에서도 돌아오는지 구현 때 본다. 남으면 다음 GPU 샌드박스를 띄우기 전에 사용량을 확인한다.
- **출력의 크기는 커널이 막는다**: 처음에는 출력 폴더의 합계를 1초마다 재었으나, `fallocate(FALLOC_FL_KEEP_SIZE)`로 크기 0인 채 블록을 잡거나, 빈 폴더를 만들거나, 읽지 못하는 폴더를 숨기면 속거나 잘못 죽였다(리드의 적대 시험). 그래서 크기와 inode 수를 정한 tmpfs 볼륨으로 바꿨다(3.4). 볼륨은 메모리를 쓰므로 한도(`tmp_mb + output_mb < memory_mb`)와 호스트의 `MemAvailable`을 함께 본다.
- **학습 입력의 정답과 검증 시작 사이의 간격**: 학습 입력 폴더에 넣는 정답(앞으로의 수익률)은 그날부터 `horizon_days` 뒤까지의 시세로 계산되므로, 정답이 쓰는 마지막 날이 검증 구간의 첫날을 넘지 않게 학습 구간의 끝을 당긴다. 지금 실험 실행기가 지키는 간격(`require_fitting_gap`(`src/roboframework/backtest/validation.py`))과 같은 규칙을 입력 폴더를 만들 때 다시 검사한다.
- **코드 사본은 실행마다 새것**: 학습과 예측, 구간마다 `code`를 새로 복사한다. 앞 실행의 컨테이너가 코드 폴더에 남긴 것이 다음 실행에 보이지 않게 하기 위해서다(`code`는 읽기 전용으로 붙이지만 사본 자체도 새로 만든다).
