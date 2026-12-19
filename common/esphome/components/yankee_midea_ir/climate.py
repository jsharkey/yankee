import esphome.codegen as cg
from esphome.components import climate_ir, remote_base, select
import esphome.config_validation as cv
from esphome.const import CONF_NAME, CONF_USE_FAHRENHEIT
from esphome.types import ConfigType

AUTO_LOAD = ["climate_ir", "coolix", "select"]

CONF_FOLLOW_ME_INTERVAL = "follow_me_interval"
CONF_FOLLOW_ME_MIN_INTERVAL = "follow_me_min_interval"
CONF_FOLLOW_ME_RIDE_THROUGH = "follow_me_ride_through"
CONF_FOLLOW_ME_HYSTERESIS = "follow_me_hysteresis"
CONF_VERTICAL_VANE_SUPPORTED = "vertical_vane_supported"
CONF_HORIZONTAL_VANE_SUPPORTED = "horizontal_vane_supported"
# Filled in by _add_vane_selects from the *_supported flags.
CONF_VERTICAL_VANE = "vertical_vane"
CONF_HORIZONTAL_VANE = "horizontal_vane"

# Order must match VANE_*_CODES in yankee_midea_ir.cpp.
VERTICAL_VANE_OPTIONS = [
    "Swing",
    "Stop",
    "Position 1 (top)",
    "Position 2",
    "Position 3",
    "Position 4",
    "Position 5 (bottom)",
]
HORIZONTAL_VANE_OPTIONS = ["Swing", "Stop"]

yankee_midea_ir_ns = cg.esphome_ns.namespace("yankee_midea_ir")
YankeeMideaIR = yankee_midea_ir_ns.class_("YankeeMideaIR", climate_ir.ClimateIR)
VaneSelect = yankee_midea_ir_ns.class_(
    "VaneSelect", select.Select, cg.Parented.template(YankeeMideaIR)
)
VaneAxis = VaneSelect.enum("Axis")


VANE_SELECTS = (
    # flag, select key, entity name, icon
    (CONF_VERTICAL_VANE_SUPPORTED, CONF_VERTICAL_VANE, "Vertical Vane", "mdi:arrow-up-down"),
    (CONF_HORIZONTAL_VANE_SUPPORTED, CONF_HORIZONTAL_VANE, "Horizontal Vane", "mdi:arrow-left-right"),
)


def _add_vane_selects(config: ConfigType) -> ConfigType:
    """Turn each *_vane_supported flag into a full select config."""
    for flag, key, name, icon in VANE_SELECTS:
        if config[flag]:
            config[key] = select.select_schema(VaneSelect, icon=icon)({CONF_NAME: name})
    return config


CONFIG_SCHEMA = cv.All(
    climate_ir.climate_ir_with_receiver_schema(YankeeMideaIR).extend(
        {
            cv.Optional(CONF_USE_FAHRENHEIT, default=False): cv.boolean,
            # Follow Me frames repeat this often (0s: only on change and after control).
            cv.Optional(
                CONF_FOLLOW_ME_INTERVAL, default="30s"
            ): cv.positive_time_period_milliseconds,
            # Changes in the room temperature are sent no more often than this.
            cv.Optional(
                CONF_FOLLOW_ME_MIN_INTERVAL, default="10s"
            ): cv.positive_time_period_milliseconds,
            # Keep sending the last good room temperature this long after the
            # sensor goes NaN or Home Assistant disconnects (HA rebooting or
            # updating, ~5 min), before stopping Follow Me. There is no
            # "unchanged for too long" timeout: Home Assistant judges its probes'
            # staleness and sends NaN when none is good.
            cv.Optional(
                CONF_FOLLOW_ME_RIDE_THROUGH, default="10min"
            ): cv.positive_time_period_milliseconds,
            # Follow Me sends whole degrees C; the value sent only moves once the
            # room is this far (C) past the halfway point to the next degree, so
            # sensor noise near x.5C can't flip it back and forth. 0 is plain rounding.
            cv.Optional(CONF_FOLLOW_ME_HYSTERESIS, default=0.25): cv.float_range(
                min=0.0, max=0.5
            ),
            # For units whose remote sends standalone Coolix vane commands: adds
            # a "Vertical Vane" / "Horizontal Vane" select, and switches swing to
            # the same commands.
            cv.Optional(CONF_VERTICAL_VANE_SUPPORTED, default=False): cv.boolean,
            cv.Optional(CONF_HORIZONTAL_VANE_SUPPORTED, default=False): cv.boolean,
        }
    ),
    _add_vane_selects,
)


async def to_code(config: ConfigType) -> None:
    # Uses MideaProtocol from C++ and auto-loads coolix, whose coolix.cpp uses
    # CoolixProtocol even when no coolix climate is configured
    remote_base.request_protocol("midea")
    remote_base.request_protocol("coolix")
    var = await climate_ir.new_climate_ir(config)
    cg.add(var.set_fahrenheit(config[CONF_USE_FAHRENHEIT]))
    cg.add(var.set_follow_me_interval(config[CONF_FOLLOW_ME_INTERVAL]))
    cg.add(var.set_follow_me_min_interval(config[CONF_FOLLOW_ME_MIN_INTERVAL]))
    cg.add(var.set_follow_me_ride_through(config[CONF_FOLLOW_ME_RIDE_THROUGH]))
    cg.add(var.set_follow_me_hysteresis(config[CONF_FOLLOW_ME_HYSTERESIS]))

    for key, axis, options, setter in (
        (CONF_VERTICAL_VANE, VaneAxis.VERTICAL, VERTICAL_VANE_OPTIONS, "set_vertical_vane"),
        (CONF_HORIZONTAL_VANE, VaneAxis.HORIZONTAL, HORIZONTAL_VANE_OPTIONS, "set_horizontal_vane"),
    ):
        if conf := config.get(key):
            vane = await select.new_select(conf, axis, options=options)
            await cg.register_parented(vane, var)
            cg.add(getattr(var, setter)(vane))
