from homeassistant.const import Platform

DOMAIN = "power_consumption_analyser"

CONF_UNTERVERTEILUNG_PATH = "unterverteilung_path"
CONF_SAFE_CIRCUITS = "safe_circuits"
CONF_BASELINE_SENSORS = "baseline_sensors"
CONF_UNTRACKED_NUMBER = "untracked_number"

# Options key to persist dynamic energy meter mappings
OPT_ENERGY_METERS_MAP = "energy_meters_map"  # entity_id -> circuit_id
OPT_DEFAULT_NOTIFY_SERVICE = "default_notify_service"
OPT_MEASURE_DURATION_S = "measure_duration_s"
OPT_EFFECT_STRATEGY = "effect_strategy"
OPT_MIN_EFFECT_W = "min_effect_w"
OPT_MIN_SAMPLES = "min_samples"
OPT_TRIM_FRACTION = "trim_fraction"
OPT_PRE_WAIT_S = "pre_wait_s"
OPT_DISCARD_FIRST_N = "discard_first_n"
OPT_HISTORY_SIZE = "history_size"

HOME_CONS_KEY = "home_consumption"
LABEL_NAME = "EnergyMeter"

SIGNAL_MEASURE = f"{DOMAIN}_measure_state"
SIGNAL_SETTINGS = f"{DOMAIN}_settings"
SIGNAL_WORKFLOW = f"{DOMAIN}_workflow_state"

PLATFORMS = [Platform.SENSOR, Platform.SWITCH, Platform.BUTTON, Platform.NUMBER, Platform.SELECT]
