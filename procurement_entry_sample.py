"""Pair a public entry-level WeGame player with an independent calibrated reference."""

import argparse
import hashlib
import time
from pathlib import Path

from procurement_advanced_benchmark import SKILLS, ladder, worn
from procurement_cn_benchmark import check_pair
from procurement_next_stage import dump, pair, pc, read


@pc.warm_search
def sample(source, dest, key, reference, ceiling=68):
    if not 65 <= ceiling <= 75 or not key.isalnum() or not reference.isalnum():
        raise ValueError("Invalid entry cohort")
    hi = read(source / (reference + "hi.json"))
    cls = hi["overview"]["class"].split("(")[-1].rstrip(")")
    target = (source / "verified" / (reference + "hi.xml")).read_text("utf8")
    high = pair.metrics(pair.batch(target, {"ref": target})["ref"])
    skill = next(k for k, name in SKILLS[cls].items() if name == high["skill"])
    verified = dest / "verified"
    verified.mkdir(exist_ok=True, parents=True)
    if any(
        (dest / (key + suffix + ".json")).exists() or (verified / (key + suffix + ".xml")).exists()
        for suffix in ("lo", "hi")
    ):
        raise FileExistsError("Use an unused key")
    used = {read(f)["id"] for f in [*dest.glob("*lo.json"), *dest.glob("*hi.json"), *source.glob("?lo.json")]}
    if hi["id"] in used:
        raise ValueError("Use another reference")
    pages = ladder.find(ladder.LEAGUE, worn.classes()[cls][1], cls, 65, ceiling, skill, limit=9)
    print(key, skill, "candidates", len(pages), flush=True)
    for entry in pages:
        if skill not in entry["skills"][:2]:
            continue
        time.sleep(1)
        try:
            data = ladder.wg.fetch_and_parse_wegame_character(entry["url"], save_as_mine=False)
            ov = data["overview"]
            account = ov["account"].strip().casefold()
            account_id = hashlib.sha256(account.encode()).hexdigest()
            if not account or account_id in used or not 65 <= ov["level"] <= ceiling:
                continue
            xml, row, _ = worn.calibrated(data, high["skill"])
            low = pair.metrics(row)
            info = {
                "id": account_id,
                "overview": {k: ov[k] for k in ("level", "class", "league")},
                "stats": {k: data["stats"].get(k) for k in ("精魂", "属性(力/敏/智)")},
                "equipped_items": data["equipped_items"],
                "panel": low,
            }
            record = {
                "low": low,
                "high": high,
                "levels": [ov["level"], hi["overview"]["level"]],
                "class": cls,
            }
            check_pair(record, [info, hi], used)
        except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
            print(key, type(exc).__name__, flush=True)
            continue
        for suffix, profile, build in (("lo", info, xml), ("hi", hi, target)):
            dump(dest / (key + suffix + ".json"), profile)
            (verified / (key + suffix + ".xml")).write_text(build, "utf8")
        print(key, record["levels"], low["gaps"], low["spirit"], flush=True)
        return True
    return False


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("dest", type=Path)
    p.add_argument("pairs", nargs="+")
    p.add_argument("--ceiling", type=int, default=68)
    args = p.parse_args()
    for key, reference in args.pairs:
        if not sample(args.source, args.dest, key, reference, args.ceiling):
            print(key, "no verified match")
