"""Local market credentials. No secret is returned to the browser or agent."""
import json
import os
import re
import tempfile
import threading
from pathlib import Path

import p2f_shopping_list as shopping

_LOCK = threading.Lock()


def configure(payload):
    with _LOCK:
        path = shopping.LOCAL / "trade.json"
        action = payload.get("action")
        if action not in ("status", "save", "clear"):
            raise ValueError("未知的市集设置操作。")
        if action != "status":
            data = json.loads(path.read_text("utf-8-sig")) if path.exists() else {}
            cn = data.setdefault("poe_cn", {})
            if action == "save":
                value = str(payload.get("cookie") or "").strip()
                value = re.sub(r"^cookie:\s*", "", value, flags=re.I)
                if (not re.fullmatch(r"[ -~]{1,16384}", value)
                        or not re.search(r"(?:^|;\s*)POESESSID=[^;\s]+(?:;|$)", value)):
                    raise ValueError("请粘贴含 POESESSID 的单行 Cookie。")
                league = str(payload.get("league") or "").strip()
                if not league or len(league) > 100 or not league.isprintable():
                    raise ValueError("请填写国服赛季名称。")
                cn.update(cookie=value, league=league, base_url="https://poe.game.qq.com")
            else:
                cn.pop("cookie", None)
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
                tmp = Path(f.name)
            try:
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
        config = shopping._load_vault_config().get("poe_cn") or {}
        return dict(ok=True, local=path.exists(),
                    configured=bool(re.search(r"(?:^|;\s*)POESESSID=[^;\s]+", str(config.get("cookie") or ""))),
                    league=config.get("league") or "瓦尔克拉斯征服者")
