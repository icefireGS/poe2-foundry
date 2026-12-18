"""Validate the procurement matrix without counting unverified characters as players."""

import argparse
import json
from pathlib import Path

from procurement_pair_benchmark import source

GRID = {(d, g) for d in (0.5, 1, 5, 10, 25) for g in ("balanced", "offense", "defense")}


def buyer_band(level):
    if type(level) is not int or not 1 <= level <= 100:
        raise ValueError("invalid buyer level")
    if level < 65:
        return "under_65"
    if level <= 75:
        return "entry_65_75"
    return "transition_76_84" if level < 85 else "advanced_85_plus"


def summarize(results):
    bands = {}
    for band in ("entry_65_75", "transition_76_84", "advanced_85_plus", "under_65"):
        players = [r for r in results.values() if r["band"] == band and not r["supplemental"]]
        bands[band] = {
            "verified": len(players),
            "wins": sum(r["upgrades"] > 0 for r in players),
            "low_budget_wins": sum(r["low_budget_upgrades"] > 0 for r in players),
            "low_budget_cases": len(players) * sum(d <= 1 for d, _ in GRID),
            "low_budget_repair_cases": sum(r["low_budget_repair_cases"] for r in players),
            "low_budget_unresolved": sum(r["low_budget_unresolved"] for r in players),
        }
    return bands


def inspect(record, div, *, low_only=False, budgets=None):
    if "quest_preview" in record or "reservation_preview" in record:
        raise ValueError("hypothetical preview excluded from audit")
    cases = record["cases"]
    expected = {x for x in GRID if x[0] <= 1} if low_only else GRID
    if budgets:
        expected = {(d, g) for d in budgets for g in ("balanced", "offense", "defense")}
    if len(cases) != len(expected) or {(c["budget"], c["goal"]) for c in cases} != expected:
        raise ValueError("incomplete or repeated budget/goal cases")
    low_budget = 0
    accepted = 0
    warnings = 0
    rejected = 0
    pending = 0
    for c in cases:
        warnings += len(c.get("warnings", []))
        if c["status"] != "upgrade":
            if c["status"] not in ("keep", "unresolved") or not c.get("reason"):
                raise ValueError("unexplained case")
            continue
        after = c["after"]
        if any(g != 0 for g in after["gaps"].values()) or after["spirit"] is None or after["spirit"] < 0:
            raise ValueError("unwearable upgrade")
        if not 0 < c["spent"] <= div * c["budget"] + 1e-6:
            raise ValueError("invalid expenditure")
        if min(c["gain"]) < 0 or max(c["gain"]) <= 0:
            raise ValueError("non-improvement")
        ranked = c.get("ranked") or {}
        if (
            ranked.get("gain") != c["gain"]
            or ranked.get("cost") != c["spent"]
            or ranked.get("slots") != c["slots"]
            or not ranked.get("costs_ok")
            or ranked.get("risks")
            or ranked.get("token", c["token"]) != c["token"]
        ):
            rejected += 1
            continue
        if ranked.get("mechanisms"):
            pending += 1
        accepted += 1
        low_budget += int(c["budget"] <= 1)
    return {
        "upgrades": accepted, "pending": pending, "warnings": warnings, "ranking_misses": rejected,
        "low_budget_upgrades": low_budget,
        # Feasible repairs can still have a damage or cost tradeoff.
        "low_budget_repair_cases": sum(c["budget"] <= 1 and c.get("repairs", 0) > 0 for c in cases),
        "low_budget_unresolved": sum(c["budget"] <= 1 and c["status"] == "unresolved" for c in cases),
    }


def audit(folder, archive=False):
    div = json.loads((folder / "board.json").read_bytes())["rates"]["divine"]
    reports = (
        sorted(folder.glob("*.archive.*.verified"))
        if archive
        else sorted(
            [
                *folder.glob("*.joint.replacement.bands"),
                *folder.glob("*.supplemental.joint.replacement.verified"),
            ]
        )
    )
    accounts = set()
    results = {}
    wins = verified = 0
    for file in reports:
        label = file.name.split(".")[0]
        if label in results:
            raise ValueError("duplicate pair")
        row = json.loads(file.read_bytes())
        info = inspect(row, div)
        supplemental = ".supplemental." in file.name
        if not supplemental:
            if row.get("cohort") == "supplemental":
                raise ValueError("misclassified pair")
            players = []
            for stem in label.split("-", 1):
                path = folder.parent / (stem + ".xml")
                if not path.exists():
                    path = folder.parent.parent / "liveboard" / path.name
                players.append(source(path))
            if len(set(players)) != 2 or accounts.intersection(players):
                raise ValueError("duplicate account")
            accounts.update(players)
            wins += int(info["upgrades"] > 0)
            verified += 1
        results[label] = {
            **info,
            "buyer_level": row["levels"][0],
            "band": buyer_band(row["levels"][0]),
            "supplemental": supplemental,
            "baseline_ok": row["bd_eligible"],
            "probes": row["probes"],
            "offers": sum(row["offers"].values()),
        }
    bands = summarize(results)
    entry = bands["entry_65_75"]
    return {
        "by_buyer_level": bands,
        "entry_sample_and_gain_pass": entry["verified"] >= 10 and entry["wins"] * 2 >= entry["verified"],
        "verified": verified,
        "wins": wins,
        "matrix_cases": len(results) * len(GRID),
        "sample_and_gain_pass": verified >= 10 and wins * 2 >= verified,
        "pairs": results,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("folder", type=Path)
    cli.add_argument("--archive", action="store_true")
    args = cli.parse_args()
    summary = audit(args.folder, args.archive)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if not summary["entry_sample_and_gain_pass"] or not summary["sample_and_gain_pass"]:
        raise SystemExit(1)
