#!/usr/bin/env bash
# 새 컴퓨터(Ubuntu나 Mac)가 준비되었는지 확인하고, 빠진 것을 설치할 명령을 보여 준다.
# 확인(check)이 바꾸는 것은 .env의 데이터 폴더 채우기뿐이고, 터미널에서 사람이 동의할 때만 한다.
# 설치(install)는 그 명령을 보여 주고 터미널에서 사람이 동의하면 차례로 한다.
# 설계: knowledge/semantic/design/Deploy.md 9절. Mac의 bash 3.2에서도 돌아야 한다.

usage() {
  cat <<'TEXT'
사용법: bash setup.sh [check | install] [선택]
  check              확인한다(기본). 아무것도 설치하지 않는다. 터미널에서는
                     .env의 데이터 폴더를 채울지만 묻고, 동의할 때만 바꾼다
  install            확인한 뒤 설치할 명령을 보여 주고, 동의하면 차례로 한다.
                     터미널에서만 된다. 다시 켜거나 다시 로그인한 뒤 또 하면 이어서 한다
  --env-file <경로>  확인할 환경 변수 파일. 기본은 저장소의 .env
  --json             화면이 읽는 JSON을 쓴다
  --with-docker      Mac에서 Docker Desktop도 필요한 것으로 본다
  --offline          시세 서버와 테마 파일 서버를 확인하지 않는다
TEXT
}

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
[ -f "$REPO/pyproject.toml" ] && [ -f "$REPO/uv.lock" ] || REPO=
# 테스트가 시스템 파일을 가짜로 바꿀 때만 쓴다.
ROOT=${ROBOFRAMEWORK_SETUP_ROOT:-}
# 방금 설치한 uv, Rust, Homebrew는 이 셸의 PATH에 아직 없을 수 있다.
PATH=$PATH:$HOME/.local/bin:$HOME/.cargo/bin:$ROOT/opt/homebrew/bin
export PATH
# 명령의 출력을 읽으므로 번역된 글이 나오지 않게 한다.
export LC_MESSAGES=C

MIN_DRIVER=580
FULL_DRIVER=595
MIN_DOCKER=25
# Rust 확장 모듈이 요구하는 가장 낮은 rustc. 설계: knowledge/semantic/design/Native.md
MIN_RUST=1.85
TEST_IMAGE=ubuntu:24.04
DRIVER_PACKAGES=('nvidia-driver-*' 'nvidia-headless-*' 'nvidia-utils-*' 'nvidia-dkms-*'
  'nvidia-kernel-*' 'linux-modules-nvidia-*')
# Docker의 공식 패키지와 함께 깔 수 없는 것. https://docs.docker.com/engine/install/ubuntu/
DOCKER_CONFLICTS=(docker.io docker-compose docker-compose-v2 docker-doc docker-buildx
  podman-docker containerd runc)

# 설치에서 한 일을 적는 곳. 다시 켠 뒤에 이어서 하려고 둔다.
STATE_FILE=${XDG_STATE_HOME:-$HOME/.local/state}/roboframework/setup-install.log

ENV_FILE=${REPO:+$REPO/.env} JSON=0 WITH_DOCKER=0 OFFLINE=0 MODE=check
while [ $# -gt 0 ]; do
  case $1 in
    check) MODE=check ;;
    install) MODE=install ;;
    --env-file)
      [ $# -ge 2 ] || { usage >&2; exit 2; }
      ENV_FILE=$2
      shift
      ;;
    --json) JSON=1 ;;
    --with-docker) WITH_DOCKER=1 ;;
    --offline) OFFLINE=1 ;;
    -h | --help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
  shift
done

has() { command -v "$1" >/dev/null 2>&1; }

# 대답 없는 명령 하나가 확인 전체를 붙잡지 않게 한다. Mac에는 timeout이 없다.
limited() {
  if has timeout; then timeout "$@"; else shift; "$@"; fi
}

# ---- 확인 결과 ----

# 결과는 배열 네 개의 같은 자리에 둔다. bash 3.2에는 연관 배열이 없다.
C_ID=() C_STATUS=() C_DETAIL=() C_ACTION=()

# put <이름> <상태> <설명> [할 일]. 이미 있는 이름이면 그 자리의 결과를 바꾼다.
put() {
  local index
  for ((index = 0; index < ${#C_ID[@]}; index++)); do
    if [ "${C_ID[index]}" = "$1" ]; then
      C_STATUS[index]=$2 C_DETAIL[index]=$3 C_ACTION[index]=${4:-}
      return
    fi
  done
  C_ID+=("$1") C_STATUS+=("$2") C_DETAIL+=("$3") C_ACTION+=("${4:-}")
}

status_of() {
  local index
  for ((index = 0; index < ${#C_ID[@]}; index++)); do
    if [ "${C_ID[index]}" = "$1" ]; then
      echo "${C_STATUS[index]}"
      return
    fi
  done
}

is_ok() { [ "$(status_of "$1")" = ok ]; }

title_of() {
  case $1 in
    os) echo "운영체제" ;;
    curl) echo "curl" ;;
    gpu) echo "GPU" ;;
    driver) echo "NVIDIA 드라이버" ;;
    docker) echo "Docker와 Compose" ;;
    docker_access) echo "Docker 쓰기" ;;
    docker_boot) echo "컴퓨터를 켤 때 Docker 켜기" ;;
    toolkit) echo "NVIDIA Container Toolkit" ;;
    gpu_container) echo "컨테이너 안의 GPU" ;;
    linker) echo "C 링커" ;;
    rust) echo "Rust" ;;
    uv) echo "uv" ;;
    libomp) echo "libomp" ;;
    engine) echo "엔진의 라이브러리" ;;
    disk) echo "디스크" ;;
    env_file) echo "환경 변수 파일" ;;
    data_dir) echo "데이터 폴더" ;;
    secrets) echo "키 저장소" ;;
    server_kis) echo "한국투자증권 서버" ;;
    server_portal) echo "공공데이터포털 서버" ;;
    server_master) echo "테마 파일 서버" ;;
    engine_api) echo "엔진 API" ;;
    electron_sandbox) echo "Electron 격리" ;;
  esac
}

# ---- 확인 ----

check_all() {
  check_os
  check_curl
  check_gpu
  check_docker
  check_toolkit
  check_tools
  check_disk
  check_env
  check_engine_api
  check_electron
  check_servers
}

check_os() {
  local machine version id
  machine=$(uname -m)
  if [ "$(uname -s)" = Darwin ]; then
    PLATFORM=mac
    version=$(sw_vers -productVersion)
    if [ "$machine" = arm64 ] && [ "${version%%.*}" -ge 14 ]; then
      put os ok "macOS $version ($machine)"
    else
      put os action "macOS $version ($machine)" "Apple Silicon의 macOS 14 이상이 필요하다."
    fi
    return
  fi
  id=$(os_release ID)
  if [ "$id" != ubuntu ]; then
    put os action "${id:-$(uname -s)} ($machine)" "Ubuntu나 Mac에서 쓴다."
    return
  fi
  PLATFORM=ubuntu
  version=$(os_release VERSION_ID)
  case "$version $machine" in
    "22.04 x86_64" | "24.04 x86_64" | "26.04 x86_64") put os ok "Ubuntu $version ($machine)" ;;
    *)
      put os action "Ubuntu $version ($machine)" \
        "Docker와 NVIDIA가 함께 지원하는 Ubuntu 22.04, 24.04, 26.04(x86_64)를 쓴다."
      ;;
  esac
}

os_release() {
  [ -r "$ROOT/etc/os-release" ] && (. "$ROOT/etc/os-release" && eval "echo \"\${$1:-}\"")
}

check_curl() {
  if has curl; then put curl ok "있음"; else put curl missing "설치되지 않음"; fi
}

has_nvidia_hardware() {
  local device
  for device in "$ROOT"/sys/bus/pci/devices/*; do
    if [ "$(cat "$device/vendor" 2>/dev/null)" = 0x10de ]; then
      # 같은 카드의 소리 장치는 GPU가 아니다.
      case $(cat "$device/class" 2>/dev/null) in 0x03*) return 0 ;; esac
    fi
  done
  return 1
}

check_gpu() {
  local rows capability version names
  if [ "$PLATFORM" = mac ]; then
    put gpu ok "애플 GPU. 컨테이너 없이 돌릴 때 PyTorch가 쓴다."
    put driver skipped "Mac에는 필요 없음"
    return
  fi
  rows=$(limited 30 nvidia-smi --query-gpu=name,driver_version,compute_cap \
    --format=csv,noheader 2>/dev/null) || rows=
  if [ -z "$rows" ]; then
    if has_nvidia_hardware; then
      GPU_USABLE=1
      put gpu ok "NVIDIA GPU가 있음. 이름과 세대는 드라이버가 있어야 안다."
      check_missing_driver
    else
      put gpu warning "NVIDIA GPU가 없음" "수집과 개발은 된다. 학습은 CPU로만 된다."
      put driver skipped "NVIDIA GPU가 없음"
    fi
    return
  fi
  names=$(echo "$rows" | awk -F', *' '{ printf "%s%s", (NR > 1 ? ", " : ""), $1 }')
  version=$(echo "$rows" | awk -F', *' 'NR == 1 { print $2 }')
  # 여러 장이면 가장 좋은 것이 쓸 만한지 본다.
  capability=$(echo "$rows" | awk -F', *' '$3 + 0 > best { best = $3 + 0 } END { print best + 0 }')
  if awk "BEGIN { exit !($capability >= 7.5) }"; then
    GPU_USABLE=1
    put gpu ok "$names (compute capability $capability)"
  else
    put gpu warning "$names (compute capability $capability)" \
      "CUDA 13이 이 GPU를 지원하지 않는다(7.5 이상 필요). 수집과 CPU로 하는 개발은 된다."
  fi
  if [ "${version%%.*}" -ge "$FULL_DRIVER" ]; then
    put driver ok "$version"
  elif [ "${version%%.*}" -ge "$MIN_DRIVER" ]; then
    put driver ok "$version. CUDA 13.2의 일부 기능에는 $FULL_DRIVER 이상이 필요할 수 있다."
  elif [ "$GPU_USABLE" = 1 ]; then
    put driver action "$version. CUDA 13에는 $MIN_DRIVER 이상이 필요함" \
      "지금 화면이 나오는 드라이버이므로 급히 바꾸지 않는다. 'sudo ubuntu-drivers list'에서 $MIN_DRIVER 이상을 골라 'sudo ubuntu-drivers install nvidia:<번호>'로 올리고 다시 켠다."
  else
    put driver ok "$version"
  fi
}

# nvidia-smi가 되지 않을 때다.
check_missing_driver() {
  local number
  # 깔린 것을 놓치면 되는 드라이버 위에 또 깔게 하므로 흔적이 하나라도 있으면 깔린 것으로 본다.
  if [ -n "$(done_this_boot driver)" ]; then
    RESTART=reboot
    put driver waiting "이 스크립트로 설치했고 아직 다시 켜지 않음" \
      "컴퓨터를 다시 켠다. Secure Boot($(secure_boot))면 켤 때 나오는 파란 화면에서 Enroll MOK를 고른다. 켠 뒤 'bash deploy/setup.sh install'을 다시 하면 이어서 한다."
  elif [ -e "$ROOT/proc/driver/nvidia/version" ] || has nvidia-smi ||
    [ -n "$(installed_packages "${DRIVER_PACKAGES[@]}")" ]; then
    put driver action "깔려 있지만 nvidia-smi가 되지 않음" \
      "설치한 뒤 다시 켜지 않았으면 다시 켠다. 켰는데도 같으면 Secure Boot($(secure_boot)) 때문일 수 있다. 다시 켤 때 나오는 파란 화면에서 키를 등록했는지 본다. 그래도 같으면 'nvidia-smi'가 내는 글을 본다."
  elif ! has ubuntu-drivers; then
    put driver missing "설치되지 않음. 권하는 판을 알려면 ubuntu-drivers가 필요함"
  else
    RECOMMENDED=$(recommended_driver)
    number=$(echo "$RECOMMENDED" | sed -n 's/^nvidia-driver-\([0-9][0-9]*\).*/\1/p')
    if [ -n "$number" ] && [ "$number" -ge "$MIN_DRIVER" ]; then
      put driver missing "설치되지 않음. Ubuntu가 권하는 판: $RECOMMENDED"
    else
      put driver action "설치되지 않음. Ubuntu가 권하는 판: ${RECOMMENDED:-알 수 없음}" \
        "$MIN_DRIVER 이상이어야 한다. 'sudo apt-get update' 뒤 'sudo ubuntu-drivers list'에 $MIN_DRIVER 이상이 있는지 본다."
    fi
  fi
}

# 깔린 패키지의 이름. 판을 묶어 둔 것(hold)도 깔린 것이다.
installed_packages() {
  dpkg-query -W -f '${Status} ${Package}\n' "$@" 2>/dev/null |
    awk '$2 == "ok" && $3 == "installed" { printf "%s%s", (found++ ? ", " : ""), $4 }'
}

recommended_driver() {
  limited 60 ubuntu-drivers devices 2>/dev/null |
    awk '/^driver/ && /recommended/ { print $3; exit }'
}

secure_boot() {
  if [ ! -d "$ROOT/sys/firmware/efi" ]; then
    echo "꺼짐"
    return
  fi
  case $(mokutil --sb-state 2>/dev/null) in
    *enabled*) echo "켜짐" ;;
    *disabled*) echo "꺼짐" ;;
    *) echo "모름" ;;
  esac
}

check_docker() {
  local number compose
  if [ "$PLATFORM" = mac ]; then
    check_docker_on_mac
    return
  fi
  if ! has docker; then
    put docker missing "설치되지 않음"
    put docker_access missing "Docker를 설치한 뒤에 한다"
    put docker_boot missing "Docker를 설치한 뒤에 한다"
    return
  fi
  number=$(docker --version 2>/dev/null | sed -n 's/^Docker version \([0-9][0-9]*\).*/\1/p')
  compose=$(docker compose version --short 2>/dev/null)
  case $(readlink -f "$(command -v docker)" 2>/dev/null) in
    /snap/* | */snap)
      put docker action "snap으로 설치됨" \
        "NVIDIA Container Toolkit과 함께 쓸 수 없다. 돌던 컨테이너를 확인하고 'sudo snap remove docker'를 한 뒤 다시 확인한다."
      ;;
    *)
      if [ -n "$number" ] && [ "$number" -ge "$MIN_DOCKER" ] && [ -n "$compose" ]; then
        put docker ok "Docker $number, Compose $compose"
      else
        put docker action "Docker ${number:-모름}, Compose ${compose:-없음}" \
          "Docker $MIN_DOCKER 이상과 Compose가 필요하다. https://docs.docker.com/engine/install/ubuntu/ 의 차례로 예전 것을 지우고 다시 확인한다."
      fi
      ;;
  esac
  if limited 30 docker info >/dev/null 2>&1; then
    put docker_access ok "sudo 없이 쓸 수 있음"
  elif ! systemctl is-active --quiet docker; then
    put docker_access action "Docker가 꺼져 있음" "'sudo systemctl start docker'로 켠다."
  elif id -nG "$(id -un)" | tr ' ' '\n' | grep -qx docker; then
    RESTART=login
    put docker_access waiting "docker 그룹에 넣었고 아직 다시 로그인하지 않음" \
      "로그아웃했다가 로그인한다(SSH면 다시 접속)."
  else
    put docker_access missing "sudo가 있어야 쓸 수 있음"
  fi
  if systemctl is-enabled --quiet docker; then
    put docker_boot ok "켜짐"
  else
    put docker_boot missing "꺼짐"
  fi
}

check_docker_on_mac() {
  if [ ! -d "$ROOT/Applications/Docker.app" ] && ! has docker; then
    if [ "$WITH_DOCKER" = 1 ]; then
      put docker missing "설치되지 않음"
    else
      put docker skipped "없음. 수집을 컨테이너로 돌릴 때만 필요함(--with-docker로 확인)"
    fi
    put docker_access skipped "Docker가 없음"
  elif docker info >/dev/null 2>&1; then
    put docker ok "$(docker --version)"
    put docker_access ok "켜져 있음"
  else
    put docker ok "설치됨"
    if [ "$WITH_DOCKER" = 1 ]; then
      put docker_access action "Docker Desktop이 꺼져 있음" "Docker Desktop을 열어 약관에 동의한다."
    else
      put docker_access warning "Docker Desktop이 꺼져 있음" \
        "수집을 컨테이너로 돌리려면 Docker Desktop을 연다."
    fi
  fi
  put docker_boot skipped "Docker Desktop의 설정에서 정한다"
}

check_toolkit() {
  if [ "$PLATFORM" = mac ] || [ "$GPU_USABLE" = 0 ]; then
    put toolkit skipped "쓸 수 있는 NVIDIA GPU가 없음"
    put gpu_container skipped "쓸 수 있는 NVIDIA GPU가 없음"
    return
  fi
  if ! has nvidia-ctk; then
    put toolkit missing "설치되지 않음"
  elif grep -q nvidia-container-runtime "$ROOT/etc/docker/daemon.json" 2>/dev/null; then
    put toolkit ok "$(nvidia-ctk --version 2>/dev/null | head -1)"
  else
    put toolkit missing "설치되었지만 Docker에 연결되지 않음"
  fi
  if ! is_ok driver || ! is_ok docker_access || ! is_ok toolkit; then
    put gpu_container skipped "드라이버, Docker, Toolkit이 먼저 되어야 함"
  elif ! docker image inspect "$TEST_IMAGE" >/dev/null 2>&1; then
    put gpu_container missing "아직 시험하지 않음"
  elif limited 120 docker run --rm --gpus all "$TEST_IMAGE" nvidia-smi >/dev/null 2>&1; then
    put gpu_container ok "컨테이너 안에서 nvidia-smi가 됨"
  else
    put gpu_container action "컨테이너 안에서 nvidia-smi가 되지 않음" \
      "'docker run --rm --gpus all $TEST_IMAGE nvidia-smi'의 오류를 본다."
  fi
}

engine_extras() {
  if [ "$PLATFORM" = mac ] || [ "$GPU_USABLE" = 1 ]; then
    echo "--extra cnn --extra trees"
  else
    echo "--extra cnn-cpu --extra trees"
  fi
}

# version_at_least <판> <가장 낮은 판>: 주 판과 부 판을 견준다.
version_at_least() {
  awk -v found="$1" -v least="$2" 'BEGIN {
    split(found, a, "."); split(least, b, ".")
    exit !(a[1] + 0 > b[1] + 0 || (a[1] + 0 == b[1] + 0 && a[2] + 0 >= b[2] + 0))
  }'
}

check_linker() {
  if [ "$PLATFORM" = mac ]; then
    if xcode-select -p >/dev/null 2>&1; then
      put linker ok "Xcode Command Line Tools"
    else
      put linker missing "Xcode Command Line Tools가 없음. Rust가 링크에 씀"
    fi
  elif has cc; then
    put linker ok "$(cc --version 2>/dev/null | head -1)"
  else
    put linker missing "cc가 없음. Rust가 링크에 씀"
  fi
}

check_rust() {
  local version
  version=$(rustc --version 2>/dev/null | sed -n 's/^rustc \([0-9][0-9]*\.[0-9][0-9]*\).*/\1/p')
  if [ -n "$version" ] && has cargo && version_at_least "$version" "$MIN_RUST"; then
    put rust ok "rustc $version"
  elif has rustup || [ -z "$version" ]; then
    put rust missing "${version:+rustc $version. }rustc $MIN_RUST 이상과 cargo가 필요함"
  else
    put rust action "rustc $version, rustup 없이 깔림. rustc $MIN_RUST 이상과 cargo가 필요함" \
      "배포판으로 깐 Rust를 지운 뒤('sudo apt-get remove rustc cargo') 다시 확인하면 rustup으로 까는 명령을 보여 준다."
  fi
}

check_tools() {
  check_linker
  check_rust
  if has uv; then put uv ok "$(uv --version)"; else put uv missing "설치되지 않음"; fi
  if [ "$PLATFORM" != mac ]; then
    put libomp skipped "Mac에만 필요함"
  elif ! has brew; then
    put libomp action "Homebrew가 없음" "https://brew.sh 의 차례로 Homebrew를 설치하고 다시 확인한다."
  elif [ -n "$(brew list --versions libomp 2>/dev/null)" ]; then
    put libomp ok "$(brew list --versions libomp)"
  else
    put libomp missing "설치되지 않음. XGBoost에 필요함"
  fi
  if [ -z "$REPO" ]; then
    put engine skipped "저장소를 받은 뒤에 확인한다"
  elif ! is_ok rust || ! is_ok linker; then
    # 개발 의존성에 Rust 확장 모듈이 있어 uv sync가 Rust로 빌드한다.
    put engine missing "깔리지 않음. Rust와 C 링커를 먼저 설치해야 Rust 확장 모듈을 빌드한다 ($(engine_extras))"
  elif has uv && (cd "$REPO" && UV_PYTHON_DOWNLOADS=never uv sync --check --locked $(engine_extras)) >/dev/null 2>&1; then
    put engine ok "$(engine_extras)"
  else
    put engine missing "깔리지 않았거나 잠금 파일과 다름 ($(engine_extras))"
  fi
}

check_disk() {
  local needed=10 free
  [ "$PLATFORM" = ubuntu ] && [ "$GPU_USABLE" = 1 ] && needed=40
  free=$(df -Pk "${REPO:-$HOME}" | awk 'NR == 2 { print int($4 / 1048576) }')
  if [ "$free" -ge "$needed" ]; then
    put disk ok "${free}GB 남음"
  else
    put disk warning "${free}GB 남음" "이미지와 라이브러리를 받으려면 ${needed}GB쯤 비운다."
  fi
}

# 파일에 적힌 값. 파일을 실행하지 않고 읽기만 한다.
env_value() {
  awk -v name="$1" '
    { sub(/\r$/, ""); sub(/^[ \t]*/, ""); sub(/^export[ \t]+/, "") }
    index($0, name "=") == 1 {
      value = substr($0, length(name) + 2)
      mark = substr(value, 1, 1)
      if (mark == "\"" || mark == "\047") {
        value = substr(value, 2)
        last = index(value, mark)
        if (last) value = substr(value, 1, last - 1)
      } else {
        sub(/^#.*/, "", value)
        sub(/[ \t]+#.*/, "", value)
        sub(/[ \t]+$/, "", value)
      }
    }
    END { print value }
  ' "$ENV_FILE"
}

# 앞은 Linux, 뒤는 Mac의 stat이다.
mode_of() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }
owner_of() { stat -c %u:%g "$1" 2>/dev/null || stat -f %u:%g "$1"; }

check_env() {
  local name empty= optional= mode
  if [ -z "$ENV_FILE" ]; then
    put env_file skipped "저장소를 받은 뒤에 확인한다"
    put data_dir skipped "환경 변수 파일에서 읽는다"
    put secrets skipped "환경 변수 파일에서 읽는다"
    return
  fi
  plan_fill
  if [ ! -r "$ENV_FILE" ]; then
    put env_file action "$ENV_FILE 을 읽을 수 없음" "쓰던 컴퓨터에서 옮기거나 .env.example을 복사해 채운다."
    put data_dir action "환경 변수 파일이 없어 알 수 없음" "$(fill_hint "ROBOFRAMEWORK_DATA_DIR을 적는다.")"
    put secrets skipped "환경 변수 파일에서 읽는다"
    return
  fi
  secret_paths
  [ -n "$(env_value ROBOFRAMEWORK_DATA_DIR)" ] || empty=" ROBOFRAMEWORK_DATA_DIR"
  # 키는 키 저장소에 있어도 채워진 것으로 본다(9.6절).
  for name in $KEY_NAMES; do
    [ -n "$(env_value "$name")" ] || is_stored "$name" || empty="$empty $name"
  done
  for name in $OPTIONAL_KEY_NAMES; do
    [ -n "$(env_value "$name")" ] || is_stored "$name" || optional="$optional $name"
  done
  mode=$(mode_of "$ENV_FILE")
  if [ ${#F_BAD[@]} -gt 0 ]; then
    # 같은 이름이 여러 줄이거나 읽지 못하는 모양이면 uv(첫 줄)와 Compose(마지막 줄)가 다른 값을 읽는다(9.4절).
    put env_file action "${empty:+비었거나 없음:$empty. }같은 이름의 줄이 여럿이거나 '이름=값'이 아닌 모양: ${F_BAD[*]}" \
      "$ENV_FILE 에서 그 이름의 줄을 '이름=값' 한 줄로 고친다. 고칠 때까지 그 이름은 채우기를 제안하지 않는다."
  elif [ -n "$empty" ]; then
    put env_file action "비었거나 없음:$empty${FILL_REFUSED:+. $FILL_REFUSED}" "$ENV_FILE 에 적는다."
  elif [ -n "$FILL_REFUSED" ]; then
    put env_file warning "필요한 이름이 모두 채워짐. $FILL_REFUSED" "가리키는 파일을 직접 고친다."
  elif [ "${mode#"${mode%??}"}" != 00 ]; then
    put env_file warning "필요한 이름이 모두 채워짐${optional:+(선택 키 없음:$optional)}. 다른 사용자가 읽을 수 있음($mode)" \
      "'chmod 600 $ENV_FILE'로 막는다."
  elif [ -n "$optional" ]; then
    put env_file warning "필요한 이름이 모두 채워짐. 선택 키 없음:$optional" \
      "공시를 받으려면 $ENV_FILE 에 DART_API_KEY를 적거나 키 저장소에 넣는다. 없으면 수집은 뜨고 공시만 꺼진다(Deploy.md 8.1절)."
  else
    put env_file ok "필요한 이름이 모두 채워짐"
  fi
  check_data_dir
  check_secrets
}

# ---- 키 저장소 (9.6절) ----

# 엔진이 읽는 키. 키 저장소나 환경 변수 파일 중 한 곳에 있으면 된다.
KEY_NAMES="KIS_APP_KEY KIS_APP_SECRET DATA_GO_KR_API_KEY"
# 없어도 수집이 뜨는 키. 없으면 경고만 한다(기본값의 공시만 꺼진다, Deploy.md 8.1절).
OPTIONAL_KEY_NAMES="DART_API_KEY"

# 열쇠 파일과 저장 파일의 경로. 환경 변수 파일, 셸의 같은 변수, XDG 기본 경로 차례다.
secret_paths() {
  SECRET_KEY=$(env_value ROBOFRAMEWORK_SECRETS_KEY_FILE)
  SECRET_STORE=$(env_value ROBOFRAMEWORK_SECRETS_FILE)
  COLLECTION_STORE=$(env_value ROBOFRAMEWORK_COLLECTION_SECRETS_FILE)
  [ -n "$SECRET_KEY" ] || SECRET_KEY=${ROBOFRAMEWORK_SECRETS_KEY_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/roboframework/secrets.key}
  [ -n "$SECRET_STORE" ] || SECRET_STORE=${ROBOFRAMEWORK_SECRETS_FILE:-${XDG_DATA_HOME:-$HOME/.local/share}/roboframework/secrets.json}
  case $SECRET_KEY in "~" | "~/"*) SECRET_KEY=$HOME${SECRET_KEY#"~"} ;; esac
  # 수집 컨테이너에 붙이는 수집용 저장 파일(Deploy.md 4.1.2절).
  [ -n "$COLLECTION_STORE" ] || COLLECTION_STORE=${ROBOFRAMEWORK_COLLECTION_SECRETS_FILE:-${XDG_DATA_HOME:-$HOME/.local/share}/roboframework/secrets-collection.json}
  case $SECRET_STORE in "~" | "~/"*) SECRET_STORE=$HOME${SECRET_STORE#"~"} ;; esac
  case $COLLECTION_STORE in "~" | "~/"*) COLLECTION_STORE=$HOME${COLLECTION_STORE#"~"} ;; esac
}

# 저장 파일에 든 이름들. 항목의 이름만 보고 열쇠로 풀지 않으며 값은 읽지 않는다.
stored_names() {
  [ -r "$SECRET_STORE" ] || return 0
  grep -Eo '"[A-Z][A-Z0-9_]*"[[:space:]]*:[[:space:]]*[{]' "$SECRET_STORE" | sed 's/^"\([A-Z0-9_]*\)".*/\1/'
}

is_stored() { stored_names | grep -qx "$1"; }

check_secrets() {
  local name names= both= mode owner user
  local move="키를 .env 밖에 두려면 'uv run python -m roboframework.secrets import-env $ENV_FILE'로 옮기고, \
엔진이 도는 것을 확인한 뒤 그 명령이 알리는 줄을 $ENV_FILE 에서 지운다. 이 스크립트는 그 파일을 바꾸지 않는다."
  if [ ! -e "$SECRET_STORE" ]; then
    put secrets ok "없음. 키는 환경 변수 파일에서 읽음" "$move"
    return
  fi
  if [ ! -r "$SECRET_STORE" ]; then
    put secrets action "$SECRET_STORE 을 읽을 수 없음 (주인 $(owner_of "$SECRET_STORE"))" "주인이나 권한을 고친다."
    return
  fi
  if [ ! -f "$SECRET_KEY" ]; then
    put secrets action "$SECRET_STORE 은 있는데 열쇠 파일 $SECRET_KEY 이 없음" \
      "쓰던 컴퓨터에서 열쇠 파일을 옮겨 온다. 열쇠가 없으면 저장된 키를 풀 수 없다."
    return
  fi
  mode=$(mode_of "$SECRET_KEY")
  if [ "${mode#"${mode%??}"}" != 00 ]; then
    put secrets action "열쇠 파일 $SECRET_KEY 을 다른 사용자가 읽을 수 있음($mode)" \
      "'chmod 600 $SECRET_KEY'로 막는다. 넓으면 엔진이 그 열쇠를 쓰지 않는다."
    return
  fi
  owner=$(owner_of "$SECRET_KEY")
  user=$(env_value ROBOFRAMEWORK_COLLECTION_USER)
  if [ "$PLATFORM" = ubuntu ] && [ "${user%%:*}" != "${owner%%:*}" ]; then
    put secrets warning "열쇠 파일 $SECRET_KEY (주인 $owner, 수집 컨테이너의 사용자 ${user:-정하지 않음})" \
      "수집 컨테이너가 열쇠를 읽으려면 ROBOFRAMEWORK_COLLECTION_USER=$owner 를 적는다."
    return
  fi
  for name in $(stored_names); do
    names="$names $name"
    [ -z "$(env_value "$name")" ] || both="$both $name"
  done
  if [ -n "$both" ]; then
    put secrets warning "저장소와 환경 변수 파일에 함께 있음:$both" \
      "엔진이 저장소로 도는 것을 확인한 뒤 $ENV_FILE 에서 이 이름의 줄을 지운다:$both. 이 스크립트는 지우지 않는다."
  elif [ ! -e "$COLLECTION_STORE" ]; then
    put secrets warning "저장소 $SECRET_STORE 은 있는데 수집용 저장 파일 $COLLECTION_STORE 이 없음" \
      "수집을 덧붙임 구성으로 다시 띄우기 전에 (Deploy.md 4.1.2절) 1) 'uv run python -m roboframework.services split-secrets --to $COLLECTION_STORE KIS_APP_KEY KIS_APP_SECRET DATA_GO_KR_API_KEY DART_API_KEY' \
2) 출력의 copied 줄에 KIS_APP_KEY, KIS_APP_SECRET(일봉을 켰으면 DATA_GO_KR_API_KEY, 공시를 받으려면 DART_API_KEY)이 있는지 본다 \
3) 'docker compose --env-file $ENV_FILE -f deploy/compose.collection.yaml -f deploy/compose.collection.secrets.yaml up --build --detach --wait' \
4) 실패하면 $ENV_FILE 에 ROBOFRAMEWORK_COLLECTION_SECRETS_FILE=$SECRET_STORE 를 적어 옛 저장소로 되돌리고 같은 명령으로 다시 띄운다."
  else
    put secrets ok "저장소에 있음:${names:- 없음}" \
      "수집을 컨테이너로 돌리면 -f deploy/compose.collection.secrets.yaml 을 더한다(수집용 저장 파일 $COLLECTION_STORE)."
  fi
}

check_data_dir() {
  local folder user owner
  folder=$(env_value ROBOFRAMEWORK_DATA_DIR)
  user=$(env_value ROBOFRAMEWORK_COLLECTION_USER)
  case $folder in
    "")
      put data_dir action "정하지 않음" "$(fill_hint "ROBOFRAMEWORK_DATA_DIR을 적는다.")"
      return
      ;;
    "~" | "~/"*) folder=$HOME${folder#"~"} ;;
    /*) ;;
    *)
      put data_dir action "$folder" "$(fill_hint "절대 경로로 적는다.")"
      return
      ;;
  esac
  if [ ! -d "$folder" ]; then
    put data_dir action "$folder 폴더가 없음" "$(fill_hint \
      "이 컴퓨터의 경로로 고친다. 새로 시작하면 폴더를 만들고, 받아 둔 시세가 있으면 먼저 옮긴다.")"
    return
  fi
  owner=$(owner_of "$folder")
  if [ ! -w "$folder" ]; then
    put data_dir action "$folder 에 쓸 수 없음 (주인 $owner)" "주인이나 권한을 고친다."
  elif [ "$PLATFORM" = ubuntu ] && [ "$user" != "$owner" ]; then
    put data_dir warning "$folder (주인 $owner, 수집 컨테이너의 사용자 ${user:-정하지 않음})" \
      "수집을 컨테이너로 돌리려면 ROBOFRAMEWORK_COLLECTION_USER=$owner 를 적는다."
  elif [ -n "$NEW_FOLDER" ] && [ "$folder" = "$NEW_FOLDER" ]; then
    put data_dir ok "$folder" "새로 만든 빈 폴더다. 전에 받은 시세가 있으면 이 폴더로 옮긴다."
  else
    put data_dir ok "$folder"
  fi
}

# ---- 데이터 폴더 채우기 (9.4절) ----

# 채울 것을 정한다(9.4절). F_* 배열의 같은 자리가 한 줄이다. 비면 제안할 것이 없다.
# FILL_VALUE, FILL_MAKE, FILL_NOW는 그 가운데 데이터 폴더의 것이다(data_dir의 할 일에 쓴다).
plan_fill() {
  F_NAME=() F_VALUE=() F_NOW=() F_MAKE=() F_REPLACE=() F_BAD=()
  FILL_VALUE= FILL_COPY=0 FILL_MAKE=0 FILL_NOW= FILL_REFUSED=
  [ -n "$REPO" ] || return 0
  case $REPO in *"'"*) return 0 ;; esac
  if [ -L "$ENV_FILE" ]; then
    # 임시 파일에 써서 옮기면 링크가 보통 파일로 바뀌므로 채우지 않는다(9.4절).
    FILL_REFUSED="환경 변수 파일이 심볼릭 링크라 채우기를 제안하지 않음"
    return 0
  fi
  if [ ! -e "$ENV_FILE" ]; then
    FILL_COPY=1
  elif [ ! -r "$ENV_FILE" ]; then
    return 0
  fi
  plan_folder ROBOFRAMEWORK_DATA_DIR "$REPO/private/data"
  # 다른 이름은 비었을 때만 채운다. 값이 있는 줄은 폴더가 없어도 바꾸지 않는다(I55).
  plan_folder ROBOFRAMEWORK_EXPERIMENTS_DIR "$REPO/private/experiments" empty
  plan_folder ROBOFRAMEWORK_JOURNAL_DIR "$REPO/private/experiments/journal" empty
  plan_user
}

# 파일의 값. 파일이 없으면 빈 글이다.
file_value() { [ -r "$ENV_FILE" ] && env_value "$1"; }

# line_problem <이름>: 그 이름의 줄이 둘 이상이거나 '이름=값'이 아닌 모양('이름 = 값', '이름: 값')이면 참.
line_problem() {
  [ -r "$ENV_FILE" ] && NAME=$1 awk '
    { sub(/\r$/, ""); sub(/^[ \t]*/, ""); sub(/^export[ \t]+/, "") }
    index($0, ENVIRON["NAME"]) == 1 {
      rest = substr($0, length(ENVIRON["NAME"]) + 1)
      if (rest ~ /^=/) good++
      else if (rest ~ /^[ \t]*[=:]/) odd++
    }
    END { exit !(odd > 0 || good > 1) }
  ' "$ENV_FILE"
}

# has_line <이름> <파일>: 그 이름의 줄이 파일에 있는지(값이 비어도). 있으면 그 줄을 바꾸고, 없으면 끝에 더한다.
has_line() {
  [ -r "$2" ] && NAME=$1 awk '
    { sub(/\r$/, ""); sub(/^[ \t]*/, ""); sub(/^export[ \t]+/, "") }
    index($0, ENVIRON["NAME"] "=") == 1 { found = 1 }
    END { exit !found }
  ' "$2"
}

# plan_one <이름> <값> <지금> <폴더를 만드는지>: 제안 하나를 더한다.
plan_one() {
  local replace=0 file=$ENV_FILE
  # 파일을 새로 만들면 복사할 .env.example에 그 줄이 있는지 본다.
  [ "$FILL_COPY" = 0 ] || file=$REPO/.env.example
  ! has_line "$1" "$file" || replace=1
  F_NAME+=("$1") F_VALUE+=("$2") F_NOW+=("$3") F_MAKE+=("$4") F_REPLACE+=("$replace")
}

# plan_folder <이름> <저장소의 폴더> [empty]: 비었으면 채우고, 옛 경로인데 저장소의 폴더가 있으면 바꾼다.
# empty를 주면 비었을 때만 채운다.
plan_folder() {
  local value folder now make=0
  if line_problem "$1"; then
    F_BAD+=("$1")
    return 0
  fi
  value=$(file_value "$1")
  [ -z "$value" ] || [ "$3" != empty ] || return 0
  folder=$value
  case $folder in "~" | "~/"*) folder=$HOME${folder#"~"} ;; esac
  case $folder in /*) [ ! -d "$folder" ] || return 0 ;; esac
  if [ -z "$value" ]; then
    now="비었음"
    [ -e "$ENV_FILE" ] || now="파일이 없음"
    [ -d "$2" ] || make=1
  elif [ -d "$2" ]; then
    now="$value 폴더가 없음"
  else
    return 0
  fi
  plan_one "$1" "$2" "$now" "$make"
  if [ "$1" = ROBOFRAMEWORK_DATA_DIR ]; then
    FILL_VALUE=$2 FILL_MAKE=$make FILL_NOW=$now
  fi
}

# 수집 컨테이너의 사용자. Ubuntu에서 비었고 데이터 폴더의 주인이 지금 사용자일 때만
# 지금 사용자의 번호로 채운다. 이 제안으로 데이터 폴더를 새로 만들 때도 주인이 같다.
plan_user() {
  local uid gid folder owner now="비었음"
  [ "$PLATFORM" = ubuntu ] || return 0
  if line_problem ROBOFRAMEWORK_COLLECTION_USER; then
    F_BAD+=(ROBOFRAMEWORK_COLLECTION_USER)
    return 0
  fi
  [ -z "$(file_value ROBOFRAMEWORK_COLLECTION_USER)" ] || return 0
  # 데이터 폴더의 줄을 믿을 수 없으면 주인을 견줄 수 없다.
  case " ${F_BAD[*]} " in *" ROBOFRAMEWORK_DATA_DIR "*) return 0 ;; esac
  uid=$(id -u 2>/dev/null) gid=$(id -g 2>/dev/null)
  case "$uid:$gid" in *[!0-9:]* | :* | *:) return 0 ;; esac
  if [ -n "$FILL_VALUE" ] && [ "$FILL_MAKE" = 1 ]; then
    :
  else
    folder=${FILL_VALUE:-$(file_value ROBOFRAMEWORK_DATA_DIR)}
    case $folder in "~" | "~/"*) folder=$HOME${folder#"~"} ;; esac
    [ -d "$folder" ] || return 0
    owner=$(owner_of "$folder" 2>/dev/null) || return 0
    [ "${owner%%:*}" = "$uid" ] || return 0
  fi
  [ -e "$ENV_FILE" ] || now="파일이 없음"
  plan_one ROBOFRAMEWORK_COLLECTION_USER "$uid:$gid" "$now" 0
}

# fill_line <이름> <값>: 환경 변수 파일에 적을 한 줄.
fill_line() {
  case $2 in
    *[!A-Za-z0-9/._~+:-]*) printf "%s='%s'" "$1" "$2" ;;
    *) printf '%s=%s' "$1" "$2" ;;
  esac
}

# fill_hint <제안이 없을 때의 할 일>
fill_hint() {
  if [ -z "$FILL_VALUE" ]; then
    echo "$1"
    return
  fi
  local made=
  [ "$FILL_MAKE" = 0 ] || made=" 폴더가 없으니 만든다."
  echo "$(fill_line ROBOFRAMEWORK_DATA_DIR "$FILL_VALUE") 로 적는다.$made 터미널에서 'bash deploy/setup.sh'를 돌리면 묻고 대신 한다."
}

# replace_env_line <파일> <이름> <줄>: 그 이름의 마지막 줄만 바꾸고, 없으면 끝에 더한 내용을 쓴다.
replace_env_line() {
  NAME=$2 LINE=$3 awk '
    function named(text) {
      sub(/\r$/, "", text); sub(/^[ \t]*/, "", text); sub(/^export[ \t]+/, "", text)
      return index(text, ENVIRON["NAME"] "=") == 1
    }
    NR == FNR { if (named($0)) last = FNR; next }
    { print (FNR == last ? ENVIRON["LINE"] : $0) }
    END { if (!last) print ENVIRON["LINE"] }
  ' "$1" "$1"
}

apply_fill() {
  local temporary=$ENV_FILE.setup.$$ index
  if [ "$FILL_COPY" = 1 ]; then
    if [ -f "$REPO/.env.example" ]; then
      (umask 077 && cp "$REPO/.env.example" "$ENV_FILE") || return 1
    else
      (umask 077 && : >"$ENV_FILE") || return 1
    fi
  fi
  for ((index = 0; index < ${#F_NAME[@]}; index++)); do
    if [ "${F_MAKE[index]}" = 1 ]; then
      mkdir -p "${F_VALUE[index]}" || return 1
      [ "${F_NAME[index]}" != ROBOFRAMEWORK_DATA_DIR ] || NEW_FOLDER=${F_VALUE[index]}
    fi
    if ! (umask 077 && replace_env_line "$ENV_FILE" "${F_NAME[index]}" \
      "$(fill_line "${F_NAME[index]}" "${F_VALUE[index]}")" >"$temporary") ||
      ! mv "$temporary" "$ENV_FILE"; then
      rm -f "$temporary"
      return 1
    fi
  done
  chmod 600 "$ENV_FILE"
}

# 대소문자를 가리지 않고 y나 yes만 동의다(I53).
agreed() {
  case $(printf '%s' "$1" | tr '[:upper:]' '[:lower:]') in
    y | yes) return 0 ;;
  esac
  return 1
}

# 터미널에서만 묻는다. 기본은 바꾸지 않는다.
offer_fill() {
  local answer=
  local index
  [ ${#F_NAME[@]} -gt 0 ] && [ "$JSON" = 0 ] && [ -t 0 ] && [ -t 1 ] || return 0
  echo "환경 변수 파일의 폴더와 사용자를 채울 수 있다."
  if [ "$FILL_COPY" = 1 ]; then
    if [ -f "$REPO/.env.example" ]; then
      echo "  - $REPO/.env.example 을 복사해 $ENV_FILE 을 만든다."
    else
      echo "  - 빈 $ENV_FILE 을 만든다."
    fi
  fi
  for ((index = 0; index < ${#F_NAME[@]}; index++)); do
    echo "  - ${F_NAME[index]} (지금: ${F_NOW[index]}) 을 ${F_VALUE[index]} 로 적는다."
    [ "${F_MAKE[index]}" = 0 ] || echo "  - ${F_VALUE[index]} 폴더를 만든다."
  done
  echo "  다른 줄은 그대로 두고, 파일의 권한은 600으로 둔다."
  printf '이대로 할까? [y/N] '
  read -r answer || answer=
  if ! agreed "$answer"; then
    echo "바꾸지 않았다."
    echo
    return 0
  fi
  if apply_fill; then
    echo "바꾸었다."
    [ -z "$NEW_FOLDER" ] ||
      echo "$NEW_FOLDER 는 새로 만든 빈 폴더다. 전에 받은 시세가 있으면 이 폴더로 옮긴다."
  else
    echo "바꾸지 못했다."
  fi
  echo
  check_env
}

check_servers() {
  local id
  if [ "$OFFLINE" = 1 ] || ! has curl; then
    for id in server_kis server_portal server_master; do
      put "$id" skipped "확인하지 않음"
    done
    return
  fi
  check_server server_kis https://openapi.koreainvestment.com:9443/ \
    "방화벽이 9443 포트를 막는지 본다."
  check_server server_portal https://apis.data.go.kr/ "네트워크를 확인한다."
  check_server server_master \
    https://new.real.download.dws.co.kr/common/master/theme_code.mst.zip \
    "이 네트워크가 파일 서버를 막고 있을 수 있다. 다른 네트워크(예: 휴대전화 핫스팟)에서 다시 해 본다."
}

# ---- 엔진 API (17절) ----

# 엔진의 python으로 'engine-api check'를 부른다. 첫 줄이 상태, 둘째 줄이 '-> 할 일'이다.
check_engine_api() {
  local python output code detail action
  python=${REPO:+$REPO/.venv/bin/python}
  if [ -z "$REPO" ] || [ -z "$ENV_FILE" ]; then
    put engine_api skipped "저장소를 받은 뒤에 확인한다"
    return
  fi
  if [ ! -r "$ENV_FILE" ]; then
    put engine_api skipped "환경 변수 파일이 없음"
    return
  fi
  if [ ! -x "$python" ]; then
    put engine_api skipped "엔진을 깐 뒤에 확인한다"
    return
  fi
  output=$(cd "$REPO" && limited 60 "$python" -m roboframework.services engine-api check \
    --env-file "$ENV_FILE" 2>/dev/null)
  code=$?
  detail=$(printf '%s\n' "$output" | sed -n 1p)
  action=$(printf '%s\n' "$output" | sed -n 's/^-> //p' | head -1)
  case $code in
    0)
      # 정지가 매매에 닿는지 끝까지 보지 못했으면 됐다고 하지 않는다(17.5).
      case $detail in
        *"끝까지 확인하지 못함"*) put engine_api warning "$detail" "$action" ;;
        *) put engine_api ok "$detail" "$action" ;;
      esac
      ;;
    2 | 4 | 5) put engine_api action "$detail" "$action" ;;
    *) put engine_api warning "확인하지 못함 (종료 코드 $code)" \
      "'uv run python -m roboframework.services engine-api check'의 출력을 본다." ;;
  esac
}

# ---- Electron의 격리 (9.7절) ----

# manual <이름> <제목> <주의> <명령들(한 줄이 명령 하나)>: 사람이 직접 할 일. install은 하지 않는다.
manual() {
  M_ID+=("$1") M_TITLE+=("$2") M_WARNING+=("$3") M_COMMANDS+=("$4")
}

check_electron() {
  local dist electron helper restrict clone profile
  M_ID=() M_TITLE=() M_WARNING=() M_COMMANDS=()
  if [ "$PLATFORM" = mac ]; then
    put electron_sandbox ok "macOS는 따로 할 일이 없음"
    return
  fi
  dist=${REPO:+$REPO/node_modules/electron/dist}
  electron=$dist/electron helper=$dist/chrome-sandbox
  if [ -z "$REPO" ] || [ ! -e "$electron" ]; then
    put electron_sandbox skipped "Electron이 깔리지 않음(npm ci 뒤에 확인)"
    return
  fi
  restrict=$(cat "$ROOT/proc/sys/kernel/apparmor_restrict_unprivileged_userns" 2>/dev/null)
  clone=$(cat "$ROOT/proc/sys/kernel/unprivileged_userns_clone" 2>/dev/null)
  if [ -e "$helper" ] && [ "$(owner_of "$helper")" = 0:0 ] && [ "$(mode_of "$helper")" = 4755 ]; then
    put electron_sandbox ok "chrome-sandbox(setuid)로 격리가 켜짐"
    return
  fi
  if [ "$restrict" != 1 ] && [ "$clone" != 0 ]; then
    put electron_sandbox ok "사용자 이름공간으로 격리가 켜짐"
    return
  fi
  profile=$(grep -lF "$electron" "$ROOT"/etc/apparmor.d/* 2>/dev/null | while read -r file; do
    grep -q 'userns,' "$file" && echo "$file"
  done | head -1)
  if [ -n "$profile" ]; then
    put electron_sandbox ok "AppArmor 프로필(${profile#"$ROOT"})이 사용자 이름공간을 허락함"
    return
  fi
  case $REPO in
    *"'"*)
      put electron_sandbox action "AppArmor가 사용자 이름공간을 막아 --no-sandbox 없이는 켜지지 않음" \
        "저장소 경로에 작은따옴표가 있어 명령을 주지 않는다. Deploy.md 9.7절대로 사람이 한다."
      return
      ;;
  esac
  put electron_sandbox action "AppArmor가 사용자 이름공간을 막아 --no-sandbox 없이는 켜지지 않음" \
    "격리를 끄지 않는다. 관리자 권한으로 'sudo chown root:root $helper'와 'sudo chmod 4755 $helper'를 한다(npm ci로 다시 깔면 다시 한다). 또는 Deploy.md 9.7절의 AppArmor 프로필을 둔다."
  manual electron_sandbox "Electron 격리 켜기 (setuid 도우미)" \
    "관리자 권한이 필요하다. npm ci로 Electron을 다시 깔면 다시 한다. 대신 이 Electron만 허락하는 AppArmor 프로필을 둘 수도 있다(Deploy.md 9.7절)." \
    "sudo chown root:root '$helper'
sudo chmod 4755 '$helper'"
}

# 어떤 대답이든 오면 닿은 것이다. 키는 보내지 않는다.
check_server() {
  local code
  code=$(curl -sS -I -o /dev/null --connect-timeout 10 --max-time 15 -w '%{http_code}' "$2" \
    2>/dev/null)
  if [ -n "$code" ] && [ "$code" != 000 ]; then
    put "$1" ok "닿음 (HTTP $code)"
  else
    put "$1" warning "닿지 않음" "$3"
  fi
}

# ---- 설치할 것 ----

# 남은 단계를 하는 차례로 PLAN에 둔다. 드라이버는 늘 마지막이다.
make_plan() {
  local id
  is_ok os || return
  for id in curl docker docker_access docker_boot toolkit linker rust uv libomp engine gpu_container; do
    [ "$(status_of "$id")" = missing ] && PLAN+=("$id")
  done
  if [ "$(status_of driver)" = missing ]; then
    if has ubuntu-drivers; then PLAN+=(driver); else PLAN+=(driver_tool); fi
  fi
}

step_title() {
  case $1 in
    curl) echo "curl 설치" ;;
    docker)
      if [ "$PLATFORM" = mac ]; then echo "Docker Desktop 설치"; else echo "Docker Engine과 Compose 설치"; fi
      ;;
    docker_access) echo "sudo 없이 Docker 쓰기" ;;
    docker_boot) echo "컴퓨터를 켤 때 Docker 켜기" ;;
    toolkit) echo "NVIDIA Container Toolkit 설치와 연결" ;;
    linker)
      if [ "$PLATFORM" = mac ]; then echo "Xcode Command Line Tools 설치"; else echo "C 링커 설치"; fi
      ;;
    rust) echo "Rust 설치 (rustup)" ;;
    uv) echo "uv 설치" ;;
    libomp) echo "libomp 설치" ;;
    engine) echo "엔진의 라이브러리 설치 (저장소 루트에서)" ;;
    gpu_container) echo "컨테이너에서 GPU 시험" ;;
    driver_tool) echo "권하는 드라이버를 알려 주는 도구 설치" ;;
    driver) echo "NVIDIA 드라이버 설치 ($RECOMMENDED)" ;;
  esac
}

step_warning() {
  local conflicts
  case $1 in
    docker)
      if [ "$PLATFORM" = mac ]; then
        echo "개인과 작은 회사에는 무료다. 설치한 뒤 열어서 약관에 동의해야 한다."
        return
      fi
      conflicts=$(installed_packages "${DOCKER_CONFLICTS[@]}")
      [ -z "$conflicts" ] ||
        echo "공식 Docker와 부딪치는 패키지가 있다($conflicts). 쓰는 프로그램이 없는지 보고 'sudo apt-get remove'로 먼저 지운다."
      ;;
    docker_access) echo "docker 그룹은 관리자와 같은 권한을 준다. 다시 로그인해야 적용된다." ;;
    toolkit) echo "Docker를 다시 시작하므로 돌던 컨테이너가 잠깐 멈춘다." ;;
    linker)
      [ "$PLATFORM" != mac ] ||
        echo "설치 창이 뜬다. 창에서 설치를 마친 뒤 이 스크립트를 다시 한다."
      ;;
    rust)
      has rustup ||
        echo "설치 중에 고르라고 하면 기본 설치(1)를 고른다. 셸 설정에 PATH를 더하므로 설치한 뒤 터미널을 새로 연다."
      ;;
    uv) echo "설치한 뒤 터미널을 새로 연다." ;;
    engine) [ "$PLATFORM" = ubuntu ] && [ "$GPU_USABLE" = 1 ] && echo "3GB 넘게 내려받는다." ;;
    driver_tool) echo "설치한 뒤 이 확인을 다시 돌리면 권하는 드라이버를 보여 준다." ;;
    driver)
      echo "드물게 설치 뒤 화면이 나오지 않을 수 있다. 다른 컴퓨터에서 SSH로 들어갈 수 있게 해 두면 안전하다. 설치 뒤 컴퓨터를 다시 켜야 한다."
      [ "$(secure_boot)" = "꺼짐" ] ||
        echo "Secure Boot: $(secure_boot). 설치 중에 비밀번호를 정하라고 하면, 다시 켤 때 나오는 파란 화면에서 Enroll MOK를 고르고 그 비밀번호를 넣어야 한다. 컴퓨터 앞에 있어야 한다."
      ;;
  esac
}

# 한 줄이 명령 하나다.
step_commands() {
  case $1 in
    curl)
      echo "sudo apt-get update"
      echo "sudo apt-get install -y ca-certificates curl"
      ;;
    docker) if [ "$PLATFORM" = mac ]; then mac_docker_commands; else ubuntu_docker_commands; fi ;;
    docker_access) echo "sudo usermod -aG docker $(id -un)" ;;
    docker_boot) echo "sudo systemctl enable --now docker.service containerd.service" ;;
    toolkit) toolkit_commands ;;
    linker)
      if [ "$PLATFORM" = mac ]; then
        echo "xcode-select --install"
      else
        echo "sudo apt-get update"
        echo "sudo apt-get install -y build-essential"
      fi
      ;;
    rust)
      if has rustup; then
        echo "rustup update stable"
        echo "rustup default stable"
      else
        echo "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh"
      fi
      ;;
    uv) echo "curl -LsSf https://astral.sh/uv/install.sh | sh" ;;
    libomp) echo "brew install libomp" ;;
    engine) echo "uv sync --locked $(engine_extras)" ;;
    gpu_container) echo "docker run --rm --gpus all $TEST_IMAGE nvidia-smi" ;;
    driver_tool)
      echo "sudo apt-get update"
      echo "sudo apt-get install -y ubuntu-drivers-common"
      ;;
    driver) echo "sudo ubuntu-drivers install" ;;
  esac
}

ubuntu_docker_commands() {
  cat <<TEXT
sudo apt-get update
sudo apt-get install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
printf 'Types: deb\nURIs: https://download.docker.com/linux/ubuntu\nSuites: $(os_release VERSION_CODENAME)\nComponents: stable\nArchitectures: amd64\nSigned-By: /etc/apt/keyrings/docker.asc\n' | sudo tee /etc/apt/sources.list.d/docker.sources
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
TEXT
}

mac_docker_commands() {
  cat <<'TEXT'
curl -fL https://desktop.docker.com/mac/main/arm64/Docker.dmg -o ~/Downloads/Docker.dmg
sudo hdiutil attach ~/Downloads/Docker.dmg
sudo /Volumes/Docker/Docker.app/Contents/MacOS/install
sudo hdiutil detach /Volumes/Docker
TEXT
}

toolkit_commands() {
  if ! has nvidia-ctk; then
    cat <<'TEXT'
sudo apt-get update
sudo apt-get install -y --no-install-recommends ca-certificates curl gnupg2
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | sudo gpg --dearmor --yes -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' | sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list
sudo apt-get update
sudo apt-get install -y nvidia-container-toolkit
TEXT
  fi
  echo "sudo nvidia-ctk runtime configure --runtime=docker"
  echo "sudo systemctl restart docker"
}

# ---- 설치 (9.5절) ----

# 이번 부팅의 번호. 모르면 빈 글이다. 드라이버를 깐 뒤 다시 켰는지 알려고 쓴다.
boot_id() { cat "$ROOT/proc/sys/kernel/random/boot_id" 2>/dev/null; }

# done_this_boot <단계>: 이번 부팅에서 그 단계를 마쳤으면 그 시각을 쓴다.
done_this_boot() {
  local boot
  boot=$(boot_id)
  [ -n "$boot" ] && [ -r "$STATE_FILE" ] || return 0
  awk -v step="$1" -v boot="$boot" '$2 == step && $3 == "done" && $4 == boot { found = $1 }
    END { if (found) print found }' "$STATE_FILE"
}

# record <단계> <done|failed>: 한 일을 적는다. 적지 못해도 설치는 계속한다.
record() {
  local stamp
  stamp=$(date +%Y-%m-%dT%H:%M:%S 2>/dev/null)
  mkdir -p "$(dirname "$STATE_FILE")" 2>/dev/null &&
    echo "${stamp:-unknown} $1 $2 $(boot_id)" >>"$STATE_FILE" 2>/dev/null
  return 0
}

# 지난 설치에서 한 일. 없으면 아무것도 쓰지 않는다.
print_history() {
  [ -r "$STATE_FILE" ] || return 0
  echo "지난 설치에서 한 일 ($STATE_FILE):"
  awk '{ printf "  %s %s %s\n", $1, $2, ($3 == "done" ? "마침" : "실패") }' "$STATE_FILE" | tail -n 10
  echo
}

# run_step <단계>: 명령을 한 줄씩 한다. 하나라도 실패하면 멈추고 1이다.
run_step() {
  local line
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    echo "\$ $line"
    if ! (cd "${REPO:-$HOME}" && bash -c "$line"); then
      echo "실패: $line"
      return 1
    fi
  done <<<"$(step_commands "$1")"
}

print_plan() {
  local id admin
  echo "설치할 것이다. 위에서부터 차례로 한다."
  for id in "${PLAN[@]}"; do
    admin=
    step_commands "$id" | grep -q 'sudo ' && admin=" [관리자 권한: sudo가 비밀번호를 물을 수 있다]"
    echo
    echo "# $(step_title "$id")$admin"
    step_warning "$id" | sed 's/^/# 주의: /'
    step_commands "$id" | sed 's/^/  /'
  done
  echo
}

# 동의를 받고 PLAN을 차례로 한다. 끝나면 다시 확인한다.
install_plan() {
  local answer= id
  print_history
  if [ ${#PLAN[@]} -eq 0 ]; then
    print_text
    return
  fi
  print_text_checks
  print_plan
  printf '이대로 할까? [y/N] '
  read -r answer || answer=
  if ! agreed "$answer"; then
    echo "설치하지 않았다."
    INSTALL_FAILED=1
    return
  fi
  # 컨테이너의 GPU 시험은 docker 그룹과 드라이버가 된 뒤에야 계획에 들어오므로 앞 단계와 겹치지 않는다.
  for id in "${PLAN[@]}"; do
    echo
    echo "# $(step_title "$id")"
    if ! run_step "$id"; then
      record "$id" failed
      echo
      echo "여기서 멈췄다. 위의 오류를 고친 뒤 'bash deploy/setup.sh install'을 다시 하면 남은 것부터 한다."
      INSTALL_FAILED=1
      return
    fi
    record "$id" done
    if [ "$id" = linker ] && [ "$PLATFORM" = mac ]; then
      echo
      echo "Xcode Command Line Tools 설치 창에서 설치를 마친 뒤 'bash deploy/setup.sh install'을 다시 하면 남은 것부터 한다."
      INSTALL_FAILED=1
      return
    fi
  done
  echo
  echo "설치를 마쳤다. 다시 확인한다."
  echo
  C_ID=() C_STATUS=() C_DETAIL=() C_ACTION=() PLAN=() RESTART=none GPU_USABLE=0
  check_all
  make_plan
  print_text
  if [ "$RESTART" != none ]; then
    echo
    echo "다시 로그인하거나 다시 켠 뒤 'bash deploy/setup.sh install'을 다시 하면 남은 것부터 한다."
  fi
}

# ---- 출력 ----

is_ready() {
  local status
  for status in "${C_STATUS[@]}"; do
    case $status in missing | action | waiting) return 1 ;; esac
  done
}

mark_of() {
  case $1 in
    ok) echo "[됨]    " ;;
    missing) echo "[없음]  " ;;
    action) echo "[할 일] " ;;
    waiting) echo "[기다림]" ;;
    warning) echo "[주의]  " ;;
    skipped) echo "[-]     " ;;
  esac
}

print_text_checks() {
  local index
  for ((index = 0; index < ${#C_ID[@]}; index++)); do
    echo "$(mark_of "${C_STATUS[index]}") $(title_of "${C_ID[index]}"): ${C_DETAIL[index]}"
    [ -z "${C_ACTION[index]}" ] || echo "          -> ${C_ACTION[index]}"
  done
  echo
}

print_text() {
  local id
  print_text_checks
  if is_ready; then
    echo "모두 준비되었다."
    return
  fi
  if [ ${#PLAN[@]} -gt 0 ]; then
    echo "[없음]을 설치하는 명령이다. 위에서부터 차례로 하고, 끝나면 이 확인을 다시 돌린다."
    echo "'bash deploy/setup.sh install'로 동의하면 이 스크립트가 차례로 한다."
    for id in "${PLAN[@]}"; do
      echo
      echo "# $(step_title "$id")"
      step_warning "$id" | sed 's/^/# 주의: /'
      step_commands "$id"
    done
    echo
  fi
  echo "[할 일]과 [기다림]은 그 줄에 적힌 대로 한다."
}

# 글 하나를 JSON 문자열로 바꾼다.
quote() {
  local tab
  tab=$(printf '\t')
  printf '%s' "$1" | LC_ALL=C tr -d '\000-\010\013-\037' |
    sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e "s/$tab/\\\\t/g" |
    awk 'BEGIN { printf "\"" } { printf "%s%s", (NR > 1 ? "\\n" : ""), $0 } END { printf "\"" }'
}

print_json() {
  local index id line comma= inner ready=false needs_admin
  is_ready && ready=true
  printf '{"version": 1, "platform": "%s", "ready": %s, "restart": "%s",\n "checks": [' \
    "$PLATFORM" "$ready" "$RESTART"
  for ((index = 0; index < ${#C_ID[@]}; index++)); do
    printf '%s\n  {"id": "%s", "status": "%s", "title": %s, "detail": %s, "action": %s}' \
      "$comma" "${C_ID[index]}" "${C_STATUS[index]}" "$(quote "$(title_of "${C_ID[index]}")")" \
      "$(quote "${C_DETAIL[index]}")" "$(quote "${C_ACTION[index]}")"
    comma=,
  done
  printf '],\n "steps": ['
  comma=
  for id in ${PLAN[@]+"${PLAN[@]}"}; do
    needs_admin=false inner=
    printf '%s\n  {"id": "%s", "title": %s, "warning": %s, "commands": [' "$comma" "$id" \
      "$(quote "$(step_title "$id")")" "$(quote "$(step_warning "$id")")"
    while IFS= read -r line; do
      case $line in *"sudo "*) needs_admin=true ;; esac
      printf '%s%s' "$inner" "$(quote "$line")"
      inner=", "
    done <<<"$(step_commands "$id")"
    printf '], "needs_admin": %s}' "$needs_admin"
    comma=,
  done
  printf '],\n "manual_steps": ['
  comma=
  for ((index = 0; index < ${#M_ID[@]}; index++)); do
    needs_admin=false inner=
    printf '%s\n  {"id": "%s", "title": %s, "warning": %s, "commands": [' "$comma" "${M_ID[index]}" \
      "$(quote "${M_TITLE[index]}")" "$(quote "${M_WARNING[index]}")"
    while IFS= read -r line; do
      case $line in *"sudo "*) needs_admin=true ;; esac
      printf '%s%s' "$inner" "$(quote "$line")"
      inner=", "
    done <<<"${M_COMMANDS[index]}"
    printf '], "needs_admin": %s}' "$needs_admin"
    comma=,
  done
  printf '],\n "fill": {"env_file": %s, "create_file": %s, "lines": [' "$(quote "$ENV_FILE")" \
    "$([ "$FILL_COPY" = 1 ] && [ ${#F_NAME[@]} -gt 0 ] && echo true || echo false)"
  comma=
  for ((index = 0; index < ${#F_NAME[@]}; index++)); do
    printf '%s\n  {"name": "%s", "value": %s, "line": %s, "now": %s, "make_dir": %s, "replace": %s}' "$comma" \
      "${F_NAME[index]}" "$(quote "${F_VALUE[index]}")" \
      "$(quote "$(fill_line "${F_NAME[index]}" "${F_VALUE[index]}")")" \
      "$(quote "${F_NOW[index]}")" "$([ "${F_MAKE[index]}" = 1 ] && echo true || echo false)" \
      "$([ "${F_REPLACE[index]}" = 1 ] && echo true || echo false)"
    comma=,
  done
  printf '],\n  "blocked": ['
  comma=
  for ((index = 0; index < ${#F_BAD[@]}; index++)); do
    printf '%s"%s"' "$comma" "${F_BAD[index]}"
    comma=", "
  done
  printf '], "refused": %s}}\n' "$(quote "$FILL_REFUSED")"
}

# ---- 시작 ----

PLATFORM=other RESTART=none GPU_USABLE=0 RECOMMENDED= PLAN=() NEW_FOLDER=
FILL_VALUE= FILL_COPY=0 FILL_MAKE=0 FILL_NOW= INSTALL_FAILED=0
F_NAME=() F_VALUE=() F_NOW=() F_MAKE=() F_REPLACE=() F_BAD=() FILL_REFUSED= M_ID=() M_TITLE=() M_WARNING=() M_COMMANDS=()
if [ "$MODE" = install ] && { [ "$JSON" = 1 ] || [ ! -t 0 ] || [ ! -t 1 ]; }; then
  echo "설치는 사람이 터미널에서 동의해야 한다. 터미널에서 --json 없이 'bash deploy/setup.sh install'을 한다." >&2
  exit 2
fi
check_all
offer_fill
make_plan
if [ "$MODE" = install ]; then
  install_plan
elif [ "$JSON" = 1 ]; then
  print_json
else
  print_text
fi
if [ "$INSTALL_FAILED" = 1 ]; then exit 1; fi
if is_ready; then exit 0; elif [ "$RESTART" != none ]; then exit 3; else exit 1; fi
