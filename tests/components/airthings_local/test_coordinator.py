"""Tests for how the Airthings BLE coordinator reports a failed poll."""
from __future__ import annotations

import logging
from collections.abc import Generator
from unittest.mock import AsyncMock, patch

import pytest
from bleak_retry_connector import (
    BleakAbortedError,
    BleakConnectionError,
    BleakNotFoundError,
    BleakOutOfConnectionSlotsError,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ADDRESS, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import (
    UpdateFailed,
    UpdateFailedUnreachable,
)
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import generate_ble_device

from custom_components.airthings_local.client import AirthingsBleError
from custom_components.airthings_local.const import DOMAIN, DeviceModel
from custom_components.airthings_local.coordinator import AirthingsDataUpdateCoordinator
from custom_components.airthings_local.models import AirthingsDeviceInfo, AirthingsSensorData

ADDRESS = "AA:BB:CC:DD:EE:FF"
BLE_LOOKUP = "homeassistant.components.bluetooth.async_ble_device_from_address"
COORDINATOR_LOGGER = "custom_components.airthings_local.coordinator"

pytestmark = pytest.mark.usefixtures("enable_bluetooth")


@pytest.fixture
def mock_client(mock_airthings_client: AsyncMock) -> Generator[AsyncMock]:
    """Patch the BLE lookup and client so setup and the first poll succeed."""
    mock_airthings_client.read_device_info.return_value = AirthingsDeviceInfo(
        address=ADDRESS,
        model=DeviceModel.WAVE_PLUS,
        model_number="2930",
        name="Airthings Wave Plus",
    )
    mock_airthings_client.read_sensor_data.return_value = AirthingsSensorData(
        temperature=21.5, humidity=40.0
    )
    with (
        patch(BLE_LOOKUP, return_value=generate_ble_device(ADDRESS, "Airthings Wave+")),
        patch(
            "custom_components.airthings_local.AirthingsBleClient",
            return_value=mock_airthings_client,
        ),
        patch(
            "custom_components.airthings_local.coordinator.AirthingsBleClient",
            return_value=mock_airthings_client,
        ),
    ):
        yield mock_airthings_client


async def _setup_coordinator(hass: HomeAssistant) -> AirthingsDataUpdateCoordinator:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=ADDRESS, data={CONF_ADDRESS: ADDRESS})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    coordinator: AirthingsDataUpdateCoordinator = entry.runtime_data
    return coordinator


def _coordinator_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """Return the coordinator records logged at info level or above."""
    return [
        record
        for record in caplog.records
        if record.name == COORDINATOR_LOGGER and record.levelno >= logging.INFO
    ]


def _temperature_state(hass: HomeAssistant) -> str:
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{ADDRESS}_temperature")
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return state.state


async def test_device_out_of_range_is_unreachable(
    hass: HomeAssistant, mock_client: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """A device no adapter or proxy can see is reported once at info level."""
    coordinator = await _setup_coordinator(hass)
    caplog.set_level(logging.INFO)
    caplog.clear()

    with patch(BLE_LOOKUP, return_value=None):
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    assert isinstance(coordinator.last_exception, UpdateFailedUnreachable)
    [record] = _coordinator_records(caplog)
    assert record.levelno == logging.INFO
    assert "is unavailable: Airthings device" in record.getMessage()
    assert _temperature_state(hass) == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(BleakNotFoundError("not found"), id="not_found"),
        pytest.param(BleakConnectionError("failed to connect"), id="connection"),
        pytest.param(BleakAbortedError("aborted"), id="aborted"),
        pytest.param(BleakOutOfConnectionSlotsError("no free slot"), id="out_of_slots"),
    ],
)
async def test_connection_failure_is_unreachable(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    """A connection that fails after every retry is reported once at info level."""
    coordinator = await _setup_coordinator(hass)
    caplog.set_level(logging.INFO)
    caplog.clear()
    mock_client.__aenter__.side_effect = error

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert isinstance(coordinator.last_exception, UpdateFailedUnreachable)
    assert coordinator.last_exception.__cause__ is error
    [record] = _coordinator_records(caplog)
    assert record.levelno == logging.INFO
    assert "is unavailable: Could not connect to the Airthings device" in record.getMessage()
    assert _temperature_state(hass) == STATE_UNAVAILABLE


async def test_timeout_is_unreachable(
    hass: HomeAssistant, mock_client: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """A device that does not answer a request in time is reported at info level."""
    coordinator = await _setup_coordinator(hass)
    caplog.set_level(logging.INFO)
    caplog.clear()
    mock_client.read_sensor_data.side_effect = TimeoutError

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert isinstance(coordinator.last_exception, UpdateFailedUnreachable)
    assert isinstance(coordinator.last_exception.__cause__, TimeoutError)
    [record] = _coordinator_records(caplog)
    assert record.levelno == logging.INFO
    assert "is unavailable: The Airthings device did not answer in time" in record.getMessage()
    assert _temperature_state(hass) == STATE_UNAVAILABLE


async def test_invalid_reply_stays_update_failed(
    hass: HomeAssistant, mock_client: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    """A reply that fails validation means the device answered, so it logs an error."""
    coordinator = await _setup_coordinator(hass)
    caplog.set_level(logging.INFO)
    caplog.clear()
    error = AirthingsBleError("Atom response does not echo the request token")
    mock_client.read_sensor_data.side_effect = error

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert not isinstance(coordinator.last_exception, UpdateFailedUnreachable)
    assert coordinator.last_exception.__cause__ is error
    [record] = _coordinator_records(caplog)
    assert record.levelno == logging.ERROR
    assert "Error fetching" in record.getMessage()
    assert _temperature_state(hass) == STATE_UNAVAILABLE
