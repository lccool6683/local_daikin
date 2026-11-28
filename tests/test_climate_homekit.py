"""Tests for HomeKit compatibility, native temperature properties, and bug fixes."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.components.climate.const import (
    ATTR_HVAC_MODE,
    HVACAction,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature

from custom_components.local_daikin.climate import (
    DaikinAttribute,
    DaikinRequest,
    LocalDaikin,
)
from custom_components.local_daikin.sensor import (
    DaikinIndoorTempSensor,
    DaikinTargetTempSensor,
)

IP = "192.168.31.71"
INDOOR = "/dsiot/edge/adr_0100.dgc_status"
POST_PATH = "custom_components.local_daikin.climate.requests.post"


def _accepted_post() -> MagicMock:
    post = MagicMock()
    post.return_value.json.return_value = {"responses": [{"rsc": 2004}]}
    return post


def _rejected_post() -> MagicMock:
    post = MagicMock()
    post.return_value.json.return_value = {"responses": [{"rsc": 4000}]}
    return post


def _leaves_by_path(payload: dict) -> list[tuple[tuple[str, ...], str, str]]:
    """Return (path, pn, pv) for every leaf in a serialized request."""
    leaves: list[tuple[tuple[str, ...], str, str]] = []

    def walk(nodes: list, path: tuple[str, ...]) -> None:
        for node in nodes:
            if "pv" in node:
                leaves.append((path, node["pn"], node["pv"]))
            else:
                walk(node.get("pch", []), (*path, node["pn"]))

    for request in payload["requests"]:
        walk(request["pc"]["pch"], ())
    return leaves


def test_daikin_request_serialize_reuses_non_trailing_existing_node():
    """Attributes sharing an earlier node must attach there, not entry[-1]."""
    req = DaikinRequest(
        [
            DaikinAttribute("p_01", "0200", ["e_1002", "e_3001"], INDOOR),
            DaikinAttribute("p_01", "01", ["e_1002", "e_A002"], INDOOR),
            DaikinAttribute("p_02", "32", ["e_1002", "e_3001"], INDOOR),
        ]
    )
    payload = req.serialize()
    assert _leaves_by_path(payload) == [
        (("e_1002", "e_3001"), "p_01", "0200"),
        (("e_1002", "e_3001"), "p_02", "32"),
        (("e_1002", "e_A002"), "p_01", "01"),
    ]


def test_set_hvac_mode_sends_mode_and_power_in_single_request():
    entity = LocalDaikin(IP)
    with patch(POST_PATH, _accepted_post()) as post:
        entity.set_hvac_mode(HVACMode.COOL)
    post.assert_called_once()
    assert _leaves_by_path(post.call_args.kwargs["json"]) == [
        (("e_1002", "e_3001"), "p_01", "0200"),
        (("e_1002", "e_A002"), "p_01", "01"),
    ]
    assert entity.hvac_mode is HVACMode.COOL


def test_set_hvac_mode_rejected_does_not_mutate_state():
    entity = LocalDaikin(IP)
    with (
        patch(POST_PATH, _rejected_post()),
        pytest.raises(Exception, match="4000"),
    ):
        entity.set_hvac_mode(HVACMode.COOL)
    assert entity.hvac_mode is HVACMode.OFF


def test_set_temperature_with_hvac_mode_switches_from_off_and_sets_temp():
    """HomeKit often calls set_temperature with hvac_mode while the unit is OFF."""
    entity = LocalDaikin(IP)
    assert entity.hvac_mode is HVACMode.OFF
    with patch(POST_PATH, _accepted_post()) as post:
        entity.set_temperature(temperature=25.5, **{ATTR_HVAC_MODE: HVACMode.COOL})
    assert post.call_count == 2
    assert _leaves_by_path(post.call_args_list[0].kwargs["json"]) == [
        (("e_1002", "e_3001"), "p_01", "0200"),
        (("e_1002", "e_A002"), "p_01", "01"),
    ]
    assert _leaves_by_path(post.call_args_list[1].kwargs["json"]) == [
        (("e_1002", "e_3001"), "p_02", "33"),
    ]
    assert entity.hvac_mode is HVACMode.COOL
    assert entity.native_target_temperature == 25.5


def test_set_temperature_with_hvac_mode_off_only_turns_off():
    entity = LocalDaikin(IP)
    entity._hvac_mode = HVACMode.COOL
    with patch(POST_PATH, _accepted_post()) as post:
        entity.set_temperature(temperature=24.0, **{ATTR_HVAC_MODE: HVACMode.OFF})
    post.assert_called_once()
    assert _leaves_by_path(post.call_args.kwargs["json"]) == [
        (("e_1002", "e_A002"), "p_01", "00"),
    ]
    assert entity.hvac_mode is HVACMode.OFF


def test_set_temperature_rejected_does_not_mutate_target():
    entity = LocalDaikin(IP)
    entity._hvac_mode = HVACMode.COOL
    entity._target_temperature = 24.0
    with (
        patch(POST_PATH, _rejected_post()),
        pytest.raises(Exception, match="4000"),
    ):
        entity.set_temperature(temperature=26.0)
    assert entity.native_target_temperature == 24.0


@pytest.mark.parametrize(
    ("mode", "current", "target", "expected"),
    [
        (HVACMode.OFF, 26.0, 24.0, HVACAction.OFF),
        (HVACMode.COOL, 26.0, 24.0, HVACAction.COOLING),
        (HVACMode.HEAT, 20.0, 24.0, HVACAction.HEATING),
        (HVACMode.DRY, 26.0, 24.0, HVACAction.DRYING),
        (HVACMode.FAN_ONLY, 26.0, 24.0, HVACAction.FAN),
        (HVACMode.AUTO, 26.0, 24.0, HVACAction.COOLING),
        (HVACMode.AUTO, 20.0, 24.0, HVACAction.HEATING),
        (HVACMode.AUTO, 24.0, 24.0, HVACAction.IDLE),
        (HVACMode.AUTO, None, 24.0, HVACAction.IDLE),
    ],
)
def test_hvac_action_reflects_mode_and_auto_temps(mode, current, target, expected):
    entity = LocalDaikin(IP)
    entity._hvac_mode = mode
    entity._current_temperature = current
    entity._target_temperature = target
    assert entity.hvac_action is expected


def test_hvac_modes_returns_enum_instances():
    entity = LocalDaikin(IP)
    assert all(isinstance(mode, HVACMode) for mode in entity.hvac_modes)
    assert isinstance(entity.hvac_mode, HVACMode)


def test_native_temperature_properties_and_sensors():
    entity = LocalDaikin(IP)
    entity._current_temperature = 25.0
    entity._target_temperature = 23.5
    assert entity.native_temperature_unit == UnitOfTemperature.CELSIUS
    assert entity.native_current_temperature == 25.0
    assert entity.native_target_temperature == 23.5

    hass = SimpleNamespace(data={"local_daikin": {"e1": {"climate_entity": entity}}})
    indoor = DaikinIndoorTempSensor(hass, "e1", IP)
    target = DaikinTargetTempSensor(hass, "e1", IP)
    indoor.update()
    target.update()
    assert indoor.native_value == 25.0
    assert target.native_value == 23.5


def test_unique_id_falls_back_to_ip_when_mac_missing():
    entity = LocalDaikin(IP)
    assert entity.unique_id == f"daikin_climate_{IP}"
    entity._mac = "aa:bb:cc:dd:ee:ff"
    assert entity.unique_id == "aa:bb:cc:dd:ee:ff"
