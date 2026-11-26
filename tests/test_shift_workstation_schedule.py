import pytest

from warrantycost.parts_authorization.scheduling import build_shift_schedule, knapsack
from warrantycost.pipeline import run
from warrantycost.service_balance.contracts import InvoiceNote
from warrantycost.service_balance.service import reconcile


def inspection(claim, minutes, saving_cents, *, reason="需要先拆检", distance=1):
    return {
        "claim": claim,
        "reason": reason,
        "standard_minutes": minutes,
        "net_avoidable_cents": saving_cents,
        "distance": distance,
    }


def test_shift_knapsack_prefers_combined_savings_over_largest_order():
    orders = [
        inspection("BIG", 10, 10000),
        inspection("A", 6, 7000),
        inspection("B", 6, 7000),
    ]
    schedule = build_shift_schedule(orders, 12)
    assert schedule.scheduled_claims == ("A", "B")
    assert schedule.total_saving_cents == 14000
    assert schedule.used_minutes == 12


def test_order_longer_than_remaining_shift_is_deferred_whole():
    schedule = build_shift_schedule([inspection("LONG", 121, 99999)], 120)
    assert schedule.scheduled_claims == ()
    assert schedule.deferred_claims == ("LONG",)
    assert schedule.orders[0].selected is False


def test_out_of_training_domain_goes_review_without_minutes():
    orders = [inspection("OOD", 999, 99999, reason="工况超出历史", distance=18)]
    schedule = build_shift_schedule(orders, 120)
    assert schedule.scheduled_claims == ()
    assert schedule.deferred_claims == ()
    assert schedule.review_claims == ("OOD",)
    assert schedule.used_minutes == 0


def test_unscheduled_inspection_labor_is_held_in_reconciliation():
    invoice = InvoiceNote.parse({
        "line": "L", "claim": "C", "part": "P", "units": 0,
        "labor_cents": 1000, "part_cents": 0, "tax_cents": 0, "invoice_cents": 1000,
    })
    plan = [{
        "claim": "C", "part": "P", "parts_reserved": 0,
        "reason": "整单顺延", "scheduled": False, "inspection_required": True,
    }]
    row = reconcile([invoice], plan)[0]
    assert row["reason"] != "核对通过"
    assert row["invoice_cents"] == 1000

    approved = [{**plan[0], "reason": "已排工位", "scheduled": True, "labor_hold": False}]
    assert reconcile([invoice], approved)[0]["reason"] == "核对通过"


def test_pipeline_recomputes_when_minute_rule_changes():
    tight = run(15, shift_minutes=60)
    wider = run(15, shift_minutes=120)
    assert tight["shift_schedule"]["排定拆检工单"] == 1
    assert wider["shift_schedule"]["排定拆检工单"] == 2
    assert tight["shift_schedule"]["整班净节省（元）"] < wider["shift_schedule"]["整班净节省（元）"]
    by_claim = {row["claim"]: row for row in wider["rows"]}
    assert by_claim["CS-087-003"]["labor_hold"] is True
    assert by_claim["CS-087-002"]["labor_hold"] is False


def test_generic_knapsack_accepts_weights_and_values():
    result = knapsack([4, 3, 2], [5, 4, 3], 6)
    assert set(result.chosen) == {0, 2}
    assert result.value == 8
