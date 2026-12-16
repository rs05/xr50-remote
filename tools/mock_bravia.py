# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""偽のブラビア（REST API）。実機が無いところで app.py を試すためのもの。

    uv run tools/mock_bravia.py --port 8099 --psk 1234
    BRAVIA_HOST=127.0.0.1:8099 BRAVIA_PSK=1234 uv run app.py

返す形はソニーの API Reference の例に合わせている。待機中は音量と入力の
問い合わせにエラーを返す（実機でもそうなる機種があるため）。
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

AUTH = {  # メソッドごとの認証レベル（API Reference より）
    "getPowerStatus": "none", "setPowerStatus": "generic",
    "getVolumeInformation": "none", "setAudioVolume": "generic",
    "setAudioMute": "generic", "getCurrentExternalInputsStatus": "none",
    "setPlayContent": "generic", "getPlayingContentInfo": "private",
    "getRemoteControllerInfo": "none", "getApplicationList": "private",
    "setActiveApp": "generic", "getSourceList": "none", "getContentList": "private",
    "getPowerSavingMode": "none", "setPowerSavingMode": "generic",
    "getPictureQualitySettings": "generic", "setPictureQualitySettings": "generic",
    "getSoundSettings": "generic", "setSoundSettings": "generic",
    "getScheduleList": "private", "getRecordingStatus": "private",
}
# 実機（K-55XR50）が返した形に合わせた見本
BUTTONS = {"Up": "AAAAAQAAAAEAAAB0Aw==", "Down": "AAAAAQAAAAEAAAB1Aw==",
           "Confirm": "AAAAAQAAAAEAAABlAw==", "Home": "AAAAAQAAAAEAAABgAw==",
           "Return": "AAAAAgAAAJcAAAAjAw==", "TvPower": "AAAAAQAAAAEAAAAVAw==",
           "Rec": "AAAAAgAAAJcAAAAgAw=="}
APPS = [{"title": "YouTube", "uri": "com.sony.dtv.youtube", "icon": ""},
        {"title": "Netflix", "uri": "com.sony.dtv.netflix", "icon": ""}]
CHANNELS = {
    "tv:isdbt": [{"uri": f"tv:isdbt?trip=1.1.{n}&srvName=局{n}", "title": f"局{n}",
                  "dispNum": f"0{n}1", "visibility": {"channelSurfing": "visible"}}
                 for n in range(1, 4)]
    + [{"uri": "tv:isdbt?trip=9.9.9&srvName=隠し", "title": "隠し", "dispNum": "999",
        "visibility": {"channelSurfing": "invisible"}}],
    "tv:isdbbs": [{"uri": f"tv:isdbbs?trip=4.{n}.{n}&srvName=BS{n}", "title": f"BS{n}",
                   "dispNum": f"{n}01"} for n in range(1, 151)],
}


class TV:
    def __init__(self):
        self.power = "standby"
        # True にすると実機のまねをする: 待機中に入を送ると Illegal State（7）で断る
        self.refuse_power_on = False
        self.volume = 12
        self.mute = False
        self.uri = "extInput:hdmi?port=1"
        self.inputs = [
            {"uri": f"extInput:hdmi?port={n}", "title": f"HDMI {n}",
             "label": label, "connection": n in (1, 2), "icon": "meta:hdmi",
             "status": "true" if n in (1, 2) else ""}
            for n, label in [(1, "レコーダー"), (2, ""), (3, ""), (4, "")]
        ]
        self.saving = "low"
        self.picture = {"brightness": "35", "pictureMode": "standard"}
        self.sound = {"outputTerminal": "speaker"}
        self.ircc: list[str] = []
        self.calls: list[tuple[str, list]] = []


def make_handler(tv: TV, psk: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, req_id, result=None, error=None, status=200):
            data = {"id": req_id}
            if error:
                data["error"] = list(error)
            else:
                data["result"] = result if result is not None else []
            body = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.path == "/sony/ircc":
                if self.headers.get("X-Auth-PSK") != psk:
                    return self.reply(None, error=(403, "Forbidden"), status=403)
                code = self.rfile.read(int(self.headers["Content-Length"])).decode()
                code = code.split("<IRCCCode>")[1].split("</IRCCCode>")[0]
                tv.ircc.append(code)
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method, params, rid = req["method"], req.get("params", []), req.get("id")
            service = self.path.removeprefix("/sony/")
            tv.calls.append((method, params))
            level = AUTH.get(method)
            if level is None:
                return self.reply(rid, error=(12, "No Such Method"))
            if level != "none" and self.headers.get("X-Auth-PSK") != psk:
                return self.reply(rid, error=(403, "Forbidden"), status=403)
            p = params[0] if params else {}
            standby = tv.power != "active"

            if service == "system" and method == "getPowerStatus":
                return self.reply(rid, [{"status": tv.power}])
            if service == "system" and method == "setPowerStatus":
                if p.get("status") and tv.refuse_power_on:
                    return self.reply(rid, error=(7, "Illegal State"))
                tv.power = "active" if p.get("status") else "standby"
                return self.reply(rid, [])
            if service == "audio" and method == "getVolumeInformation":
                if standby:
                    return self.reply(rid, error=(40005, "Display Is Turned off"))
                return self.reply(rid, [[
                    {"target": "speaker", "volume": tv.volume, "mute": tv.mute,
                     "maxVolume": 100, "minVolume": 0},
                ]])
            if service == "audio" and method == "setAudioVolume":
                if req.get("version") != "1.2":
                    return self.reply(rid, error=(14, "Unsupported Version"))
                if p.get("target") != "speaker":
                    return self.reply(rid, error=(40800, "target not supported"))
                v = p["volume"]
                new = tv.volume + int(v) if v[:1] in "+-" else int(v)
                if not 0 <= new <= 100:
                    return self.reply(rid, error=(40801, "Volume is out of range"))
                tv.volume = new
                return self.reply(rid, [])
            if service == "audio" and method == "setAudioMute":
                tv.mute = bool(p.get("status"))
                return self.reply(rid, [0])
            if service == "avContent" and method == "getCurrentExternalInputsStatus":
                if standby:
                    return self.reply(rid, error=(7, "Illegal State"))
                return self.reply(rid, [tv.inputs])
            channels = [c for cs in CHANNELS.values() for c in cs]
            if service == "avContent" and method == "setPlayContent":
                if not any(i["uri"] == p.get("uri") for i in tv.inputs + channels):
                    return self.reply(rid, error=(41001, "Content does not exist"))
                tv.uri = p["uri"]
                return self.reply(rid, [])
            if service == "avContent" and method == "getPlayingContentInfo":
                if standby:
                    return self.reply(rid, error=(7, "Illegal State"))
                ch = next((c for c in channels if c["uri"] == tv.uri), None)
                if ch:
                    return self.reply(rid, [{
                        "uri": ch["uri"], "source": ch["uri"].split("?")[0],
                        "title": ch["title"], "dispNum": ch["dispNum"],
                        "programTitle": "ニュース", "startDateTime": "2026-12-14T20:45:00+0900",
                        "durationSec": 900}])
                title = next(i["title"] for i in tv.inputs if i["uri"] == tv.uri)
                return self.reply(rid, [{"uri": tv.uri, "source": "extInput:hdmi",
                                         "title": title}])
            if service == "system" and method == "getRemoteControllerInfo":
                return self.reply(rid, [{"bundled": True, "type": "-"},
                                        [{"name": k, "value": v} for k, v in BUTTONS.items()]])
            if service == "appControl" and method == "getApplicationList":
                return self.reply(rid, [APPS])
            if service == "appControl" and method == "setActiveApp":
                tv.uri = p.get("uri")
                return self.reply(rid, [])
            if service == "avContent" and method == "getSourceList":
                return self.reply(rid, [[{"source": s} for s in CHANNELS]])
            if service == "avContent" and method == "getContentList":
                if req.get("version") != "1.5":
                    return self.reply(rid, error=(14, "Unsupported Version"))
                items = CHANNELS.get(p.get("uri"), [])
                st, cnt = p.get("stIdx", 0), p.get("cnt", 50)
                return self.reply(rid, [items[st:st + cnt]])
            if service == "system" and method == "getPowerSavingMode":
                return self.reply(rid, [{"mode": tv.saving}])
            if service == "system" and method == "setPowerSavingMode":
                tv.saving = p["mode"]
                return self.reply(rid, [])
            if service == "video" and method == "getPictureQualitySettings":
                return self.reply(rid, [[
                    {"target": "brightness", "currentValue": tv.picture["brightness"],
                     "isAvailable": True, "candidate": [{"max": 50, "min": 0, "step": 1}]},
                    {"target": "pictureMode", "currentValue": tv.picture["pictureMode"],
                     "isAvailable": True,
                     "candidate": [{"value": "standard"}, {"value": "vivid"}]},
                    {"target": "hdrMode", "currentValue": "auto", "isAvailable": False,
                     "candidate": [{"value": "auto"}, {"value": "off"}]},
                ]])
            if service == "video" and method == "setPictureQualitySettings":
                for item in p["settings"]:
                    tv.picture[item["target"]] = item["value"]
                return self.reply(rid, [])
            if service == "audio" and method == "getSoundSettings":
                return self.reply(rid, [[{"target": k, "currentValue": v}
                                         for k, v in tv.sound.items()]])
            if service == "audio" and method == "setSoundSettings":
                for item in p["settings"]:
                    tv.sound[item["target"]] = item["value"]
                return self.reply(rid, [])
            if service == "recording" and method == "getRecordingStatus":
                return self.reply(rid, [{"status": "notStarted"}])
            if service == "recording" and method == "getScheduleList":
                return self.reply(rid, [[{
                    "id": "1", "type": "", "uri": CHANNELS["tv:isdbt"][0]["uri"],
                    "title": "ドラマ", "channelName": "局1",
                    "startDateTime": "2026-12-15T21:00:00+0900", "durationSec": 3600,
                    "repeatType": "weekly", "overlapStatus": "notOverlapped",
                    "recordingStatus": "notStarted", "quality": "DR"}]])
            return self.reply(rid, error=(12, "No Such Method"))

    return Handler


def serve(port: int, psk: str, tv: TV | None = None) -> ThreadingHTTPServer:
    tv = tv or TV()
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(tv, psk))
    server.tv = tv
    return server


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--psk", default="1234")
    args = ap.parse_args()
    print(f"偽のブラビア: http://127.0.0.1:{args.port}（PSK {args.psk}）")
    serve(args.port, args.psk).serve_forever()
