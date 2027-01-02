"""실전 서비스가 뜨기 앞에 붙은 자리를 본다: 봇이 실전을 보고 있는지, 목표·계좌 폴더와 키 저장 파일이 모의의 것이 아닌지.

읽기만 한다. 봇의 표시만 봇이 쓴다.

@doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
"""

import json
import os
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from roboframework.secrets.store import SecretError, SecretPaths, SecretStore
from roboframework.services.secret_split import LIVE_ORDER_NAMES
from roboframework.services.targets import another_account
from roboframework.services.telegram_folder import _write_private, read_small_text
from roboframework.trading.accounts import AccountPaths

# 봇이 실전의 텔레그램 폴더에 남기는 표시와, 이만큼 새것이어야 봇이 보고 있는 것으로 치는 시간.
# @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
WATCH_FILE = "bot_watch.json"
# @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
WATCH_KEEP = timedelta(minutes=10)
# 폴더마다 새것부터 이만큼의 날만 본다. 하루하루는 목표 명령과 매매 고리가 다시 본다.
_NEWEST = 5
_BOT_TODO = "봇을 deploy/compose.trading.live-telegram.yaml을 더해 띄우고 1분 뒤에 다시 띄우세요"


def write_watch(telegram_dir: Path, halt_dir: Path, now: datetime) -> None:
    """봇이 이 두 폴더를 보고 있다고 적는다. 정지 파일의 폴더는 이름이 아니라 장치와 inode로 적는다. 못 쓰면 OSError다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    _write_private(telegram_dir / WATCH_FILE, {"at": now.isoformat(), "halt": _folder_id(halt_dir)})


def watch_problem(telegram_dir: Path, halt_dir: Path, now: datetime) -> str | None:
    """봇이 지금 이 두 폴더를 보고 있지 않으면 까닭과 할 일. `/halt`가 닿지 않는 실전을 띄우지 않기 위해서다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    try:
        found = json.loads(read_small_text(telegram_dir / WATCH_FILE))
        at = datetime.fromisoformat(found["at"])
        is_new = abs(now - at) <= WATCH_KEEP
        halt = found["halt"]
    except FileNotFoundError:
        return f"the bot has not said that it watches this live account -> {_BOT_TODO}"
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        return f"{WATCH_FILE} of the bot cannot be read ({type(error).__name__}) -> 그 파일을 지우고, {_BOT_TODO}"
    if not is_new:
        return f"the bot last said that it watches this live account at {at.isoformat()} -> {_BOT_TODO}"
    try:
        mine = _folder_id(halt_dir)
    except OSError as error:
        return f"the folder of the halt file cannot be read ({type(error).__name__}) -> 정지 파일의 폴더의 주인과 권한을 고치세요"
    if halt != mine:
        return (
            "the bot stops another halt folder than this service watches -> 봇과 실전의 설정에서 "
            "ROBOFRAMEWORK_LIVE_HALT_DIR을 같은 곳으로 고치고 둘 다 다시 띄우세요"
        )
    return None


def _folder_id(folder: Path) -> list[int]:
    found = os.stat(folder)
    return [found.st_dev, found.st_ino]


def targets_problem(targets_dir: Path) -> str | None:
    """목표 폴더에 실전의 것이 아닌 목표나 결과가 있으면 까닭과 할 일. 빈 폴더는 괜찮다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    for path in (*_newest(targets_dir), *_newest(targets_dir / "service")):
        if (problem := another_account(path, "live")) is not None:
            return (
                f"the targets folder is not of the live account ({path.name}: {problem}) -> "
                "실전의 설정의 ROBOFRAMEWORK_TARGETS_DIR을 실전만 쓰는 폴더로 고치세요"
            )
    return None


def account_problem(trading_dir: Path) -> str | None:
    """계좌 폴더가 모의의 것이면 까닭과 할 일. 실전의 짝(`account.json`)이 있거나 빈 폴더면 괜찮다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    paths = AccountPaths(trading_dir)
    if os.path.lexists(paths.account_file):
        return None  # 정말 이 계좌의 것인지는 주문 명령이 키와 견준다
    # 첫 받아들이기는 주문 기록보다 `account.json`을 먼저 쓴다.
    signs = [path.name for path in (paths.journal_file, paths.broker_orders_file) if os.path.lexists(path)]
    signs += [path.name for path in _newest(paths.service_days_dir) if another_account(path, "live") is not None]
    if not signs:
        return None
    return (
        f"the account folder has {signs[0]} of a paper account and no {paths.account_file.name} -> "
        "실전의 설정의 ROBOFRAMEWORK_TRADING_DIR을 실전만 쓰는 폴더로 고치세요. 모의의 폴더는 지우거나 고치지 마세요"
    )


def store_problem(environ: Mapping[str, str]) -> str | None:
    """붙은 키 저장 파일에 실전 주문용 셋이 아닌 이름이 있으면 까닭과 할 일. 값은 풀지 않는다. 없거나 못 읽는 파일은 주문 명령이 말한다.

    @doc: knowledge/semantic/design/Deploy.md#13151-띄우기와-끄기
    """
    try:
        names = SecretStore(SecretPaths.from_env(environ)).names()
    except (SecretError, OSError, ValueError, RecursionError):
        return None
    others = sorted(set(names) - set(LIVE_ORDER_NAMES))
    if not others:
        return None
    return (
        f"the secrets file has {len(others)} names that are not for live orders -> split-secrets로 만든 "
        "secrets-trading-live.json(실전 주문용 셋만 든 것)을 ROBOFRAMEWORK_SECRETS_FILE에 적으세요"
    )


def _newest(folder: Path) -> list[Path]:
    try:
        names: Any = sorted((path for path in folder.glob("[0-9]*.json") if path.is_file()), reverse=True)
    except OSError:
        return []
    return names[:_NEWEST]
