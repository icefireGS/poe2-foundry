"""Search effort is independent of currency and BD scoring preferences."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Budget:
    extra_queries: int = 18
    per_slot: int = 3
    single_slot: int = 5
    probes: int = 2
    probe_seconds: int = 20
    beam: int = 30
    changes: int = 3
    feedback_rounds: int = 2
    swap_cases: int = 30
    swap_seconds: int = 25
    preference_seconds: int = 18
    demand_seconds: int = 22
    final_plans: int = 10
    final_seconds: int = 35


LOW = Budget()
HIGH = Budget(
    extra_queries=42,
    per_slot=7,
    single_slot=12,
    probes=5,
    probe_seconds=55,
    beam=120,
    changes=5,
    feedback_rounds=5,
    swap_cases=100,
    swap_seconds=60,
    preference_seconds=45,
    demand_seconds=60,
    final_plans=40,
    final_seconds=70,
)


def validate(value):
    if value not in ("low", "high"):
        raise ValueError("搜索档位请选择低档或高档。")
    return value


def budget(profile):
    return HIGH if (profile or {}).get("search_depth") == "high" else LOW
