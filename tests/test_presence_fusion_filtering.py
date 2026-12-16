"""Tests for PresenceFusionManager occupancy filtering and telemetry publishing."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from custom_components.otis_ai.presence_manager import PresenceFusionManager


def _make_state(entity_id: str, state: str, attributes: dict | None = None, last_changed=None):
    st = SimpleNamespace(
        entity_id=entity_id,
        state=state,
        attributes=attributes or {},
        last_changed=last_changed or datetime.now(timezone.utc),
    )
    return st


@pytest.mark.asyncio
async def test_presence_fusion_filters_frigate_all_dog_and_stale_ecobee():
    """Rooms with only *_all_occupancy / *_dog_occupancy or stale *_temp_occupancy stay vacant with mmWave idle."""
    stale_ts = datetime.now(timezone.utc) - timedelta(minutes=30)
    states = [
        _make_state(
            "binary_sensor.foyer_all_occupancy",
            "on",
            {"device_class": "occupancy", "friendly_name": "Foyer All Occupancy"},
        ),
        _make_state(
            "binary_sensor.foyer_dog_occupancy",
            "on",
            {"device_class": "occupancy", "friendly_name": "Foyer Dog Occupancy"},
        ),
        _make_state(
            "binary_sensor.foyer_person_occupancy",
            "off",
            {"device_class": "occupancy", "friendly_name": "Foyer Person Occupancy"},
        ),
        _make_state(
            "binary_sensor.otis_presence_foyer",
            "on",
            {"device_class": "occupancy", "friendly_name": "Otis Presence Foyer"},
        ),
        _make_state(
            "binary_sensor.study_temp_occupancy",
            "on",
            {"device_class": "occupancy", "friendly_name": "Study Temp Occupancy"},
            last_changed=stale_ts,
        ),
    ]

    from custom_components.otis_ai.const import DOMAIN

    hass = MagicMock()
    mock_ent = MagicMock()
    hass.data = {DOMAIN: {"test_entry": {"entities": {"sensor.otis_fused_presence": mock_ent}}}}
    hass.states = MagicMock()
    hass.states.async_all = MagicMock(return_value=states)

    areas = [
        SimpleNamespace(id="foyer", name="Foyer"),
        SimpleNamespace(id="study", name="Study"),
    ]
    ent_entries = {
        "binary_sensor.foyer_all_occupancy": SimpleNamespace(
            entity_id="binary_sensor.foyer_all_occupancy", area_id="foyer", device_id=None
        ),
        "binary_sensor.foyer_dog_occupancy": SimpleNamespace(
            entity_id="binary_sensor.foyer_dog_occupancy", area_id="foyer", device_id=None
        ),
        "binary_sensor.foyer_person_occupancy": SimpleNamespace(
            entity_id="binary_sensor.foyer_person_occupancy", area_id="foyer", device_id=None
        ),
        "binary_sensor.otis_presence_foyer": SimpleNamespace(
            entity_id="binary_sensor.otis_presence_foyer", area_id="foyer", device_id=None
        ),
        "binary_sensor.study_temp_occupancy": SimpleNamespace(
            entity_id="binary_sensor.study_temp_occupancy", area_id="study", device_id=None
        ),
    }

    area_reg = MagicMock()
    area_reg.async_list_areas = MagicMock(return_value=areas)
    ent_reg = MagicMock()
    ent_reg.entities = ent_entries
    dev_reg = MagicMock()
    dev_reg.devices = {}

    with (
        patch("custom_components.otis_ai.presence_manager.ar.async_get", return_value=area_reg),
        patch("custom_components.otis_ai.presence_manager.er.async_get", return_value=ent_reg),
        patch("custom_components.otis_ai.presence_manager.dr.async_get", return_value=dev_reg),
    ):
        pm = PresenceFusionManager(hass)
        telemetry = await pm.async_fuse_presence(use_cache=False)

    foyer = telemetry["rooms"]["foyer"]
    assert foyer["status"] == "vacant"
    assert foyer["modalities"]["mmwave"]["active"] is False

    study = telemetry["rooms"]["study"]
    assert study["status"] == "occupied"
    assert study["modalities"]["mmwave"]["active"] is False
    assert study["modalities"]["pir"]["active"] is True

    mock_ent.async_set_state.assert_called_once()
    state_val, _attrs = mock_ent.async_set_state.call_args[0]
    assert state_val == "occupied"


def test_connected_indoor_ha_areas_traverses_non_ha_subzone():
    """Pass-through spatial nodes like 'kitchen' resolve to connected HA areas such as 'mudroom'."""
    from custom_components.otis_ai.vision_manager import VisionPresenceManager

    hass = MagicMock()
    spatial_mgr = MagicMock()
    graph = {
        "great_room": ["foyer", "hallway", "kitchen", "dining_room"],
        "kitchen": ["great_room", "dining_room", "mudroom"],
    }
    spatial_mgr.get_adjacent_areas = MagicMock(side_effect=lambda aid: graph.get(aid, []))

    vm = VisionPresenceManager(hass, spatial_manager=spatial_mgr)
    known_ha_areas = {"foyer", "hallway", "great_room", "dining_room", "mudroom", "frontyard"}
    connected = vm._get_connected_indoor_ha_areas("great_room", known_ha_areas)
    assert connected == ["foyer", "hallway", "dining_room", "mudroom"]


@pytest.mark.asyncio
async def test_presence_fusion_pir_recency_hold_and_expiry():
    """Transient camera/PIR triggers decay through 'likely' for 90s before returning to 'vacant'."""
    hass = MagicMock()
    hass.states = MagicMock()
    hass.states.async_set = MagicMock()
    hass.data = {}

    foyer_person_state = _make_state("binary_sensor.foyer_person_occupancy", "on", {"device_class": "occupancy"})
    hass.states.async_all = MagicMock(return_value=[foyer_person_state])
    hass.states.get = MagicMock(return_value=None)

    area_reg = MagicMock()
    area_reg.async_list_areas = MagicMock(return_value=[SimpleNamespace(id="foyer", name="Foyer")])
    ent_reg = MagicMock()
    ent_reg.entities = {
        "binary_sensor.foyer_person_occupancy": MagicMock(
            entity_id="binary_sensor.foyer_person_occupancy", area_id="foyer", device_id=None
        )
    }
    dev_reg = MagicMock()
    dev_reg.devices = {}

    with (
        patch("custom_components.otis_ai.presence_manager.ar.async_get", return_value=area_reg),
        patch("custom_components.otis_ai.presence_manager.er.async_get", return_value=ent_reg),
        patch("custom_components.otis_ai.presence_manager.dr.async_get", return_value=dev_reg),
        patch("custom_components.otis_ai.presence_manager.time.time", side_effect=[1000.0, 1000.0, 1000.0]),
    ):
        pm = PresenceFusionManager(hass)
        t1 = await pm.async_fuse_presence(use_cache=False)

    assert t1["rooms"]["foyer"]["status"] == "occupied"
    assert t1["rooms"]["foyer"]["confidence_percent"] == 75

    # Turn off sensor; 30s later it should hold as 'likely' with seconds_since_motion=30
    foyer_person_state.state = "off"
    with (
        patch("custom_components.otis_ai.presence_manager.ar.async_get", return_value=area_reg),
        patch("custom_components.otis_ai.presence_manager.er.async_get", return_value=ent_reg),
        patch("custom_components.otis_ai.presence_manager.dr.async_get", return_value=dev_reg),
        patch("custom_components.otis_ai.presence_manager.time.time", side_effect=[1030.0, 1030.0, 1030.0]),
    ):
        t2 = await pm.async_fuse_presence(use_cache=False)

    assert t2["rooms"]["foyer"]["status"] == "likely_occupied"
    assert t2["rooms"]["foyer"]["modalities"]["pir"]["active"] is False
    assert t2["rooms"]["foyer"]["modalities"]["pir"]["seconds_since_motion"] == 30

    # 100s after trigger (past 90s hold), it should return to 'vacant'
    with (
        patch("custom_components.otis_ai.presence_manager.ar.async_get", return_value=area_reg),
        patch("custom_components.otis_ai.presence_manager.er.async_get", return_value=ent_reg),
        patch("custom_components.otis_ai.presence_manager.dr.async_get", return_value=dev_reg),
        patch("custom_components.otis_ai.presence_manager.time.time", side_effect=[1100.0, 1100.0, 1100.0]),
    ):
        t3 = await pm.async_fuse_presence(use_cache=False)

    assert t3["rooms"]["foyer"]["status"] == "vacant"
    assert t3["rooms"]["foyer"]["confidence_percent"] == 0
    assert t3["rooms"]["foyer"]["modalities"]["pir"]["seconds_since_motion"] is None


def test_classify_presence_binary_sensor_strict_allowlist():
    from custom_components.otis_ai.const import classify_presence_binary_sensor

    # Vehicles & deliveries must NEVER trigger presence even when Reolink/Frigate set motion/occupancy device_class
    assert classify_presence_binary_sensor("binary_sensor.garage_garage_vehicle", device_class="motion", platform="reolink") == "excluded"
    assert classify_presence_binary_sensor("binary_sensor.frontdoor_usps_occupancy", device_class="occupancy", platform="frigate") == "excluded"
    assert classify_presence_binary_sensor("binary_sensor.frontyard_car_occupancy", device_class="occupancy", platform="frigate") == "excluded"
    assert classify_presence_binary_sensor("binary_sensor.garage_all_occupancy", device_class="occupancy", platform="frigate") == "excluded"
    assert classify_presence_binary_sensor("binary_sensor.garage_bird_occupancy", device_class="occupancy", platform="frigate") == "excluded"
    # Raw outdoor camera pixel motion excluded
    assert classify_presence_binary_sensor("binary_sensor.frontyard_motion_2", device_class="motion", platform="reolink", is_outdoor=True) == "excluded"
    # Explicit person camera sensors & household pets & indoor mmWave allowed in their exact categories
    assert classify_presence_binary_sensor("binary_sensor.foyer_person_occupancy", device_class="occupancy", platform="frigate") == "person_camera"
    assert classify_presence_binary_sensor("binary_sensor.garage_garage_person", device_class="motion", platform="reolink") == "person_camera"
    assert classify_presence_binary_sensor("binary_sensor.foyer_dog_occupancy", device_class="occupancy", platform="frigate") == "pet"
    assert classify_presence_binary_sensor("binary_sensor.study_mmwave_presence", device_class="occupancy", platform="esphome") == "mmwave"


@pytest.mark.asyncio
async def test_vision_presence_excludes_vehicles_and_tracks_pet_present_by_room_mode():
    from custom_components.otis_ai.vision_manager import VisionPresenceManager

    states = [
        SimpleNamespace(entity_id="binary_sensor.garage_garage_vehicle", state="on", attributes={"device_class": "motion", "friendly_name": "Garage Vehicle"}),
        SimpleNamespace(entity_id="binary_sensor.garage_driveway_usps_occupancy", state="on", attributes={"device_class": "occupancy", "friendly_name": "Garage USPS"}),
        SimpleNamespace(entity_id="binary_sensor.garage_dog_occupancy", state="on", attributes={"device_class": "occupancy", "friendly_name": "Garage Dog"}),
    ]
    hass = MagicMock()
    hass.states.async_all.return_value = states
    area_reg = MagicMock()
    area_reg.async_list_areas.return_value = [SimpleNamespace(id="garage", name="Garage")]
    ent_reg = MagicMock()
    ent_reg.entities = {
        "binary_sensor.garage_garage_vehicle": SimpleNamespace(entity_id="binary_sensor.garage_garage_vehicle", area_id="garage", device_id=None, platform="reolink"),
        "binary_sensor.garage_driveway_usps_occupancy": SimpleNamespace(entity_id="binary_sensor.garage_driveway_usps_occupancy", area_id="garage", device_id=None, platform="frigate"),
        "binary_sensor.garage_dog_occupancy": SimpleNamespace(entity_id="binary_sensor.garage_dog_occupancy", area_id="garage", device_id=None, platform="frigate"),
    }
    dev_reg = MagicMock()
    dev_reg.devices = {}

    rm = MagicMock()
    rm.get_rules.return_value = {"presence_include_pets_areas": []}
    vm = VisionPresenceManager(hass)
    vm.rules_manager = rm

    with (
        patch("custom_components.otis_ai.vision_manager.ar.async_get", return_value=area_reg),
        patch("custom_components.otis_ai.vision_manager.er.async_get", return_value=ent_reg),
        patch("custom_components.otis_ai.vision_manager.dr.async_get", return_value=dev_reg),
    ):
        res_people_only = await vm.async_get_presence_states(use_cache=False)

    garage = res_people_only["rooms"]["garage"]
    assert garage["status"] == "vacant"
    assert garage["human_occupied"] is False
    assert garage["pet_present"] is True
    assert garage["presence_mode"] == "people_only"

    # Opting the room into People & Pets allows pet_present to mark the room occupied
    rm.get_rules.return_value = {"presence_include_pets_areas": ["garage"]}
    with (
        patch("custom_components.otis_ai.vision_manager.ar.async_get", return_value=area_reg),
        patch("custom_components.otis_ai.vision_manager.er.async_get", return_value=ent_reg),
        patch("custom_components.otis_ai.vision_manager.dr.async_get", return_value=dev_reg),
    ):
        res_with_pets = await vm.async_get_presence_states(use_cache=False)

    garage_pets = res_with_pets["rooms"]["garage"]
    assert garage_pets["status"] == "occupied"
    assert garage_pets["human_occupied"] is False
    assert garage_pets["pet_present"] is True
    assert garage_pets["presence_mode"] == "people_and_pets"


def test_outdoor_3gate_passerby_property_zone_and_wildlife_helpers():
    from custom_components.otis_ai.vision_manager import (
        classify_outdoor_area_type,
        evaluate_outdoor_person_gate,
        evaluate_outdoor_pet_corroboration,
        is_property_zone_sensor,
    )

    assert classify_outdoor_area_type("backyard", "Backyard") == "outdoor_living"
    assert classify_outdoor_area_type("frontyard", "Frontyard") == "outdoor_perimeter"
    assert is_property_zone_sensor("binary_sensor.backyard_porch_zone_person_occupancy") is True
    assert is_property_zone_sensor("binary_sensor.frontyard_person") is False

    # Brief street walker (8s) on full-frame frontyard camera -> street_passerby (blocked!)
    allow, cls = evaluate_outdoor_person_gate(
        outdoor_type="outdoor_perimeter",
        person_active=True,
        property_zone_active=False,
        has_property_zone_sensors=False,
        dwell_seconds=8.0,
        egress_corroborated=False,
        ble_active=False,
    )
    assert allow is False
    assert cls == "street_passerby"

    # Person stepping inside Frigate porch_zone OR with recent door egress -> outdoor_occupied!
    allow_zone, cls_zone = evaluate_outdoor_person_gate(
        outdoor_type="outdoor_living",
        person_active=True,
        property_zone_active=True,
        has_property_zone_sensors=True,
        dwell_seconds=3.0,
        egress_corroborated=False,
        ble_active=False,
    )
    assert allow_zone is True
    assert cls_zone == "outdoor_occupied"

    allow_egress, cls_egress = evaluate_outdoor_person_gate(
        outdoor_type="outdoor_perimeter",
        person_active=True,
        property_zone_active=False,
        has_property_zone_sensors=False,
        dwell_seconds=4.0,
        egress_corroborated=True,
        ble_active=False,
    )
    assert allow_egress is True
    assert cls_egress == "outdoor_occupied"

    # Unknown animal in frontyard with no pet tracker / door open -> outdoor_wildlife
    is_pet, animal_cls = evaluate_outdoor_pet_corroboration(
        outdoor_type="outdoor_perimeter",
        raw_pet_detected=True,
        property_zone_pet_active=False,
        household_pet_home=False,
        recent_door_open=False,
    )
    assert is_pet is False
    assert animal_cls == "outdoor_wildlife"

    # Corroborated household dog in backyard -> household_pet
    is_hh_pet, hh_cls = evaluate_outdoor_pet_corroboration(
        outdoor_type="outdoor_living",
        raw_pet_detected=True,
        property_zone_pet_active=True,
        household_pet_home=True,
        recent_door_open=True,
    )
    assert is_hh_pet is True
    assert hh_cls == "household_pet"


@pytest.mark.asyncio
async def test_outdoor_frontyard_filters_street_walker_and_stray_animal_end_to_end():
    import time
    from custom_components.otis_ai.vision_manager import VisionPresenceManager

    now = time.time()
    states = [
        SimpleNamespace(
            entity_id="binary_sensor.frontyard_person",
            state="on",
            last_changed=now - 5.0,
            attributes={"device_class": "motion", "friendly_name": "Frontyard Person"},
        ),
        SimpleNamespace(
            entity_id="binary_sensor.frontyard_pet",
            state="on",
            last_changed=now - 5.0,
            attributes={"device_class": "motion", "friendly_name": "Frontyard Pet"},
        ),
    ]
    hass = MagicMock()
    hass.states.async_all.return_value = states
    area_reg = MagicMock()
    area_reg.async_list_areas.return_value = [SimpleNamespace(id="frontyard", name="Frontyard")]
    ent_reg = MagicMock()
    ent_reg.entities = {
        s.entity_id: SimpleNamespace(entity_id=s.entity_id, area_id="frontyard", device_id=None, platform="reolink")
        for s in states
    }
    dev_reg = MagicMock()
    dev_reg.devices = {}

    vm = VisionPresenceManager(hass)
    with (
        patch("custom_components.otis_ai.vision_manager.ar.async_get", return_value=area_reg),
        patch("custom_components.otis_ai.vision_manager.er.async_get", return_value=ent_reg),
        patch("custom_components.otis_ai.vision_manager.dr.async_get", return_value=dev_reg),
    ):
        res = await vm.async_get_presence_states(use_cache=False)

    fy = res["rooms"]["frontyard"]
    assert fy["status"] == "vacant"
    assert fy["outdoor_type"] == "outdoor_perimeter"
    assert fy["outdoor_person_status"] == "street_passerby"
    assert fy["outdoor_animal_status"] == "outdoor_wildlife"
    assert fy["pet_present"] is False



