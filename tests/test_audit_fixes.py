"""Regression tests for the 0.18.0-beta1 safety, multi-car, DST, and solar fixes."""
from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from custom_components.evledger.smart import plan, solar, vehicles
from custom_components.evledger.smart.charger import says_plugged
from custom_components.evledger.tesla_models import TESLA_MODEL_SPECS

CPH = ZoneInfo("Europe/Copenhagen")


def test_winter_dst_price_parsing_keeps_both_0200_hours():
    """On the 25-hour fall-back night, both 02:00 (CEST, fold=0) and 02:00 (CET, fold=1) must survive as UTC slots."""
    t_01 = datetime(2026, 10, 25, 1, 0, tzinfo=CPH)
    t_02a = datetime(2026, 10, 25, 2, 0, tzinfo=CPH, fold=0)
    t_02b = datetime(2026, 10, 25, 2, 0, tzinfo=CPH, fold=1)
    t_03 = datetime(2026, 10, 25, 3, 0, tzinfo=CPH)
    attrs = {
        "raw_today": [
            {"start": t_01, "end": t_02a, "price": 1.0},
            {"start": t_02a, "end": t_02b, "price": 0.5},
            {"start": t_02b, "end": t_03, "price": 0.2},
        ]
    }
    slots = plan.parse_price_attributes(attrs)
    assert len(slots) == 12  # 3 full hours * 4 quarters
    prices_by_utc_hour = {slot.start.astimezone(UTC).hour: slot.price for slot in slots}
    assert prices_by_utc_hour[23] == 1.0  # 01:00 CEST = 23:00 UTC
    assert prices_by_utc_hour[0] == 0.5   # 02:00 CEST = 00:00 UTC
    assert prices_by_utc_hour[1] == 0.2   # 02:00 CET  = 01:00 UTC
    timeline = plan.build_timeline(t_01, slots, t_03, borrow=False)
    assert len(timeline) == 12
    assert {s.start.hour: s.price for s in timeline} == {23: 1.0, 0: 0.5, 1: 0.2}


def test_winter_dst_next_deadline_is_strictly_in_future_utc():
    """At 02:15 CET (fold=1), 02:30 CEST (fold=0) is in the past; next_deadline must pick 02:30 CET (fold=1)."""
    now = datetime(2026, 10, 25, 2, 15, tzinfo=CPH, fold=1)
    deadline = plan.next_deadline(now, time(2, 30))
    assert deadline.astimezone(UTC) > now.astimezone(UTC)
    assert deadline.fold == 1


def test_firm_trip_constraint_not_dropped_by_earlier_price_limited_departure():
    """A firm trip at 09:00 for 80 % must survive even if an earlier non-firm departure at 07:00 also asks for 80 %."""
    now = datetime(2026, 11, 10, 0, 0, tzinfo=UTC)
    timeline = [
        plan.TimelineSlot(now + timedelta(minutes=15 * i), now + timedelta(minutes=15 * (i + 1)), 2.5, False)
        for i in range(40)
    ]
    data = plan.ScheduleInput(
        mode=plan.MODE_SMART,
        soc=50.0,
        target_soc=80.0,
        capacity_kwh=60.0,
        power_kw=11.0,
        efficiency=0.9,
        price_factor=1.0,
        timeline=timeline,
        constraints=(
            plan.Constraint(now + timedelta(hours=7), 80.0, firm=False),
            plan.Constraint(now + timedelta(hours=9), 80.0, firm=True),
        ),
        max_price=1.0,
        floor_soc=55.0,
    )
    schedule = plan.build_schedule(data, now)
    # 50 % -> 80 % on 60 kWh / 0.9 eff = 20.0 kWh; must not stop at floor_soc (55 %).
    assert schedule.energy_kwh >= 19.5


def test_negative_prices_prefer_cheaper_split_not_dearer():
    """With negative prices, _split_loses must not invert the threshold and pick a more expensive plan."""
    now = datetime(2026, 11, 10, 0, 0, tzinfo=UTC)
    # Two very negative quarters separated by expensive quarters.
    prices = [-1.0, -1.0, 2.0, 2.0, 2.0, 2.0, -1.0, -1.0]
    timeline = [
        plan.TimelineSlot(now + timedelta(minutes=15 * i), now + timedelta(minutes=15 * (i + 1)), p, False)
        for i, p in enumerate(prices)
    ]
    data = plan.ScheduleInput(
        mode=plan.MODE_SMART,
        soc=70.0,
        target_soc=80.0,
        capacity_kwh=50.0,
        power_kw=11.0,
        efficiency=1.0,
        price_factor=1.0,
        timeline=timeline,
        constraints=(plan.Constraint(now + timedelta(hours=2), 80.0),),
    )
    schedule = plan.build_schedule(data, now)
    assert schedule.cost is not None and schedule.cost < 0


def test_says_plugged_supports_mercedes_numeric_coupler_status():
    assert says_plugged("on") is True
    assert says_plugged("off") is False
    assert says_plugged("0") is True   # MercedesME 2020: plugged
    assert says_plugged("1") is True
    assert says_plugged("2") is False  # MercedesME 2020: not plugged
    assert says_plugged("3") is False
    assert says_plugged("4") is False
    assert says_plugged("unavailable") is None
    assert says_plugged("unknown") is None


def test_eqa_models_present_in_catalog_with_nmc_chemistry():
    assert "eqa_250" in TESLA_MODEL_SPECS
    assert "eqa_250_plus" in TESLA_MODEL_SPECS
    assert vehicles.LEDGER_CHEMISTRY["eqa_250"] == "nmc"
    assert vehicles.LEDGER_CHEMISTRY["eqa_250_plus"] == "nmc"


def test_solar_regulator_deadband_and_rollback():
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    reg = solar.SolarRegulator(on=True)
    # 3 phases * 230 V = 690 W/A -> 7 A = 4830 W, 8 A = 5520 W
    assert reg.current_change(4900, t0, phases=3) == 7
    # Just barely above 8 A threshold (+50 W < 100 W deadband): must not step up yet
    assert reg.current_change(5570, t0 + timedelta(seconds=70), phases=3) is None
    # Clearly above 8 A threshold (+150 W >= 100 W deadband): steps up
    assert reg.current_change(5670, t0 + timedelta(seconds=70), phases=3) == 8
    # Rollback after a failed service call lets it retry immediately
    reg.rollback_amps(7, t0)
    assert reg.amps == 7
    assert reg.current_change(5670, t0 + timedelta(seconds=70), phases=3) == 8
