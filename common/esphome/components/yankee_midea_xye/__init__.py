"""Read-only Midea XYE (RS-485) poller.

Polls one or more Midea indoor units on a shared XYE bus with the C0 (query)
and C4 (extended query) commands only, and publishes what they report as plain
sensors. It never sends a set/control command.

Frame layouts and field meanings were learned from HomeOps/ESPHome-Midea-XYE
(MIT, https://github.com/HomeOps/ESPHome-Midea-XYE); no code is shared.
"""

import esphome.codegen as cg
from esphome.components import binary_sensor, sensor, text_sensor, uart
import esphome.config_validation as cv
from esphome.const import (
    CONF_ADDRESS,
    CONF_DEVICE_ID,
    CONF_ID,
    CONF_NAME,
    DEVICE_CLASS_CONNECTIVITY,
    DEVICE_CLASS_RUNNING,
    DEVICE_CLASS_TEMPERATURE,
    ENTITY_CATEGORY_DIAGNOSTIC,
    STATE_CLASS_MEASUREMENT,
    UNIT_CELSIUS,
)

CODEOWNERS = ["@jsharkey"]
DEPENDENCIES = ["uart"]
AUTO_LOAD = ["sensor", "text_sensor", "binary_sensor"]
MULTI_CONF = True

CONF_UNITS = "units"
CONF_RESPONSE_TIMEOUT = "response_timeout"
CONF_SENSORS = "sensors"
CONF_TEXT_SENSORS = "text_sensors"
CONF_BINARY_SENSORS = "binary_sensors"

yankee_midea_xye_ns = cg.esphome_ns.namespace("yankee_midea_xye")
YankeeMideaXye = yankee_midea_xye_ns.class_("YankeeMideaXye", cg.PollingComponent, uart.UARTDevice)

DIAG = ENTITY_CATEGORY_DIAGNOSTIC


def _temp(label, diag=False):
    return dict(
        label=label,
        unit_of_measurement=UNIT_CELSIUS,
        device_class=DEVICE_CLASS_TEMPERATURE,
        state_class=STATE_CLASS_MEASUREMENT,
        accuracy_decimals=1,
        entity_category=DIAG if diag else None,
    )


def _raw(label, icon, measurement=True):
    return dict(
        label=label,
        icon=icon,
        accuracy_decimals=0,
        state_class=STATE_CLASS_MEASUREMENT if measurement else None,
        entity_category=DIAG,
    )


# Order must match SensorField in yankee_midea_xye.h.
SENSORS = [
    _temp("Setpoint"),
    _temp("Room Temperature"),  # C0 T1
    _temp("Indoor Coil Inlet"),  # C0 T2A
    _temp("Indoor Coil Outlet"),  # C0 T2B
    _temp("Outdoor Coil"),  # C0 T3
    _temp("Outdoor Temperature"),  # C4
    _temp("Discharge Temperature", diag=True),  # C4
    _raw("Current", "mdi:current-ac"),  # C0, often 0xFF (unsupported)
    _raw("Compressor Frequency", "mdi:sine-wave"),  # C4, Hz or outdoor fan RPM
    _raw("Indoor Fan PWM", "mdi:fan"),  # C4
    _raw("Indoor Fan Tach", "mdi:fan"),  # C4
    _raw("EXV Position", "mdi:valve"),  # C4
    _raw("Static Pressure", "mdi:gauge"),  # C4
    _raw("Error Flags", "mdi:alert-circle-outline", measurement=False),  # C0
    _raw("Protect Flags", "mdi:shield-alert-outline", measurement=False),  # C0
    _raw("Comm Error Flags", "mdi:lan-disconnect", measurement=False),  # C0 CCM
]

# Order must match TextField in yankee_midea_xye.h.
TEXT_SENSORS = [
    dict(label="Mode", icon="mdi:thermostat"),
    dict(label="Fan", icon="mdi:fan"),
    dict(label="Raw C0", icon="mdi:code-brackets", entity_category=DIAG),
    dict(label="Raw C4", icon="mdi:code-brackets", entity_category=DIAG),
]

# Order must match BinaryField in yankee_midea_xye.h.
BINARY_SENSORS = [
    dict(label="Online", device_class=DEVICE_CLASS_CONNECTIVITY, entity_category=DIAG),
    dict(label="Compressor", device_class=DEVICE_CLASS_RUNNING),
    dict(label="Defrost", icon="mdi:snowflake-melt"),
]


def _schema_kwargs(spec):
    return {k: v for k, v in spec.items() if k != "label" and v is not None}


def _expand_unit(config):
    """Create every entity for a unit.

    With device_id, the entities go on that sub-device and are named by label
    alone, so Home Assistant names them '<sub-device> <label>'. With name, the
    name prefixes each label instead.
    """
    prefix = f"{config[CONF_NAME]} " if CONF_NAME in config else ""
    base = {}
    if CONF_DEVICE_ID in config:
        base[CONF_DEVICE_ID] = config[CONF_DEVICE_ID]

    def entity(spec):
        return {**base, CONF_NAME: f"{prefix}{spec['label']}"}

    config[CONF_SENSORS] = [
        sensor.sensor_schema(**_schema_kwargs(s))(entity(s)) for s in SENSORS
    ]
    config[CONF_TEXT_SENSORS] = [
        text_sensor.text_sensor_schema(**_schema_kwargs(s))(entity(s))
        for s in TEXT_SENSORS
    ]
    config[CONF_BINARY_SENSORS] = [
        binary_sensor.binary_sensor_schema(**_schema_kwargs(s))(entity(s))
        for s in BINARY_SENSORS
    ]
    return config


UNIT_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.Required(CONF_ADDRESS): cv.int_range(min=0x00, max=0x3F),
            cv.Optional(CONF_DEVICE_ID): cv.string_strict,
            cv.Optional(CONF_NAME): cv.string_strict,
        }
    ),
    cv.has_at_least_one_key(CONF_DEVICE_ID, CONF_NAME),
    _expand_unit,
)


def _unique_addresses(units):
    seen = [u[CONF_ADDRESS] for u in units]
    if len(seen) != len(set(seen)):
        raise cv.Invalid("each unit needs its own address")
    return units


CONFIG_SCHEMA = (
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(YankeeMideaXye),
            cv.Required(CONF_UNITS): cv.All(
                cv.ensure_list(UNIT_SCHEMA), cv.Length(min=1), _unique_addresses
            ),
            cv.Optional(
                CONF_RESPONSE_TIMEOUT, default="200ms"
            ): cv.positive_time_period_milliseconds,
        }
    )
    .extend(cv.polling_component_schema("60s"))
    .extend(uart.UART_DEVICE_SCHEMA)
)

FINAL_VALIDATE_SCHEMA = uart.final_validate_device_schema(
    "yankee_midea_xye", baud_rate=4800, data_bits=8, parity="NONE", stop_bits=1
)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    await uart.register_uart_device(var, config)
    cg.add(var.set_response_timeout(config[CONF_RESPONSE_TIMEOUT]))

    for index, unit in enumerate(config[CONF_UNITS]):
        cg.add(var.add_unit(unit[CONF_ADDRESS]))
        for field, conf in enumerate(unit[CONF_SENSORS]):
            s = await sensor.new_sensor(conf)
            cg.add(var.set_sensor(index, field, s))
        for field, conf in enumerate(unit[CONF_TEXT_SENSORS]):
            s = await text_sensor.new_text_sensor(conf)
            cg.add(var.set_text_sensor(index, field, s))
        for field, conf in enumerate(unit[CONF_BINARY_SENSORS]):
            s = await binary_sensor.new_binary_sensor(conf)
            cg.add(var.set_binary_sensor(index, field, s))
