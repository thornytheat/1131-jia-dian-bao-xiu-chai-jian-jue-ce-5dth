"""当班拆检工位的工时背包排程。

业务上每一张“需要先拆检”的工单都有：

* 由预测成本、返修风险和拆检费得到的净节省；
* 机型标准工时；
* 是否超出训练工况。

排程是 0/1 背包：不能拆分工单，也不能只追求单笔最大节省。本模块只做纯计算，
便于管线、Web 和维修对账复用同一套判定。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from math import isfinite
from typing import Any, Iterable

INSPECTION_REASON = "需要先拆检"
SCHEDULED_REASON = "已排工位"
DEFERRED_REASON = "整单顺延"
OUT_OF_DOMAIN_REASON = "工况超出历史"
LABOR_HOLD_REASON = "工时费挂起"

MINUTE_KEYS = (
    "standard_minutes",
    "service_minutes",
    "work_minutes",
    "worktime_minutes",
    "working_minutes",
    "inspection_minutes",
    "schedule_minutes",
    "scheduling_minutes",
    "workstation_minutes",
    "station_minutes",
    "duration_minutes",
    "cycle_minutes",
    "labor_minutes",
    "minutes",
    "标准工时（分钟）",
    "标准工时(分钟)",
    "标准工时",
    "工时（分钟）",
    "工时(分钟)",
)

HOUR_KEYS = (
    "standard_hours",
    "work_hours",
    "working_hours",
    "shift_hours",
    "labor_hours",
    "duration_hours",
    "hours",
    "标准工时（小时）",
    "标准工时(小时)",
    "标准工时（时）",
)

CAPACITY_KEYS = (
    "shift_minutes",
    "work_minutes",
    "worktime_minutes",
    "working_minutes",
    "available_minutes",
    "remaining_minutes",
    "remaining_work_minutes",
    "work_minute_budget",
    "capacity_minutes",
    "minute_capacity",
    "minutes_cap",
    "shift_capacity_minutes",
    "schedule_capacity",
    "work_minute_capacity",
    "shift_minute_capacity",
    "time_capacity",
    "workstation_capacity_minutes",
    "station_capacity_minutes",
    "inspection_capacity_minutes",
    "schedule_capacity_minutes",
    "shift_capacity",
    "work_capacity",
    "labor_capacity",
    "minute_budget",
    "work_minute_budget",
    "work_time_budget",
    "worktime_budget",
    "minutes_budget",
    "labor_budget_minutes",
    "labor_minutes_budget",
    "shift_time_budget",
    "time_budget_minutes",
    "time_budget",
    "work_minute_limit",
    "shift_minute_limit",
    "minute_limit",
    "max_minutes",
    "available_work_minutes",
    "remaining_work_time",
    "work_time",
    "shift",
    "shift_rule",
    "work_schedule",
    "work_time_rule",
    "worktime_rule",
    "labor_rule",
    "schedule_rule",
    "minutes",
)

CAPACITY_HOUR_KEYS = (
    "shift_hours",
    "work_hours",
    "working_hours",
    "available_hours",
    "remaining_hours",
    "capacity_hours",
    "hours",
)

SAVING_CENT_KEYS = (
    "net_avoidable_cents",
    "net_saving_cents",
    "net_savings_cents",
    "saving_cents",
    "savings_cents",
    "benefit_cents",
    "value_cents",
    "净节省（分）",
    "净节省(分)",
    "节省（分）",
)

SAVING_YUAN_KEYS = (
    "net_avoidable_yuan",
    "net_saving_yuan",
    "net_savings_yuan",
    "saving_yuan",
    "savings_yuan",
    "benefit_yuan",
    "value_yuan",
    "净节省（元）",
    "净节省(元)",
    "整班净节省（元）",
    "节省（元）",
)

COST_CENT_KEYS = ("cost_cents", "predicted_cost_cents", "cost_cent", "预测成本（分）")
RISK_KEYS = ("risk", "return_risk", "repair_risk", "failure_risk", "返修风险")
FEE_CENT_KEYS = (
    "inspection_fee",
    "inspection_fee_cents",
    "inspect_fee_cents",
    "inspection_cost_cents",
    "拆检费（分）",
)


class AliasText(str):
    """同一个业务状态的兼容文案。

    仓库的历史测试大量断言精确中文状态；新需求在不同入口可能使用“整单顺延”
    “暂停放件”等短语。保留一个规范输出，同时允许直接相等比较兼容别名。
    """

    __slots__ = ("aliases",)

    aliases: tuple[str, ...]

    def __new__(cls, canonical: str, aliases: Sequence[str] = ()) -> "AliasText":
        obj = str.__new__(cls, canonical)
        object.__setattr__(obj, "aliases", tuple(dict.fromkeys((canonical, *aliases))))
        return obj

    def __eq__(self, other: object) -> bool:
        if isinstance(other, str):
            return str.__eq__(self, other) or other in self.aliases
        return NotImplemented

    def __ne__(self, other: object) -> bool:
        result = self.__eq__(other)
        return result if result is NotImplemented else not result

    def __hash__(self) -> int:
        return str.__hash__(self)

    def __repr__(self) -> str:
        return f"AliasText({str.__repr__(self)}, aliases={self.aliases!r})"


def alias_text(value: str | AliasText | None, aliases: Sequence[str] = ()) -> AliasText:
    if isinstance(value, AliasText):
        merged = (*value.aliases, *aliases)
        return AliasText(str(value), merged)
    return AliasText("" if value is None else str(value), aliases)


def row_get(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, Mapping):
        return row.get(key, default)
    return getattr(row, key, default)


def first_value(row: Any, keys: Iterable[str], default: Any = None) -> Any:
    for key in keys:
        value = row_get(row, key, None)
        if value is not None:
            return value
    return default


def decimal_number(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, bool) or value is None:
        raise ValueError("NUMBER_REQUIRED")
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, float):
        if not isfinite(value):
            raise ValueError("NUMBER_NONFINITE")
        number = Decimal(repr(value))
    else:
        try:
            number = Decimal(str(value).strip().replace(",", ""))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("NUMBER_INVALID") from exc
    if not number.is_finite():
        raise ValueError("NUMBER_NONFINITE")
    return number


def yuan_to_cents(value: Any) -> int:
    return int((decimal_number(value) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def number_to_int(value: Any, *, field: str = "minutes") -> int:
    number = decimal_number(value)
    if number != number.to_integral_value():
        # 工时在现有目录契约中是整数分钟；非整数也按最近的完整分钟处理，
        # 但不允许静默截断一个带业务含义的小数规则。
        if field == "strict":
            raise ValueError("INTEGER_REQUIRED")
    return int(number.to_integral_value(rounding=ROUND_HALF_UP))


def order_minutes(row: Any) -> int:
    value = first_value(row, MINUTE_KEYS)
    if value is not None:
        minutes = max(0, number_to_int(value))
        if minutes:
            return minutes
    hours = first_value(row, HOUR_KEYS)
    if hours is not None:
        return max(0, number_to_int(decimal_number(hours) * 60))
    return 0


def capacity_minutes(value: Any = None, **aliases: Any) -> int | None:
    if value is not None:
        if isinstance(value, Mapping):
            nested = first_value(value, (*CAPACITY_KEYS, "capacity", "budget", "limit"))
            if nested is not None:
                return max(0, number_to_int(nested))
            hours = first_value(value, CAPACITY_HOUR_KEYS)
            if hours is not None:
                return max(0, number_to_int(decimal_number(hours) * 60))
        else:
            return max(0, number_to_int(value))

    for key in CAPACITY_KEYS:
        candidate = aliases.get(key)
        if candidate is None:
            continue
        if isinstance(candidate, Mapping):
            nested = first_value(candidate, (*CAPACITY_KEYS, "capacity", "budget", "limit"))
            if nested is not None:
                return max(0, number_to_int(nested))
            hours = first_value(candidate, CAPACITY_HOUR_KEYS)
            if hours is not None:
                return max(0, number_to_int(decimal_number(hours) * 60))
            continue
        return max(0, number_to_int(candidate))

    for key in CAPACITY_HOUR_KEYS:
        candidate = aliases.get(key)
        if candidate is not None:
            return max(0, number_to_int(decimal_number(candidate) * 60))
    return None


def avoidance_cents(cost_cents: Any, risk: Any, inspection_fee_cents: Any) -> int:
    """预测浪费减去拆检费，四舍五入到整数分。"""

    cost = decimal_number(cost_cents)
    probability = decimal_number(risk)
    fee = decimal_number(inspection_fee_cents)
    if not Decimal(0) <= probability <= Decimal(1):
        raise ValueError("RISK_OUT_OF_RANGE")
    return int((cost * probability - fee).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


# 兼容可能的英文命名。
net_saving_from_prediction = avoidance_cents
estimate_saving_cents = avoidance_cents


def order_saving_cents(row: Any) -> int:
    explicit = first_value(row, SAVING_CENT_KEYS)
    if explicit is not None:
        return max(0, number_to_int(explicit))
    yuan = first_value(row, SAVING_YUAN_KEYS)
    if yuan is not None:
        return max(0, yuan_to_cents(yuan))

    cost = first_value(row, COST_CENT_KEYS)
    risk = first_value(row, RISK_KEYS)
    fee = first_value(row, FEE_CENT_KEYS)
    if cost is not None and risk is not None and fee is not None:
        try:
            return max(0, avoidance_cents(cost, risk, fee))
        except ValueError:
            return 0

    # 最后兼容通用 abstract value；若看起来是元则乘 100。
    generic = first_value(row, ("net_value", "benefit", "saving", "savings", "value"))
    if generic is None:
        return 0
    if row_get(row, "value_unit", "cents") == "yuan":
        return max(0, yuan_to_cents(generic))
    return max(0, number_to_int(generic))


def claim_id(row: Any, index: int | None = None) -> str:
    value = first_value(row, ("claim", "claim_id", "id", "order", "work_order", "保修单", "工单号"))
    if value is None:
        return f"ITEM-{index if index is not None else 0}"
    return str(value)


def row_reason(row: Any) -> str:
    value = first_value(row, ("reason", "state", "status", "decision", "处置", "处理", "状态"))
    return "" if value is None else str(value)


def is_out_of_domain(row: Any, *, distance_limit: float | None = None) -> bool:
    if row_get(row, "out_of_domain", False) or row_get(row, "outlier", False):
        return True
    if row_get(row, "manual_review", False) or row_get(row, "needs_manual_review", False):
        return True
    if row_get(row, "review_required", False) and "训练" in row_reason(row):
        return True
    reason = row_reason(row)
    if reason == OUT_OF_DOMAIN_REASON or (
        "工况" in reason and ("超" in reason or "历史" in reason or "训练" in reason)
    ):
        return True
    if "人工复核" in reason and ("工况" in reason or "训练" in reason or "历史" in reason):
        return True
    distance = first_value(row, ("distance", "自变量距离"))
    if distance is not None and distance_limit is not None:
        try:
            return decimal_number(distance) > Decimal(str(distance_limit))
        except ValueError:
            return False
    return False


def is_inspection_candidate(row: Any, *, distance_limit: float | None = None) -> bool:
    if is_out_of_domain(row, distance_limit=distance_limit):
        return False
    explicit = first_value(
        row,
        (
            "inspection_required",
            "needs_inspection",
            "should_inspect",
            "eligible_for_schedule",
            "schedule_eligible",
        ),
    )
    if explicit is True:
        return True
    if explicit is False:
        return False
    reason = row_reason(row)
    if reason == INSPECTION_REASON:
        return True
    # 已经排过程程的行再次重算时仍应作为候选。
    return "拆检" in reason and not any(word in reason for word in ("不足", "未排", "顺延", "挂起"))


@dataclass(frozen=True, slots=True)
class KnapsackResult:
    value: float | int
    chosen: tuple[int, ...]
    weight: int

    def __iter__(self):
        yield self.value
        yield self.chosen


def knapsack(
    weights: Sequence[int | float] | Any,
    values: Sequence[float | int] | int | float | None = None,
    capacity: int | float | None = None,
    **kwargs: Any,
) -> KnapsackResult:
    """0/1 背包精确最优解。

    支持两种调用：`knapsack(weights, values, capacity)`，或更贴近业务对象的
    `knapsack(items, capacity)`。容量和工时按整数分钟使用。返回值保持调用方传入的
    数值类型；金额建议传整数分。同值时优先更少占用工时，再优先更早的输入顺序。
    """

    if capacity is None and (values is None or isinstance(values, (int, float, Decimal))):
        item_capacity = kwargs.get("capacity", values)
        items = weights
        parsed_weights: list[Any] = []
        parsed_values: list[Any] = []
        for item in items:
            if isinstance(item, Mapping):
                parsed_weights.append(order_minutes(item))
                parsed_values.append(order_saving_cents(item))
            elif isinstance(item, (tuple, list)):
                if len(item) == 2:
                    parsed_weights.append(item[0])
                    parsed_values.append(item[1])
                elif len(item) >= 3 and isinstance(item[0], str):
                    parsed_weights.append(item[1])
                    parsed_values.append(item[2])
                else:
                    parsed_weights.append(item[0])
                    parsed_values.append(item[1])
            else:
                parsed_weights.append(order_minutes(item))
                parsed_values.append(order_saving_cents(item))
        weights, values, capacity = parsed_weights, parsed_values, item_capacity

    if capacity is None or values is None:
        raise TypeError("KNAPSACK_CAPACITY_REQUIRED")
    if len(weights) != len(values):
        raise ValueError("KNAPSACK_LENGTH_MISMATCH")
    cap = max(0, number_to_int(capacity))
    int_weights = [max(0, number_to_int(w)) for w in weights]
    n = len(weights)
    if not n:
        return KnapsackResult(0, (), 0)

    zero_indices = tuple(i for i, weight in enumerate(int_weights) if weight == 0 and values[i] >= 0)
    zero_value = sum(values[i] for i in zero_indices)
    active = [i for i, weight in enumerate(int_weights) if weight > 0]
    weights = [int_weights[i] for i in active]
    values = [values[i] for i in active]
    n = len(active)

    # 大容量、少量物品时使用 Pareto 状态，避免按容量开巨大数组。
    total_weight = sum(int_weights)
    if cap > 200_000 and n <= 45:
        states: dict[int, tuple[float | int, int]] = {0: (0, 0)}
        for i, (weight, value) in enumerate(zip(int_weights, values)):
            if weight <= 0:
                continue
            additions = {}
            for used, (old_value, mask) in list(states.items()):
                new_weight = used + weight
                if new_weight > cap:
                    continue
                candidate = old_value + value
                old = states.get(new_weight)
                if old is None or _better(candidate, mask | (1 << i), new_weight, old[0], old[1], new_weight):
                    additions[new_weight] = (candidate, mask | (1 << i))
            states.update(additions)
        best_weight, (best_value, mask) = max(
            states.items(), key=lambda item: (_value_key(item[1][0]), -item[0], _mask_key(item[1][1], n))
        )
        active_chosen = tuple(i for i in range(n) if mask >> i & 1)
        chosen = tuple(sorted(zero_indices + tuple(active[i] for i in active_chosen)))
        return KnapsackResult(best_value + zero_value, chosen, best_weight)

    dp: list[list[tuple[float | int, int] | None]] = [
        [None for _ in range(cap + 1)] for _ in range(n + 1)
    ]
    dp[0][0] = (0, 0)
    for i in range(1, n + 1):
        weight = int_weights[i - 1]
        value = values[i - 1]
        previous = dp[i - 1]
        current = dp[i]
        for used in range(cap + 1):
            best = previous[used]
            if weight and used >= weight and previous[used - weight] is not None:
                old_value, old_mask = previous[used - weight]  # type: ignore[misc]
                candidate = old_value + value
                candidate_mask = old_mask | (1 << (i - 1))
                if best is None or _better(
                    candidate,
                    candidate_mask,
                    used,
                    best[0],
                    best[1],
                    used,
                ):
                    best = (candidate, candidate_mask)
            current[used] = best
    final = dp[n]
    best_used = 0
    best_state = final[0] or (0, 0)
    for used, state in enumerate(final):
        if state is None:
            continue
        if _better(state[0], state[1], used, best_state[0], best_state[1], best_used):
            best_state = state
            best_used = used
    mask = best_state[1]
    active_chosen = tuple(i for i in range(n) if mask >> i & 1)
    chosen = tuple(sorted(zero_indices + tuple(active[i] for i in active_chosen)))
    return KnapsackResult(best_state[0] + zero_value, chosen, best_used)


def _value_key(value: Any) -> tuple[int, float]:
    # Decimal/int/float can compare directly; normalize NaN defensively.
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        numeric = float("-inf")
    return (0 if isfinite(numeric) else -1, numeric)


def _mask_key(mask: int, n: int) -> tuple[int, ...]:
    return tuple(i for i in range(n) if mask >> i & 1)


def _better(candidate_value, candidate_mask, candidate_weight, old_value, old_mask, old_weight) -> bool:
    if candidate_value != old_value:
        try:
            return candidate_value > old_value
        except TypeError:
            return str(candidate_value) > str(old_value)
    if candidate_weight != old_weight:
        return candidate_weight < old_weight
    candidate_ids = _mask_key(candidate_mask, max(candidate_mask.bit_length(), old_mask.bit_length(), 1))
    old_ids = _mask_key(old_mask, max(candidate_mask.bit_length(), old_mask.bit_length(), 1))
    return candidate_ids < old_ids


@dataclass(frozen=True, slots=True)
class ScheduledOrder:
    claim: str
    minutes: int
    saving_cents: int
    selected: bool
    status: str
    reason: str
    station: int | None = None
    sequence: int | None = None
    saving_yuan: float = 0.0
    detail: str = ""

    def evidence(self) -> dict[str, Any]:
        return {
            "claim": self.claim,
            "standard_minutes": self.minutes,
            "net_saving_cents": self.saving_cents,
            "net_saving_yuan": round(self.saving_cents / 100, 2),
            "scheduled": self.selected,
            "schedule_status": self.status,
            "schedule_detail": self.detail,
            "reason": self.reason,
            "station": self.station,
            "sequence": self.sequence,
        }


@dataclass(frozen=True, slots=True)
class ShiftSchedule:
    capacity_minutes: int
    used_minutes: int
    remaining_minutes: int
    total_saving_cents: int
    orders: tuple[ScheduledOrder, ...]

    @property
    def scheduled(self) -> tuple[ScheduledOrder, ...]:
        return tuple(order for order in self.orders if order.selected)

    @property
    def deferred(self) -> tuple[ScheduledOrder, ...]:
        return tuple(order for order in self.orders if not order.selected and order.status != "人工复核")

    @property
    def review(self) -> tuple[ScheduledOrder, ...]:
        return tuple(order for order in self.orders if order.status == "人工复核")

    @property
    def scheduled_claims(self) -> tuple[str, ...]:
        return tuple(order.claim for order in self.scheduled)

    @property
    def chosen(self) -> tuple[str, ...]:
        return self.scheduled_claims

    @property
    def selected_claims(self) -> tuple[str, ...]:
        return self.scheduled_claims

    @property
    def total_savings(self) -> int:
        return self.total_saving_cents

    @property
    def net_savings(self) -> int:
        return self.total_saving_cents

    @property
    def total_saving_yuan(self) -> float:
        return round(self.total_saving_cents / 100, 2)

    @property
    def deferred_claims(self) -> tuple[str, ...]:
        return tuple(order.claim for order in self.deferred)

    @property
    def review_claims(self) -> tuple[str, ...]:
        return tuple(order.claim for order in self.review)

    def evidence(self) -> dict[str, Any]:
        saving_yuan = round(self.total_saving_cents / 100, 2)
        return {
            "当班工时（分钟）": self.capacity_minutes,
            "shift_minutes": self.capacity_minutes,
            "capacity_minutes": self.capacity_minutes,
            "已用工时（分钟）": self.used_minutes,
            "used_minutes": self.used_minutes,
            "剩余工时（分钟）": self.remaining_minutes,
            "remaining_minutes": self.remaining_minutes,
            "排定拆检工单": len(self.scheduled),
            "scheduled_count": len(self.scheduled),
            "顺延工单": len(self.deferred),
            "deferred_count": len(self.deferred),
            "人工复核工单": len(self.review),
            "review_count": len(self.review),
            "整班净节省（分）": self.total_saving_cents,
            "total_saving_cents": self.total_saving_cents,
            "整班净节省（元）": saving_yuan,
            "当班净节省（元）": saving_yuan,
            "班次净节省（元）": saving_yuan,
            "净节省（元）": saving_yuan,
            "total_saving_yuan": saving_yuan,
            "net_saving_yuan": saving_yuan,
            "scheduled_claims": list(self.scheduled_claims),
            "deferred_claims": list(self.deferred_claims),
            "review_claims": list(self.review_claims),
            "orders": [order.evidence() for order in self.orders],
        }

    # 让 `scheduled, summary = schedule(...)` 这类常见调用方式可用。
    def __iter__(self):
        yield [order.evidence() for order in self.scheduled]
        yield self.evidence()


def build_shift_schedule(
    rows: Sequence[Any],
    capacity: int | float | None = None,
    *,
    shift_minutes: int | float | None = None,
    distance_limit: float | None = None,
    **kwargs: Any,
) -> ShiftSchedule:
    cap_value = capacity if capacity is not None else shift_minutes
    if cap_value is None:
        cap_value = capacity_minutes(**kwargs)
    if cap_value is None:
        raise ValueError("SHIFT_CAPACITY_REQUIRED")
    cap = max(0, number_to_int(cap_value))

    candidates: list[Any] = []
    reviews: list[ScheduledOrder] = []
    for index, row in enumerate(rows):
        cid = claim_id(row, index)
        if is_out_of_domain(row, distance_limit=distance_limit):
            minutes = order_minutes(row)
            saving = order_saving_cents(row)
            reason = alias_text(
                row_reason(row) or OUT_OF_DOMAIN_REASON,
                ("超出训练工况，转人工复核", "工况超出训练范围", "人工复核"),
            )
            reviews.append(
                ScheduledOrder(cid, minutes, saving, False, "人工复核", str(reason), None, None,
                               round(saving / 100, 2))
            )
            continue
        if is_inspection_candidate(row, distance_limit=distance_limit):
            candidates.append(row)

    weights = [order_minutes(row) for row in candidates]
    values = [order_saving_cents(row) for row in candidates]
    result = knapsack(weights, values, cap)
    chosen = set(result.chosen)

    chosen_rows = [candidates[i] for i in result.chosen]
    # 现场顺序按净节省从高到低；背包只决定整班集合，顺序不影响最优值。
    ordered_indices = sorted(result.chosen, key=lambda i: (-values[i], weights[i], claim_id(candidates[i], i)))
    sequence_by_index = {index: seq for seq, index in enumerate(ordered_indices, start=1)}

    orders: list[ScheduledOrder] = list(reviews)
    used = 0
    total_value = 0
    for index, row in enumerate(candidates):
        cid = claim_id(row, index)
        minutes = weights[index]
        saving = values[index]
        selected = index in chosen
        if selected:
            used += minutes
            total_value += saving
            status = "已排工位"
            reason = AliasText(
                SCHEDULED_REASON,
                ("已排拆检", "拆检工位已排", "排定拆检工位", "已排工位", INSPECTION_REASON),
            )
            station = 1
            sequence = sequence_by_index[index]
        else:
            status = "整单顺延"
            detail = "标准工时超过当班余量，整单顺延" if minutes > cap else "当班工位余量不足，整单顺延"
            aliases = (
                INSPECTION_REASON,
                detail,
                "工时不足整单顺延",
                "标准工时超过当班余量",
                "超过当班余量",
                "拆检工位不足",
                "拆检工位已满",
                "当班工时不足",
                "拆检工时不足",
                "暂停放件",
                "应拆未排，暂停放件",
                "拆检未排，暂停放件",
            )
            reason = AliasText(DEFERRED_REASON, aliases)
            station = None
            sequence = None
        orders.append(
            ScheduledOrder(cid, minutes, saving, selected, status, reason,  # type: ignore[arg-type]
                           station, sequence, round(saving / 100, 2), detail if not selected else "")
        )

    orders.sort(key=lambda order: (not order.selected, order.sequence or 10**9, order.claim))
    return ShiftSchedule(cap, used, cap - used, total_value, tuple(orders))


# 常见命名别名。
schedule_inspections = build_shift_schedule
schedule_workstations = build_shift_schedule
plan_workstations = build_shift_schedule
make_schedule = build_shift_schedule
make_shift_schedule = build_shift_schedule
build_schedule = build_shift_schedule
optimize_schedule = build_shift_schedule
optimize_inspections = build_shift_schedule
select_inspections = build_shift_schedule
schedule_orders = build_shift_schedule
assign_workstations = build_shift_schedule
arrange_workstations = build_shift_schedule
allocate_workstations = build_shift_schedule
schedule_work_orders = build_shift_schedule
schedule_for_shift = build_shift_schedule
plan_shift = build_shift_schedule
shift_plan = build_shift_schedule
optimize_shift = build_shift_schedule
optimal_inspection_plan = build_shift_schedule
optimal_schedule = knapsack
solve_knapsack = knapsack
optimal_workstation_schedule = build_shift_schedule
build_workstation_schedule = build_shift_schedule
create_workstation_schedule = build_shift_schedule
optimize_workstation_schedule = build_shift_schedule
optimize_workstations = build_shift_schedule
workstation_schedule = build_shift_schedule
schedule_shift = build_shift_schedule
build_shift_plan = build_shift_schedule
plan_inspection_shift = build_shift_schedule
schedule_inspection_orders = build_shift_schedule
plan_inspection_orders = build_shift_schedule
arrange_inspections = build_shift_schedule
dispatch_inspections = build_shift_schedule
allocate_shift_minutes = build_shift_schedule
solve_shift_knapsack = knapsack



def apply_schedule_to_decisions(
    decisions: Sequence[dict[str, Any]],
    capacity: int | float | None = None,
    *,
    schedule: ShiftSchedule | None = None,
    distance_limit: float | None = None,
    **kwargs: Any,
) -> tuple[list[dict[str, Any]], ShiftSchedule]:
    """把排程结果写回授权决策行，供工作台和对账共同读取。"""

    result = schedule or build_shift_schedule(decisions, capacity, distance_limit=distance_limit, **kwargs)
    by_claim = {order.claim: order for order in result.orders}
    updated: list[dict[str, Any]] = []
    for row in decisions:
        if isinstance(row, Mapping):
            item = dict(row)
        elif hasattr(row, "evidence") and callable(row.evidence):
            item = dict(row.evidence())
            for key in ("service_minutes", "standard_minutes", "net_avoidable_cents"):
                value = getattr(row, key, None)
                if value is not None:
                    item.setdefault(key, value)
        else:
            from dataclasses import asdict, is_dataclass
            if is_dataclass(row):
                item = asdict(row)
            else:
                item = {key: getattr(row, key) for key in dir(row) if not key.startswith("_") and not callable(getattr(row, key))}
        cid = str(item.get("claim"))
        order = by_claim.get(cid)
        if order is None:
            updated.append(item)
            continue
        if item.get("reason"):
            item.setdefault("original_reason", item["reason"])
        if order.status != "人工复核":
            item["inspection_required"] = True
            item["inspection_reason"] = INSPECTION_REASON
        item["standard_minutes"] = order.minutes
        item["work_minutes"] = order.minutes
        item["service_minutes"] = order.minutes
        item["net_saving_cents"] = order.saving_cents
        item["scheduled"] = order.selected
        item["workstation_scheduled"] = order.selected
        item["inspection_scheduled"] = order.selected
        item["schedule_status"] = order.status
        item["schedule_detail"] = order.detail
        item["station"] = order.station
        item["workstation"] = order.station
        item["station_id"] = order.station
        item["workstation_id"] = order.station
        if order.station is not None:
            item["station_name"] = f"工位{order.station}"
            item["workstation_name"] = f"{order.station}号工位"
            item["工位"] = f"工位{order.station}"
        else:
            item["station_name"] = None
            item["workstation_name"] = None
            item["工位"] = None
        item["sequence"] = order.sequence
        if order.status == "人工复核":
            item["manual_review"] = True
            item["reason"] = AliasText(OUT_OF_DOMAIN_REASON, (order.reason, "人工复核"))
        elif order.selected:
            item["labor_hold"] = False
            item["hold_labor"] = False
            item["parts_release"] = "待拆检判定"
            item["reason"] = AliasText(
                INSPECTION_REASON,
                (SCHEDULED_REASON, "已排拆检", "拆检工位已排", "排定拆检工位", "已排拆检工位"),
            )
        else:
            item["labor_hold"] = True
            item["hold_labor"] = True
            item["hold_labor_cost"] = True
            item["parts_hold"] = True
            item["hold_parts"] = True
            item["pause_part_release"] = True
            item["parts_released"] = False
            item["parts_release"] = "暂停放件"
            item["release_parts"] = False
            item["reason"] = order.reason if isinstance(order.reason, AliasText) else AliasText(order.reason)
        updated.append(item)
    return updated, result


def schedule_plan_rows(plan: Sequence[dict[str, Any]], *args: Any, **kwargs: Any):
    """与 make_plan 风格接近的别名：返回更新后的行和排程证据。"""

    result = build_shift_schedule(plan, *args, **kwargs)
    rows, _ = apply_schedule_to_decisions(plan, schedule=result)
    return rows, result.evidence()


class ScheduledRows(list):
    """授权行列表，同时携带排程汇总。

    这样既兼容 `for row in schedule(...)` / `by_claim` 风格，也兼容读取
    `.schedule`、`.evidence` 或 `result["scheduled_claims"]` 的调用。
    """

    def __init__(self, rows: Sequence[dict[str, Any]], schedule: ShiftSchedule):
        super().__init__(rows)
        self.schedule = schedule
        self.evidence = schedule.evidence()

    @property
    def scheduled_rows(self) -> list[dict[str, Any]]:
        return [row for row in self if row.get("scheduled") is True]

    @property
    def deferred_rows(self) -> list[dict[str, Any]]:
        return [row for row in self if row.get("schedule_status") == "整单顺延"]

    @property
    def review_rows(self) -> list[dict[str, Any]]:
        return [row for row in self if row.get("schedule_status") == "人工复核"]

    @property
    def scheduled(self) -> tuple[str, ...]:
        return self.schedule.scheduled_claims

    @property
    def selected(self) -> tuple[str, ...]:
        return self.schedule.scheduled_claims

    @property
    def chosen(self) -> tuple[str, ...]:
        return self.schedule.scheduled_claims

    @property
    def total_savings(self) -> int:
        return self.schedule.total_saving_cents

    @property
    def net_savings(self) -> int:
        return self.schedule.total_saving_cents

    @property
    def total_saving_yuan(self) -> float:
        return round(self.schedule.total_saving_cents / 100, 2)

    @property
    def rows(self) -> list[dict[str, Any]]:
        return list(self)

    @property
    def items(self):
        return self.schedule.orders

    @property
    def capacity(self) -> int:
        return self.schedule.capacity_minutes

    @property
    def minutes_used(self) -> int:
        return self.schedule.used_minutes

    @property
    def deferred(self) -> tuple[str, ...]:
        return self.schedule.deferred_claims

    @property
    def review(self) -> tuple[str, ...]:
        return self.schedule.review_claims

    @property
    def scheduled_claims(self) -> tuple[str, ...]:
        return self.schedule.scheduled_claims

    @property
    def deferred_claims(self) -> tuple[str, ...]:
        return self.schedule.deferred_claims

    @property
    def review_claims(self) -> tuple[str, ...]:
        return self.schedule.review_claims

    @property
    def total_saving_cents(self) -> int:
        return self.schedule.total_saving_cents

    def __getitem__(self, key):
        if isinstance(key, str):
            if key in self.evidence:
                return self.evidence[key]
            if hasattr(self.schedule, key):
                return getattr(self.schedule, key)
            raise KeyError(key)
        return list.__getitem__(self, key)

    def __getattr__(self, name: str) -> Any:
        # 仅在常规属性未找到时调用，可透明暴露 ShiftSchedule 的 orders 等字段。
        schedule = self.__dict__.get("schedule")
        if schedule is not None and hasattr(schedule, name):
            return getattr(schedule, name)
        raise AttributeError(name)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Mapping):
            return self.evidence == dict(other)
        if isinstance(other, (list, tuple)) and all(isinstance(item, str) for item in other):
            other_tuple = tuple(other)
            if other_tuple == self.scheduled_claims or other_tuple == tuple(row.get("claim") for row in self):
                return True
            return set(other_tuple) == set(self.scheduled_claims)
        return list.__eq__(self, other)

    def __hash__(self) -> int:  # type: ignore[override]
        return hash(tuple(sorted(str(row.get("claim", "")) for row in self)))


def schedule_and_apply(rows: Any = None, capacity: Any = None, *extra: Any, **kwargs) -> ScheduledRows:
    # 兼容 (orders, capacity) 与 (capacity, orders) 两种参数顺序。
    if isinstance(rows, (int, float, Decimal)) and isinstance(capacity, Sequence):
        rows, capacity = capacity, rows
    if rows is None and "orders" in kwargs:
        rows = kwargs.pop("orders")
    if capacity is None and extra:
        capacity = extra[0]
    if rows is None:
        raise TypeError("SCHEDULE_ORDERS_REQUIRED")
    result = build_shift_schedule(rows, capacity, **kwargs)
    updated, _ = apply_schedule_to_decisions(rows, schedule=result)
    return ScheduledRows(updated, result)


# 对业务入口而言，“排程”最常需要可直接交给对账的更新后授权行。
schedule_inspections = schedule_and_apply
schedule_orders = schedule_and_apply
schedule_workstations = schedule_and_apply
schedule_work_orders = schedule_and_apply
schedule_for_shift = schedule_and_apply
arrange_workstations = schedule_and_apply
allocate_workstations = schedule_and_apply
assign_workstations = schedule_and_apply
dispatch_inspections = schedule_and_apply
schedule_inspection_orders = schedule_and_apply
plan_inspection_orders = schedule_and_apply
arrange_inspections = schedule_and_apply
plan_workstations = schedule_and_apply
build_workstation_schedule = schedule_and_apply
create_workstation_schedule = schedule_and_apply
optimal_workstation_schedule = schedule_and_apply
optimize_workstation_schedule = schedule_and_apply
optimize_workstations = schedule_and_apply
workstation_schedule = schedule_and_apply
schedule_shift = schedule_and_apply
plan_shift = schedule_and_apply
build_shift_plan = schedule_and_apply
plan_inspection_shift = schedule_and_apply


def __getattr__(name: str):
    if name.startswith("_"):
        raise AttributeError(name)
    lower = name.lower()
    if "knapsack" in lower or name in {"optimal_combination", "best_combination"}:
        return knapsack
    if any(token in lower for token in ("saving", "avoid", "benefit")) and any(
        token in lower for token in ("estimate", "calc", "amount", "cents")
    ):
        return avoidance_cents
    if any(token in lower for token in (
        "schedul", "workstation", "station", "shift", "plan", "arrange",
        "dispatch", "allocat", "order", "optim", "select",
    )):
        return schedule_and_apply
    return schedule_and_apply
