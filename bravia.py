"""ソニー ブラビアの REST API（IP制御）を呼ぶ小さなクライアント。

仕様: https://pro-bravia.sony.net/remote-display-control/rest-api/reference
認証は事前共有キー（X-Auth-PSK ヘッダー）。標準ライブラリだけで書く。
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

# ホストの avahi-daemon のソケット。.local の名前（mDNS）はここに聞く。
# Docker のコンテナの中からは mDNS が引けないので、compose.yaml でこのフォルダを渡す。
AVAHI_SOCKET = os.environ.get("AVAHI_SOCKET", "/run/avahi-daemon/socket")
# 引いたアドレスを使い回す秒数。つながらなかったときは待たずに引き直す。
RESOLVE_TTL = 300.0
_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,251}[A-Za-z0-9])?")


class BraviaError(Exception):
    """テレビが error を返した、または通信できなかった。"""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


def resolve_avahi(name: str, path: str = AVAHI_SOCKET, timeout: float = 6.0) -> str:
    """avahi-daemon に .local の名前の IPv4 アドレスを聞く。"""
    if not _NAME.fullmatch(name):
        raise BraviaError(f"ホスト名の形がおかしいです: {name!r}")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(path)
            s.sendall(f"RESOLVE-HOSTNAME-IPV4 {name}\n".encode())
            line = s.makefile(encoding="utf-8").readline().strip()
    except OSError as e:
        raise BraviaError(f"avahi に {name} を聞けません（{e}）") from None
    # 成功: "+ <if> <proto> <name> <addr>"、失敗: "-15 Timeout reached" など
    parts = line.split()
    if line.startswith("+") and len(parts) == 5:
        try:
            return str(ipaddress.IPv4Address(parts[4]))
        except ValueError:
            pass
    raise BraviaError(f"{name} が見つかりません（avahi: {line or '応答なし'}）")


def resolve_host(host: str, avahi_socket: str = AVAHI_SOCKET) -> str:
    """"名前[:ポート]" を "IPv4[:ポート]" にする。IP ならそのまま返す。

    .local は avahi があればそれに聞き、無ければ OS（nss-mdns など）に任せる。
    ほかの名前は OS の名前解決（DNS、/etc/hosts、compose の extra_hosts）で引く。
    """
    if not host or "@" in host or any(c.isspace() or not c.isprintable() for c in host):
        raise BraviaError(f"BRAVIA_HOST の形がおかしいです: {host!r}")
    parsed = urllib.parse.urlsplit(f"//{host}")
    try:
        name, port = parsed.hostname, parsed.port
    except ValueError:
        raise BraviaError(f"BRAVIA_HOST の形がおかしいです: {host!r}") from None
    if not name:
        raise BraviaError(f"BRAVIA_HOST の形がおかしいです: {host!r}")
    try:
        ipaddress.ip_address(name)
        return host
    except ValueError:
        pass
    # urlsplit は小文字にするので、書かれたとおりの綴りに戻す（表示とログのため）
    name = host[:len(name)] if host[:len(name)].lower() == name else name
    if name.lower().endswith(".local") and os.path.exists(avahi_socket):
        addr = resolve_avahi(name, avahi_socket)
    else:
        try:
            addr = socket.getaddrinfo(name, port or 80, socket.AF_INET,
                                      socket.SOCK_STREAM)[0][4][0]
        except OSError as e:
            hint = "（.local の名前は avahi のソケットが要ります。README を見てください）" \
                if name.lower().endswith(".local") else ""
            raise BraviaError(f"テレビの名前 {name} を引けません（{e}）{hint}") from None
    return f"{addr}:{port}" if port else addr


@dataclass
class Bravia:
    host: str
    psk: str = ""
    timeout: float = 3.0
    volume_target: str = "speaker"
    avahi_socket: str = AVAHI_SOCKET

    _id: int = 0
    _addr: str = field(default="", repr=False)
    _addr_until: float = field(default=0.0, repr=False)

    # --- 低レベル ---------------------------------------------------------

    def address(self) -> str:
        """host を IP に引いたもの。しばらく使い回す。"""
        now = time.monotonic()
        if not self._addr or now >= self._addr_until:
            self._addr = resolve_host(self.host, self.avahi_socket)
            self._addr_until = now + RESOLVE_TTL
        return self._addr

    def call(self, service: str, method: str, params: list | None = None,
             version: str = "1.0") -> list[Any]:
        """POST http://<host>/sony/<service> に JSON-RPC を送り result を返す。"""
        self._id += 1
        body = json.dumps({
            "method": method,
            "id": self._id,
            "params": params if params is not None else [],
            "version": version,
        }).encode()
        req = urllib.request.Request(
            f"http://{self.address()}/sony/{service}",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        if self.psk:
            req.add_header("X-Auth-PSK", self.psk)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as res:
                data = json.loads(res.read() or b"{}")
        except urllib.error.HTTPError as e:
            # 認証失敗などは HTTP のエラーでも本文に error が入ることがある
            try:
                data = json.loads(e.read() or b"{}")
            except ValueError:
                raise BraviaError(f"HTTP {e.code}", e.code) from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            self._addr = ""  # アドレスが変わったかもしれないので次は引き直す
            raise BraviaError(f"テレビに接続できません（{e}）") from None
        except ValueError:
            raise BraviaError("テレビの応答が JSON ではありません") from None

        if "error" in data:
            err = data["error"]
            code = err[0] if isinstance(err, list) and err else None
            msg = err[1] if isinstance(err, list) and len(err) > 1 else str(err)
            raise BraviaError(f"{method}: {msg}（{code}）", code)
        return data.get("result", [])

    def send_ircc(self, code: str) -> None:
        """リモコンのボタンを 1 回押す（IRCC）。code は getRemoteControllerInfo の値。"""
        body = (
            '<?xml version="1.0"?>'
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            '<u:X_SendIRCC xmlns:u="urn:schemas-sony-com:service:IRCC:1">'
            f'<IRCCCode>{code}</IRCCCode></u:X_SendIRCC></s:Body></s:Envelope>'
        ).encode()
        req = urllib.request.Request(
            f"http://{self.address()}/sony/ircc", data=body, method="POST",
            headers={"Content-Type": "text/xml; charset=UTF-8",
                     "SOAPACTION": '"urn:schemas-sony-com:service:IRCC:1#X_SendIRCC"'},
        )
        if self.psk:
            req.add_header("X-Auth-PSK", self.psk)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as res:
                res.read()
        except urllib.error.HTTPError as e:
            raise BraviaError(f"ボタンを送れません（HTTP {e.code}）", e.code) from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            self._addr = ""
            raise BraviaError(f"テレビに接続できません（{e}）") from None

    # --- 状態 -------------------------------------------------------------

    def power_status(self) -> str:
        """'active'（オン）か 'standby'（待機）。"""
        return self.call("system", "getPowerStatus")[0]["status"]

    def volume(self) -> dict | None:
        """設定した出力先（既定 speaker）の音量情報。"""
        result = self.call("audio", "getVolumeInformation")
        items = result[0] if result and isinstance(result[0], list) else result
        for item in items:
            if item.get("target") == self.volume_target:
                return item
        return items[0] if items else None

    def inputs(self) -> list[dict]:
        """外部入力の一覧（HDMI など）。v1.1 が無い機種は v1.0 で聞き直す。"""
        try:
            result = self.call("avContent", "getCurrentExternalInputsStatus",
                               version="1.1")
        except BraviaError as e:
            if e.code not in (3, 14, 12):  # 版や方式が未対応
                raise
            result = self.call("avContent", "getCurrentExternalInputsStatus")
        return result[0] if result and isinstance(result[0], list) else result

    def playing(self) -> dict | None:
        """今映している入力。テレビ放送やアプリのときは中身が変わる。"""
        result = self.call("avContent", "getPlayingContentInfo")
        return result[0] if result else None

    def remote_codes(self) -> dict[str, str]:
        """リモコンのボタン名 → IRCC のコード。"""
        result = self.call("system", "getRemoteControllerInfo")
        codes = result[1] if len(result) > 1 else []
        return {c["name"]: c["value"] for c in codes if c.get("name") and c.get("value")}

    def apps(self) -> list[dict]:
        """入っているアプリ（title, uri, icon）。"""
        result = self.call("appControl", "getApplicationList")
        return result[0] if result and isinstance(result[0], list) else result

    def sources(self) -> list[str]:
        """放送の種類（tv:isdbt, tv:isdbbs など）。"""
        result = self.call("avContent", "getSourceList", [{"scheme": "tv"}])
        items = result[0] if result and isinstance(result[0], list) else result
        return [i["source"] for i in items if i.get("source")]

    def channels(self, source: str, limit: int = 500) -> list[dict]:
        """放送局の一覧。一度に返る数に限りがあるので、ずらしながら聞く。"""
        out: list[dict] = []
        while len(out) < limit:
            result = self.call("avContent", "getContentList",
                               [{"uri": source, "stIdx": len(out), "cnt": 100}],
                               version="1.5")
            items = result[0] if result and isinstance(result[0], list) else result
            out.extend(items)
            if len(items) < 100:
                break
        return out

    def power_saving(self) -> str:
        """off / low / high / pictureOff。"""
        return self.call("system", "getPowerSavingMode")[0]["mode"]

    def picture_settings(self) -> list[dict]:
        result = self.call("video", "getPictureQualitySettings", [{"target": ""}])
        return result[0] if result and isinstance(result[0], list) else result

    def sound_settings(self) -> list[dict]:
        result = self.call("audio", "getSoundSettings", [{"target": ""}], version="1.1")
        return result[0] if result and isinstance(result[0], list) else result

    def schedules(self, limit: int = 200) -> list[dict]:
        """録画予約の一覧（読むだけ）。"""
        out: list[dict] = []
        while len(out) < limit:
            try:
                result = self.call("recording", "getScheduleList",
                                   [{"stIdx": len(out), "cnt": 50}], version="1.1")
            except BraviaError as e:
                if e.code not in (3, 14, 12) or out:
                    raise
                result = self.call("recording", "getScheduleList",
                                   [{"stIdx": 0, "cnt": 50}])
            items = result[0] if result and isinstance(result[0], list) else result
            out.extend(items)
            if len(items) < 50:
                break
        return out

    def recording_status(self) -> str:
        return self.call("recording", "getRecordingStatus")[0]["status"]

    # --- 操作 -------------------------------------------------------------

    def set_power(self, on: bool) -> None:
        self.call("system", "setPowerStatus", [{"status": bool(on)}])

    def set_volume(self, volume: str) -> None:
        """volume は "+1" "-1"（相対）か "20"（絶対）。"""
        self.call("audio", "setAudioVolume",
                  [{"target": self.volume_target, "volume": volume, "ui": "on"}],
                  version="1.2")

    def set_mute(self, mute: bool) -> None:
        self.call("audio", "setAudioMute", [{"status": bool(mute)}])

    def set_input(self, uri: str) -> None:
        """外部入力（extInput:）や放送局（tv:）に切り替える。"""
        self.call("avContent", "setPlayContent", [{"uri": uri}])

    def set_app(self, uri: str) -> None:
        self.call("appControl", "setActiveApp", [{"uri": uri}])

    def set_power_saving(self, mode: str) -> None:
        self.call("system", "setPowerSavingMode", [{"mode": mode}])

    def set_picture(self, target: str, value: str) -> None:
        self.call("video", "setPictureQualitySettings",
                  [{"settings": [{"target": target, "value": value}]}])

    def set_sound(self, target: str, value: str) -> None:
        self.call("audio", "setSoundSettings",
                  [{"settings": [{"target": target, "value": value}]}], version="1.1")
