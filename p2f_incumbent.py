"""Retain recipes, never cached PoB results or stale market records."""
import hashlib
import json
from copy import deepcopy

import p2f_portfolio as portfolio
from p2f_purchase_solver import spent

FIELDS=("ids","checks","achieved","deferred","changes","total","extra","stats","points","transfers",
        "sockets","placements","removed_rune_lines","res_gaps","runes","finishes","anoint","joint_setup")


def fingerprint(s,p):
    # Scoring/probe metadata can change when a stronger competitor arrives.
    # Bind to the actual selected items and current inputs, not the whole pool.
    parts=[{k:s.get(k) for k in ("xml","base","extra","floors","scope","level","confirmed_reservation",
            "accepted_swap","modifiers","rates","league","allow_finishing","allow_anoint","chaos",
            "prior","paid","retired","resCorrection","preferences","required_slots","div")},
           (s.get("tree_context") or {}).get("seed"),p]
    profile=s.get("profile") or {}
    if any(profile.get(k) for k in ("core_nodes","core_skills")) or s.get("locked_nodes"):
        parts.append([profile.get("core_nodes"),profile.get("core_skills"),s.get("locked_nodes")])
    if p.get("runes"):
        parts.append((s.get("augment_market") or {}).get("prices"))
    for b,k in zip(s["bundles"],p["ids"],strict=True):
        o=b["options"][k]
        parts.append([b["slot"],b["lock"],b["required"],b.get("entry"),
                      {a:o.get(a) for a in ("name","rarity","price_ex","mods","mod_ids","req","own","delta",
                                            "quality_pct","holes","free","rune_choices","socketed_items",
                                            "corrupted","live_base_type","owned_location","random_verified")}])
    normalized=json.loads(json.dumps(parts,default=list))
    raw=json.dumps(normalized,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def record(s,p):
    if not portfolio.feasible(s,p) or p.get("unverified") or p.get("progress") or p["total"]<=spent(s):
        return
    # External crafting/oil prices need a fresh optimizer pass. Retain the
    # equipment IDs through the usual previous_control path in that case.
    if p.get("finishes") or p.get("anoint"):
        return
    recipe=deepcopy({k:p[k] for k in FIELDS if k in p})
    return dict(recipe=recipe,digest=fingerprint(s,recipe))


def restore(s,records):
    for saved in records:
        p=saved.get("recipe")
        if not p or not portfolio.feasible(s,p) or saved.get("digest")!=fingerprint(s,p):
            continue
        yield deepcopy(p)
