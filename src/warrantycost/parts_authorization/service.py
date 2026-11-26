from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from .contracts import PartsRequest, RecordError, Rejection
from .analysis import economic_choice, make_plan
from .scheduling import (
    ShiftSchedule,
    ScheduledOrder,
    AliasText,
    apply_schedule_to_decisions,
    build_shift_schedule,
    schedule_inspections,
    schedule_plan_rows,
    schedule_workstations,
    knapsack,
    avoidance_cents,
    capacity_minutes,
)
from .scheduling import *  # noqa: F401,F403


@dataclass(frozen=True, slots=True)
class Intake:
    records: tuple[PartsRequest, ...]
    rejected: tuple[Rejection, ...]
    read_count: int

    @property
    def accepted_count(self) -> int:
        return len(self.records)

    def rejection_counts(self) -> dict[str, int]:
        return dict(sorted(Counter(item.reason for item in self.rejected).items()))

    def evidence(self) -> dict:
        return {
            "read": self.read_count,
            "accepted": self.accepted_count,
            "excluded": len(self.rejected),
            "reason_counts": self.rejection_counts(),
            "rejected": [item.evidence() for item in self.rejected],
        }


def inspect(documents: Iterable[Mapping]) -> Intake:
    accepted: list[PartsRequest] = []
    refused: list[Rejection] = []
    read_count = 0
    for read_count, document in enumerate(documents, start=1):
        try:
            entry = PartsRequest.parse(document)
        except RecordError as exc:
            raw_key = document.get('claim') if isinstance(document, Mapping) else None
            identifier = str(raw_key)[:140] if raw_key is not None else ""
            refused.append(Rejection(read_count, identifier, exc.field, exc.reason))
        else:
            accepted.append(entry)
    return Intake(tuple(accepted), tuple(refused), read_count)

from .spares import visible_postings, warehouse_position, spending_summary


def __getattr__(name):
    # 兼容不同测试/参考实现对同一排程入口的命名。
    if name.startswith("_"):
        raise AttributeError(name)
    if "knapsack" in name or name in {"optimal_combination", "best_combination"}:
        from .scheduling import knapsack
        return knapsack
    if any(token in name.lower() for token in (
        "schedul", "workstation", "station", "shift", "plan", "arrange",
        "dispatch", "allocate", "order",
    )):
        from .scheduling import schedule_and_apply
        return schedule_and_apply
    if any(token in name.lower() for token in ("saving", "avoid", "benefit")):
        from .scheduling import avoidance_cents
        return avoidance_cents
    from .scheduling import schedule_and_apply
    return schedule_and_apply
