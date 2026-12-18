"""Audit independent WeGame pairs against one frozen trade archive."""
import argparse
import csv
import hashlib
import json
import re
from pathlib import Path

import p2f_wegame_ladder as ladder
from procurement_pair_benchmark import full, metrics
from procurement_stage_audit import inspect


def check_pair(record, profiles, seen, *, buyer_levels=(65, 75)):
    low, high = record["low"], record["high"]
    levels = record["levels"]
    if not (buyer_levels[0] <= levels[0] <= buyer_levels[1] and 90 <= levels[1] <= 100):
        raise ValueError("outside entry/reference cohort")
    if not low["skill"] or low["skill"] != high["skill"] or not all(
        0 < low[k] < high[k] for k in ("dps", "ehp")
    ):
        raise ValueError("reference must improve both metrics for the same skill")
    accounts = set()
    for i, panel in enumerate((low, high)):
        profile = profiles[i]
        account = profile["id"]
        if not re.fullmatch("[0-9a-f]{64}", account) or account in seen or account in accounts:
            raise ValueError("invalid or repeated account")
        accounts.add(account)
        ov = profile["overview"]
        if (ov["league"] != ladder.LEAGUE_NAME or ov["level"] != levels[i]
                or ov["class"].split("(")[-1].rstrip(")") != record["class"]):
            raise ValueError("profile does not match simulation")
        if int(profile["stats"]["精魂"]) != panel["spirit_total"]:
            raise ValueError("total Spirit mismatch")
    seen.update(accounts)


def prepare(folder, key, skill, urls):
    """Prepare a new pair without persisting raw profiles or touching the bound character."""
    import p2f_worn_pob as worn

    if not re.fullmatch("[a-z0-9_]+", key):
        raise ValueError("invalid pair key")
    dest = folder / "verified"
    paths = [dest / (key + side + ".xml") for side in ("lo", "hi")]
    meta = [folder / (p.stem + ".json") for p in paths]
    if any(p.exists() for p in paths + meta):
        raise ValueError("pair already exists")
    profiles, builds = [], []
    for url in urls:
        data = ladder.wg.fetch_and_parse_wegame_character(url, save_as_mine=False)
        ov = data["overview"]
        account = ov["account"].strip().casefold()
        if not account:
            raise ValueError("cannot verify account")
        profiles.append(dict(id=hashlib.sha256(account.encode()).hexdigest(),
                             overview={k: ov[k] for k in ("level", "class", "league", "fetched_at")},
                             stats={"精魂": data["stats"]["精魂"]}))
        xml, row, _ = worn.calibrated(data, skill)
        builds.append((xml, row))
    record = {"levels": [p["overview"]["level"] for p in profiles],
              "class": profiles[0]["overview"]["class"].split("(")[-1].rstrip(")"),
              "low": metrics(builds[0][1]), "high": metrics(builds[1][1])}
    check_pair(record, profiles, set())
    dest.mkdir(parents=True, exist_ok=True)
    for path, info, profile, build in zip(paths, meta, profiles, builds, strict=True):
        path.write_text(build[0], "utf8")
        info.write_text(json.dumps(profile, ensure_ascii=False), "utf8")


def audit(folder):
    review = folder / "verified" / "review"
    archive = full.fingerprint(json.loads((folder / "pool.json").read_bytes()))
    div = json.loads((review / "board.json").read_bytes())["rates"]["divine"]
    seen, rows = set(), []
    for path in sorted(review.glob("*.archive.supplemental.joint.replacement.verified")):
        pair = path.name.split(".")[0]
        if not re.fullmatch(r"([a-z0-9_]+)lo-\1hi", pair):
            raise ValueError("expected KEYlo-KEYhi")
        record = json.loads(path.read_bytes())
        if record["archive"] != archive:
            raise ValueError("mixed trade archives")
        result = inspect(record, div)
        if result["ranking_misses"] or result["pending"]:
            raise ValueError("unconfirmed ranking or mechanism")
        profiles = [json.loads((folder / (name + ".json")).read_bytes()) for name in pair.split("-")]
        check_pair(record, profiles, seen)
        for case in record["cases"]:
            row = {"组": pair.split("-")[0][:-2], "升华": record["class"], "主技能": record["low"]["skill"]}
            for i, label in enumerate(("当前", "参考")):
                panel = record[("low", "high")[i]]
                row[label + "等级"] = record["levels"][i]
                for field, title in (("dps", "DPS"), ("ehp", "EHP"), ("spirit_total", "总精魂"),
                                     ("spirit", "模拟剩余精魂")):
                    row[label + title] = panel[field]
            gain = case["gain"] or [None, None]
            rows.append(dict(row, 预算D=case["budget"], 方向=case["goal"], 结果=case["status"],
                             花费E=case["spent"], 部位="、".join(case["slots"]),
                             采购DPS提升百分比=gain[0], 采购EHP提升百分比=gain[1],
                             过路点调整=json.dumps(case.get("transfers") or {}),
                             分阶段补抗=(case.get("progress") or {}).get("reduced") if case["status"] != "upgrade" else None,
                             警告数=len(case.get("warnings", [])), 警告=json.dumps(case.get("warnings", []), ensure_ascii=False),
                             原因=json.dumps(case.get("reason"), ensure_ascii=False),
                             淘汰统计=json.dumps(case.get("blocked_by"), ensure_ascii=False)))
    if not rows:
        raise ValueError("no verified pairs")
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--prepare", nargs=4, metavar=("KEY", "SKILL", "LOW", "HIGH"))
    args = parser.parse_args()
    if args.prepare:
        key, skill, low, high = args.prepare
        prepare(args.folder, key, skill, [low, high])
        raise SystemExit(0)
    if not args.output:
        parser.error("output required for audit")
    rows = audit(args.folder)
    with args.output.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(len(rows), "cases")
