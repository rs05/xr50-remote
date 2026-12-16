"""テレビの電源 入 を、SwitchBot ハブの赤外線で送る。

K-55XR50 は省電力まわりの設定によって、待機中に REST API の setPowerStatus（入）を
Illegal State（7）で断る。WoL も受けない。そのときは電源 入 だけをこちらで送る。
標準ライブラリだけで書く。

SwitchBot API v1.1: https://github.com/OpenWonderLabs/SwitchBotAPI
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass

SWITCHBOT_API = "https://api.switch-bot.com"
_DEVICE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class WakeError(Exception):
    """SwitchBot に送れなかった、または設定がおかしい。"""


@dataclass
class SwitchBot:
    """SwitchBot ハブに登録した赤外線のテレビに、電源 入 を送る。"""
    token: str
    secret: str
    device_id: str
    button: str = ""  # 空なら turnOn。学習させたボタン（customize）の名前も書ける
    api: str = SWITCHBOT_API
    timeout: float = 10.0

    def __post_init__(self) -> None:
        if not _DEVICE_ID.fullmatch(self.device_id):
            raise WakeError("SWITCHBOT_DEVICE_ID の形がおかしいです")

    def headers(self) -> dict[str, str]:
        """API v1.1 の認証ヘッダー。sign は token + t + nonce の HMAC-SHA256（base64）。"""
        t = str(int(time.time() * 1000))
        nonce = str(uuid.uuid4())
        sign = base64.b64encode(hmac.new(self.secret.encode(),
                                         (self.token + t + nonce).encode(),
                                         hashlib.sha256).digest()).decode()
        return {"Authorization": self.token, "sign": sign, "t": t, "nonce": nonce,
                "Content-Type": "application/json; charset=utf8"}

    def request(self, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(
            f"{self.api.rstrip('/')}{path}",
            data=json.dumps(body).encode() if body is not None else None,
            method="POST" if body is not None else "GET", headers=self.headers())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as res:
                data = json.loads(res.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise WakeError(f"SwitchBot に送れません（HTTP {e.code}）") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise WakeError(f"SwitchBot に接続できません（{e}）") from None
        except ValueError:
            raise WakeError("SwitchBot の応答が JSON ではありません") from None
        if data.get("statusCode") != 100:
            raise WakeError(f"SwitchBot: {data.get('message')}（{data.get('statusCode')}）")
        return data.get("body") or {}

    def power_on(self) -> None:
        if self.button:
            body = {"command": self.button, "parameter": "default",
                    "commandType": "customize"}
        else:
            body = {"command": "turnOn", "parameter": "default", "commandType": "command"}
        self.request(f"/v1.1/devices/{urllib.parse.quote(self.device_id)}/commands", body)

    def devices(self) -> dict:
        """登録した機器の一覧（読むだけ）。"""
        return self.request("/v1.1/devices")
