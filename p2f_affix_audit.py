"""Run a read-only audit of local purchases against the installed PoB mod parser."""

import argparse
import collections
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import p2f_affixes as affixes


def probe(lines):
    lines = sorted(set(lines))
    if not lines:
        return {}
    if any(not x or "\n" in x or "\r" in x or "\x00" in x for x in lines):
        raise ValueError("词缀必须是单行")
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("p2f_pob_calc.py")), "--probe-affixes"],
        input="\n".join(lines) + "\n",
        capture_output=True,
        encoding="utf8",
        errors="replace",
        timeout=45,
        check=True,
    )
    payload = next((v[10:] for v in result.stdout.splitlines() if v.startswith("P2F_PROBE ")), "{}")
    values = json.loads(payload).get("probe", [])
    if len(values) != len(lines):
        raise ValueError("PoB 词缀检测返回数量不一致")
    return dict(zip(lines, values))


def audit(items):
    pairs = [
        (raw, r)
        for o in items
        for raw, r in zip(o.get("mods", []), affixes.records(o.get("mods"), o.get("mod_ids")))
    ]
    lines = {x for _, r in pairs for x in (*r.lines, r.item) if x}
    stamp = affixes.engine_stamp()
    statuses = probe(lines)
    if not stamp or stamp != affixes.engine_stamp():
        raise ValueError("PoB 版本未确认或运行中发生变化")
    cache = affixes.PROBE_FILE
    cache.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=cache.parent, delete=False, encoding="utf8") as f:
        json.dump({"engine": stamp, "results": statuses}, f)
    Path(f.name).replace(cache)
    issues = collections.Counter(
        (i["reason"], affixes.template(i["text"])) for o in items for i in affixes.audit(o)
    )
    return {
        "items": len(items),
        "affixes": len(pairs),
        "statIds": sum(bool(r.stat_id) for _, r in pairs),
        "parser": collections.Counter(r.status for _, r in pairs),
        "engine": collections.Counter(statuses.values()),
        "issues": [{"reason": k[0], "template": k[1], "count": n} for k, n in issues.most_common()],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--history", action="store_true", help="include archived purchase plans")
    args = parser.parse_args()
    folder = affixes.PROBE_FILE.parent
    files = [folder / "active.json"]
    if args.history:
        files.extend(sorted(folder.glob("history-*.json")))
    items = [
        o
        for path in files
        if path.exists()
        for bundle in json.loads(path.read_text(encoding="utf8"))["bundles"]
        for o in bundle["options"].values()
    ]
    if not items:
        parser.error("没有可用的本地采购快照")
    print(json.dumps(audit(items), ensure_ascii=False, indent=2))
