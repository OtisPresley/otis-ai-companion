"""Tests for the device-centric composite appliance card engine (Phase 3A)."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

# NOTE: custom_components imports are intentionally lazy (inside tests). Importing the package at
# module level would bind it to conftest's conversation mock during collection, before
# test_core_rebuilt.py installs its own `homeassistant.components.conversation` mock.

DRYER_DEVICE_ID = "dryer-dev-1"
DRYER_META = {DRYER_DEVICE_ID: {"name": "Dryer", "model": "DA_WM_TP1_21_COMMON", "manufacturer": "Samsung Electronics"}}


def _ent(eid, name, state="unknown", device_class=None, category=None, device_id=DRYER_DEVICE_ID, platform="smartthings"):
    return {
        "entity_id": eid,
        "name": name,
        "domain": eid.split(".", 1)[0],
        "platform": platform,
        "device_id": device_id,
        "area_id": "laundry_room",
        "state": state,
        "entity_category": category,
        "device_class": device_class,
    }


def samsung_dryer_entities() -> list[dict]:
    """The exact 15 SmartThings entities exposed by the live Samsung dryer."""
    p = "laundry_room_dryer"
    return [
        _ent(f"binary_sensor.{p}_wrinkle_prevent_active", "Wrinkle prevent active", "off", category="diagnostic"),
        _ent(f"binary_sensor.{p}_child_lock", "Child lock", "off"),
        _ent(f"binary_sensor.{p}_remote_control", "Remote control", "on"),
        _ent(f"binary_sensor.{p}_power", "Power", "off", device_class="power"),
        _ent(f"select.{p}", None, "stop"),
        _ent(f"sensor.{p}_machine_state", "Machine state", "stop", device_class="enum"),
        _ent(f"sensor.{p}_job_state", "Job state", "none", device_class="enum"),
        _ent(f"sensor.{p}_completion_time", "Completion time", "2026-12-15T12:00:00+00:00", device_class="timestamp"),
        _ent(f"sensor.{p}_energy", "Energy", "12.3", device_class="energy"),
        _ent(f"sensor.{p}_power", "Power", "0", device_class="power"),
        _ent(f"sensor.{p}_energy_difference", "Energy difference", "0.1", device_class="energy"),
        _ent(f"sensor.{p}_power_energy", "Power energy", "0.0", device_class="energy"),
        _ent(f"sensor.{p}_energy_saved", "Energy saved", "0.0", device_class="energy"),
        _ent(f"sensor.{p}_progress", "Progress", "0"),
        _ent(f"switch.{p}_wrinkle_prevent", "Wrinkle prevent", "off", category="config"),
    ]


def _flatten(card: dict) -> list[dict]:
    return list(card["cards"])


def _all_entity_refs(cards: list[dict]) -> list[str]:
    refs: list[str] = []
    for card in cards:
        for sub in _flatten(card):
            if sub.get("entity"):
                refs.append(sub["entity"])
            refs.extend(e for e in sub.get("entities", []) if isinstance(e, str))
    return refs


def test_entity_roles_are_capability_based():
    from custom_components.otis_ai.appliance_cards import classify_roles, entity_role

    roles = classify_roles(samsung_dryer_entities())
    assert [e["entity_id"] for e in roles["status"]][0].endswith("machine_state")
    assert roles["eta"][0]["entity_id"].endswith("completion_time")
    assert roles["progress"][0]["entity_id"].endswith("progress")
    assert roles["power"][0]["entity_id"] == "sensor.laundry_room_dryer_power"
    assert roles["energy"][0]["entity_id"] == "sensor.laundry_room_dryer_energy"
    assert roles["running"][0]["entity_id"] == "binary_sensor.laundry_room_dryer_power"
    assert roles["control"][0]["entity_id"] == "select.laundry_room_dryer"
    detail_ids = {e["entity_id"] for e in roles["detail"]}
    assert "switch.laundry_room_dryer_wrinkle_prevent" in detail_ids
    assert "sensor.laundry_room_dryer_energy_saved" in detail_ids
    assert "sensor.laundry_room_dryer_energy_difference" in detail_ids
    assert entity_role(_ent("sensor.x_connection_status", "Connection status", "on")) == "detail"
    # Config select/number still map to 'setting'; diagnostic/config/indicator switches demote to 'detail'
    assert entity_role(_ent("select.dryer_temp", "Temp", "med", category="config")) == "setting"
    assert entity_role(_ent("switch.smoke_led", "LED", "on")) == "detail"
    assert entity_role(_ent("switch.smoke_indicator", "Indicator", "on")) == "detail"
    assert entity_role(_ent("switch.smoke_backlight", "Backlight", "on")) == "detail"
    assert entity_role(_ent("switch.smoke_diag", "Self test", "off", category="diagnostic")) == "detail"
    # Word-boundary guard: 'scheduled' / 'enabled' must NOT false-match 'led'
    assert entity_role(_ent("switch.heater_scheduled", "Scheduled Mode", "on")) == "control"


def test_dryer_renders_every_entity_exactly_once_sections_layout():
    from custom_components.otis_ai.appliance_cards import build_composite_appliance_cards

    entities = samsung_dryer_entities()
    cards, claimed = build_composite_appliance_cards(
        entities, DRYER_META, is_sections=True, area_words={"laundry", "room"}
    )
    assert len(cards) == 1
    assert cards[0]["title"] == "🧺 Dryer"
    assert claimed == {e["entity_id"] for e in entities}

    refs = _all_entity_refs(cards)
    assert sorted(refs) == sorted(e["entity_id"] for e in entities), "Every dryer entity must appear exactly once"

    subs = _flatten(cards[0])
    hero = subs[0]
    assert hero["entity"].endswith("machine_state")
    assert hero["icon"] == "mdi:tumble-dryer"
    select_tile = next(c for c in subs if c.get("entity") == "select.laundry_room_dryer")
    assert select_tile["features"] == [{"type": "select-options"}]
    headings = [c["heading"] for c in subs if c.get("type") == "heading"]
    assert headings == ["Controls", "Power & Telemetry", "Details"]


def test_dryer_classic_layout_has_no_headings_and_titled_details():
    from custom_components.otis_ai.appliance_cards import build_composite_appliance_cards

    cards, _ = build_composite_appliance_cards(samsung_dryer_entities(), DRYER_META, is_sections=False)
    subs = _flatten(cards[0])
    assert not any(c.get("type") == "heading" for c in subs)
    details = next(c for c in subs if c.get("type") == "entities")
    assert details["title"] == "Details"


def test_non_appliance_devices_are_not_claimed():
    from custom_components.otis_ai.appliance_cards import build_composite_appliance_cards

    plug = [
        _ent("switch.kitchen_plug", "Plug", "on", device_id="plug-1", platform="tplink"),
        _ent("sensor.kitchen_plug_power", "Power", "5", device_class="power", device_id="plug-1", platform="tplink"),
    ]
    light_fixture = [
        _ent("light.hall_lamp", "Hall Lamp", "on", device_id="lamp-1", platform="tplink"),
        _ent("sensor.hall_lamp_power", "Power", "9", device_class="power", device_id="lamp-1", platform="tplink"),
        _ent("sensor.hall_lamp_energy", "Energy", "1", device_class="energy", device_id="lamp-1", platform="tplink"),
    ]
    camera = [
        _ent("camera.drive", "Drive", "idle", device_id="cam-1", platform="reolink"),
        _ent("binary_sensor.drive_motion", "Motion", "off", device_id="cam-1", platform="reolink"),
        _ent("switch.drive_detect", "Detect", "on", device_id="cam-1", platform="reolink"),
    ]
    cards, claimed = build_composite_appliance_cards(plug + light_fixture + camera, {}, is_sections=True)
    assert cards == []
    assert claimed == set()


def test_untitled_device_gets_kind_label_and_duplicates_are_numbered():
    from custom_components.otis_ai.appliance_cards import build_composite_appliance_cards

    def washer(dev_id):
        return [
            _ent(f"sensor.{dev_id}_machine_state", "Machine state", "run", device_class="enum", device_id=dev_id),
            _ent(f"sensor.{dev_id}_progress", "Progress", "40", device_id=dev_id),
            _ent(f"select.{dev_id}", None, "run", device_id=dev_id),
        ]

    meta = {"w1": {"name": "Washer"}, "w2": {"name": "Washer"}}
    cards, claimed = build_composite_appliance_cards(washer("w1") + washer("w2"), meta, is_sections=True)
    assert [c["title"] for c in cards] == ["🧺 Washer", "🧺 Washer (2)"]
    assert len(claimed) == 6


def test_loose_telemetry_surfaces_battery_and_power_but_not_noise():
    from custom_components.otis_ai.appliance_cards import select_loose_telemetry

    ents = [
        _ent("sensor.door_battery", "Door battery", "88", device_class="battery", category="diagnostic", device_id=None, platform="zha"),
        _ent("sensor.desk_power", "Desk power", "40", device_class="power", device_id=None, platform="tplink"),
        _ent("sensor.hades_vl12_rx_discards", "Rx discards", "3", device_class="power", device_id=None, platform="snmp"),
        _ent("sensor.random_diag", "Diag", "3", device_class="energy", category="diagnostic", device_id=None),
        _ent("sensor.shown_already", "Shown", "3", device_class="power", device_id=None),
    ]
    picked = select_loose_telemetry(ents, {"sensor.shown_already"}, exclude_keywords=("snmp", "_vl", "discards"))
    assert picked == ["sensor.door_battery", "sensor.desk_power"]


def test_room_subview_renders_full_dryer_with_registry_meta_in_both_layouts():
    from custom_components.otis_ai.dashboard_manager import DashboardManager

    hass = MagicMock()
    hass.services.async_services = MagicMock(return_value={})
    dev_reg = MagicMock()
    dev_reg.async_get.side_effect = lambda did: (
        SimpleNamespace(name_by_user=None, name="Dryer", model="DA_WM_TP1_21_COMMON", manufacturer="Samsung Electronics")
        if did == DRYER_DEVICE_ID
        else None
    )
    entities = samsung_dryer_entities()
    battery = _ent("sensor.laundry_sensor_battery", "Leak battery", "91", device_class="battery", device_id=None, platform="zha")
    dm = DashboardManager(hass)

    with patch("custom_components.otis_ai.dashboard_manager.dr.async_get", return_value=dev_reg):
        sections_view = dm._build_room_subview(
            "laundry_room", {"name": "Laundry Room"}, entities + [battery], layout_style="modern_sections"
        )
        classic_view = dm._build_room_subview(
            "laundry_room", {"name": "Laundry Room"}, entities + [battery], layout_style="classic_grid"
        )

    for view in (sections_view, classic_view):
        assert view is not None
        assert view["type"] == "panel"
        assert "sections" not in view
        assert len(view["cards"]) == 1
        card = view["cards"][0]
        assert card["type"] == "custom:otis-companion-card"
        assert card["mode"] == "room_view"
        serialized = json.dumps(view)
        for ent in entities:
            assert ent["entity_id"] in serialized, f"{ent['entity_id']} missing from room view"
        assert "sensor.laundry_sensor_battery" in serialized
        room_data = card["room_data"]
        assert "sensor.laundry_sensor_battery" in room_data["sensors"]["telemetry"]
        # Dryer entities must not be duplicated into the generic 'extra' controls bucket
        assert room_data["controls"]["extra"] == []

    card = sections_view["cards"][0]
    dryer_sec = next(
        (a for a in card["room_data"]["appliances"] if a.get("mode") == "appliance"),
        None,
    )
    assert dryer_sec is not None
    assert dryer_sec["type"] == "custom:otis-companion-card"
    assert dryer_sec["title"] == "🧺 Dryer"
    assert dryer_sec["entities"]["status"] == "sensor.laundry_room_dryer_machine_state"
    assert dryer_sec["entities"]["progress"] == "sensor.laundry_room_dryer_progress"
    assert dryer_sec["entities"]["eta"] == "sensor.laundry_room_dryer_completion_time"
    assert "select.laundry_room_dryer" in dryer_sec["entities"]["controls"]
    assert "switch.laundry_room_dryer_wrinkle_prevent" in dryer_sec["entities"]["details"]
    assert dryer_sec["device_category"] == "appliance"

    # Native Lovelace room badges should surface primary dryer status and power
    badge_eids = [b["entity"] for b in sections_view["badges"]]
    assert "sensor.laundry_room_dryer_machine_state" in badge_eids
    assert "sensor.laundry_room_dryer_power" in badge_eids
    # Default sleek_buttons / compact_pills disables bulky Studio Navigation on room subviews
    assert card["show_studio_nav"] is False
    # No hardcoded view theme override when user did not set one in Rules
    assert "theme" not in sections_view


def test_room_subview_honors_standard_grid_nav_and_explicit_theme():
    from custom_components.otis_ai.dashboard_manager import DashboardManager

    hass = MagicMock()
    hass.services.async_services = MagicMock(return_value={})
    rm = MagicMock()
    rm.get_rules.return_value = {"navigation_style": "standard_grid", "theme": "otis_generate_sunset_amber"}
    dm = DashboardManager(hass, rules_manager=rm)
    view = dm._build_room_subview(
        "laundry_room",
        {"name": "Laundry Room"},
        [_ent("light.laundry_ceiling", "Laundry Ceiling", "off", device_id=None, platform="tplink")],
    )
    assert view is not None
    assert view["type"] == "panel"
    assert view["cards"][0]["show_studio_nav"] is True
    assert view["cards"][0]["nav_style"] == "standard_grid"
    assert view["theme"] == "otis_generate_sunset_amber"


def test_unified_room_canvas_collapses_matrix_amp_dsp_entities():
    """Verify Matrix Amp DSP controls collapse into media.dsp_entities instead of cluttering switches/controls."""
    from custom_components.otis_ai.dashboard_manager import DashboardManager

    hass = MagicMock()
    hass.services.async_services = MagicMock(return_value={
        "media_player": {"turn_on": {}},
        "number": {"set_value": {}},
        "select": {"select_option": {}},
        "switch": {"turn_on": {}},
        "light": {"turn_on": {}},
    })
    hass.states.async_all = MagicMock(return_value=[])
    dm = DashboardManager(hass)
    room_entities = [
        {"entity_id": "light.media_sconces", "domain": "light", "name": "Media Sconces", "state": "on"},
        {"entity_id": "media_player.media_room_tv", "domain": "media_player", "name": "Media Room TV", "state": "playing", "device_id": "dev_tv"},
        {"entity_id": "media_player.matrix_amp_1_media_room", "domain": "media_player", "name": "Matrix Amp Media Room", "state": "idle", "device_id": "dev_c4_z1", "platform": "control4_amp"},
        {"entity_id": "number.matrix_amp_1_media_room_treble", "domain": "number", "name": "Treble", "state": "2", "device_id": "dev_c4_z1", "platform": "control4_amp"},
        {"entity_id": "number.matrix_amp_1_media_room_bass", "domain": "number", "name": "Bass", "state": "4", "device_id": "dev_c4_z1", "platform": "control4_amp"},
        {"entity_id": "number.matrix_amp_1_media_room_balance", "domain": "number", "name": "Balance", "state": "0", "device_id": "dev_c4_z1", "platform": "control4_amp"},
        {"entity_id": "switch.matrix_amp_1_media_room_loudness", "domain": "switch", "name": "Loudness", "state": "off", "device_id": "dev_c4_z1", "platform": "control4_amp"},
        {"entity_id": "select.matrix_amp_1_media_room_eq_preset", "domain": "select", "name": "EQ Preset", "state": "Cinema", "device_id": "dev_c4_z1", "platform": "control4_amp"},
        {"entity_id": "switch.media_popcorn_maker", "domain": "switch", "name": "Popcorn Maker", "state": "off", "platform": "tplink"},
    ]
    view = dm._build_room_subview("media_room", {"name": "Media Room"}, room_entities)
    assert view is not None
    assert view["type"] == "panel"
    card = view["cards"][0]
    assert card["type"] == "custom:otis-companion-card"
    assert card["mode"] == "room_view"
    media = card["room_data"]["media"]
    assert media["primary"] == "media_player.media_room_tv"
    assert "media_player.matrix_amp_1_media_room" in media["secondary"]
    for dsp_eid in (
        "number.matrix_amp_1_media_room_treble",
        "number.matrix_amp_1_media_room_bass",
        "number.matrix_amp_1_media_room_balance",
        "switch.matrix_amp_1_media_room_loudness",
        "select.matrix_amp_1_media_room_eq_preset",
    ):
        assert dsp_eid in media["dsp_entities"]
        assert dsp_eid in media["dsp_by_player"]["media_player.matrix_amp_1_media_room"]
        assert dsp_eid not in card["room_data"]["controls"]["switches"]
        assert dsp_eid not in card["room_data"]["controls"]["extra"]
    assert card["room_data"]["controls"]["switches"] == ["switch.media_popcorn_maker"]


def test_user_theme_self_service_endpoint_and_bidirectional_sync():
    import asyncio
    from unittest.mock import AsyncMock

    from custom_components.otis_ai import OtisUserThemeView
    from custom_components.otis_ai.theme_manager import ThemeManager

    hass = MagicMock()
    hass.states.async_all.return_value = [
        SimpleNamespace(entity_id="person.kitchen", attributes={"user_id": "kitchen-uid-123"})
    ]
    tm = ThemeManager(hass)
    tm._user_themes_store.async_load = AsyncMock(return_value={"person.kitchen": "otis_generate_sunset_amber"})
    saved = {}

    async def _save(data):
        saved.clear()
        saved.update(data)

    tm._user_themes_store.async_save = AsyncMock(side_effect=_save)
    view = OtisUserThemeView(hass, theme_manager=tm)

    req = MagicMock()
    req.get.side_effect = lambda k, d=None: SimpleNamespace(id="kitchen-uid-123", is_admin=False) if k == "hass_user" else d
    req.json = AsyncMock(return_value={"theme": "otis_modern_frosted_glass"})

    with patch("custom_components.otis_ai.web.json_response", side_effect=lambda payload, status=200: (status, payload)):
        status, payload = asyncio.run(view.post(req))

    assert status == 200
    assert payload["success"] is True
    assert saved["kitchen-uid-123"] == "otis_modern_frosted_glass"
    assert saved["person.kitchen"] == "otis_modern_frosted_glass"

    # Unauthenticated request rejected with 401
    unauth_req = MagicMock()
    unauth_req.get.return_value = None
    with patch("custom_components.otis_ai.web.json_response", side_effect=lambda payload, status=200: (status, payload)):
        status401, _ = asyncio.run(view.post(unauth_req))
    assert status401 == 401


def test_xsense_smoke_co_card_demotes_led_config_switches_and_preserves_title():
    from custom_components.otis_ai.appliance_cards import build_composite_appliance_cards

    dev_id = "xsense-1"
    entities = [
        _ent("binary_sensor.amys_office_smoke", "Smoke", "off", device_class="smoke", device_id=dev_id, platform="xsense"),
        _ent("binary_sensor.amys_office_co", "Carbon Monoxide", "off", device_class="carbon_monoxide", device_id=dev_id, platform="xsense"),
        _ent("sensor.amys_office_battery", "Battery", "100", device_class="battery", category="diagnostic", device_id=dev_id, platform="xsense"),
        _ent("switch.amys_office_led", "LED", "on", device_id=dev_id, platform="xsense"),
        _ent("switch.amys_office_indicator", "Status Indicator", "on", device_id=dev_id, platform="xsense"),
        _ent("switch.amys_office_backlight", "Backlight", "off", device_id=dev_id, platform="xsense"),
        _ent("switch.amys_office_night_mode", "Night Mode", "off", category="config", device_id=dev_id, platform="xsense"),
        _ent("switch.amys_office_diag_mode", "Diag Mode", "off", category="diagnostic", device_id=dev_id, platform="xsense"),
        _ent("button.amys_office_mute", "Mute", "unknown", device_id=dev_id, platform="xsense"),
    ]
    area_words = {"amy", "s", "office", "amys"}

    # Device named identically to area ("Amy's Office") must never truncate to "Amy's"
    meta_room_only = {dev_id: {"name": "Amy's Office", "manufacturer": "X-Sense", "model": "SC07-WX"}}
    cards, claimed = build_composite_appliance_cards(
        entities, meta_room_only, is_sections=True, area_words=area_words, use_custom_card=True
    )
    assert len(cards) == 1
    card = cards[0]
    assert claimed == {e["entity_id"] for e in entities}
    assert card["title"] == "🚨 Smoke & CO"
    assert "Amy's" not in card["title"]
    assert card["appliance_kind"] == "smoke_co"
    assert card["device_category"] == "safety"
    emap = card["entities"]
    assert emap["status"] == "binary_sensor.amys_office_smoke"
    assert emap["extra_status"] == ["binary_sensor.amys_office_co"]
    assert emap["controls"] == ["button.amys_office_mute"]
    assert emap["settings"] == []
    assert emap["telemetry"] == ["sensor.amys_office_battery"]
    assert set(emap["details"]) == {
        "switch.amys_office_led",
        "switch.amys_office_indicator",
        "switch.amys_office_backlight",
        "switch.amys_office_night_mode",
        "switch.amys_office_diag_mode",
    }

    # Device named "Amy's Office - X-Sense SC07" strips the possessive area prefix + separator cleanly
    meta_prefixed = {dev_id: {"name": "Amy's Office - X-Sense SC07", "manufacturer": "X-Sense", "model": "SC07-WX"}}
    cards2, _ = build_composite_appliance_cards(
        entities, meta_prefixed, is_sections=True, area_words=area_words, use_custom_card=True
    )
    assert cards2[0]["title"] == "🚨 X-Sense SC07"


def test_expanded_device_archetypes_cover_all_categories():
    from custom_components.otis_ai.appliance_cards import resolve_profile

    cases = [
        # Safety
        ({"name": "Hallway Detector", "manufacturer": "X-Sense"}, [_ent("binary_sensor.h_smoke", "Smoke", device_class="smoke")], set(), "smoke_co", "safety"),
        ({"name": "Under Sink"}, [_ent("binary_sensor.sink_leak", "Leak", device_class="moisture")], {"kitchen"}, "leak_sensor", "safety"),
        ({"name": "Basement Methane"}, [_ent("binary_sensor.b_gas", "Gas", device_class="gas")], {"basement"}, "gas_detector", "safety"),
        # Climate / Air
        ({"name": "Main Floor"}, [_ent("climate.main", "Thermostat")], {"main", "floor"}, "thermostat", "climate"),
        ({"name": "Bedroom Purifier", "manufacturer": "Levoit"}, [_ent("sensor.pm25", "PM2.5", device_class="pm25")], {"bedroom"}, "air_purifier", "climate"),
        ({"name": "Master"}, [_ent("humidifier.master", "Humidifier")], {"master"}, "humidifier", "climate"),
        ({"name": "Patio"}, [_ent("fan.patio", "Fan")], {"patio"}, "fan", "climate"),
        # Security / Access
        ({"name": "Front Door", "manufacturer": "Schlage"}, [_ent("lock.front", "Front Lock")], {"entry"}, "lock", "security"),
        ({"name": "Garage Door"}, [_ent("cover.garage", "Garage", device_class="garage")], {"garage"}, "garage", "security"),
        ({"name": "Living Room Blinds"}, [_ent("cover.living_blinds", "Blinds")], {"living", "room"}, "cover", "security"),
        # Power / Energy
        ({"name": "Wallbox Charger"}, [_ent("sensor.ev_power", "Power", device_class="power")], {"garage"}, "ev_charger", "power"),
        ({"name": "Desk Outlet"}, [_ent("switch.desk", "Desk"), _ent("sensor.desk_power", "Power", device_class="power"), _ent("sensor.desk_energy", "Energy", device_class="energy")], {"office"}, "smart_plug", "power"),
        ({"name": "Rack CyberPower UPS"}, [_ent("sensor.ups_load", "Load")], {"closet"}, "ups", "power"),
        # Network / Infra
        ({"name": "Office Access Point", "model": "U6 Pro"}, [_ent("sensor.ap_clients", "Clients")], {"office"}, "access_point", "network"),
        ({"name": "Core Network Switch", "model": "USW Pro Max"}, [_ent("sensor.sw_poe", "PoE")], {"rack"}, "network_switch", "network"),
        ({"name": "Synology DiskStation"}, [_ent("sensor.nas_temp", "Temp", device_class="temperature")], {"office"}, "nas", "network"),
        ({"name": "Brother LaserJet"}, [_ent("sensor.printer_status", "Status")], {"office"}, "printer", "network"),
        # Area-word isolation: "Garage Freezer" in area "Garage" must resolve to refrigerator, not garage
        ({"name": "Garage Freezer"}, [_ent("sensor.freezer_temp", "Temp", device_class="temperature")], {"garage"}, "refrigerator", "appliance"),
    ]

    for meta, ents, area_words, expected_kind, expected_cat in cases:
        profile = resolve_profile(meta, ents, area_words)
        assert profile.kind == expected_kind, f"Expected {expected_kind} for {meta}, got {profile.kind}"
        assert profile.category == expected_cat, f"Expected {expected_cat} for {meta}, got {profile.category}"


def test_room_view_frontend_renders_responsive_svg_cards_and_dsp_drawer_in_quickjs():
    """Execute _renderRoomView in QuickJS to verify JS syntax, SVG cards, DSP drawer, and XSS escaping."""
    from pathlib import Path
    import quickjs

    frontend_dir = Path("custom_components/otis_ai/frontend")
    tabs_src = (frontend_dir / "card-tabs.js").read_text(encoding="utf-8")
    styles_src = (frontend_dir / "card-styles.js").read_text(encoding="utf-8")
    main_src = (frontend_dir / "otis-companion-card.js").read_text(encoding="utf-8")

    # Ensure responsive CSS Grid breakpoints and mode-room-view wiring exist
    assert ".otis-room-grid" in styles_src
    assert "@container otis-canvas (min-width: 600px)" in styles_src
    assert "@container otis-canvas (min-width: 960px)" in styles_src
    assert "@container otis-canvas (min-width: 1360px)" in styles_src
    assert "this._renderRoomView()" in main_src
    assert "_hasRelevantRoomStateChange" in main_src

    # Strip ES module export/import syntax so QuickJS can evaluate card-tabs.js directly
    eval_tabs = tabs_src.replace("export const tabsMixin =", "const tabsMixin =", 1)
    ctx = quickjs.Context()
    ctx.eval(eval_tabs)

    harness = """
    const host = Object.assign({
      _escapeHtml(str) {
        return String(str ?? "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;")
          .replace(/'/g, "&#39;");
      },
      _roomDspOpen: {},
      _applianceDetailsOpenMap: {},
      _config: {
        mode: "room_view",
        title: "📍 Media Room",
        dashboard_url_path: "command-center",
        show_studio_nav: true,
        badges: [{ type: "entity", entity: "sensor.media_temp" }],
        room_data: {
          lights: ["light.media_sconces"],
          media: {
            primary: "media_player.media_room_tv",
            players: ["media_player.media_room_tv", "media_player.matrix_amp_1_media_room"],
            secondary: ["media_player.matrix_amp_1_media_room"],
            remotes: [],
            dsp_entities: ["number.matrix_amp_1_media_room_treble"],
            dsp_by_player: {
              "media_player.matrix_amp_1_media_room": ["number.matrix_amp_1_media_room_treble"]
            }
          },
          climate: { thermostats: ["climate.media_ac"], fans: ["fan.media_ceiling"], sensors: ["sensor.media_temp"] },
          security: { locks: ["lock.media_door"], covers: ["cover.media_shades"], alarms: [], valves: [], sensors: [] },
          cameras: ["camera.media_cam"],
          appliances: [{
            type: "custom:otis-companion-card",
            mode: "appliance",
            title: "🚨 Smoke & CO",
            appliance_kind: "smoke_co",
            device_category: "safety",
            entities: { status: "binary_sensor.media_smoke" }
          }],
          controls: { switches: [], pool_spa: [], appliances_misc: [], presets: [], extra: [] },
          sensors: { telemetry: [], status: [] }
        }
      },
      _hass: {
        config: { unit_system: { temperature: "°F" } },
        states: {
          "light.media_sconces": {
            state: "on",
            attributes: {
              friendly_name: "Media <script>alert(1)</script> Sconces",
              brightness: 180,
              color_temp_kelvin: 3200,
              min_color_temp_kelvin: 2200,
              max_color_temp_kelvin: 6500,
              supported_color_modes: ["color_temp"]
            }
          },
          "media_player.media_room_tv": {
            state: "playing",
            attributes: { friendly_name: "Media TV", media_title: "Dune", volume_level: 0.45, source: "Apple TV", source_list: ["Apple TV", "PS5"] }
          },
          "media_player.matrix_amp_1_media_room": {
            state: "on",
            attributes: { friendly_name: "Matrix Amp", volume_level: 0.6 }
          },
          "number.matrix_amp_1_media_room_treble": {
            state: "3",
            attributes: { friendly_name: "Treble", min: -10, max: 10, step: 1, unit_of_measurement: "dB" }
          },
          "climate.media_ac": {
            state: "cool",
            attributes: { friendly_name: "Media AC", current_temperature: 71, temperature: 70, hvac_modes: ["off", "cool", "heat"] }
          },
          "fan.media_ceiling": {
            state: "on",
            attributes: { friendly_name: "Ceiling Fan", percentage: 60 }
          },
          "lock.media_door": { state: "locked", attributes: { friendly_name: "Media Door" } },
          "cover.media_shades": { state: "closed", attributes: { friendly_name: "Shades", current_position: 0 } },
          "camera.media_cam": { state: "idle", attributes: { friendly_name: "Media Cam" } },
          "binary_sensor.media_smoke": { state: "off", attributes: { friendly_name: "Smoke", device_class: "smoke" } },
          "sensor.media_temp": { state: "71", attributes: { friendly_name: "Temp", device_class: "temperature", unit_of_measurement: "°F" } }
        }
      }
    }, tabsMixin);

    const collapsedHtml = host._renderRoomView();
    host._roomDspOpen["media_player.matrix_amp_1_media_room"] = true;
    const expandedHtml = host._renderRoomView();
    JSON.stringify({ collapsedHtml, expandedHtml });
    """
    out = json.loads(ctx.eval(harness))
    collapsed = out["collapsedHtml"]
    expanded = out["expandedHtml"]

    assert "otis-room-header" in collapsed
    assert "otis-room-grid" in collapsed
    assert "room-light-brightness" in collapsed
    assert "room-light-kelvin" in collapsed
    assert "Pro Audio DSP (1)" in collapsed
    assert "room-dsp-drawer" not in collapsed
    assert "room-dsp-drawer" in expanded
    assert "number.matrix_amp_1_media_room_treble" in expanded
    assert "otis-appliance-card" in collapsed
    assert "room-climate-step" in collapsed
    assert "room-lock-toggle" in collapsed
    assert "room-cover-cmd" in collapsed
    assert "room-camera-card" in collapsed
    # XSS must be escaped
    assert "<script>alert(1)</script>" not in collapsed
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in collapsed

    # Null current_temperature on thermostat must never render "null°F"
    null_temp_html = ctx.eval("""
      host._hass.states["climate.media_ac"].attributes.current_temperature = null;
      host._renderRoomView();
    """)
    assert "null°F" not in null_temp_html
    assert "null°" not in null_temp_html


def test_home_overview_frontend_renders_unified_canvas_in_quickjs():
    """Execute _renderHomeOverview in QuickJS to verify Studios, Glance, People, and Rooms."""
    from pathlib import Path
    import quickjs

    tabs_src = (Path("custom_components/otis_ai/frontend") / "card-tabs.js").read_text(encoding="utf-8")
    eval_tabs = tabs_src.replace("export const tabsMixin =", "const tabsMixin =", 1)
    ctx = quickjs.Context()
    ctx.eval(eval_tabs)

    html = ctx.eval("""
    const host = Object.assign({
      _escapeHtml(str) {
        return String(str ?? "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;")
          .replace(/'/g, "&#39;");
      },
      _config: {
        mode: "home_overview",
        title: "🏠 Command Center",
        dashboard_url_path: "command-center",
        content_focus: "balanced",
        home_data: {
          studios: [{ key: "energy", name: "Energy Studio", path: "energy", icon: "mdi:flash" }],
          weather_entity: "weather.home",
          calendar_entities: ["calendar.family"],
          people: ["person.jamie"],
          house_mode_entity: "input_select.house_mode",
          presence_enabled: true,
          rooms: [
            {
              id: "great_room",
              name: "Great Room",
              slug: "great_room",
              path: "/command-center/area_great_room",
              presence_entity: "binary_sensor.otis_presence_great_room",
              temp_entity: "sensor.great_room_temp",
              lights: ["light.island"],
              media_players: ["media_player.great_room_tv"],
              climates: [],
              locks: []
            }
          ]
        }
      },
      _hass: {
        config: { unit_system: { temperature: "°F" } },
        states: {
          "weather.home": { state: "rainy", attributes: { temperature: 61, temperature_unit: "°F", humidity: 82 } },
          "calendar.family": { state: "on", attributes: { message: "Dinner", start_time: "2026-12-15T19:00:00" } },
          "person.jamie": { state: "home", attributes: { friendly_name: "Jamie" } },
          "input_select.house_mode": { state: "Home", attributes: { options: ["Home", "Away", "Night", "Guest"] } },
          "binary_sensor.otis_presence_great_room": { state: "on", attributes: {} },
          "sensor.great_room_temp": { state: "72", attributes: { unit_of_measurement: "°F" } },
          "light.island": { state: "on", attributes: { friendly_name: "Island" } },
          "media_player.great_room_tv": { state: "playing", attributes: { friendly_name: "Great Room TV" } }
        }
      }
    }, tabsMixin);
    host._renderHomeOverview();
    """)

    assert "otis-home-canvas" in html
    assert "home-studios-grid" in html
    assert "Energy Studio" in html
    assert "61°F" in html
    assert "Dinner" in html
    assert "home-person-pill" in html
    assert "Active Rooms (1)" in html
    assert "Great Room" in html
    assert "home-room-lights-toggle" in html
    assert "home-house-mode-select" in html


def test_energy_studio_ups_token_boundary_and_quickjs_studio_canvas():
    """Verify 'ups' does not false-match 'upstairs_*' and _renderStudioCanvas runs cleanly in QuickJS."""
    from pathlib import Path
    import quickjs
    from custom_components.otis_ai.dashboard_manager import DashboardManager

    hass = MagicMock()
    hass.states.async_all = MagicMock(return_value=[])
    dm = DashboardManager(hass)
    cap_map = {
        "energy_topology": {"total_power_w": 1220, "tariff": {"period": "peak"}, "solar": {"production_w": 0}},
        "entities": [
            {"entity_id": "sensor.upstairs_temperature", "domain": "sensor", "state": "73"},
            {"entity_id": "binary_sensor.upstairs_occupancy", "domain": "binary_sensor", "state": "off"},
            {"entity_id": "sensor.rack_ups_battery", "domain": "sensor", "state": "100", "device_class": "battery"},
            {"entity_id": "sensor.fridge_power", "domain": "sensor", "state": "142", "attributes": {"unit_of_measurement": "W"}},
        ],
    }
    energy_card = dm._build_energy_view_cards(cap_map)[0]
    batteries = energy_card["studio_data"]["batteries_ups"]
    assert "sensor.rack_ups_battery" in batteries
    assert "sensor.upstairs_temperature" not in batteries
    assert "binary_sensor.upstairs_occupancy" not in batteries

    tabs_src = (Path("custom_components/otis_ai/frontend") / "card-tabs.js").read_text(encoding="utf-8")
    eval_tabs = tabs_src.replace("export const tabsMixin =", "const tabsMixin =", 1)
    ctx = quickjs.Context()
    ctx.eval(eval_tabs)
    energy_html = ctx.eval(f"""
    const host = Object.assign({{
      _escapeHtml(str) {{ return String(str ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }},
      _config: {json.dumps(energy_card)},
      _hass: {{
        config: {{ unit_system: {{ temperature: "°F" }} }},
        states: {{
          "sensor.rack_ups_battery": {{ state: "100", attributes: {{ friendly_name: "Rack UPS Battery", unit_of_measurement: "%" }} }},
          "sensor.fridge_power": {{ state: "142", attributes: {{ friendly_name: "Fridge Power", unit_of_measurement: "W" }} }}
        }}
      }}
    }}, tabsMixin);
    host._renderStudioCanvas("energy");
    """)
    assert "otis-studio-canvas" in energy_html
    assert "Shed Non-Essential Loads" in energy_html
    assert "Rack UPS Battery" in energy_html
    assert "Upstairs" not in energy_html


def test_command_center_home_merge_never_duplicates_cards_or_strips_panel_type():
    """Verify repeated merges on Command Center Home keep type: panel, 1 card, and People & Pets."""
    from custom_components.otis_ai.const import COMMAND_CENTER_DASHBOARD_ID
    from custom_components.otis_ai.dashboard_manager import DashboardManager

    hass = MagicMock()
    hass.states.async_all = MagicMock(return_value=[])
    hass.states.get = MagicMock(return_value=None)
    dm = DashboardManager(hass)

    cap_map = {
        "areas": {"great_room": {"name": "Great Room", "entities": ["light.island"]}},
        "entities": [
            {"entity_id": "light.island", "domain": "light", "name": "Island", "area_id": "great_room", "state": "on"},
            {
                "entity_id": "person.jamie",
                "domain": "person",
                "name": "Jamie",
                "state": "home",
                "attributes": {"entity_picture": "/local/jamie.jpg"},
            },
        ],
    }

    fresh = dm._build_user_command_center_dashboard_config(cap_map)
    assert fresh["views"][0]["type"] == "panel"
    assert fresh["views"][0]["cards"][0]["home_data"]["people"] == ["person.jamie"]

    # Simulate legacy saved Home view with sections + People & Pets + stale home_overview copies
    existing_views = [
        {
            "title": "Home",
            "path": "home",
            "type": "sections",
            "sections": [{"type": "grid", "cards": []}],
            "cards": [
                {"type": "custom:otis-companion-card", "mode": "home_overview", "title": "🏠 Command Center"},
                {"type": "grid", "title": "People & Pets", "cards": [{"type": "tile", "entity": "person.jamie"}]},
                {"type": "grid", "title": "People & Pets", "cards": [{"type": "tile", "entity": "person.jamie"}]},
            ],
        }
    ]

    merged = fresh
    for _ in range(3):
        merged = dm._merge_dashboard_config_preserving_user_views(
            existing_views, COMMAND_CENTER_DASHBOARD_ID, fresh, force_regenerate=False
        )
        existing_views = merged["views"]

    home_v = merged["views"][0]
    assert home_v["type"] == "panel"
    assert home_v.get("panel") is True
    assert "sections" not in home_v
    assert len(home_v["cards"]) == 1
    assert home_v["cards"][0]["mode"] == "home_overview"
    assert home_v["cards"][0]["home_data"]["people"] == ["person.jamie"]


def test_sleep_number_bed_with_underbed_light_builds_complete_composite_card():
    """Verify SleepIQ Smart Bed with an underbed light entity is NOT disqualified from composite appliance cards."""
    from custom_components.otis_ai.appliance_cards import build_composite_appliance_cards

    bed_entities = [
        {"entity_id": "light.sleepnumber_super_sleep_light_1", "domain": "light", "platform": "sleepiq", "device_id": "bed_dev", "name": "Underbed Light"},
        {"entity_id": "select.sleepnumber_super_sleep_foundation_preset_left", "domain": "select", "platform": "sleepiq", "device_id": "bed_dev", "name": "Foundation Preset Left"},
        {"entity_id": "select.sleepnumber_super_sleep_foundation_preset_right", "domain": "select", "platform": "sleepiq", "device_id": "bed_dev", "name": "Foundation Preset Right"},
        {"entity_id": "select.sleepnumber_super_sleep_amy_foot_warmer", "domain": "select", "platform": "sleepiq", "device_id": "bed_dev", "name": "Amy Foot Warmer"},
        {"entity_id": "select.sleepnumber_super_sleep_jamie_core_climate", "domain": "select", "platform": "sleepiq", "device_id": "bed_dev", "name": "Jamie Core Climate"},
        {"entity_id": "number.sleepnumber_super_sleep_amy_firmness", "domain": "number", "platform": "sleepiq", "device_id": "bed_dev", "name": "Amy Firmness"},
        {"entity_id": "number.sleepnumber_super_sleep_jamie_firmness", "domain": "number", "platform": "sleepiq", "device_id": "bed_dev", "name": "Jamie Firmness"},
        {"entity_id": "switch.sleepnumber_super_sleep_pause_mode", "domain": "switch", "platform": "sleepiq", "device_id": "bed_dev", "name": "Pause Mode"},
        {"entity_id": "switch.master_super_sleep_sleepnumber_super_sleep_jamie_responsive_air", "domain": "switch", "platform": "sleepiq", "device_id": "bed_dev", "name": "Jamie Responsive Air"},
        {"entity_id": "binary_sensor.sleepnumber_super_sleep_jamie_is_in_bed", "domain": "binary_sensor", "platform": "sleepiq", "device_id": "bed_dev", "name": "Jamie Is In Bed"},
    ]
    device_meta = {
        "bed_dev": {"name": "SleepNumber Super Sleep", "model": "i8", "manufacturer": "Sleep Number"}
    }
    cards, claimed = build_composite_appliance_cards(
        bed_entities,
        device_meta,
        is_sections=False,
        area_words={"master", "bedroom"},
        use_custom_card=True,
    )
    assert len(cards) == 1
    card = cards[0]
    assert card["appliance_kind"] == "bed"
    controls = card["entities"]["controls"]
    assert "light.sleepnumber_super_sleep_light_1" in controls
    assert "select.sleepnumber_super_sleep_foundation_preset_left" in controls
    assert "select.sleepnumber_super_sleep_foundation_preset_right" in controls
    assert "select.sleepnumber_super_sleep_jamie_core_climate" in controls
    assert "number.sleepnumber_super_sleep_jamie_firmness" in controls
    assert "switch.sleepnumber_super_sleep_pause_mode" in controls
    assert len(claimed) == len(bed_entities)


def test_pool_controller_and_monitor_consolidate_in_climate_studio():
    """WaterGuru Pool and Pentair Pool Controller consolidate into composite cards in Climate & Pool Studio."""
    from unittest.mock import MagicMock

    from custom_components.otis_ai.dashboard_manager import DashboardManager

    hass = MagicMock()
    hass.states.get = MagicMock(return_value=None)
    dm = DashboardManager(hass, MagicMock())
    dm._resolve_device_meta = MagicMock(return_value={
        "dev_wg": {"name": "WaterGuru Pool", "model": "SENSE", "manufacturer": "WaterGuru"},
        "dev_pentair": {"name": "Pentair: 13-D9-20", "model": "ScreenLogic", "manufacturer": "Pentair"},
    })

    entities = [
        {"entity_id": "sensor.waterguru_pool_ph", "domain": "sensor", "platform": "waterguru", "device_id": "dev_wg", "name": "WaterGuru Pool pH", "state": "7.4"},
        {"entity_id": "sensor.waterguru_pool_free_chlorine", "domain": "sensor", "platform": "waterguru", "device_id": "dev_wg", "name": "WaterGuru Pool Free Chlorine", "state": "4.2"},
        {"entity_id": "sensor.waterguru_pool_skimmer_flow", "domain": "sensor", "platform": "waterguru", "device_id": "dev_wg", "name": "WaterGuru Pool Skimmer Flow", "state": "13"},
        {"entity_id": "sensor.waterguru_pool_ph_alert", "domain": "sensor", "platform": "waterguru", "device_id": "dev_wg", "name": "WaterGuru Pool pH Alert", "state": "Ok"},
        {"entity_id": "switch.pentair_pool_pump", "domain": "switch", "platform": "screenlogic", "device_id": "dev_pentair", "name": "Pentair Pool Pump", "state": "on"},
        {"entity_id": "sensor.pentair_pool_salt_level", "domain": "sensor", "platform": "screenlogic", "device_id": "dev_pentair", "name": "Pool Salt Level", "state": "2800"},
        {"entity_id": "sensor.pentair_pool_current_gpm", "domain": "sensor", "platform": "screenlogic", "device_id": "dev_pentair", "name": "Pool Current GPM", "state": "39"},
        {"entity_id": "sensor.pentair_controller_state", "domain": "sensor", "platform": "screenlogic", "device_id": "dev_pentair", "name": "Pentair Controller state", "state": "ready"},
        {"entity_id": "climate.pentair_pool_heater", "domain": "climate", "platform": "screenlogic", "device_id": "dev_pentair", "name": "Pool Heater", "state": "off"},
    ]
    cards = dm._build_climate_view_cards({"entities": entities})
    sd = cards[0]["studio_data"]
    pool_apps = sd["pool_appliances"]
    kinds = {c["appliance_kind"] for c in pool_apps}
    assert "pool_monitor" in kinds
    assert "pool_controller" in kinds
    # Claimed pool entities should not also be duplicated in flat fallback lists
    assert sd["pool_controls"] == []
    assert sd["pool_chemistry"] == []
    assert sd["pool_telemetry"] == []
    # Pool climate heater stays in dedicated Pool & Spa Heaters section
    assert "climate.pentair_pool_heater" in sd["pool_climates"]


def test_energy_and_security_studios_consolidate_multi_entity_devices():
    """Energy Studio (UPS/Solar) and Security Studio (Smoke & CO) consolidate multi-entity devices."""
    from unittest.mock import MagicMock

    from custom_components.otis_ai.dashboard_manager import DashboardManager

    hass = MagicMock()
    hass.states.get = MagicMock(return_value=None)
    dm = DashboardManager(hass, MagicMock())
    dm._resolve_device_meta = MagicMock(return_value={
        "dev_ups": {"name": "Rack CyberPower UPS", "model": "CP1500", "manufacturer": "CyberPower"},
        "dev_smoke": {"name": "Hallway X-Sense Smoke", "model": "SC07", "manufacturer": "X-Sense"},
    })

    entities = [
        {"entity_id": "sensor.rack_ups_power", "domain": "sensor", "platform": "nut", "device_id": "dev_ups", "name": "Rack UPS Power", "state": "140", "device_class": "power", "attributes": {"unit_of_measurement": "W"}},
        {"entity_id": "sensor.rack_ups_battery", "domain": "sensor", "platform": "nut", "device_id": "dev_ups", "name": "Rack UPS Battery", "state": "100", "device_class": "battery"},
        {"entity_id": "sensor.rack_ups_energy", "domain": "sensor", "platform": "nut", "device_id": "dev_ups", "name": "Rack UPS Energy", "state": "12.4", "device_class": "energy", "attributes": {"unit_of_measurement": "kWh"}},
        {"entity_id": "binary_sensor.hallway_smoke", "domain": "binary_sensor", "platform": "xsense", "device_id": "dev_smoke", "name": "Hallway Smoke", "state": "off", "device_class": "smoke"},
        {"entity_id": "binary_sensor.hallway_co", "domain": "binary_sensor", "platform": "xsense", "device_id": "dev_smoke", "name": "Hallway CO", "state": "off", "device_class": "carbon_monoxide"},
        {"entity_id": "sensor.hallway_smoke_battery", "domain": "sensor", "platform": "xsense", "device_id": "dev_smoke", "name": "Hallway Smoke Battery", "state": "95", "device_class": "battery"},
    ]

    e_cards = dm._build_energy_view_cards({"entities": entities, "energy_topology": {}})
    esd = e_cards[0]["studio_data"]
    assert len(esd["energy_appliances"]) == 1
    assert esd["energy_appliances"][0]["appliance_kind"] == "ups"
    assert "sensor.rack_ups_power" not in esd["power_sensors"]
    assert "sensor.rack_ups_battery" not in esd["batteries_ups"]

    s_cards = dm._build_security_view_cards({"entities": entities, "security_topology": {}, "vision_topology": {}})
    ssd = s_cards[0]["studio_data"]
    assert len(ssd["security_appliances"]) == 1
    assert ssd["security_appliances"][0]["appliance_kind"] == "smoke_co"


def test_live_dashboard_style_rules_wired_across_frontend():
    """Verify all Dashboard & Layout rules (layout, nav, calendar, focus, presence) are wired live across views."""
    from pathlib import Path

    fe = Path("custom_components/otis_ai/frontend")
    card_js = (fe / "otis-companion-card.js").read_text(encoding="utf-8")
    tabs_js = (fe / "card-tabs.js").read_text(encoding="utf-8")
    styles_js = (fe / "card-styles.js").read_text(encoding="utf-8")

    # Shared live rules loader & broadcaster invoked for unified room/studio/home modes
    assert "_loadDisplayRules()" in card_js
    assert "_broadcastDisplayRules(" in card_js
    assert "otis-ai-rules-updated" in card_js

    # Home overview reads live _userRules for focus, presence_room_cards, and calendar_view
    assert "this._userRules?.primary_content_focus" in tabs_js
    assert "this._userRules?.presence_room_cards" in tabs_js
    assert "this._userRules?.calendar_view" in tabs_js
    assert "home-cal-month-grid" in tabs_js

    # CSS covers all dashboard_layout & navigation_style presets across unified views
    for selector in (
        "layout-compact .otis-room-grid",
        "layout-classic .otis-room-grid",
        "nav-sleek_buttons .home-studios-grid",
        "nav-standard_grid .home-studios-grid",
        "nav-compact_pills .home-studios-grid",
        ".home-cal-month-grid",
    ):
        assert selector in styles_js, f"Missing CSS rule for {selector}"


def test_discovery_driven_consolidation_and_assist_status_for_unknown_brands(monkeypatch):
    """Unknown brands consolidate automatically by capability and answer Assist queries from device_registry."""
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from custom_components.otis_ai import local_system_broker as lsb
    from custom_components.otis_ai.appliance_cards import build_composite_appliance_cards

    # 1. Unknown-brand robot cleaner (vacuum + aux light + controls + sensors)
    robot_entities = [
        {"entity_id": "vacuum.acme_aquabot", "domain": "vacuum", "device_id": "dev_bot", "name": "Acme AquaBot"},
        {"entity_id": "light.acme_aquabot_led", "domain": "light", "device_id": "dev_bot", "name": "Acme AquaBot LED"},
        {"entity_id": "select.acme_aquabot_mode", "domain": "select", "device_id": "dev_bot", "name": "Acme AquaBot Mode"},
        {"entity_id": "button.acme_aquabot_reset", "domain": "button", "device_id": "dev_bot", "name": "Acme AquaBot Reset"},
        {"entity_id": "sensor.acme_aquabot_cycle_time", "domain": "sensor", "device_id": "dev_bot", "name": "Cycle Time"},
    ]
    # 2. Unknown-brand hydro controller (climate + pumps + aux light) -> climate splits out, rest consolidates
    hydro_entities = [
        {"entity_id": "climate.zeta_hydro_heater", "domain": "climate", "device_id": "dev_hydro", "name": "Zeta Heater"},
        {"entity_id": "switch.zeta_hydro_pump_1", "domain": "switch", "device_id": "dev_hydro", "name": "Pump 1"},
        {"entity_id": "switch.zeta_hydro_pump_2", "domain": "switch", "device_id": "dev_hydro", "name": "Pump 2"},
        {"entity_id": "light.zeta_hydro_light", "domain": "light", "device_id": "dev_hydro", "name": "Hydro Light"},
        {"entity_id": "sensor.zeta_hydro_fault", "domain": "sensor", "device_id": "dev_hydro", "name": "Last Fault"},
    ]
    meta = {
        "dev_bot": {"name": "Acme AquaBot 9000", "model": "AQ9", "manufacturer": "Acme"},
        "dev_hydro": {"name": "Zeta HydroController", "model": "ZH1", "manufacturer": "Zeta"},
    }

    cards, claimed = build_composite_appliance_cards(
        robot_entities + hydro_entities,
        meta,
        is_sections=False,
        use_custom_card=True,
    )
    titles = {c["title"] for c in cards}
    assert any("Acme AquaBot 9000" in t for t in titles)
    assert any("Zeta HydroController" in t for t in titles)
    assert "vacuum.acme_aquabot" in claimed
    assert "light.acme_aquabot_led" in claimed
    assert "climate.zeta_hydro_heater" not in claimed
    assert "switch.zeta_hydro_pump_1" in claimed
    assert "light.zeta_hydro_light" in claimed

    # 3. Dynamic Assist Co-Pilot device_registry lookup for "How is Acme AquaBot?"
    from unittest.mock import AsyncMock

    hass = MagicMock()
    hass.auth.async_get_user = AsyncMock(return_value=SimpleNamespace(id="admin_1", is_admin=True))
    hass.states.async_all = MagicMock(return_value=[
        SimpleNamespace(entity_id="vacuum.acme_aquabot", state="docked", attributes={"friendly_name": "Acme AquaBot"}),
        SimpleNamespace(entity_id="sensor.acme_aquabot_cycle_time", state="120", attributes={"friendly_name": "Cycle Time", "unit_of_measurement": "min"}),
    ])
    fake_dev_reg = SimpleNamespace(devices={"dev_bot": SimpleNamespace(id="dev_bot", name="Acme AquaBot 9000", name_by_user=None, model="AQ9", manufacturer="Acme")})
    fake_ent_reg = SimpleNamespace(entities={
        "vacuum.acme_aquabot": SimpleNamespace(entity_id="vacuum.acme_aquabot", device_id="dev_bot", disabled_by=None),
        "sensor.acme_aquabot_cycle_time": SimpleNamespace(entity_id="sensor.acme_aquabot_cycle_time", device_id="dev_bot", disabled_by=None),
    })
    monkeypatch.setattr(lsb.dr, "async_get", lambda _h: fake_dev_reg)
    monkeypatch.setattr(lsb.er, "async_get", lambda _h: fake_ent_reg)

    broker = lsb.LocalSystemBroker(hass)
    res = asyncio.run(
        lsb.async_query_composite_appliance_status(
            broker, "How is Acme AquaBot?", context=SimpleNamespace(user_id="admin_1")
        )
    )
    assert res is not None
    speech, _detail = res
    assert "Acme AquaBot 9000" in speech
    assert "docked" in speech










