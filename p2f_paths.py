"""Optional integrations. Resolve paths against this checkout, including in Lua workers."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOCAL = ROOT / ".purchase_data"


def directory(key, sibling):
    value = os.environ.get(key, "").strip()
    if value:
        return (ROOT / Path(value).expanduser()).resolve()
    return ROOT.parent / sibling


POB2_DIR = directory("POB2_DIR", "pob2")
P2V_ROOT = directory("P2V_ROOT", "poe2-vault")
APPRAISER_ROOT = directory("APPRAISER_ROOT", "poe2-cn-appraiser")
TRADE_CACHE = LOCAL / "trade-cache"


def trade_data(filename):
    for base in (P2V_ROOT / "cache", APPRAISER_ROOT / "cache", TRADE_CACHE):
        yield base / filename
