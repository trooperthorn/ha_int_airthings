"""DataUpdateCoordinator for Airthings BLE devices."""
from __future__ import annotations

import logging
from datetime import timedelta

from bleak_retry_connector import (
    BleakAbortedError,
    BleakConnectionError,
    BleakNotFoundError,
    BleakOutOfConnectionSlotsError,
)
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .client import AirthingsBleClient, AirthingsBleError
from .const import DOMAIN
from .models import AirthingsDeviceInfo, AirthingsSensorData

_LOGGER = logging.getLogger(__name__)

# establish_connection raises one of these once every attempt has failed, so
# the device was not reached. See docs/decisions.md.
_CONNECTION_ERRORS = (
    BleakAbortedError,
    BleakConnectionError,
    BleakNotFoundError,
    BleakOutOfConnectionSlotsError,
)


class AirthingsDataUpdateCoordinator(DataUpdateCoordinator[AirthingsSensorData]):
    """Connects to one Airthings BLE device on a schedule and decodes it."""

    config_entry: AirthingsConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: AirthingsConfigEntry,
        address: str,
        device_info: AirthingsDeviceInfo,
        scan_interval_seconds: int,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}-{address}",
            update_interval=timedelta(seconds=scan_interval_seconds),
        )
        self.address = address
        self.device_info = device_info

    async def _async_update_data(self) -> AirthingsSensorData:
        ble_device = bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )
        if ble_device is None:
            raise UpdateFailedUnreachable(
                f"Airthings device {self.address} not currently reachable via Bluetooth"
            )

        try:
            async with AirthingsBleClient(ble_device) as client:
                data = await client.read_sensor_data(self.device_info.model)
        except _CONNECTION_ERRORS as err:
            raise UpdateFailedUnreachable(
                f"Could not connect to the Airthings device: {err}"
            ) from err
        except TimeoutError as err:
            raise UpdateFailedUnreachable("The Airthings device did not answer in time") from err
        except AirthingsBleError as err:
            # The device answered, but the reply failed validation.
            raise UpdateFailed(f"Failed reading Airthings device {self.address}: {err}") from err

        data.rssi = ble_device.rssi if hasattr(ble_device, "rssi") else None
        return data


type AirthingsConfigEntry = ConfigEntry[AirthingsDataUpdateCoordinator]
