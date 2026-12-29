"""Edit this package while the adapter and Core stay loaded."""

from .reading import VALUE
from .sensor import ProbeSensor


async def async_setup(scope):
    scope.data["pings"] = 0

    def on_ping(event):
        scope.data["pings"] += 1
        if sensor := scope.data.get("sensor"):
            sensor.async_write_ha_state()

    scope.listen("reloadkit_demo_ping", on_ping)


async def async_setup_platform(scope, platform, async_add_entities):
    sensor = ProbeSensor(scope)
    scope.data["sensor"] = sensor
    async_add_entities([sensor])


async def async_check(scope):
    sensor = scope.data["sensor"]
    state = scope.hass.states.get(sensor.entity_id)
    if state is None or state.state != VALUE:
        raise RuntimeError("Sensor did not publish the expected reading")


async def async_describe(scope):
    """The stable HTTP adapter invokes this handler on the current revision."""
    return {
        "value": VALUE,
        "pings": scope.data["pings"],
        "revision": scope.revision,
        "entity_id": scope.data["sensor"].entity_id,
    }
