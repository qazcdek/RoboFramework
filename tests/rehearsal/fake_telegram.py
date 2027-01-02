"""연습용 가짜 텔레그램. 봇이 보낸 글을 장부에 적고, 정한 때에 사용자가 쓴 것처럼 글과 버튼을 보낸다. 밖으로 연결하지 않는다.

@doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
"""

import json
import re
import sys
from collections.abc import Mapping
from typing import Any

from practice_http import Answer, App, Call, Request, is_count, need, now, only_keys, run, safe_path

_METHODS = frozenset({"getUpdates", "sendMessage", "editMessageText", "answerCallbackQuery"})
_TEXT_LIMIT = 4096
_ESCAPED = re.compile(r"\\([\\_*\[\]()~`>#+\-=|{}.!])")
_CHOICES = {"approve": "a:", "reject": "r:"}


class FakeTelegram(App):
    """연습용 가짜 텔레그램 서버.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """

    name = "telegram"
    host = "api.telegram.org"
    calls = frozenset({"any"}) | _METHODS
    own_faults = {
        "say": {"text", "after_seconds", "other_chat"},
        "press": {"choice", "request", "after_seconds"},
    }

    def __init__(self, config: Mapping[str, Any]) -> None:
        config = only_keys(config, {"bot_token", "chat_id", "faults"}, "the config", {"bot_token", "chat_id"})
        # 진짜 봇의 토큰으로는 시작하지 않는다.
        need(isinstance(config["bot_token"], str) and "PRACTICE" in config["bot_token"], "bot_token must contain PRACTICE")
        need(is_count(config["chat_id"], 1), "chat_id must be a positive number")
        self._token, self._chat = config["bot_token"], config["chat_id"]
        for fault in config.get("faults", []) if isinstance(config.get("faults", []), list) else []:
            if isinstance(fault, dict) and fault.get("do") in self.own_faults:
                name = fault.get("name")
                need((fault.get("when") or {}).get("call") == "getUpdates", f"{name}: the user acts at getUpdates")
                need(is_count(fault.get("after_seconds", 0)), f"{name}: after_seconds must be whole seconds")
                if fault["do"] == "say":
                    need(isinstance(fault.get("text"), str) and fault["text"].strip(), f"{name}: say needs a text")
                    need(type(fault.get("other_chat", False)) is bool, f"{name}: other_chat is true or false")
                else:
                    need(fault.get("choice") in _CHOICES, f"{name}: choice is approve or reject")
                    need(isinstance(fault.get("request"), str), f"{name}: press needs the start of a request id")
        self.state = {"next_update": 1, "next_message": 1, "updates": [], "messages": {}, "queries": []}

    @property
    def secrets(self) -> tuple[str, ...]:
        """봇의 토큰."""
        return (self._token,)

    def read(self, request: Request) -> Call:
        """`/bot<토큰>/<메서드>`를 알아본다. 토큰은 맞는지만 적는다."""
        found = re.fullmatch(r"/bot([^/]+)/([A-Za-z]+)", request.target)
        method = found[2] if found and found[2] in _METHODS else None
        if found is None or method is None or request.method != "POST":
            path = re.sub(r"^/bot[^/]*", "/bot***", request.path)
            return Call(("any",), {"path": safe_path(path), "call": None}, unexpected="not in the table")
        record: dict[str, Any] = {"path": f"/bot***/{method}", "call": method}
        record["token"] = "match" if found[1] == self._token else "other"
        call = Call(("any", method), record, data={"name": method, "is_query": method == "getUpdates"})
        try:
            fields = json.loads(request.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            fields = None
        if not isinstance(fields, dict):
            call.unexpected = "the body is not a JSON object"
            return call
        call.data["fields"] = fields
        if method in ("sendMessage", "editMessageText"):
            text = fields.get("text")
            text = text if isinstance(text, str) else ""
            shown = _ESCAPED.sub(r"\1", text) if fields.get("parse_mode") == "MarkdownV2" else text
            call.data["shown"] = shown
            buttons = _buttons(fields)
            call.data["buttons"] = buttons
            call.data["prefix"] = next((button["data"].partition(":")[2] for button in buttons), "")
            record["message"] = {
                "chat": "match" if fields.get("chat_id") == self._chat else "other",
                "text": shown,
                "buttons": buttons,
            }
        return call

    def can_change(self, fault: Mapping[str, Any]) -> bool:
        """누를 버튼이 아직 없으면 기다린다."""
        return fault["do"] != "press" or self._target(fault) is not None

    def _target(self, fault: Mapping[str, Any]) -> tuple[str, str] | None:
        """(메시지 번호, 버튼의 값). 가장 새 메시지부터 본다."""
        start = _CHOICES[fault["choice"]] + fault["request"]
        for number, message in sorted(self.state["messages"].items(), key=lambda item: -int(item[0])):
            for data in message["buttons"]:
                if data.startswith(start):
                    return number, data
        return None

    def change(self, fault: Mapping[str, Any], call: Call | None) -> None:
        """사용자가 글을 쓰거나 버튼을 누른다. after_seconds 뒤에 봇에게 보인다."""
        at = now()
        chat = self._chat + 1 if fault.get("other_chat") else self._chat
        number = self.state["next_update"]
        self.state["next_update"] += 1
        update: dict[str, Any] = {"update_id": number}
        queued: dict[str, Any] = {"due": at.timestamp() + fault.get("after_seconds", 0), "update": update}
        user = {"id": chat, "is_bot": False, "first_name": "연습"}
        if fault["do"] == "say":
            message = {**self._message(self._new_message(), fault["text"], chat), "from": user}
            if fault["text"].startswith("/"):
                message["entities"] = [{"offset": 0, "length": len(fault["text"].split()[0]), "type": "bot_command"}]
            update["message"] = message
        else:
            target = self._target(fault)
            assert target is not None
            message = self._message(int(target[0]), self.state["messages"][target[0]]["text"], chat)
            query = f"practice-{number}"
            self.state["queries"].append(query)
            update["callback_query"] = {
                "id": query,
                "from": user,
                "message": message,
                "chat_instance": "practice",
                "data": target[1],
            }
            queued["press"] = {
                "fault": fault["name"],
                "at": at.isoformat(timespec="milliseconds"),
                "request_id": target[1].partition(":")[2],
                "choice": fault["choice"],
                "update_id": number,
                "chat": "match" if chat == self._chat else "other",
            }
        self.state["updates"].append(queued)

    def wait_seconds(self, call: Call) -> float:
        """긴 폴링의 기다리는 초."""
        fields = call.data["fields"]
        if call.data["name"] != "getUpdates" or call.record["token"] != "match" or type(fields.get("offset", 0)) is not int:
            return 0
        seconds = fields.get("timeout", 0)
        return min(seconds, 50) if type(seconds) is int else 0

    def is_ready(self, call: Call) -> bool:
        """보낼 업데이트가 있는가."""
        return bool(self._waiting(call))

    def _waiting(self, call: Call) -> list[dict[str, Any]]:
        offset = call.data["fields"].get("offset", 0)
        at = now().timestamp()
        due = [item for item in self.state["updates"] if item["due"] <= at]
        return due[offset:] if offset < 0 else [item for item in due if item["update"]["update_id"] >= offset]

    def answer(self, call: Call) -> Answer:
        """메서드마다 답한다.

        @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
        """
        if call.record["token"] != "match":
            return self.refusal(call, code="401", message="Unauthorized", status=401)
        fields, name = call.data["fields"], call.data["name"]
        if name == "getUpdates":
            if type(fields.get("offset", 0)) is not int:
                return self.refusal(call, code="400", message="Bad Request: invalid offset", status=400)
            waiting = self._waiting(call)
            updates = [item["update"] for item in waiting]
            first = updates[0]["update_id"] if updates and fields.get("offset", 0) < 0 else fields.get("offset", 0)
            # 물은 위치 앞의 것은 봇이 받은 것이라 지운다.
            self.state["updates"] = [item for item in self.state["updates"] if item["update"]["update_id"] >= first]
            call.record["updates"] = [update["update_id"] for update in updates]
            presses = [item["press"] for item in waiting if "press" in item]
            return Answer({"ok": True, "result": updates}, reply_record={"presses": presses} if presses else {})
        if name == "answerCallbackQuery":
            if fields.get("callback_query_id") not in self.state["queries"]:
                return self.refusal(call, code="400", message="Bad Request: query is too old", status=400)
            self.state["queries"].remove(fields["callback_query_id"])
            return Answer({"ok": True, "result": True})
        shown = call.data["shown"]
        if fields.get("chat_id") != self._chat:
            return self.refusal(call, code="400", message="Bad Request: chat not found", status=400)
        if not shown.strip():
            return self.refusal(call, code="400", message="Bad Request: message text is empty", status=400)
        if len(shown.encode("utf-16-le", "surrogatepass")) // 2 > _TEXT_LIMIT:
            return self.refusal(call, code="400", message="Bad Request: message is too long", status=400)
        if name == "sendMessage":
            number = self._new_message()
        else:
            number = fields.get("message_id") if type(fields.get("message_id")) is int else 0
            if str(number) not in self.state["messages"]:
                return self.refusal(call, code="400", message="Bad Request: message to edit not found", status=400)
        self.state["messages"][str(number)] = {"text": shown, "buttons": [button["data"] for button in call.data["buttons"]]}
        call.record["message"]["message_id"] = number
        return Answer({"ok": True, "result": self._message(number, shown, self._chat)})

    def refusal(self, call: Call, *, code: str, message: str, status: int) -> Answer:
        """ok가 거짓인 답."""
        number = int(code) if code.isdigit() else status
        return Answer({"ok": False, "error_code": number, "description": message}, kind="refused", status=status, code=code)

    def shortcut(self, kind: str, call: Call) -> Answer:
        """429와 401."""
        if kind == "token_rejected":
            return self.refusal(call, code="401", message="Unauthorized", status=401)
        answer = self.refusal(call, code="429", message="Too Many Requests: retry after 1", status=429)
        answer.payload["parameters"] = {"retry_after": 1}
        return answer

    def _new_message(self) -> int:
        number = self.state["next_message"]
        self.state["next_message"] += 1
        return int(number)

    def _message(self, number: int, text: str, chat: int) -> dict[str, Any]:
        return {"message_id": number, "date": int(now().timestamp()), "chat": {"id": chat, "type": "private"}, "text": text}


def _buttons(fields: Mapping[str, Any]) -> list[dict[str, str]]:
    markup = fields.get("reply_markup")
    rows = markup.get("inline_keyboard") if isinstance(markup, dict) else None
    cells = [cell for row in rows if isinstance(row, list) for cell in row] if isinstance(rows, list) else []
    return [
        {"text": str(cell.get("text", "")), "data": str(cell.get("callback_data", ""))} for cell in cells if isinstance(cell, dict)
    ]


if __name__ == "__main__":
    sys.exit(run(FakeTelegram))
