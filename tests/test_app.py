"""偽のテレビを立てて、app.py の /api を通しで試す。

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import socket
import socketserver
import sys
import tempfile
import threading
import unittest
import unittest.mock
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import app  # noqa: E402
import bravia  # noqa: E402
import mock_bravia  # noqa: E402
import wake  # noqa: E402

PSK = "test-psk"


def start(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class AppTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tv_server = start(mock_bravia.serve(0, PSK))
        cls.tv = cls.tv_server.tv
        os.environ.update({
            "BRAVIA_HOST": f"127.0.0.1:{cls.tv_server.server_address[1]}",
            "BRAVIA_PSK": PSK,
        })
        cls.app_server = start(ThreadingHTTPServer(
            ("127.0.0.1", 0), app.make_handler(app.App(app.Config()))))
        cls.base = f"http://127.0.0.1:{cls.app_server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        for s in (cls.tv_server, cls.app_server):
            s.shutdown()

    def setUp(self):
        self.tv.__init__()  # 試験ごとにテレビを待機中に戻す

    def get(self, path):
        with urllib.request.urlopen(self.base + path) as r:
            return json.loads(r.read())

    def post(self, path, body, ctype="application/json"):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
                                     method="POST", headers={"Content-Type": ctype})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_flow(self):
        s = self.get("/api/tv/status")
        self.assertEqual(s["power"], "standby")
        self.assertEqual(s["errors"], [])

        self.assertEqual(self.post("/api/tv/power", {"on": True})[0], 200)
        s = self.get("/api/tv/status")
        self.assertEqual(s["power"], "active")
        self.assertEqual(s["volume"], 12)
        self.assertEqual(len(s["inputs"]), 4)
        self.assertEqual(s["inputs"][0]["label"], "レコーダー")
        self.assertEqual(s["inputs"][1]["label"], "HDMI 2")
        self.assertEqual(s["current"]["uri"], "extInput:hdmi?port=1")

        self.post("/api/tv/volume", {"step": 1})
        self.post("/api/tv/volume", {"step": 1})
        self.post("/api/tv/volume", {"step": -1})
        self.assertEqual(self.tv.volume, 13)
        self.post("/api/tv/mute", {"mute": True})
        self.assertTrue(self.get("/api/tv/status")["mute"])
        self.post("/api/tv/input", {"uri": "extInput:hdmi?port=2"})
        self.assertEqual(self.get("/api/tv/status")["current"]["uri"], "extInput:hdmi?port=2")

        # 送った電文が公式の形どおりか
        calls = dict((m, p) for m, p in self.tv.calls)
        self.assertEqual(calls["setPowerStatus"], [{"status": True}])
        self.assertEqual(calls["setAudioMute"], [{"status": True}])
        self.assertEqual(calls["setPlayContent"], [{"uri": "extInput:hdmi?port=2"}])

        self.assertEqual(self.post("/api/tv/power", {"on": False})[0], 200)
        self.assertEqual(self.get("/api/tv/status")["power"], "standby")

    def test_rejects(self):
        self.assertEqual(self.post("/api/tv/power", {"on": True}, "text/plain")[0], 415)
        self.assertEqual(self.post("/api/tv/input", {"uri": "http://evil"})[0], 400)
        self.assertEqual(self.post("/api/tv/volume", {"step": 50})[0], 400)
        self.assertEqual(self.post("/api/tv/nope", {})[0], 404)

    def test_features(self):
        self.post("/api/tv/power", {"on": True})

        # リモコン: 決めたボタンだけ。電源や録画は出さず、送らせない
        names = [b["name"] for b in self.get("/api/tv/remote")["buttons"]]
        self.assertEqual(names, ["Up", "Down", "Confirm", "Return", "Home"])
        self.assertEqual(self.post("/api/tv/remote", {"button": "Up"})[0], 200)
        self.assertEqual(self.tv.ircc[-1], mock_bravia.BUTTONS["Up"])
        for bad in ("TvPower", "Rec", "Nope", ""):
            self.assertEqual(self.post("/api/tv/remote", {"button": bad})[0], 400)

        # アプリ: 一覧にあるものだけ起動できる
        apps = self.get("/api/tv/apps")["apps"]
        self.assertEqual([a["title"] for a in apps], ["YouTube", "Netflix"])
        self.assertEqual(self.post("/api/tv/app", {"uri": apps[0]["uri"]})[0], 200)
        self.assertEqual(self.tv.uri, apps[0]["uri"])
        self.assertEqual(self.post("/api/tv/app", {"uri": "com.evil"})[0], 400)

        # チャンネル: 150 局ある BS もずらしながら全部取る。隠した局は出さない
        sources = self.get("/api/tv/channels")["sources"]
        self.assertEqual([(g["label"], len(g["channels"])) for g in sources],
                         [("地デジ", 3), ("BS", 150)])
        ch = sources[0]["channels"][1]
        self.assertEqual(self.post("/api/tv/channel", {"uri": ch["uri"]})[0], 200)
        cur = self.get("/api/tv/status")["current"]
        self.assertEqual((cur["uri"], cur["programTitle"], cur["dispNum"]),
                         (ch["uri"], "ニュース", "021"))
        for bad in ("tv:isdbt?trip=9.9.9&srvName=隠し", "extInput:hdmi?port=1", "tv:x"):
            self.assertEqual(self.post("/api/tv/channel", {"uri": bad})[0], 400)

        # 画面だけ消す: 消す前の省電力モード（low）に戻す
        self.assertFalse(self.get("/api/tv/status")["screenOff"])
        self.post("/api/tv/screen", {"off": True})
        self.assertEqual(self.tv.saving, "pictureOff")
        self.assertTrue(self.get("/api/tv/status")["screenOff"])
        self.post("/api/tv/screen", {"off": True})  # 二度押しても low を忘れない
        self.post("/api/tv/screen", {"off": False})
        self.assertEqual(self.tv.saving, "low")
        self.assertEqual(self.post("/api/tv/screen", {"off": "yes"})[0], 400)

        # 画質・音質: 候補と範囲の中だけ
        st = self.get("/api/tv/settings")
        self.assertEqual([i["target"] for i in st["picture"]],
                         ["brightness", "pictureMode", "hdrMode"])
        self.assertEqual(st["sound"][0]["candidate"][0], {"value": "speaker"})
        self.assertEqual(self.post("/api/tv/picture", {"target": "brightness", "value": 40})[0], 200)
        self.assertEqual(self.tv.picture["brightness"], "40")
        self.assertEqual(self.post("/api/tv/picture",
                                   {"target": "pictureMode", "value": "vivid"})[0], 200)
        for bad in ({"target": "brightness", "value": 51},
                    {"target": "brightness", "value": "x"},
                    {"target": "pictureMode", "value": "nope"},
                    {"target": "hdrMode", "value": "off"},  # 今は変えられない
                    {"target": "nope", "value": "1"}):
            self.assertEqual(self.post("/api/tv/picture", bad)[0], 400, bad)
        self.assertEqual(self.post("/api/tv/sound",
                                   {"target": "outputTerminal", "value": "hdmi"})[0], 200)
        self.assertEqual(self.tv.sound["outputTerminal"], "hdmi")
        self.assertEqual(self.post("/api/tv/sound",
                                   {"target": "outputTerminal", "value": "x"})[0], 400)

        # 録画: 一覧を読むだけ。予約を変える口は無い
        rec = self.get("/api/tv/recordings")
        self.assertEqual(rec["status"], "notStarted")
        self.assertEqual(rec["schedules"][0]["title"], "ドラマ")
        for path in ("/api/tv/recordings", "/api/tv/deleteSchedule", "/api/tv/addSchedule"):
            self.assertEqual(self.post(path, {})[0], 404)

        # 送った電文が公式の形どおりか
        calls = [(m, p) for m, p in self.tv.calls]
        self.assertIn(("setActiveApp", [{"uri": apps[0]["uri"]}]), calls)
        self.assertIn(("setPowerSavingMode", [{"mode": "pictureOff"}]), calls)
        self.assertIn(("setPictureQualitySettings",
                       [{"settings": [{"target": "brightness", "value": "40"}]}]), calls)

    def test_bad_psk(self):
        tv = app.Bravia(host=os.environ["BRAVIA_HOST"], psk="wrong")
        with self.assertRaises(app.BraviaError) as cm:
            tv.set_power(True)
        self.assertEqual(cm.exception.code, 403)

    def test_static(self):
        with urllib.request.urlopen(self.base + "/") as r:
            self.assertIn("xr50-remote", r.read().decode())
        self.assertEqual(self.get("/api/config"),
                         {"tv": True, "tvName": "テレビ"})


class FakeAvahi(socketserver.StreamRequestHandler):
    """avahi-daemon のソケットのふり。tv.local だけ 127.0.0.1 を返す。"""
    asked: list = []

    def handle(self):
        line = self.rfile.readline().decode().strip()
        FakeAvahi.asked.append(line)
        if line.lower() == "resolve-hostname-ipv4 tv.local":  # mDNS は大文字小文字を区別しない
            self.wfile.write(b"+ 2 0 tv.local 127.0.0.1\n")
        else:
            self.wfile.write(b"-15 Timeout reached\n")


class ResolveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.sock = os.path.join(cls.tmp.name, "socket")
        cls.avahi = start(socketserver.ThreadingUnixStreamServer(cls.sock, FakeAvahi))
        cls.tv_server = start(mock_bravia.serve(0, PSK))
        cls.port = cls.tv_server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.avahi.shutdown()
        cls.avahi.server_close()
        cls.tv_server.shutdown()
        cls.tmp.cleanup()

    def test_ip_as_is(self):
        for host in ("192.168.0.50", "192.168.0.50:8080", "[::1]:80"):
            self.assertEqual(bravia.resolve_host(host, self.sock), host)

    def test_dns_name(self):
        self.assertEqual(bravia.resolve_host("localhost:8080", self.sock), "127.0.0.1:8080")

    def test_avahi(self):
        self.assertEqual(bravia.resolve_host("tv.local:81", self.sock), "127.0.0.1:81")
        self.assertIn("RESOLVE-HOSTNAME-IPV4 tv.local", FakeAvahi.asked)
        bravia.resolve_host("TV.local", self.sock)  # 書いたとおりの綴りで聞く
        self.assertIn("RESOLVE-HOSTNAME-IPV4 TV.local", FakeAvahi.asked)
        with self.assertRaises(bravia.BraviaError) as cm:
            bravia.resolve_host("other.local", self.sock)
        self.assertIn("見つかりません", str(cm.exception))

    def test_bad_names(self):
        for host in ("tv\n.local", "-x.local", ":80", "tv.local:99999", "a@tv.local"):
            with self.assertRaises(bravia.BraviaError):
                bravia.resolve_host(host, self.sock)

    def test_unknown_name(self):
        with self.assertRaises(bravia.BraviaError) as cm:
            bravia.resolve_host("no-such-host.invalid", self.sock)
        self.assertIn("引けません", str(cm.exception))

    def test_tv_by_name(self):
        tv = bravia.Bravia(host=f"tv.local:{self.port}", psk=PSK, avahi_socket=self.sock)
        self.assertIn(tv.power_status(), ("active", "standby"))
        self.assertEqual(tv.address(), f"127.0.0.1:{self.port}")
        # つながらなくなったら次の呼び出しで引き直す
        tv._addr = "127.0.0.1:1"
        with self.assertRaises(bravia.BraviaError):
            tv.power_status()
        self.assertEqual(tv._addr, "")
        tv.power_status()
        self.assertEqual(tv.address(), f"127.0.0.1:{self.port}")


class FakeSwitchBot(BaseHTTPRequestHandler):
    """SwitchBot API のふり。署名を確かめ、受けた命令を覚えて、偽のテレビをつける。"""
    received: list = []
    tv = None

    def log_message(self, *args):
        pass

    def do_POST(self):
        h = self.headers
        want = base64.b64encode(hmac.new(b"sb-secret", (h["Authorization"] + h["t"]
                                         + h["nonce"]).encode(), hashlib.sha256).digest())
        ok = h["Authorization"] == "sb-token" and h["sign"].encode() == want
        body = json.loads(self.rfile.read(int(h["Content-Length"])))
        if ok:
            FakeSwitchBot.received.append((self.path, body))
            # 赤外線の電源ボタンは切り替え: オンのテレビに送ると切れる
            self.tv.power = "standby" if self.tv.power == "active" else "active"
        data = json.dumps({"statusCode": 100 if ok else 190, "body": {},
                           "message": "success" if ok else "wrong sign"}).encode()
        self.send_response(200 if ok else 401)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)


class SwitchBotTest(unittest.TestCase):
    """待機中は REST API で電源が入らないテレビを、SwitchBot の赤外線で入れる。"""

    @classmethod
    def setUpClass(cls):
        cls.tv_server = start(mock_bravia.serve(0, PSK))
        FakeSwitchBot.tv = cls.tv_server.tv
        cls.sb_server = start(ThreadingHTTPServer(("127.0.0.1", 0), FakeSwitchBot))
        cls.tv_host = f"127.0.0.1:{cls.tv_server.server_address[1]}"
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        cls.dead_host = f"127.0.0.1:{closed.getsockname()[1]}"  # 誰も待ち受けない
        closed.close()

    @classmethod
    def tearDownClass(cls):
        cls.sb_server.shutdown()
        cls.tv_server.shutdown()

    def setUp(self):
        FakeSwitchBot.received.clear()
        self.tv = self.tv_server.tv
        self.tv.__init__()
        self.tv.refuse_power_on = True

    def make_app(self, host=None, **env):
        sb = {"SWITCHBOT_TOKEN": "sb-token", "SWITCHBOT_SECRET": "sb-secret",
              "SWITCHBOT_DEVICE_ID": "02-ABC123",
              "SWITCHBOT_API_URL": f"http://127.0.0.1:{self.sb_server.server_address[1]}"}
        sb.update(env)
        sb = {k: v for k, v in sb.items() if v is not None}
        with unittest.mock.patch.dict(os.environ, {"BRAVIA_HOST": host or self.tv_host,
                                                   "BRAVIA_PSK": PSK, **sb}):
            for k in ("SWITCHBOT_TOKEN", "SWITCHBOT_SECRET", "SWITCHBOT_DEVICE_ID",
                      "SWITCHBOT_BUTTON"):
                if k not in sb:
                    os.environ.pop(k, None)
            a = app.App(app.Config())
        server = start(ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler(a)))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_address[1]}"
        return a

    get = AppTest.get
    post = AppTest.post

    def test_power_on(self):
        self.make_app()
        s = self.get("/api/tv/status")
        self.assertEqual((s["power"], s["switchbot"]), ("standby", True))
        self.assertEqual(self.post("/api/tv/power", {"on": True}), (200, {"ok": True}))
        self.assertEqual(FakeSwitchBot.received, [(
            "/v1.1/devices/02-ABC123/commands",
            {"command": "turnOn", "parameter": "default", "commandType": "command"})])
        self.assertEqual(self.get("/api/tv/status")["power"], "active")
        self.assertNotIn("setPowerStatus", [m for m, _ in self.tv.calls])
        # オンのときは送らない（切り替えの赤外線で切れてしまうので）
        self.post("/api/tv/power", {"on": True})
        self.assertEqual(len(FakeSwitchBot.received), 1)
        self.assertEqual(self.tv.power, "active")
        # 切るのは今まで通り REST API で
        self.assertEqual(self.post("/api/tv/power", {"on": False})[0], 200)
        self.assertEqual(self.tv.power, "standby")
        # 送ってすぐは、待機中でも二度送らない
        self.post("/api/tv/power", {"on": True})
        self.assertEqual(len(FakeSwitchBot.received), 1)

    def test_custom_button(self):
        self.make_app(SWITCHBOT_BUTTON="電源オン")
        self.post("/api/tv/power", {"on": True})
        self.assertEqual(FakeSwitchBot.received[0][1],
                         {"command": "電源オン", "parameter": "default",
                          "commandType": "customize"})

    def test_tv_unreachable(self):
        a = self.make_app(self.dead_host)
        s = self.get("/api/tv/status")
        self.assertEqual((s["power"], s["switchbot"], s["errors"]), (None, True, []))
        self.assertEqual(self.post("/api/tv/power", {"on": True})[0], 200)
        self.assertEqual(len(FakeSwitchBot.received), 1)
        self.assertTrue(a.config.switchbot)

    def test_bad_secret(self):
        self.make_app(SWITCHBOT_SECRET="wrong")
        code, body = self.post("/api/tv/power", {"on": True})
        self.assertEqual(code, 502)
        self.assertIn("SwitchBot", body["error"])
        self.assertNotIn("sb-token", body["error"])

    def test_incomplete(self):
        a = self.make_app(SWITCHBOT_SECRET=None, SWITCHBOT_DEVICE_ID=None)
        self.assertIsNone(a.config.switchbot)
        self.assertIn("SWITCHBOT_SECRET", a.config.switchbot_error)
        self.assertNotIn("sb-token", a.config.switchbot_error)
        # 設定が無ければ今まで通り REST API で送る（実機のまねで断られる）
        self.assertEqual(self.post("/api/tv/power", {"on": True})[0], 502)
        self.assertEqual(FakeSwitchBot.received, [])
        self.assertFalse(self.get("/api/tv/status")["switchbot"])

    def test_bad_device_id(self):
        a = self.make_app(SWITCHBOT_DEVICE_ID="../x")
        self.assertIsNone(a.config.switchbot)
        self.assertIn("SWITCHBOT_DEVICE_ID", a.config.switchbot_error)


if __name__ == "__main__":
    unittest.main()
