"""Solar charging without Home Assistant: the surplus, the hysteresis, the current's rate limit, the charger's own
solar mode and the solar part of the cheapest plan."""

from datetime import datetime, timedelta, timezone

from _load import load

plan = load("plan")
solar = load("solar")

TZ = timezone(timedelta(hours=2))
T0 = datetime(2026, 6, 10, 12, 0, tzinfo=TZ)


# -- surplus -------------------------------------------------------------------------------------

def test_surplus_is_the_export_plus_what_the_car_takes_less_the_buffer():
    assert solar.surplus(-2000, 0).watts == 1800
    assert solar.surplus(-500, 3000).watts == 3300, "the car's own power is part of the surplus"
    assert solar.surplus(1000, 0).watts == 0, "buying power: no surplus"


def test_a_charging_home_battery_counts_as_surplus():
    assert solar.surplus(0, 0, battery_w=1500).watts == 1300
    assert solar.surplus(-1000, 2000, battery_w=500).watts == 3300


def test_the_home_battery_is_never_emptied_into_the_car():
    small = solar.surplus(0, 3000, battery_w=-200)
    assert small.watts == 2600 and small.reason is None, "a small discharge is taken off the surplus"
    big = solar.surplus(-3000, 3000, battery_w=-500)
    assert big.watts == 0 and big.reason == solar.REASON_BATTERY_DISCHARGING


def test_no_grid_reading_is_no_surplus():
    found = solar.surplus(None, 2000)
    assert found.watts == 0 and found.reason == solar.REASON_GRID_UNAVAILABLE


def test_watts_from_kilowatts_and_the_sign_turned():
    assert solar.to_watts("-2.5", "kW") == -2500
    assert solar.to_watts("1200", "W") == 1200
    assert solar.to_watts("unavailable", "W") is None
    turned = -solar.to_watts("2.5", "kW")  # a meter that shows export as plus, with "turn the sign" on
    assert solar.surplus(turned, 0).watts == 2300


def test_power_from_the_sun():
    assert solar.from_sun(-1000, 3000) == 3000, "exporting: everything the car takes is solar"
    assert solar.from_sun(1000, 3000) == 2000, "buying 1 kW: that part is from the grid"
    assert solar.from_sun(0, 3000, battery_w=-500) == 2500, "the home battery's part is not solar"
    assert solar.from_sun(500, 0) == 0


# -- hysteresis and current ------------------------------------------------------------------------

def test_start_after_three_minutes_and_stop_after_five():
    reg = solar.SolarRegulator()
    need = solar.min_watts(1)  # 6 A on one phase: 1380 W
    assert need == 1380
    assert not reg.update(1500, T0, 1)
    assert not reg.update(1500, T0 + timedelta(minutes=2, seconds=59), 1)
    assert reg.update(1500, T0 + timedelta(minutes=3), 1), "on after 3 minutes over the minimum"
    assert reg.update(800, T0 + timedelta(minutes=4), 1)
    assert reg.update(800, T0 + timedelta(minutes=8, seconds=59), 1), "still on before 5 minutes below"
    assert not reg.update(800, T0 + timedelta(minutes=9), 1), "off after 5 minutes below"


def test_a_short_dip_starts_the_wait_again():
    reg = solar.SolarRegulator()
    reg.update(1500, T0, 1)
    reg.update(1000, T0 + timedelta(minutes=2), 1)  # a cloud
    assert not reg.update(1500, T0 + timedelta(minutes=4), 1)
    assert not reg.update(1500, T0 + timedelta(minutes=6, seconds=59), 1)
    assert reg.update(1500, T0 + timedelta(minutes=7), 1)


def test_three_phases_need_more():
    reg = solar.SolarRegulator()
    reg.update(3000, T0, 3)
    assert not reg.update(3000, T0 + timedelta(minutes=10), 3), "6 A on three phases needs 4.1 kW"


def test_current_from_the_surplus_within_the_limits():
    assert solar.current_for(2300, 1) == 10
    assert solar.current_for(500, 1) == 6, "never below the minimum"
    assert solar.current_for(20000, 3, max_current=16) == 16
    assert solar.current_for(7000, 3) == 10


def test_the_current_changes_at_most_once_a_minute():
    reg = solar.SolarRegulator(on=True)
    assert reg.current_change(2300, T0, 1) == 10
    assert reg.current_change(3000, T0 + timedelta(seconds=30), 1) is None, "rate limited"
    assert reg.current_change(2300, T0 + timedelta(seconds=90), 1) is None, "unchanged"
    assert reg.current_change(3000, T0 + timedelta(seconds=90), 1) == 13
    assert reg.current_change(1400, T0 + timedelta(seconds=120), 1) is None
    assert reg.current_change(1400, T0 + timedelta(seconds=150), 1) == 6


def test_no_current_while_off_and_the_maximum_restored_afterwards():
    reg = solar.SolarRegulator()
    assert reg.current_change(5000, T0, 1) is None
    assert reg.restore_change(T0, 16) is None, "never set by us: left alone"
    reg.on = True
    reg.current_change(2300, T0, 1)
    assert reg.restore_change(T0 + timedelta(seconds=30), 16) is None, "rate limited too"
    assert reg.restore_change(T0 + timedelta(seconds=60), 16) == 16
    assert reg.restore_change(T0 + timedelta(seconds=200), 16) is None


def test_green_mode_switches_between_the_two_options():
    assert solar.green_option(True, "green_power_priority", "fast_charging") == "green_power_priority"
    assert solar.green_option(False, "green_power_priority", "fast_charging") == "fast_charging"


def test_reason_text_is_plain_danish():
    text = solar.reason_text(solar.REASON_WAITING, 800, 1380)
    assert text == "Venter på sol – 0,8 kW overskud, skal bruge 1,4 kW"
    assert "nettets effektmåler" in solar.reason_text(solar.REASON_NO_GRID_SENSOR)


# -- forecast ----------------------------------------------------------------------------------------

def test_a_day_total_is_spread_over_the_day():
    sunrise, sunset = T0.replace(hour=5), T0.replace(hour=21)
    periods = solar.periods_from_total(30.0, sunrise, sunset)
    assert abs(sum(p.kwh for p in periods) - 30.0) < 1e-6
    noon = max(periods, key=lambda p: p.kwh)
    assert 12 <= noon.start.hour <= 13, "most at noon"
    rest = solar.periods_from_total(10.0, sunrise, sunset, now=T0.replace(hour=15), remaining=True)
    assert rest[0].start == T0.replace(hour=15) and abs(sum(p.kwh for p in rest) - 10.0) < 1e-6


def test_solcast_detailed_forecast():
    attributes = {"detailedForecast": [
        {"period_start": T0.isoformat(), "pv_estimate": 4.0},
        {"period_start": (T0 + timedelta(minutes=30)).isoformat(), "pv_estimate": 2.0}]}
    periods = solar.periods_from_detailed(attributes)
    assert [round(p.kwh, 2) for p in periods] == [2.0, 1.0]


def test_usable_solar_leaves_out_the_margin_the_house_and_weak_hours():
    periods = [solar.SolarPeriod(T0, T0 + timedelta(hours=1), 5.0),
               solar.SolarPeriod(T0 + timedelta(hours=1), T0 + timedelta(hours=2), 1.5)]
    slots = solar.usable_slots(periods, T0, None, max_kw=11, min_kw=1.38, price=0.3)
    assert len(slots) == 1, "1.5 kWh less 30 % and the house is below the charger's minimum"
    assert abs(slots[0].kwh - (5.0 * 0.7 - 0.3)) < 1e-6


# -- the cheapest plan with the sun ------------------------------------------------------------------------

def timeline(start: datetime, hours: int, price) -> list:
    return [plan.TimelineSlot(start + timedelta(minutes=15 * i), start + timedelta(minutes=15 * (i + 1)),
                              price(start + timedelta(minutes=15 * i)), False) for i in range(hours * 4)]


def schedule(now, deadline, slots, soc=20.0, target=80.0, prices=None):
    constraints = (plan.Constraint(deadline, target),)
    line = timeline(now, int((deadline - now).total_seconds() // 3600) + 1,
                    prices or (lambda moment: 0.5 if moment.hour < 6 else 2.0))
    by_start = {slot.start: slot.price for slot in line}
    solar_plan = solar.plan_solar(slots, constraints, soc, 60, 0.9,
                                  lambda moment: by_start.get(moment.replace(minute=moment.minute // 15 * 15)))
    grid = plan.build_schedule(plan.ScheduleInput(
        mode=plan.MODE_SMART, soc=soc, target_soc=target, capacity_kwh=60, efficiency=0.9, power_kw=11,
        price_factor=1.0, timeline=line, constraints=solar_plan.constraints), now)
    return solar_plan, grid


def sunny_day(day_start: datetime, kw: float = 4.0) -> list:
    return [solar.SolarSlot(day_start.replace(hour=h), day_start.replace(hour=h + 1), kw, 0.3) for h in range(10, 16)]


def test_sun_first_and_the_rest_from_the_grid_never_late():
    now = T0.replace(hour=22)
    deadline = (now + timedelta(days=1)).replace(hour=17)
    need = (80 - 20) * 60 / 100 / 0.9
    solar_plan, grid = schedule(now, deadline, sunny_day(now + timedelta(days=1)))
    assert solar_plan.kwh == 24.0
    assert abs(grid.energy_kwh - (need - 24.0)) < 0.5, "the grid only buys what the sun does not give"
    assert all(block.end <= deadline for block in grid.blocks)
    assert grid.energy_kwh + solar_plan.kwh >= need - 0.01, "never short at the ready-by time"
    assert all(block.start.hour < 6 for block in grid.blocks), "the rest in the cheap night"


def test_sun_after_the_ready_by_time_does_not_count():
    now = T0.replace(hour=22)
    deadline = (now + timedelta(days=1)).replace(hour=7)
    need = (80 - 20) * 60 / 100 / 0.9
    solar_plan, grid = schedule(now, deadline, sunny_day(now + timedelta(days=1)))
    assert solar_plan.kwh == 0
    assert grid.energy_kwh >= need - 0.01 and all(block.end <= deadline for block in grid.blocks)


def test_enough_sun_buys_nothing():
    now = T0.replace(hour=8)
    deadline = now.replace(hour=20)
    solar_plan, grid = schedule(now, deadline, sunny_day(now, kw=8.0), soc=60)
    assert solar_plan.kwh == round(20 * 60 / 100 / 0.9, 2)
    assert grid.energy_kwh == 0


def test_a_grid_hour_cheaper_than_the_sun_is_bought_instead():
    now = T0.replace(hour=8)
    deadline = now.replace(hour=20)
    solar_plan, _grid = schedule(now, deadline, sunny_day(now), soc=60,
                                 prices=lambda moment: 0.1 if moment.hour == 11 else 2.0)
    assert all(slot.start.hour != 11 for slot in solar_plan.slots)


def test_without_a_forecast_it_is_the_cheapest_plan():
    now = T0.replace(hour=22)
    deadline = (now + timedelta(days=1)).replace(hour=7)
    solar_plan, grid = schedule(now, deadline, [])
    _, smart = schedule(now, deadline, [])
    assert solar_plan.kwh == 0 and solar_plan.constraints[0].target_soc == 80
    assert grid.energy_kwh == smart.energy_kwh and grid.blocks == smart.blocks
