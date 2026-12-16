"""Unit tests for Phase 11A DashboardRestyler & Broken-Entity Healer."""
from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


def _state(eid: str, state: str = "on", name: str | None = None, device_class: str | None = None):
    attrs = {"friendly_name": name or eid.split(".", 1)[-1].replace("_", " ").title()}
    if device_class:
        attrs["device_class"] = device_class
    return SimpleNamespace(entity_id=eid, state=state, attributes=attrs)


def _make_hass(tmp_path, states: list[SimpleNamespace]):
    hass = MagicMock()
    hass.config.path = lambda *parts: os.path.join(str(tmp_path), *parts)
    by_eid = {s.entity_id: s for s in states}
    hass.states.get = MagicMock(side_effect=lambda eid: by_eid.get(eid))
    hass.states.async_all = MagicMock(return_value=list(states))

    async def _run_exec(fn, *args):
        return fn(*args)

    hass.async_add_executor_job = _run_exec
    return hass


def test_audit_and_heal_entities_swaps_unambiguous_and_flags_unresolved(tmp_path):
    from custom_components.otis_ai.dashboard_restyler import audit_and_heal_entities

    states = [
        _state("light.kitchen_island_2", "on", "Kitchen Island"),
        _state("media_player.matrix_amp_1_study", "idle", "Study Amp"),
        _state("sensor.old_dead_zigbee_temp", "unavailable", "Old Zigbee Temp"),
        _state("sensor.living_room_temp", "71", "Living Room Temp"),
        _state("sensor.patio_temp", "64", "Patio Temp"),
        _state("light.hallway", "off", "Hallway"),
    ]
    hass = _make_hass(tmp_path, states)

    res = audit_and_heal_entities(
        hass,
        [
            "light.hallway",
            "light.kitchen_island",           # missing -> clear clone match light.kitchen_island_2
            "media_player.matrix_amp_1_sstudy",  # typo -> clear match media_player.matrix_amp_1_study
            "sensor.old_dead_zigbee_temp",    # unavailable -> no confident match, must NOT guess
        ],
        view_title="Kitchen",
    )

    assert "light.hallway" in res.healthy
    assert res.healed_map["light.kitchen_island"] == "light.kitchen_island_2"
    assert res.healed_map["media_player.matrix_amp_1_sstudy"] == "media_player.matrix_amp_1_study"
    assert len(res.healed) == 2
    assert len(res.unresolved) == 1
    assert res.unresolved[0]["entity_id"] == "sensor.old_dead_zigbee_temp"
    assert res.unresolved[0]["status"] == "unavailable"
    assert "sensor.old_dead_zigbee_temp" not in res.healthy


def test_restyle_dashboard_config_promotes_devices_preserves_custom_cards_and_heals(tmp_path):
    from custom_components.otis_ai.dashboard_restyler import restyle_dashboard_config

    states = [
        _state("light.kitchen_island_2", "on", "Kitchen Island"),
        _state("binary_sensor.kitchen_smoke", "off", "Smoke", device_class="smoke"),
        _state("binary_sensor.kitchen_co", "off", "CO", device_class="carbon_monoxide"),
        _state("sensor.kitchen_smoke_battery", "95", "Battery", device_class="battery"),
        _state("switch.kitchen_smoke_led", "on", "LED"),
        _state("sensor.dead_sensor", "unavailable", "Dead Sensor"),
    ]
    hass = _make_hass(tmp_path, states)

    ent_reg = MagicMock()
    dev_map = {
        "binary_sensor.kitchen_smoke": SimpleNamespace(device_id="xs-1", area_id="kitchen", platform="xsense", entity_category=None, device_class="smoke", name="Smoke"),
        "binary_sensor.kitchen_co": SimpleNamespace(device_id="xs-1", area_id="kitchen", platform="xsense", entity_category=None, device_class="carbon_monoxide", name="CO"),
        "sensor.kitchen_smoke_battery": SimpleNamespace(device_id="xs-1", area_id="kitchen", platform="xsense", entity_category="diagnostic", device_class="battery", name="Battery"),
        "switch.kitchen_smoke_led": SimpleNamespace(device_id="xs-1", area_id="kitchen", platform="xsense", entity_category=None, device_class=None, name="LED"),
    }
    ent_reg.async_get = MagicMock(side_effect=lambda eid: dev_map.get(eid))
    dev_reg = MagicMock()
    dev_reg.async_get = MagicMock(
        side_effect=lambda did: SimpleNamespace(name_by_user=None, name="Kitchen Smoke", model="SC07", manufacturer="X-Sense") if did == "xs-1" else None
    )
    area_reg = MagicMock()
    area_reg.async_list_areas = MagicMock(return_value=[SimpleNamespace(id="kitchen", name="Kitchen")])

    source_cfg = {
        "title": "My Home",
        "views": [
            {
                "title": "Kitchen",
                "path": "kitchen",
                "cards": [
                    {
                        "type": "entities",
                        "entities": [
                            "light.kitchen_island",  # missing -> healed to light.kitchen_island_2
                            "binary_sensor.kitchen_smoke",
                            "binary_sensor.kitchen_co",
                            "sensor.kitchen_smoke_battery",
                            "switch.kitchen_smoke_led",
                            "sensor.dead_sensor",  # unavailable -> unresolved
                        ],
                    },
                    {
                        "type": "custom:apexcharts-card",
                        "header": {"title": "Power Trend"},
                        "series": [{"entity": "light.kitchen_island"}],
                    },
                ],
            }
        ],
    }

    with (
        patch("custom_components.otis_ai.dashboard_restyler.er.async_get", return_value=ent_reg),
        patch("custom_components.otis_ai.dashboard_restyler.dr.async_get", return_value=dev_reg),
        patch("custom_components.otis_ai.dashboard_restyler.ar.async_get", return_value=area_reg),
    ):
        restyled, report = restyle_dashboard_config(hass, source_cfg, layout_style="modern_sections")

    assert report["views_converted"] == 1
    assert report["healed_count"] == 1
    assert report["unresolved_count"] == 1
    assert report["unresolved_entities"][0]["entity_id"] == "sensor.dead_sensor"

    # View uses unified type: panel custom canvas (vertical-stack when preserving custom cards)
    view = restyled["views"][0]
    assert view["type"] == "panel"
    assert "sections" not in view
    assert view["cards"][0]["type"] == "vertical-stack"
    canvas_card = view["cards"][0]["cards"][0]
    assert canvas_card["type"] == "custom:otis-companion-card"
    assert canvas_card["mode"] == "room_view"
    assert "light.kitchen_island_2" in canvas_card["room_data"]["lights"]

    serialized = json.dumps(restyled)
    # Healed light swapped in BOTH unified canvas and preserved custom card
    assert "light.kitchen_island_2" in serialized
    assert '"light.kitchen_island"' not in serialized
    # Multi-entity X-Sense detector promoted to Phase 9 custom appliance card inside room_data
    assert '"mode": "appliance"' in serialized
    assert '"appliance_kind": "smoke_co"' in serialized
    # Third-party custom card preserved intact underneath the unified canvas
    assert "custom:apexcharts-card" in serialized
    # Unresolved dead sensor kept out of the clean restyled view
    assert "sensor.dead_sensor" not in serialized


def test_dashboard_restyler_clone_backup_and_broken_entity_notification(tmp_path):
    from custom_components.otis_ai.dashboard_restyler import DashboardRestyler

    states = [
        _state("light.living_lamp", "on", "Living Lamp"),
        _state("sensor.broken_leak", "unavailable", "Broken Leak"),
    ]
    hass = _make_hass(tmp_path, states)

    source_cfg = {
        "title": "Family Home",
        "views": [
            {
                "title": "Living Room",
                "cards": [{"type": "entities", "entities": ["light.living_lamp", "sensor.broken_leak"]}],
            }
        ],
    }

    dash_home = MagicMock()
    dash_home.config = {"title": "Family Home", "mode": "storage"}
    dash_home.async_load = AsyncMock(return_value=source_cfg)
    dash_home.async_save = AsyncMock()

    ll_data = SimpleNamespace(
        dashboards={
            "family-home": dash_home,
            "otis-ai": MagicMock(),
            "command-center": MagicMock(),
            "family-home-otis": MagicMock(),
        }
    )

    dm = MagicMock()
    dm._get_lovelace_data = MagicMock(return_value=ll_data)
    dm._async_load_dashboard_config = AsyncMock(return_value=source_cfg)
    dm._async_register_and_save_dashboard = AsyncMock(return_value={"success": True})

    broker = MagicMock()
    broker.async_notify = AsyncMock(return_value={"success": True})

    restyler = DashboardRestyler(hass, dm, notification_broker=broker)

    # While 'family-home-otis' exists, 'family-home' is hidden; once deleted, it re-appears
    assert restyler.list_convertible_dashboards() == []
    del ll_data.dashboards["family-home-otis"]
    convertible = restyler.list_convertible_dashboards()
    assert [c["url_path"] for c in convertible] == ["family-home"]

    # 1. Non-destructive clone notifies user of unresolved broken entity
    res = asyncio.run(restyler.async_restyle_dashboard("family-home", apply_in_place=False))
    assert res["success"] is True
    assert res["target_url_path"] == "family-home-otis"
    assert res["unresolved_count"] == 1
    dm._async_register_and_save_dashboard.assert_awaited_once()
    broker.async_notify.assert_awaited_once()
    notify_kwargs = broker.async_notify.call_args.kwargs
    assert notify_kwargs["severity"] == "warning"
    assert "sensor.broken_leak" in notify_kwargs["message"]
    assert notify_kwargs["url"] == "/family-home-otis"

    # 2. In-place replace writes private backup JSON first
    res_in_place = asyncio.run(
        restyler.async_restyle_dashboard("family-home", apply_in_place=True, notify_broken=False)
    )
    assert res_in_place["success"] is True
    assert res_in_place["backup_path"] is not None
    assert ".storage/otis_ai/dashboard_backups" in res_in_place["backup_path"].replace("\\", "/")
    assert os.path.isfile(res_in_place["backup_path"])
    dash_home.async_save.assert_awaited_once()

    # 3. 1-click backup restore writes original config back through Lovelace API
    dash_home.async_save.reset_mock()
    restored = asyncio.run(restyler.async_restore_backup("family-home"))
    assert restored["success"] is True
    assert restored["views_restored"] == 1
    dash_home.async_save.assert_awaited_once_with(source_cfg)


def test_restyle_map_dashboard_never_places_person_entities_in_controls_extra(tmp_path):
    """Verify person.* entities appear only in room_data.people, never in Controls & Presets."""
    from custom_components.otis_ai.dashboard_restyler import restyle_dashboard_config

    states = [
        _state("person.jamie", "home", "Jamie"),
        _state("person.amy", "home", "Amy"),
    ]
    hass = _make_hass(tmp_path, states)
    hass.services = MagicMock()
    hass.services.async_services = MagicMock(return_value={"person": {"reload": {}}, "light": {"turn_on": {}}})

    source_cfg = {
        "title": "Map",
        "views": [
            {
                "title": "Map",
                "path": "map",
                "cards": [
                    {"type": "map", "entities": ["person.jamie", "person.amy"]},
                ],
            }
        ],
    }

    restyled, _report = restyle_dashboard_config(hass, source_cfg)
    view = restyled["views"][0]
    assert view["type"] == "panel"
    canvas = view["cards"][0]["cards"][0]
    assert canvas["mode"] == "room_view"
    assert canvas["room_data"]["people"] == ["person.jamie", "person.amy"]
    assert canvas["room_data"]["controls"]["extra"] == []


def test_restyle_multiview_kitchen_preserves_subviews_nav_media_studio_and_conditionals(tmp_path):
    """Verify multi-view dashboards keep Media Studio, TV remote, rewritten nav links, and conditional wrappers."""
    from custom_components.otis_ai.dashboard_restyler import restyle_dashboard_config

    states = [
        _state("switch.fireplace_switch", "off", "Fireplace"),
        _state("remote.bravia_4k", "on", "Kitchen TV Remote"),
        _state("light.kitchen", "on", "Kitchen"),
        _state("media_player.bridge", "playing", "Bridge"),
        _state("input_boolean.guest_mode", "off", "Guest Mode"),
    ]
    hass = _make_hass(tmp_path, states)

    source_cfg = {
        "title": "Kitchen",
        "views": [
            {
                "path": "home",
                "type": "custom:grid-layout",
                "cards": [
                    {
                        "type": "grid",
                        "cards": [
                            {
                                "type": "button",
                                "icon": "mdi:lightbulb",
                                "tap_action": {"action": "navigate", "navigation_path": "/dashboard-kitchen/lights"},
                            },
                            {
                                "type": "button",
                                "entity": "switch.fireplace_switch",
                            },
                            {
                                "type": "custom:otis-companion-card",
                                "mode": "media_studio",
                                "title": "Media Studio & Source-to-Zone Router",
                            },
                            {
                                "type": "custom:android-tv-card",
                                "remote_id": "remote.bravia_4k",
                            },
                        ],
                    }
                ],
            },
            {
                "title": "Now Playing",
                "path": "now-playing",
                "subview": True,
                "cards": [
                    {
                        "type": "conditional",
                        "conditions": [{"condition": "state", "entity": "media_player.bridge", "state": "playing"}],
                        "card": {"type": "custom:mini-media-player", "entity": "media_player.bridge"},
                    }
                ],
            },
            {
                "title": "Lights",
                "path": "lights",
                "subview": True,
                "cards": [{"type": "tile", "entity": "light.kitchen"}],
            },
        ],
    }

    restyled, report = restyle_dashboard_config(
        hass,
        source_cfg,
        source_url_path="dashboard-kitchen",
        target_url_path="dashboard-kitchen-otis",
    )

    assert report["views_converted"] == 3
    v0, v1, v2 = restyled["views"]
    assert v0["title"] == "Home"
    assert v1["title"] == "Now Playing"
    assert v2["title"] == "Lights"

    # View 0 preserves media_studio Otis card, android-tv-card, Otis nav_shortcuts (Lights + Now Playing), and hides Back button
    v0_canvas = v0["cards"][0]["cards"][0]
    assert v0_canvas["show_back"] is False
    nav_shortcuts = v0_canvas["room_data"]["nav_shortcuts"]
    assert {"name": "Lights", "icon": "mdi:lightbulb", "path": "/dashboard-kitchen-otis/lights"} in nav_shortcuts
    assert any(sc["name"] == "Now Playing" and sc["path"] == "/dashboard-kitchen-otis/now-playing" for sc in nav_shortcuts)
    v0_json = json.dumps(v0)
    assert '"mode": "media_studio"' in v0_json
    assert "custom:android-tv-card" in v0_json
    assert "/dashboard-kitchen/lights" not in v0_json

    # View 1 keeps conditional wrapper around custom:mini-media-player intact
    v1_stack_cards = v1["cards"][0]["cards"]
    assert any(c.get("type") == "conditional" and c.get("card", {}).get("type") == "custom:mini-media-player" for c in v1_stack_cards)

    # Subview back-navigation points to dashboard-kitchen-otis/home, never otis-ai or command-center
    assert v2["cards"][0]["show_back"] is True
    assert v2["cards"][0]["dashboard_url_path"] == "dashboard-kitchen-otis"
    assert v2["cards"][0]["back_path"] == "/dashboard-kitchen-otis/home"


def test_restyle_consolidates_pool_controller_with_climate_and_infra_devices(tmp_path, monkeypatch):
    """Restyler consolidates Pool Controllers (splitting out climate) and infra/network multi-entity devices."""
    from custom_components.otis_ai import dashboard_restyler as dr_mod
    from custom_components.otis_ai.dashboard_restyler import restyle_dashboard_config

    states = [
        _state("climate.pentair_pool_heater", "off", "Pool Heater"),
        _state("switch.pentair_pool_pump", "on", "Pool Pump"),
        _state("sensor.pentair_salt_level", "2800", "Pool Salt Level"),
        _state("sensor.pentair_current_gpm", "39", "Pool Current GPM"),
        _state("sensor.pentair_controller_state", "ready", "Controller State"),
        _state("switch.core_switch_port_1_poe", "on", "Core Switch Port 1 PoE"),
        _state("sensor.core_switch_cpu", "12", "Core Switch CPU"),
        _state("sensor.core_switch_temp", "45", "Core Switch Temp", "temperature"),
        _state("sensor.core_switch_status", "online", "Core Switch Status"),
    ]
    ent_entries = {
        "climate.pentair_pool_heater": SimpleNamespace(device_id="dev_pool", area_id=None, platform="screenlogic", entity_category=None, device_class=None, name=None),
        "switch.pentair_pool_pump": SimpleNamespace(device_id="dev_pool", area_id=None, platform="screenlogic", entity_category=None, device_class=None, name=None),
        "sensor.pentair_salt_level": SimpleNamespace(device_id="dev_pool", area_id=None, platform="screenlogic", entity_category=None, device_class=None, name=None),
        "sensor.pentair_current_gpm": SimpleNamespace(device_id="dev_pool", area_id=None, platform="screenlogic", entity_category=None, device_class=None, name=None),
        "sensor.pentair_controller_state": SimpleNamespace(device_id="dev_pool", area_id=None, platform="screenlogic", entity_category=None, device_class=None, name=None),
        "switch.core_switch_port_1_poe": SimpleNamespace(device_id="dev_sw", area_id=None, platform="snmp_switch_manager", entity_category=None, device_class=None, name=None),
        "sensor.core_switch_cpu": SimpleNamespace(device_id="dev_sw", area_id=None, platform="snmp_switch_manager", entity_category=None, device_class=None, name=None),
        "sensor.core_switch_temp": SimpleNamespace(device_id="dev_sw", area_id=None, platform="snmp_switch_manager", entity_category=None, device_class="temperature", name=None),
        "sensor.core_switch_status": SimpleNamespace(device_id="dev_sw", area_id=None, platform="snmp_switch_manager", entity_category=None, device_class=None, name=None),
    }
    dev_entries = {
        "dev_pool": SimpleNamespace(name_by_user=None, name="Pentair: 13-D9-20", model="ScreenLogic", manufacturer="Pentair"),
        "dev_sw": SimpleNamespace(name_by_user=None, name="Core Managed Switch", model="USW-Pro", manufacturer="Ubiquiti"),
    }

    monkeypatch.setattr(dr_mod.er, "async_get", lambda _h: SimpleNamespace(async_get=lambda eid: ent_entries.get(eid)))
    monkeypatch.setattr(dr_mod.dr, "async_get", lambda _h: SimpleNamespace(async_get=lambda did: dev_entries.get(did)))
    monkeypatch.setattr(dr_mod.ar, "async_get", lambda _h: SimpleNamespace(async_list_areas=lambda: []))

    hass = _make_hass(tmp_path, states)
    source = {
        "title": "Systems",
        "views": [
            {
                "title": "Pool & Rack",
                "path": "pool-rack",
                "cards": [
                    {"type": "entities", "entities": [s.entity_id for s in states]},
                ],
            }
        ],
    }

    restyled, _report = restyle_dashboard_config(hass, source, target_url_path="systems-otis")
    room_data = restyled["views"][0]["cards"][0]["room_data"]
    kinds = {c["appliance_kind"] for c in room_data["appliances"]}
    assert "pool_controller" in kinds
    assert "network_switch" in kinds
    assert "climate.pentair_pool_heater" in room_data["climate"]["thermostats"]
    assert "switch.pentair_pool_pump" not in room_data.get("power_switches", [])
    assert "switch.pentair_pool_pump" not in room_data.get("extra_controls", [])



