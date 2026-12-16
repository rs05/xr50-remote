# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""SwitchBot に登録した機器の名前とデバイス ID を出す（SWITCHBOT_DEVICE_ID を調べる用）。

    set -a; . ./.env; set +a; uv run tools/switchbot_devices.py

SWITCHBOT_TOKEN と SWITCHBOT_SECRET（または _FILE 付き）を読む。読むだけで、何も操作しない。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import secret  # noqa: E402
from wake import SWITCHBOT_API, SwitchBot, WakeError  # noqa: E402


def main() -> int:
    token, key = secret("SWITCHBOT_TOKEN"), secret("SWITCHBOT_SECRET")
    if not token or not key:
        print("SWITCHBOT_TOKEN と SWITCHBOT_SECRET を設定してください", file=sys.stderr)
        return 2
    sb = SwitchBot(token=token, secret=key, device_id="list",
                   api=os.environ.get("SWITCHBOT_API_URL", "").strip() or SWITCHBOT_API)
    try:
        body = sb.devices()
    except WakeError as e:
        print(e, file=sys.stderr)
        return 1
    hubs = {d.get("deviceId"): d.get("deviceName") for d in body.get("deviceList") or []}
    print("赤外線の機器（SWITCHBOT_DEVICE_ID には、このテレビの ID を 1 つ書く）:")
    print("  デバイス ID\t種類\t名前\tハブ")
    for d in body.get("infraredRemoteList") or []:
        hub = d.get("hubDeviceId")
        print(f"  {d.get('deviceId')}\t{d.get('remoteType')}\t{d.get('deviceName')}"
              f"\t{hubs.get(hub) or hub}")
    print("ほかの機器:")
    for d in body.get("deviceList") or []:
        print(f"  {d.get('deviceId')}\t{d.get('deviceType')}\t{d.get('deviceName')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
