# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""xr50-remote: ソニー BRAVIA K-55XR50 を REST API（IP 制御）で操作するページ。

標準ライブラリだけの小さな Web サーバー。static/ のページを配り、/api/ で
テレビを操作する。ソニーとは関係のない非公式のツール。

    uv run app.py            # http://localhost:8080
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bravia import Bravia, BraviaError  # noqa: E402
from wake import SWITCHBOT_API, SwitchBot, WakeError  # noqa: E402

log = logging.getLogger("xr50-remote")

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
INPUTS_CACHE_SECONDS = 30
LISTS_CACHE_SECONDS = 600  # アプリと放送局の一覧はめったに変わらない

# ページから押せるリモコンのボタン（IRCC）。電源・録画・デモ用などは入れない。
REMOTE_BUTTONS = {
    "Up": "上", "Down": "下", "Left": "左", "Right": "右", "Confirm": "決定",
    "Return": "戻る", "Home": "ホーム", "Options": "オプション",
    "GGuide": "番組表", "Display": "画面表示", "ChannelUp": "チャンネル ＋",
    "ChannelDown": "チャンネル −",
    **{f"Num{n}": str(n) for n in range(1, 10)}, "Num0": "10",
    "Num11": "11", "Num12": "12",
    "Digital": "地デジ", "BS": "BS", "CS": "CS",
    "Blue": "青", "Red": "赤", "Green": "緑", "Yellow": "黄",
    "Ddata": "dデータ", "SubTitle": "字幕",
    "Play": "再生", "Pause": "一時停止", "Stop": "停止",
    "Rewind": "巻戻し", "Forward": "早送り", "Prev": "前", "Next": "次",
}
SOURCE_LABELS = {"tv:isdbt": "地デジ", "tv:isdbbs": "BS", "tv:isdbcs": "CS",
                 "tv:isdbs3bs": "BS4K", "tv:isdbs3cs": "CS4K"}
# 画面だけ消す（音は出る）ときの省電力モード
SCREEN_OFF_MODE = "pictureOff"
# 実機が候補を返さない設定の、受けてよい値（ソニーの API Reference の値）
SOUND_VALUES = {"outputTerminal": ["speaker", "speaker_hdmi", "hdmi", "audioSystem"]}
IRCC_CODE = re.compile(r"[A-Za-z0-9+/]+=*")
# 赤外線の電源ボタンは入/切の切り替えのことがあるので、続けて送らない秒数
WAKE_COOLDOWN = 15.0


def check_setting(items: list[dict], target: str, value, fallback: dict | None = None) -> str:
    """設定の値が、テレビの返した候補か範囲に入っているか確かめて文字列で返す。"""
    item = next((i for i in items if i.get("target") == target), None)
    if item is None or item.get("isAvailable") is False:
        raise ValueError("その設定は今は変えられません")
    value = str(value)
    candidates = item.get("candidate") or []
    choices = [c["value"] for c in candidates if "value" in c]
    ranges = [c for c in candidates if "min" in c and "max" in c]
    if not candidates and fallback and target in fallback:
        choices = fallback[target]
    if choices:
        if value not in choices:
            raise ValueError("設定の値が正しくありません")
        return value
    for r in ranges:
        try:
            n = int(value)
        except ValueError:
            break
        step = int(r.get("step") or 1)
        if r["min"] <= n <= r["max"] and (n - r["min"]) % step == 0:
            return str(n)
    raise ValueError("設定の値が正しくありません")


def secret(name: str) -> str:
    """NAME か NAME_FILE（中身を読む）から秘密の値を取る。"""
    value = os.environ.get(name, "").strip()
    path = os.environ.get(f"{name}_FILE", "").strip()
    if not value and path:
        value = Path(path).read_text(encoding="utf-8").strip()
    return value


class Config:
    def __init__(self) -> None:
        self.listen = os.environ.get("LISTEN_HOST", "0.0.0.0")
        self.port = int(os.environ.get("PORT", "8080"))
        self.tv_name = os.environ.get("TV_NAME", "テレビ")
        host = os.environ.get("BRAVIA_HOST", "").strip()
        self.tv = Bravia(
            host=host,
            psk=secret("BRAVIA_PSK"),
            volume_target=os.environ.get("BRAVIA_VOLUME_TARGET", "speaker"),
        ) if host else None
        # 電源 入 を SwitchBot の赤外線で送るとき（3 つそろったときだけ）
        self.switchbot: SwitchBot | None = None
        self.switchbot_error = ""
        sb = {k: secret(f"SWITCHBOT_{k}") for k in ("TOKEN", "SECRET")}
        sb["DEVICE_ID"] = os.environ.get("SWITCHBOT_DEVICE_ID", "").strip()
        missing = [f"SWITCHBOT_{k}" for k, v in sb.items() if not v]
        if missing and len(missing) < len(sb):
            self.switchbot_error = f"{', '.join(missing)} が未設定なので SwitchBot は使いません"
        elif not missing:
            try:
                self.switchbot = SwitchBot(
                    token=sb["TOKEN"], secret=sb["SECRET"], device_id=sb["DEVICE_ID"],
                    button=os.environ.get("SWITCHBOT_BUTTON", "").strip(),
                    api=os.environ.get("SWITCHBOT_API_URL", "").strip() or SWITCHBOT_API)
            except WakeError as e:
                self.switchbot_error = str(e)


class App:
    def __init__(self, config: Config):
        self.config = config
        self.tv_lock = threading.Lock()  # テレビへは一度に1つずつ送る
        self._inputs: list[dict] = []
        self._inputs_at = 0.0
        self._remote: dict[str, str] = {}
        self._apps: list[dict] = []
        self._apps_at = 0.0
        self._channels: list[dict] = []
        self._channels_at = 0.0
        self._saving_before = "off"  # 画面を消す前の省電力モード
        self.wake_lock = threading.Lock()
        self._woke_at = -WAKE_COOLDOWN

    # --- テレビ ------------------------------------------------------------

    def tv_status(self) -> dict:
        tv = self.config.tv
        status: dict = {"name": self.config.tv_name, "power": None,
                        "volume": None, "mute": None, "maxVolume": None,
                        "inputs": [], "current": None, "screenOff": None,
                        "switchbot": self.config.switchbot is not None,
                        "errors": []}
        with self.tv_lock:
            try:
                status["power"] = tv.power_status()
            except BraviaError as e:
                if not self.config.switchbot:
                    # SwitchBot で入れるときは、待機中につながらなくてもエラーにしない
                    status["errors"].append(str(e))
                return status
            if status["power"] != "active":
                # 待機中は音量や入力を聞くとエラーになる機種があるので聞かない
                status["inputs"] = self._inputs
                return status
            try:
                v = tv.volume()
                if v:
                    status.update(volume=v.get("volume"), mute=v.get("mute"),
                                  maxVolume=v.get("maxVolume"))
            except BraviaError as e:
                status["errors"].append(str(e))
            try:
                if time.monotonic() - self._inputs_at > INPUTS_CACHE_SECONDS:
                    self._inputs = [
                        {"uri": i.get("uri"),
                         "label": i.get("label") or i.get("title") or i.get("uri"),
                         "title": i.get("title")}
                        for i in tv.inputs() if i.get("uri")
                    ]
                    self._inputs_at = time.monotonic()
                status["inputs"] = self._inputs
            except BraviaError as e:
                status["errors"].append(str(e))
            try:
                playing = tv.playing()
                if playing:
                    status["current"] = {
                        k: playing.get(k) for k in
                        ("uri", "title", "source", "dispNum", "programTitle",
                         "startDateTime", "durationSec")}
            except BraviaError:
                # テレビ放送やアプリ表示中は入力を返さない機種があるので、エラーにしない
                pass
            try:
                status["screenOff"] = tv.power_saving() == SCREEN_OFF_MODE
            except BraviaError:
                pass
        return status

    def _remote_codes(self) -> dict[str, str]:
        if not self._remote:
            self._remote = self.config.tv.remote_codes()
        return self._remote

    def _app_list(self) -> list[dict]:
        if not self._apps or time.monotonic() - self._apps_at > LISTS_CACHE_SECONDS:
            self._apps = [{"title": a.get("title") or a["uri"], "uri": a["uri"]}
                          for a in self.config.tv.apps() if a.get("uri")]
            self._apps_at = time.monotonic()
        return self._apps

    def _channel_list(self) -> list[dict]:
        if not self._channels or time.monotonic() - self._channels_at > LISTS_CACHE_SECONDS:
            groups = []
            for source in self.config.tv.sources():
                items = [
                    {"uri": c["uri"], "title": c.get("title") or c["uri"],
                     "dispNum": c.get("dispNum")}
                    for c in self.config.tv.channels(source)
                    if str(c.get("uri", "")).startswith("tv:")
                    and (c.get("visibility") or {}).get("channelSurfing") != "invisible"
                ]
                if items:
                    groups.append({"source": source,
                                   "label": SOURCE_LABELS.get(source, source),
                                   "channels": items})
            self._channels = groups
            self._channels_at = time.monotonic()
        return self._channels

    def tv_info(self, what: str) -> dict:
        """ページが開いたときに読む一覧（読むだけ）。"""
        tv = self.config.tv
        with self.tv_lock:
            if what == "remote":
                codes = self._remote_codes()
                return {"buttons": [{"name": n, "label": label}
                                    for n, label in REMOTE_BUTTONS.items() if n in codes]}
            if what == "apps":
                return {"apps": self._app_list()}
            if what == "channels":
                return {"sources": self._channel_list()}
            if what == "settings":
                out: dict = {"picture": [], "sound": [], "errors": []}
                for key, get in (("picture", tv.picture_settings),
                                 ("sound", tv.sound_settings)):
                    try:
                        out[key] = [
                            {k: i.get(k) for k in
                             ("target", "currentValue", "isAvailable", "candidate")}
                            for i in get()]
                    except BraviaError as e:
                        out["errors"].append(str(e))
                for item in out["sound"]:
                    if not item.get("candidate") and item["target"] in SOUND_VALUES:
                        item["candidate"] = [{"value": v} for v in SOUND_VALUES[item["target"]]]
                return out
            if what == "recordings":
                out = {"status": None, "schedules": [], "errors": []}
                try:
                    out["status"] = tv.recording_status()
                except BraviaError as e:
                    out["errors"].append(str(e))
                try:
                    out["schedules"] = [
                        {k: i.get(k) for k in
                         ("title", "channelName", "startDateTime", "durationSec",
                          "repeatType", "recordingStatus", "overlapStatus")}
                        for i in tv.schedules()]
                except BraviaError as e:
                    out["errors"].append(str(e))
                return out
        raise LookupError(what)

    def wake_tv(self) -> bool:
        """SwitchBot の赤外線で電源を入れる。送らなかったときは False。"""
        with self.wake_lock:
            with self.tv_lock:
                try:
                    power = self.config.tv.power_status()
                except BraviaError:
                    power = None  # つながらないのは待機中だからと見なす
            if power == "active":
                return False  # もうついている（赤外線だと切れてしまうことがある）
            if time.monotonic() - self._woke_at < WAKE_COOLDOWN:
                return False  # 二度押しで切れないように
            self.config.switchbot.power_on()  # SwitchBot は tv_lock の外で送る
            self._woke_at = time.monotonic()
            return True

    def tv_action(self, action: str, body: dict) -> None:
        tv = self.config.tv
        if action == "power" and body.get("on") is True and self.config.switchbot:
            # 待機中のテレビは REST API の入を断るので、赤外線で送る
            sent = self.wake_tv()
            log.info("電源 入（SwitchBot）: %s", "送信" if sent else "オンか送信直後なので送らず")
            return
        with self.tv_lock:
            if action == "power":
                tv.set_power(bool(body.get("on")))
            elif action == "volume":
                step = body.get("step")
                level = body.get("level")
                if step in (1, -1, "+1", "-1"):
                    tv.set_volume(f"{int(step):+d}")
                elif isinstance(level, int) and 0 <= level <= 100:
                    tv.set_volume(str(level))
                else:
                    raise ValueError("音量の指定が正しくありません")
            elif action == "mute":
                tv.set_mute(bool(body.get("mute")))
            elif action == "input":
                uri = str(body.get("uri", ""))
                if not uri.startswith("extInput:"):
                    raise ValueError("入力の指定が正しくありません")
                tv.set_input(uri)
            elif action == "remote":
                name = str(body.get("button", ""))
                code = self._remote_codes().get(name) if name in REMOTE_BUTTONS else None
                if not code or not IRCC_CODE.fullmatch(code):
                    raise ValueError("ボタンの指定が正しくありません")
                tv.send_ircc(code)
            elif action == "app":
                uri = str(body.get("uri", ""))
                if not any(a["uri"] == uri for a in self._app_list()):
                    raise ValueError("アプリの指定が正しくありません")
                tv.set_app(uri)
            elif action == "channel":
                uri = str(body.get("uri", ""))
                if not uri.startswith("tv:") or not any(
                        c["uri"] == uri for g in self._channel_list() for c in g["channels"]):
                    raise ValueError("チャンネルの指定が正しくありません")
                tv.set_input(uri)
            elif action == "screen":
                off = body.get("off")
                if not isinstance(off, bool):
                    raise ValueError("画面の指定が正しくありません")
                now = tv.power_saving()
                if off and now != SCREEN_OFF_MODE:
                    self._saving_before = now
                    tv.set_power_saving(SCREEN_OFF_MODE)
                elif not off and now == SCREEN_OFF_MODE:
                    tv.set_power_saving(self._saving_before)
            elif action == "picture":
                target = str(body.get("target", ""))
                value = check_setting(tv.picture_settings(), target, body.get("value"))
                tv.set_picture(target, value)
            elif action == "sound":
                target = str(body.get("target", ""))
                value = check_setting(tv.sound_settings(), target, body.get("value"),
                                      SOUND_VALUES)
                tv.set_sound(target, value)
            else:
                raise LookupError(action)


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "xr50-remote"

        def log_message(self, fmt, *args):  # 標準のアクセスログは出さない
            log.debug("%s - %s", self.address_string(), fmt % args)

        def send_json(self, data, status=HTTPStatus.OK):
            body = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def error_json(self, message, status=HTTPStatus.BAD_REQUEST):
            self.send_json({"ok": False, "error": message}, status)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/healthz":
                return self.send_json({"ok": True})
            if path == "/api/config":
                return self.send_json({
                    "tv": app.config.tv is not None,
                    "tvName": app.config.tv_name,
                })
            if path == "/api/tv/status":
                if not app.config.tv:
                    return self.error_json("BRAVIA_HOST が設定されていません",
                                           HTTPStatus.NOT_FOUND)
                return self.send_json(app.tv_status())
            if path in ("/api/tv/remote", "/api/tv/apps", "/api/tv/channels",
                        "/api/tv/settings", "/api/tv/recordings"):
                if not app.config.tv:
                    return self.error_json("BRAVIA_HOST が設定されていません",
                                           HTTPStatus.NOT_FOUND)
                try:
                    return self.send_json(app.tv_info(path.removeprefix("/api/tv/")))
                except BraviaError as e:
                    return self.error_json(str(e), HTTPStatus.BAD_GATEWAY)
            if path in STATIC_FILES:
                name, ctype = STATIC_FILES[path]
                body = (STATIC_DIR / name).read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(body)
                return
            self.error_json("見つかりません", HTTPStatus.NOT_FOUND)

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            # JSON 以外は受けない。ほかのサイトのフォームから勝手に送らせないため
            # （JSON の POST はブラウザが事前確認をし、このサーバーは許可しない）。
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return self.error_json("Content-Type は application/json にしてください",
                                       HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 10_000)
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self.error_json("JSON が読めません")

            if path.startswith("/api/tv/"):
                if not app.config.tv:
                    return self.error_json("BRAVIA_HOST が設定されていません",
                                           HTTPStatus.NOT_FOUND)
                action = path.removeprefix("/api/tv/")
                try:
                    app.tv_action(action, body)
                except LookupError:
                    return self.error_json("見つかりません", HTTPStatus.NOT_FOUND)
                except ValueError as e:
                    return self.error_json(str(e))
                except (BraviaError, WakeError) as e:
                    log.warning("テレビの操作に失敗: %s %s", action, e)
                    return self.error_json(str(e), HTTPStatus.BAD_GATEWAY)
                log.info("テレビ: %s %s", action, json.dumps(body, ensure_ascii=False))
                return self.send_json({"ok": True})

            self.error_json("見つかりません", HTTPStatus.NOT_FOUND)

    return Handler


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(message)s")
    config = Config()
    if not config.tv:
        log.warning("BRAVIA_HOST が未設定なので、テレビの欄は出ません")
    elif not config.tv.psk:
        log.warning("BRAVIA_PSK が未設定です。操作は 403 になります")
    if config.switchbot_error:
        log.warning("電源 入: %s", config.switchbot_error)
    if config.tv and config.switchbot:
        log.info("電源 入 は SwitchBot（赤外線）で送ります")
    if config.tv:
        try:
            log.info("テレビ: %s → %s", config.tv.host, config.tv.address())
        except BraviaError as e:
            log.warning("テレビ: %s（あとで引き直します）", e)
    server = ThreadingHTTPServer((config.listen, config.port), make_handler(App(config)))
    log.info("http://%s:%d で待ち受けます", config.listen, config.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
