"""Constants for Fasbalanserare."""

DOMAIN = "phase_balancer"
VERSION = "0.6.0"

CONF_FUSE_A = "fuse_a"
CONF_MARGIN_A = "margin_a"
CONF_PHASE_L1 = "phase_l1"
CONF_PHASE_L2 = "phase_l2"
CONF_PHASE_L3 = "phase_l3"
CONF_GRID_POWER = "grid_power"      # reserve measurement when the phase sensors are silent
CONF_HOLD_S = "hold_s"
CONF_RECOVER_S = "recover_s"
CONF_STALE_S = "stale_s"
CONF_OVERLOAD_A = "overload_a"

DEFAULTS = {
    CONF_FUSE_A: 16.0,
    CONF_MARGIN_A: 1.0,
    CONF_HOLD_S: 45,
    CONF_RECOVER_S: 180,
    CONF_STALE_S: 60,
    CONF_OVERLOAD_A: 2.0,
}

SUBENTRY_DEVICE = "device"

CONF_KIND = "kind"
CONF_PHASES = "phases"
CONF_POWER_SENSOR = "power_sensor"
CONF_CONTROL_ENTITY = "control_entity"
CONF_REQUEST_SENSOR = "request_sensor"
CONF_MAX_KW = "max_kw"
CONF_MIN_KW = "min_kw"
CONF_PRIORITY = "priority"
CONF_CLASS = "default_class"
CONF_MIN_INTERVAL_S = "min_interval_s"
CONF_SETBACK_C = "setback_c"
CONF_MIN_ON_S = "min_on_s"
CONF_CLIMATE_OFF = "climate_off"
DEFAULT_SETBACK_C = 3.0

KIND_BATTERY = "battery"
KIND_CHARGER = "charger"
KIND_HEATER = "heater"          # an element: on or off
KIND_HEAT_PUMP = "heat_pump"    # modulating
KIND_RELAY = "relay"            # water heater, pool, spa: on or off
KINDS = [KIND_BATTERY, KIND_CHARGER, KIND_HEATER, KIND_HEAT_PUMP, KIND_RELAY]
ON_OFF_KINDS = {KIND_HEATER, KIND_RELAY}

PHASE_NAMES = ["L1", "L2", "L3"]

# Starting values per kind: class, least time between raises (s), minimum power (kW)
KIND_DEFAULTS = {
    KIND_BATTERY: {CONF_MIN_ON_S: 0, CONF_CLASS: "planerad", CONF_MIN_INTERVAL_S: 60, CONF_MIN_KW: 0.0, CONF_PHASES: PHASE_NAMES},
    KIND_CHARGER: {CONF_MIN_ON_S: 0, CONF_CLASS: "planerad", CONF_MIN_INTERVAL_S: 30, CONF_MIN_KW: 4.1, CONF_PHASES: PHASE_NAMES},
    KIND_HEATER: {CONF_MIN_ON_S: 300, CONF_CLASS: "komfort", CONF_MIN_INTERVAL_S: 300, CONF_MIN_KW: 0.0, CONF_PHASES: ["L1"]},
    KIND_HEAT_PUMP: {CONF_MIN_ON_S: 600, CONF_CLASS: "komfort", CONF_MIN_INTERVAL_S: 600, CONF_MIN_KW: 0.0, CONF_PHASES: ["L1"]},
    KIND_RELAY: {CONF_MIN_ON_S: 600, CONF_CLASS: "overskott", CONF_MIN_INTERVAL_S: 600, CONF_MIN_KW: 0.0, CONF_PHASES: ["L1"]},
}

UPDATE_INTERVAL_S = 5
LOG_SIZE = 50           # entries kept in the balancing log
