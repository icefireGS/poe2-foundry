"""Bound PoB worker calls across all rounds of one search."""

from time import monotonic
from hashlib import sha256
import json
import p2f_pob_calc as pc


class SearchBudget:
    def __init__(self, seconds, limit):
        self.seconds = seconds
        self.limit = limit
        self.start = monotonic()
        self.sent = 0
        self.done = 0
        self.stop = None
        self.cache = {}
        self.hits = 0
        self.rate = None
        self.rounds = []
        self.reason = None

    def capacity(self, desired, reserve=0):
        available = self.limit - self.sent
        if self.rate:
            available = min(available, int((self.seconds - (monotonic() - self.start) - 0.5) / self.rate))
        return max(0, min(desired, available - reserve)) if not self.stop else 0

    def status(self):
        return dict(
            seconds=self.seconds,
            elapsed=round(monotonic() - self.start, 2),
            limit=self.limit,
            submitted=self.sent,
            completed=self.done,
            stopped=self.stop,
            cached=self.hits,
            rounds=list(self.rounds),
            termination=self.reason,
        )

    def run(self, xml, scenes, **kwargs):
        if self.stop:
            return None
        if not scenes or any("xml" not in sc for sc in scenes):
            return self._run(xml, scenes, **kwargs)

        def digest(obj):
            return sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).digest()

        base = digest([pc.get_local_pob2_version(), xml, kwargs])
        pending = {}
        keys = {}
        for sc in scenes:
            key = (base, digest({k: v for k, v in sc.items() if k != "id"}))
            keys[sc["id"]] = key
            if key in self.cache or key in pending:
                self.hits += 1
            else:
                pending[key] = sc
        if pending:
            result = self._run(xml, list(pending.values()), **kwargs)
            if result:
                meta = {k: v for k, v in result.items() if k != "batch"}
                for key, sc in pending.items():
                    if sc["id"] in result["batch"]:
                        self.cache[key] = meta, result["batch"][sc["id"]]
        rows = {}
        first = None
        for cid, key in keys.items():
            if key in self.cache:
                info, row = self.cache[key]
                if first and any(
                    first.get(k) != info.get(k) for k in ("main_skill_group", "main_skill", "stats")
                ):
                    raise ValueError("PoB 缓存基线不一致")
                first = info
                rows[cid] = row
        return dict(first, batch=rows) if first else None

    def _run(self, xml, scenes, **kwargs):
        first = None
        rows = {}
        while scenes and not self.stop:
            remaining = self.seconds - (monotonic() - self.start)
            if remaining < 1:
                self.stop = "时间预算已用完"
                break
            size = min(26, self.limit - self.sent)
            if size <= 0:
                self.stop = "场景预算已用完"
                break
            chunk, scenes = scenes[:size], scenes[size:]
            self.sent += len(chunk)
            started = monotonic()
            result = pc.batch_what_if_pob_xml(xml, chunk, timeout_sec=remaining, **kwargs)
            if not result.get("ok"):
                error = str(result.get("error") or "PoB 计算失败")[:180]
                if "超时" not in error and "timeout" not in error.lower():
                    raise ValueError(error)
                self.stop = "PoB 批次超时"
                break
            if first is None:
                first = result
            elif any(first.get(k) != result.get(k) for k in ("main_skill_group", "main_skill", "stats")):
                raise ValueError("PoB 跨批次基线不一致")
            batch = result["batch"]
            if any(s["id"] not in batch for s in chunk):
                raise ValueError("PoB 批次缺少场景")
            rows.update(batch)
            self.done += len(chunk)
            cost = max(0.001, monotonic() - started) / len(chunk)
            if len(chunk) > 1:
                self.rate = cost if self.rate is None else self.rate * 0.35 + cost * 0.65
            self.rounds.append(len(chunk))
        if first is None:
            if not self.done:
                raise ValueError(self.stop or "未取得 PoB 基线")
            return None
        return dict(first, batch=rows)
