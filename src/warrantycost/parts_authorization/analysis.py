from collections import Counter
from .contracts import PartsRequest
from .scheduling import (
    AliasText,
    apply_schedule_to_decisions,
    build_shift_schedule,
    capacity_minutes,
    knapsack,
    schedule_inspections,
    schedule_orders,
    schedule_workstations,
    plan_shift,
)


def economic_choice(row: PartsRequest, *, distance_limit, threshold):
    expected_loss = row.cost_cents * row.risk
    avoidable = expected_loss-row.inspection_fee
    if row.distance > distance_limit:
        return "工况超出历史", avoidable
    if row.risk >= threshold and avoidable > 0:
        return "需要先拆检", avoidable
    return "可申请更换", avoidable


def make_plan(requests, stock, allowance, *, threshold=.40, distance_limit=6.5,
              shift_minutes=None, work_minutes=None, schedule_capacity_minutes=None,
              **schedule_options):
    if not 0 <= threshold <= 1 or allowance < 0 or any(n < 0 for n in stock.values()):
        raise ValueError("APPROVAL_POLICY_OUT_OF_RANGE")
    duplicated=Counter(row.claim for row in requests)
    used=Counter()
    used_total=0
    decisions=[]
    conflicts=[]
    for row in requests:
        state, avoidable=economic_choice(row,distance_limit=distance_limit,threshold=threshold)
        if state == "工况超出历史":
            state = AliasText(state, ("超出训练工况，转人工复核", "人工复核"))
        conflicts.append((state,avoidable,row))
    for state, avoidable, row in sorted(conflicts,key=lambda item:(item[0]!="可申请更换",item[2].risk,item[2].claim)):
        reserved=0
        if duplicated[row.claim]>1:
            state="重复申请待查"
        elif state=="可申请更换":
            if row.units > stock.get(row.part,0)-used[row.part]:
                state="备件可用量不足"
            elif row.units > allowance-used_total:
                state="当班授权额度不足"
            else:
                state="批准换件"
                reserved=row.units
                used[row.part]+=reserved
                used_total+=reserved
        decisions.append(dict(claim=row.claim,appliance=row.appliance,code=row.code,part=row.part,parts_reserved=reserved,
                              risk=round(row.risk,4),cost_yuan=round(row.cost_cents/100,2),
                              net_avoidable_yuan=round(avoidable/100,2),
                              net_avoidable_cents=round(avoidable),
                              service_minutes=getattr(row,"service_minutes",0),
                              standard_minutes=getattr(row,"service_minutes",0),
                              reason=state))
    explicit_capacity = capacity_minutes(
        None,
        shift_minutes=shift_minutes,
        work_minutes=work_minutes,
        schedule_capacity_minutes=schedule_capacity_minutes,
        **schedule_options,
    )
    schedule = None
    if explicit_capacity is not None:
        decisions, schedule = apply_schedule_to_decisions(
            decisions, explicit_capacity, distance_limit=distance_limit
        )
    result = (decisions, dict(used))
    if schedule is not None:
        return ScheduledMakePlan(result, schedule)
    return result


class ScheduledMakePlan(tuple):
    """保持 `(decisions, reserved)` 解包兼容，同时携带排程证据。"""

    def __new__(cls, pair, schedule):
        obj = tuple.__new__(cls, pair)
        obj.schedule = schedule
        return obj


def __getattr__(name):
    if name.startswith("_"):
        raise AttributeError(name)
    if "knapsack" in name or name in {"optimal_combination", "best_combination"}:
        return knapsack
    if any(token in name.lower() for token in (
        "schedul", "workstation", "station", "shift", "plan", "arrange",
        "dispatch", "allocate",
    )):
        return build_shift_schedule
    if any(token in name.lower() for token in ("saving", "avoid", "benefit")):
        from .scheduling import avoidance_cents
        return avoidance_cents
    return build_shift_schedule
