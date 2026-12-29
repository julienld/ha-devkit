"""An actual entity class that changes identity on every code change."""

from homeassistant.components.sensor import SensorEntity

from .reading import VALUE


class ProbeSensor(SensorEntity):
    _attr_should_poll = False

    def __init__(self, scope):
        self._scope = scope
        self._attr_unique_id = f"{scope.entry.entry_id}_probe"
        self._attr_name = f"ReloadKit {scope.entry.title}"
        self._attr_native_value = VALUE

    @property
    def extra_state_attributes(self):
        return {"pings": self._scope.data["pings"], "revision": self._scope.revision}
