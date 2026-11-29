"""Sensors reporting the result of the last sync."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import YnabPayPalConfigEntry
from .const import DOMAIN, SIGNAL_SYNC_COMPLETE

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class SyncSensorDescription(SensorEntityDescription):
    """Describes a sync sensor."""

    value_fn: Callable[[dict[str, Any]], Any]
    attrs_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None


SENSORS: tuple[SyncSensorDescription, ...] = (
    SyncSensorDescription(
        key="last_sync",
        translation_key="last_sync",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda s: dt_util.parse_datetime(s["synced_at"]),
        attrs_fn=lambda s: {"errors": s.get("errors", [])},
    ),
    SyncSensorDescription(
        key="matched",
        translation_key="matched",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s["matched"],
    ),
    SyncSensorDescription(
        key="unmatched",
        translation_key="unmatched",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: len(s["unmatched"]),
        attrs_fn=lambda s: {"transactions": s["unmatched"]},
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: YnabPayPalConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors."""
    async_add_entities(SyncSensor(entry, d) for d in SENSORS)


class SyncSensor(SensorEntity):
    """A sensor describing the last sync."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    entity_description: SyncSensorDescription

    def __init__(
        self, entry: YnabPayPalConfigEntry, description: SyncSensorDescription
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=f"YNAB PayPal ({entry.title})",
            manufacturer="YNAB PayPal Matcher",
            entry_type=DeviceEntryType.SERVICE,
        )
        self._update_from_state()

    @callback
    def _update_from_state(self) -> None:
        last = self._entry.runtime_data.state.last_sync
        if last is None:
            self._attr_native_value = None
            self._attr_extra_state_attributes = {}
            return
        self._attr_native_value = self.entity_description.value_fn(last)
        if self.entity_description.attrs_fn:
            self._attr_extra_state_attributes = self.entity_description.attrs_fn(last)

    async def async_added_to_hass(self) -> None:
        """Subscribe to sync updates."""

        @callback
        def _handle() -> None:
            self._update_from_state()
            self.async_write_ha_state()

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_SYNC_COMPLETE.format(entry_id=self._entry.entry_id),
                _handle,
            )
        )
