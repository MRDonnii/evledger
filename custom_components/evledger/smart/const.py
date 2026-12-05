"""Constants for smart charging (formerly the EV Smart Charge integration)."""

from datetime import time

DOMAIN = "evledger"
CONF_SMART_CHARGE = "smart_charge"
CONF_SMART_ENABLED = "enabled"

CONF_BATTERY_ENTITY = "battery_entity"
CONF_PRICE_ENTITIES = "price_entities"
CONF_CAPACITY = "battery_capacity_kwh"
CONF_CHARGER_TYPE = "charger_type"
CONF_ZAPTEC_MODE_ENTITY = "zaptec_mode_entity"
CONF_CHARGE_SWITCH = "charge_switch"
CONF_CAR_PLUGGED_ENTITY = "car_plugged_entity"
CONF_CAR_DEVICE = "car_device"
CONF_NOTIFY_SERVICES = "notify_services"
CONF_NOTIFY_ONLY_HOME = "notify_only_home"
# Dashboard path opened when the notification itself is tapped, e.g. /dashboard-ev/car.
CONF_NOTIFY_URL = "notify_url"
# Icon on the phone messages (Material Design Icon), and its background colour.
CONF_NOTIFY_ICON = "notify_icon"
DEFAULT_NOTIFY_ICON = "mdi:ev-station"
NOTIFY_COLOR = "#16a34a"
CONF_VEHICLE_MODEL = "vehicle_model"
VEHICLE_AUTO = "auto"

CHARGER_NONE = "none"
CHARGER_ZAPTEC = "zaptec"
CHARGER_SWITCH = "switch"
CHARGER_TYPES = [CHARGER_NONE, CHARGER_ZAPTEC, CHARGER_SWITCH]

DEFAULT_CAPACITY = 57.5
DEFAULT_TARGET_SOC = 80.0
DEFAULT_POWER_KW = 11.0
DEFAULT_EFFICIENCY = 0.9
DEFAULT_PRICE_FACTOR = 1.0
DEFAULT_READY_BY = "07:00"
DEFAULT_FIXED_START = "22:00"
DEFAULT_FIXED_END = "06:00"
DEFAULT_PRICE_CAP = 1.5
# Price limit on the cheapest plan: above the floor, charge only at or below the price (kr/kWh).
DEFAULT_SMART_MAX_PRICE = 0.0  # 0: no fixed price, only what waiting saves counts
DEFAULT_ASK_MIN_SAVING = 10.0
DEFAULT_SMART_FLOOR_SOC = 20.0
DEFAULT_MIN_SOC = 20.0
DEFAULT_CONSUMPTION = 180.0
DEFAULT_TRIP_MARGIN = 15.0
DEFAULT_TRIP_RESERVE = 10.0

# Wait this long after start-up before sending commands, so charger and car states have settled.
STARTUP_GRACE_SECONDS = 60
# A charger that reboots or loses its connection reports "disconnected" for a short while; only a
# disconnect longer than this counts as the car being unplugged.
UNPLUG_GRACE_SECONDS = 120
# A sleeping car reports its plug a little after the charger does (up to a few minutes); "another car is plugged in"
# is only told to the phones when no sensor of the car has said plugged in for this long.
CAR_REPORT_GRACE_SECONDS = 240
# How long to wait for the car's battery level and the prices after a start before planning without
# them (with the last known battery level, or an assumed low one, and estimated prices).
INPUT_WAIT_SECONDS = 600
ASSUMED_SOC = 20.0
# A cloud car integration can report the battery level up to an hour late while the car charges: a reading older
# than this is moved forward by the energy the charger has delivered since (see ChargePlanner._update_soc_estimate).
SOC_ESTIMATE_AFTER_SECONDS = 180
# The plan must want charging this long before a start is sent (see control.Controller).
START_DELAY_SECONDS = 15

# Ready by on Saturdays and Sundays, when "another time at the weekend" is on.
DEFAULT_READY_BY_WEEKEND = "09:00"
# The evening check: a reminder when the car is home without the cable and its battery is below the level, and
# a warning when the charger is offline while the car is plugged in.
DEFAULT_REMINDER_TIME = "21:00"
# Messages that only tell what happens arrive without sound between these clock times (the window may cross midnight).
DEFAULT_QUIET_FROM = "22:00"
DEFAULT_QUIET_UNTIL = "07:00"
DEFAULT_REMINDER_SOC = 50.0
# The evening check is only made this long after its time (not when Home Assistant starts at night).
REMINDER_WINDOW_HOURS = 3
# A charger offline this long while the plan wants to charge is reported at once.
CHARGER_OFFLINE_ALERT_MINUTES = 10
# The charger still charges this long after the plan stopped it (the stop is repeated every 45 s): the phones are told.
STOP_FAILED_ALERT_MINUTES = 10
# A charge saved before a restart counts in the done message only if its last period ended this recently.
CHARGE_RUN_KEEP_HOURS = 24
# Preconditioning: the car's climate is turned on this long before the ready-by time (or a trip's departure),
# and turned off again this long after it if the car is still plugged in at home.
DEFAULT_PRECONDITION_MINUTES = 20.0
PRECONDITION_OFF_AFTER_MINUTES = 30
# Trips from a calendar: events in the next hours whose title has the keyword (or, without one, that have a
# location) become the temporary plan, leaving early enough to arrive at the event's start.
CONF_TRIP_CALENDAR = "trip_calendar"
CONF_TRIP_KEYWORD = "trip_calendar_keyword"
CALENDAR_LOOKAHEAD_HOURS = 36
CALENDAR_REFRESH_MINUTES = 15
# Leave this long before the event when the drive time is not known yet, and this much earlier than the drive time.
CALENDAR_LEAD_MINUTES = 45
CALENDAR_MARGIN_MINUTES = 10
# The car's location (from EV Ledger's setup), for the reminder and preconditioning.
CONF_CAR_TRACKER = "car_tracker"
# The charger's session energy sensor (kWh) EV Ledger already knows: the battery level is estimated forward from it.
CONF_CHARGER_ENERGY_ENTITY = "charger_energy_entity"
# The car's climate entity, when it is not on the battery sensor's device (another car integration sends the
# commands, e.g. Teslemetry or Tesla Fleet next to Tesla Custom).
CONF_CAR_CLIMATE = "car_climate_entity"
# Solar charging (Claude AI, 2026-12-04): the grid's power (+ import, - export, or turned with the invert option), the
# panels, the home battery and a forecast, all from the optional "Solceller" step.
CONF_SOLAR_SETUP = "solar_setup"  # on the smart charging form: show the solar step
CONF_SOLAR_GRID = "solar_grid_entity"
CONF_SOLAR_GRID_INVERT = "solar_grid_invert"
CONF_SOLAR_PV = "solar_pv_entity"
CONF_SOLAR_BATTERY_SOC = "solar_battery_soc_entity"
CONF_SOLAR_BATTERY_POWER = "solar_battery_power_entity"
CONF_SOLAR_BATTERY_INVERT = "solar_battery_invert"
CONF_SOLAR_FORECAST = "solar_forecast_entities"
CONF_SOLAR_EXPORT_PRICE = "solar_export_price"
CONF_SOLAR_CHARGER_POWER = "solar_charger_power_entity"
# The ledger's charger power sensor, for learning the charging power (set from the ledger, not chosen)
CONF_CHARGER_POWER_ENTITY = "charger_power_entity"
CONF_SOLAR_CURRENT = "solar_current_entity"
CONF_SOLAR_PHASES = "solar_phases"
CONF_SOLAR_MAX_CURRENT = "solar_max_current"
# The charger's own solar mode (e.g. Huawei SCharger "green_power_priority"): EV Ledger only switches a select.
CONF_SOLAR_GREEN = "solar_green_mode"
CONF_SOLAR_GREEN_SELECT = "solar_green_select"
CONF_SOLAR_GREEN_OPTION = "solar_green_option"
CONF_SOLAR_NORMAL_OPTION = "solar_normal_option"
SOLAR_KEYS = (CONF_SOLAR_GRID, CONF_SOLAR_GRID_INVERT, CONF_SOLAR_PV, CONF_SOLAR_BATTERY_SOC, CONF_SOLAR_BATTERY_POWER,
              CONF_SOLAR_BATTERY_INVERT, CONF_SOLAR_FORECAST, CONF_SOLAR_EXPORT_PRICE, CONF_SOLAR_CHARGER_POWER,
              CONF_SOLAR_CURRENT, CONF_SOLAR_PHASES, CONF_SOLAR_MAX_CURRENT, CONF_SOLAR_GREEN,
              CONF_SOLAR_GREEN_SELECT, CONF_SOLAR_GREEN_OPTION, CONF_SOLAR_NORMAL_OPTION)
# How often the solar surplus is read and the current adjusted (seconds).
SOLAR_TICK_SECONDS = 30

STATUS_PLAN_ONLY = "plan_only"
STATUS_MANUAL = "manual"
STATUS_DISCONNECTED = "disconnected"
STATUS_OTHER_CAR = "other_car"
STATUS_UNKNOWN = "unknown"
STATUS_CHARGING = "charging"
STATUS_STOPPED_EXTERNALLY = "stopped_externally"
STATUS_NOT_RESPONDING = "not_responding"
STATUS_PAUSED = "paused"
STATUS_STARTING = "starting"
STATUS_DONE = "done"
STATUS_WAITING = "waiting"
STATUS_AWAITING_CONFIRMATION = "awaiting_confirmation"
STATUS_WAITING_SUN = "waiting_sun"
# Without an answer on the phone, the cheapest plan runs anyway after this long.
CONFIRM_TIMEOUT_MINUTES = 60
STATUSES = [STATUS_PLAN_ONLY, STATUS_MANUAL, STATUS_DISCONNECTED, STATUS_OTHER_CAR, STATUS_UNKNOWN,
            STATUS_CHARGING, STATUS_STOPPED_EXTERNALLY, STATUS_NOT_RESPONDING, STATUS_PAUSED,
            STATUS_STARTING, STATUS_DONE, STATUS_WAITING, STATUS_AWAITING_CONFIRMATION, STATUS_WAITING_SUN]

# A second "charging started" message only after this long (the car pausing or a charger reboot is no new start).
STARTED_NOTE_QUIET_MINUTES = 30
# The saving against "Charge now" is shown from this amount (also when the plan cost more).
SAVING_SHOWN = 0.5
SAVED_MONTHS_KEPT = 3
# Learning the charging power and efficiency from the ledger's charges.
LEARN_MIN_HOURS = 0.5
LEARN_TOP_SOC = 90.0  # above this cars charge slower: those charges do not count for the power
LEARN_MIN_SOC_GAIN = 10.0
LEARN_MIN_SAMPLES = 2
LEARN_WEIGHT = 0.3
LEARN_POWER_RANGE = (1.0, 22.0)  # the "charging power" number goes from 1 to 22 kW (AC at most 3 x 32 A)
LEARN_EFFICIENCY_RANGE = (0.7, 1.0)
# The charging power is learned from the time the charger delivered power (Claude AI, 2026-12-05). Values learned the
# old way (the whole session, with the waits and breaks) were too low: they are cleared once, marked by this version.
LEARN_POWER_VERSION = 2
# Without a power sensor a session is only used when its average is at least this share of the power known so far
# (a lower average means the car waited or paused during the session).
LEARN_GAP_SHARE = 0.6
# The battery level at the end of a charge must be at most this old (s); otherwise the next reading after the end is
# waited for, at most LEARN_LATE_READING_MINUTES (cloud readings can be up to an hour late while charging).
LEARN_READING_MAX_AGE = 180
LEARN_LATE_READING_MINUTES = 60
# The monthly summary: on the first days of the month from this time (once).
MONTHLY_AT = time(9, 0)
MONTHLY_DAYS = 3
MONTH_NAMES = ("januar", "februar", "marts", "april", "maj", "juni", "juli", "august", "september", "oktober",
               "november", "december")
# "Plug in": this long before the plan's cheapest start. "Power is cheap": in the daytime, at most this often.
PLUG_SOON_MINUTES = 30
LOW_PRICE_FROM = time(8, 0)
LOW_PRICE_UNTIL = time(21, 0)
LOW_PRICE_EVERY_HOURS = 3
DEFAULT_LOW_PRICE = 0.5
# Keep the battery at the target while the car heats (or cools) on the charger: up to this price per kWh, starting
# when the battery is this far below the target.
DEFAULT_HEAT_HOLD_PRICE = 3.0
HEAT_HOLD_MARGIN = 1.0
# A climate that is still on from the drive when the car is plugged in is not heating on the charger: it only counts
# once it has stayed on this long after the plug-in (it goes off when the driver leaves the car). A climate turned on
# while plugged in (preconditioning) counts at once.
HEAT_HOLD_ARRIVAL_SECONDS = 300

# "Wait for a cheaper day": skip charging tonight when a night within WAIT_MAX_DAYS is clearly cheaper (at least
# WAIT_MIN_SHARE per kWh and WAIT_MIN_KR in all) and the battery lasts until then with WAIT_RESERVE % above the
# minimum level, judged from the driving of the last USE_DAYS days (at least MIN_USE_HISTORY_DAYS of history).
WAIT_MAX_DAYS = 3
WAIT_MIN_SHARE = 0.15
WAIT_MIN_KR = 2.0
WAIT_RESERVE = 10.0
USE_DAYS = 14
# Asking before dear charging: later (cheaper) periods are looked for up to this many hours after the ready-by time
# (Strømligning's forecast covers about six days), as long as the daily driving leaves the reserve in the battery.
LIMIT_LOOK_HOURS = 72
# A later period priced from the forecast counts as this much dearer when deciding whether waiting pays (and up to which
# price tonight's quarters are charged): forecasts miss, and waiting must still pay when they do (10 %).
FORECAST_MARGIN = 0.10
# The car's time from a start to drawing power until three starts are measured (minutes): cautious, so a plan with
# several periods keeps enough time (14 Oct 2026 the car took ten minutes).
DEFAULT_WAKE_MINUTES = 5.0
# The plan is done this long before the ready-by time when the cheap slots allow it (minutes): a short outage of Home
# Assistant, a car that wakes late or a slow last percent do not make the car late.
DEFAULT_READY_MARGIN = 15.0
# Sparing an NMC battery (Claude AI, 2026-11-05): above this level (%) the cheapest plan charges only in the last hours
# (DEFAULT_TOP_UP_WINDOW) before the ready-by time, done DEFAULT_TOP_UP_MARGIN minutes before it.
DEFAULT_TOP_UP_SOC = 80.0
DEFAULT_TOP_UP_MARGIN = 30.0
DEFAULT_TOP_UP_WINDOW = 3.0
# Home Assistant was away longer than this while a planned period should have started: the plan is made again at once,
# and the phones are told (minutes; Home Assistant saves the restore data every 15 minutes and when it stops).
OUTAGE_MIN_MINUTES = 20
MIN_USE_HISTORY_DAYS = 7
# "Message if the target is not reached": checked this long after the ready-by time; a shortfall of more than
# MORNING_SHORT % counts.
MORNING_CHECK_MINUTES = 30
MORNING_SHORT = 3.0
# Charge now returns to the default plan this long after it has charged the car to the target.
NOW_DONE_MINUTES = 2
