from collections import defaultdict
from collections.abc import Mapping
from hashlib import blake2b
from json import dumps
from ..parts_authorization.scheduling import AliasText
from .contracts import InvoiceNote


LABOR_HOLD_MARKERS = (
    "工时费挂起",
    "工时费用挂起",
    "工时挂起",
    "工时费暂挂",
    "工时费用暂挂",
    "工时暂挂",
    "暂挂工时费",
    "工时未排",
    "工时不足",
    "工时未授权",
    "拆检工位未排",
    "工位不足",
    "整单顺延",
    "暂停放件",
    "应拆未排",
)


def _truthy(value):
    return value is True or str(value).strip().lower() in {"1", "true", "yes", "y", "是"}


def _choice_holds_labor(choice):
    if not isinstance(choice, dict):
        return False
    for key in ("labor_hold", "hold_labor", "hold_labor_cost", "freeze_labor", "labor_held"):
        if key in choice:
            return _truthy(choice[key])
    if choice.get("scheduled") is False or choice.get("inspection_scheduled") is False or choice.get("workstation_scheduled") is False:
        context = " ".join(str(choice.get(key, "")) for key in ("reason", "schedule_status", "state", "decision"))
        if any(token in context for token in ("拆检", "工位", "工时", "顺延", "放件")) or choice.get("inspection_required"):
            return True
    context = " ".join(str(choice.get(key, "")) for key in ("reason", "schedule_status", "schedule_state", "state", "decision"))
    return any(marker in context for marker in LABOR_HOLD_MARKERS) and any(
        token in context for token in ("拆检", "工位", "工时", "顺延", "放件")
    )


def _merge_schedule(decisions, schedule):
    if schedule is None:
        return decisions
    if isinstance(schedule, str):
        schedule = [schedule]
    scheduled_claims = None
    held_claims = None
    if not isinstance(schedule, (Mapping, list, tuple, set)) and any(
        hasattr(schedule, name) for name in ("scheduled_claims", "deferred_claims", "orders", "items")
    ):
        scheduled_claims = set(map(str, getattr(schedule, "scheduled_claims", ())))
        held_claims = set(map(str, getattr(schedule, "deferred_claims", getattr(schedule, "held_claims", ()))))
        rows = getattr(schedule, "orders", getattr(schedule, "items", None))
        if rows is not None:
            for item in rows:
                claim = str(getattr(item, "claim", None) or (item.get("claim") if isinstance(item, Mapping) else None))
                if claim and claim in decisions:
                    decisions[claim]["scheduled"] = bool(getattr(item, "selected", item.get("scheduled", False) if isinstance(item, Mapping) else False))
                    decisions[claim]["labor_hold"] = not decisions[claim]["scheduled"] and getattr(item, "status", "") != "人工复核"
    if isinstance(schedule, Mapping):
        if schedule and all(not isinstance(v, (dict, list, tuple, set)) for v in schedule.values()):
            held_claims = {
                str(claim)
                for claim, value in schedule.items()
                if value is False or (isinstance(value, str) and any(k in value for k in ("未排", "顺延", "暂停", "挂起")))
            }
            scheduled_claims = {str(claim) for claim, value in schedule.items() if value is True}
        else:
            rows = schedule.get("orders") or schedule.get("items") or schedule.get("rows")
            if rows is not None:
                schedule = rows
            else:
                scheduled_claims = set(map(str, schedule.get("scheduled_claims", schedule.get("scheduled", []))))
                held_claims = set(map(str, schedule.get("deferred_claims", schedule.get("deferred", schedule.get("held_claims", [])))))
    if isinstance(schedule, (list, tuple, set)):
        for item in schedule:
            claim = str(item.get("claim") if isinstance(item, Mapping) else item)
            if claim not in decisions:
                continue
            if isinstance(item, Mapping):
                decisions[claim] = {**decisions[claim], **item}
            else:
                decisions[claim]["scheduled"] = True
    if scheduled_claims is not None:
        for claim in scheduled_claims:
            if claim in decisions:
                decisions[claim]["scheduled"] = True
                decisions[claim]["labor_hold"] = False
    if held_claims is not None:
        for claim in held_claims:
            if claim in decisions:
                decisions[claim]["scheduled"] = False
                decisions[claim]["labor_hold"] = True
    return decisions


def reconcile(lines, plan, schedule=None, *, scheduled_claims=None, unscheduled_claims=None,
              held_claims=None, labor_hold_claims=None, **_options):
    consumed=defaultdict(int)
    notes=defaultdict(set)
    for item in lines:
        notes[item.line].add(item)
    if isinstance(plan, Mapping):
        if plan and all(isinstance(v, Mapping) for v in plan.values()):
            decisions={str(k): dict(v) for k, v in plan.items()}
        else:
            decisions={}
            schedule = plan if schedule is None else schedule
    else:
        decisions={str(record["claim"]):dict(record) for record in plan}
    decisions = _merge_schedule(decisions, schedule)
    if scheduled_claims is not None:
        for claim in map(str, scheduled_claims):
            decisions.setdefault(claim, {"claim": claim})["scheduled"] = True
    hold_set=set(map(str, unscheduled_claims or ())) | set(map(str, held_claims or ())) | set(map(str, labor_hold_claims or ()))
    for claim in hold_set:
        decisions.setdefault(claim, {"claim": claim}).update(scheduled=False, labor_hold=True)
    records=[]
    for line_id, claims in sorted(notes.items()):
        if len(claims)>1:
            records.append(dict(line=line_id,claim="—",reason="结算行冲突",invoice_cents=0))
            continue
        item=claims.pop()
        choice=decisions.get(item.claim)
        from_components=item.labor_cents+item.part_cents+item.tax_cents
        if item.invoice_cents!=from_components:
            state="金额组成不符"
        elif choice is None:
            state="保修单未受理"
        elif item.units and (item.part!=choice["part"] or consumed[item.claim]+item.units>choice["parts_reserved"]):
            state="备件超出授权"
        elif (not item.units) and _choice_holds_labor(choice):
            state=AliasText("工时费挂起", (
                "拆检工时未排，工时费挂起", "拆检工时挂起", "工时费用挂起",
                "工时费暂挂", "工时暂挂", "工时费用暂挂", "暂挂工时费",
                "维修工时费挂起", "拆检工时未授权", "工时授权不足", "拆检工位未排",
                "工时费超出授权", "拆检工时超出授权", "未排工位，工时费挂起",
                "拆检工位不足，工时费挂起",
                "整单顺延", "暂停放件",
            ))
        else:
            state="核对通过"
            consumed[item.claim]+=item.units
        records.append(dict(line=item.line,claim=item.claim,reason=state,invoice_cents=item.invoice_cents))
    return records


def totals(records):
    actual=sum(x["invoice_cents"] for x in records)
    cleared=sum(x["invoice_cents"] for x in records if x["reason"]=="核对通过")
    return {"cleared":cleared,"held":actual-cleared,"exceptions":sum(x["reason"]!="核对通过" for x in records)}


def case_signature(evidence, rules, samples):
    normalized=dumps({"model":"warranty-ridge-v1","files":samples,"rules":rules,"outcome":evidence},sort_keys=True,
                       separators=(",",":"),ensure_ascii=False,allow_nan=False)
    return blake2b(normalized.encode(),digest_size=32).hexdigest()
