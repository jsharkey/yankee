import esphome.codegen as cg
from esphome.components import climate_ir, remote_base
import esphome.config_validation as cv
from esphome.const import CONF_USE_FAHRENHEIT
from esphome.types import ConfigType

AUTO_LOAD = ["climate_ir", "coolix"]

CONF_FOLLOW_ME_INTERVAL = "follow_me_interval"
CONF_FOLLOW_ME_MIN_INTERVAL = "follow_me_min_interval"
CONF_FOLLOW_ME_TIMEOUT = "follow_me_timeout"

yankee_midea_ir_ns = cg.esphome_ns.namespace("yankee_midea_ir")
YankeeMideaIR = yankee_midea_ir_ns.class_("YankeeMideaIR", climate_ir.ClimateIR)


CONFIG_SCHEMA = climate_ir.climate_ir_with_receiver_schema(YankeeMideaIR).extend(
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
        # Stop sending Follow Me when the sensor hasn't updated for this long.
        cv.Optional(
            CONF_FOLLOW_ME_TIMEOUT, default="180min"
        ): cv.positive_time_period_milliseconds,
    }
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
    cg.add(var.set_follow_me_timeout(config[CONF_FOLLOW_ME_TIMEOUT]))
