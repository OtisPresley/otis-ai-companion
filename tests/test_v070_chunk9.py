"""Tests for v0.7.0 Chunk 9: AmbientBroker trigger flexibility & optional autonomous schedules."""
from __future__ import annotations

import asyncio
from datetime import datetime
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

COMPONENT_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "otis_ai"
FRONTEND_DIR = COMPONENT_DIR / "frontend"


def _make_hass(state_map: dict, *, bus=None, create_task=None):
    states = SimpleNamespace(
        get=lambda eid: state_map.get(eid),
        async_all=lambda dom=None: [
            v for k, v in state_map.items() if not dom or k.startswith(f"{dom}.")
        ],
    )
    services = SimpleNamespace(async_call=AsyncMock())
    return SimpleNamespace(
        states=states,
        services=services,
        bus=bus,
        async_create_task=create_task or (lambda coro: asyncio.create_task(coro)),
    )


def test_lighting_time_of_day_windows_and_guard():
    """time_of_day supports same-day windows, overnight wrap, single bounds, and missing-bounds guard."""
    from custom_components.otis_ai.ambient_broker import AmbientBroker

    state_map = {
        "sun.sun": SimpleNamespace(entity_id="sun.sun", state="above_horizon", attributes={"elevation": 25.0, "azimuth": 150.0}),
        "light.foyer": SimpleNamespace(entity_id="light.foyer", state="off", attributes={}),
    }
    hass = _make_hass(state_map)
    broker = AmbientBroker(hass, rules_manager=MagicMock(get_rules=lambda: {"quiet_hours_enabled": False}))

    # Missing bounds -> blocked
    res_missing = asyncio.run(
        broker.async_evaluate_and_control_lighting(
            trigger_mode="time_of_day", action="evaluate", now=datetime(2026, 6, 1, 18, 0)
        )
    )
    assert res_missing["allowed"] is False
    assert res_missing["blocked_by"] == "time_of_day"

    # Same-day window 17:00-22:00
    assert asyncio.run(
        broker.async_evaluate_and_control_lighting(
            trigger_mode="time_of_day",
            earliest_time="17:00",
            latest_time="22:00",
            action="turn_on",
            target_lights=["light.foyer"],
            now=datetime(2026, 6, 1, 16, 59),
        )
    )["allowed"] is False

    res_in = asyncio.run(
        broker.async_evaluate_and_control_lighting(
            trigger_mode="time_of_day",
            earliest_time="17:00",
            latest_time="22:00",
            action="turn_on",
            target_lights=["light.foyer"],
            now=datetime(2026, 6, 1, 18, 30),
        )
    )
    assert res_in["allowed"] is True
    assert res_in["executed_entities"] == ["light.foyer"]
    assert res_in["trigger_mode"] == "time_of_day"

    # Turn-off blocked inside window, allowed outside
    assert asyncio.run(
        broker.async_evaluate_and_control_lighting(
            trigger_mode="time_of_day",
            earliest_time="17:00",
            latest_time="22:00",
            action="turn_off",
            now=datetime(2026, 6, 1, 19, 0),
        )
    )["allowed"] is False
    assert asyncio.run(
        broker.async_evaluate_and_control_lighting(
            trigger_mode="time_of_day",
            earliest_time="17:00",
            latest_time="22:00",
            action="turn_off",
            now=datetime(2026, 6, 1, 22, 15),
        )
    )["allowed"] is True

    # Overnight wrap 18:00-06:00
    assert asyncio.run(
        broker.async_evaluate_and_control_lighting(
            trigger_mode="time_of_day",
            earliest_time="18:00",
            latest_time="06:00",
            action="evaluate",
            now=datetime(2026, 6, 1, 2, 0),
        )
    )["allowed"] is True
    assert asyncio.run(
        broker.async_evaluate_and_control_lighting(
            trigger_mode="time_of_day",
            earliest_time="18:00",
            latest_time="06:00",
            action="evaluate",
            now=datetime(2026, 6, 1, 12, 0),
        )
    )["allowed"] is False


def test_lighting_hybrid_clamps_and_guards():
    """hybrid enforces earliest_time clamp, sun/lux middle evaluation, latest_time force-allow, and safety guards."""
    from custom_components.otis_ai.ambient_broker import AmbientBroker

    state_map = {
        "sun.sun": SimpleNamespace(entity_id="sun.sun", state="above_horizon", attributes={"elevation": 10.0, "azimuth": 250.0}),
        "binary_sensor.master_in_bed": SimpleNamespace(entity_id="binary_sensor.master_in_bed", state="off", attributes={}),
    }
    rules = {"quiet_hours_enabled": True, "quiet_hours_start": "22:00", "quiet_hours_end": "07:00", "ambient_lighting_inside_on_below": 0.0}
    hass = _make_hass(state_map)
    broker = AmbientBroker(hass, rules_manager=MagicMock(get_rules=lambda: rules))

    # Before earliest_time -> blocked by time_clamp even when sun is low
    state_map["sun.sun"].attributes["elevation"] = -5.0
    r1 = asyncio.run(
        broker.async_evaluate_and_control_lighting(
            trigger_mode="hybrid",
            earliest_time="16:30",
            latest_time="20:30",
            action="turn_on",
            now=datetime(2026, 6, 1, 16, 0),
        )
    )
    assert r1["allowed"] is False
    assert r1["blocked_by"] == "time_clamp"

    # Between clamps, sun high -> blocked by sun_elevation
    state_map["sun.sun"].attributes["elevation"] = 10.0
    r2 = asyncio.run(
        broker.async_evaluate_and_control_lighting(
            trigger_mode="hybrid",
            earliest_time="16:30",
            latest_time="20:30",
            action="turn_on",
            now=datetime(2026, 6, 1, 18, 0),
        )
    )
    assert r2["allowed"] is False
    assert r2["blocked_by"] == "sun_elevation"

    # Between clamps, sun low -> allowed
    state_map["sun.sun"].attributes["elevation"] = -1.0
    r3 = asyncio.run(
        broker.async_evaluate_and_control_lighting(
            trigger_mode="hybrid",
            earliest_time="16:30",
            latest_time="20:30",
            action="turn_on",
            now=datetime(2026, 6, 1, 18, 0),
        )
    )
    assert r3["allowed"] is True

    # At/after latest_time clamp, sun high -> forced allowed
    state_map["sun.sun"].attributes["elevation"] = 15.0
    r4 = asyncio.run(
        broker.async_evaluate_and_control_lighting(
            trigger_mode="hybrid",
            earliest_time="16:30",
            latest_time="20:30",
            action="turn_on",
            now=datetime(2026, 6, 1, 20, 35),
        )
    )
    assert r4["allowed"] is True
    assert "latest_time" in r4["reason"]

    # Safety guards still win over latest_time clamp
    state_map["binary_sensor.master_in_bed"].state = "on"
    r5 = asyncio.run(
        broker.async_evaluate_and_control_lighting(
            trigger_mode="hybrid",
            earliest_time="16:30",
            latest_time="20:30",
            action="turn_on",
            now=datetime(2026, 6, 1, 20, 35),
        )
    )
    assert r5["allowed"] is False
    assert r5["blocked_by"] == "in_bed"

    state_map["binary_sensor.master_in_bed"].state = "off"
    r6 = asyncio.run(
        broker.async_evaluate_and_control_lighting(
            trigger_mode="hybrid",
            earliest_time="16:30",
            latest_time="22:30",
            action="turn_on",
            now=datetime(2026, 6, 1, 22, 40),
        )
    )
    assert r6["allowed"] is False
    assert r6["blocked_by"] == "quiet_hours"

    # Invalid trigger_mode
    r_bad = asyncio.run(
        broker.async_evaluate_and_control_lighting(trigger_mode="bogus_mode", action="evaluate")
    )
    assert r_bad["success"] is False
    assert r_bad["blocked_by"] == "invalid_trigger_mode"


def test_lighting_lux_hysteresis_autodiscovery_and_fallback():
    """lux mode auto-discovers illuminance sensors, enforces hysteresis, and falls back to sun_elevation."""
    from custom_components.otis_ai.ambient_broker import AmbientBroker

    state_map = {
        "sun.sun": SimpleNamespace(entity_id="sun.sun", state="above_horizon", attributes={"elevation": -3.0, "azimuth": 200.0}),
        "sensor.living_room_lux": SimpleNamespace(
            entity_id="sensor.living_room_lux",
            state="30",
            attributes={"device_class": "illuminance", "unit_of_measurement": "lx"},
        ),
        "sensor.porch_temp": SimpleNamespace(
            entity_id="sensor.porch_temp",
            state="70",
            attributes={"device_class": "temperature", "unit_of_measurement": "°F"},
        ),
    }
    hass = _make_hass(state_map)
    broker = AmbientBroker(hass, rules_manager=MagicMock(get_rules=lambda: {"quiet_hours_enabled": False}))

    # Auto-discovered lux <= 50 -> turn_on allowed
    r_on = asyncio.run(
        broker.async_evaluate_and_control_lighting(trigger_mode="lux", action="turn_on", lux_on_below=50.0, lux_off_above=150.0)
    )
    assert r_on["allowed"] is True
    assert r_on["lux_sensor"] == "sensor.living_room_lux"
    assert r_on["lux_value"] == 30.0

    # Hysteresis band (100 lx) blocks both turn_on (>50) and turn_off (<150)
    state_map["sensor.living_room_lux"].state = "100"
    assert asyncio.run(
        broker.async_evaluate_and_control_lighting(trigger_mode="lux", action="turn_on", lux_on_below=50.0, lux_off_above=150.0)
    )["blocked_by"] == "lux"
    assert asyncio.run(
        broker.async_evaluate_and_control_lighting(trigger_mode="lux", action="turn_off", lux_on_below=50.0, lux_off_above=150.0)
    )["blocked_by"] == "lux"

    # Bright (200 lx) -> turn_off allowed
    state_map["sensor.living_room_lux"].state = "200"
    assert asyncio.run(
        broker.async_evaluate_and_control_lighting(trigger_mode="lux", action="turn_off", lux_on_below=50.0, lux_off_above=150.0)
    )["allowed"] is True

    # Unavailable -> graceful fallback to sun_elevation (-3 <= 0 -> allowed)
    state_map["sensor.living_room_lux"].state = "unavailable"
    r_fb = asyncio.run(
        broker.async_evaluate_and_control_lighting(trigger_mode="lux", action="turn_on")
    )
    assert r_fb["allowed"] is True
    assert "fallback" in r_fb["reason"].lower()


def test_covers_trigger_modes_and_deadband():
    """Covers support time_of_day, lux, and hybrid modes alongside deadband suppression."""
    from custom_components.otis_ai.ambient_broker import AmbientBroker

    state_map = {
        "sun.sun": SimpleNamespace(entity_id="sun.sun", state="above_horizon", attributes={"elevation": 45.0, "azimuth": 150.0}),
        "weather.home": SimpleNamespace(entity_id="weather.home", state="sunny", attributes={}),
        "sensor.window_lux": SimpleNamespace(
            entity_id="sensor.window_lux",
            state="25000",
            attributes={"device_class": "illuminance", "unit_of_measurement": "lx"},
        ),
        "cover.study": SimpleNamespace(entity_id="cover.study", state="open", attributes={"current_tilt_position": 50}),
    }
    hass = _make_hass(state_map)
    broker = AmbientBroker(hass, rules_manager=MagicMock(get_rules=lambda: {}))

    # time_of_day inside open window -> target 50 matches current 50 -> skipped_deadband
    r_tod_in = asyncio.run(
        broker.async_control_covers(
            targets=["cover.study"],
            trigger_mode="time_of_day",
            earliest_time="07:00",
            latest_time="20:00",
            now=datetime(2026, 6, 1, 10, 0),
        )
    )
    assert r_tod_in["target_value"] == 50
    assert r_tod_in["skipped_deadband"] == ["cover.study"]

    # time_of_day outside open window -> closes to 0
    r_tod_out = asyncio.run(
        broker.async_control_covers(
            targets=["cover.study"],
            trigger_mode="time_of_day",
            earliest_time="07:00",
            latest_time="20:00",
            now=datetime(2026, 6, 1, 21, 0),
        )
    )
    assert r_tod_out["target_value"] == 0
    assert r_tod_out["moved_entities"] == ["cover.study"]

    # lux high glare -> tilt 75
    r_lux_glare = asyncio.run(
        broker.async_control_covers(
            targets=["cover.study"],
            trigger_mode="lux",
            lux_sensor="sensor.window_lux",
            lux_glare_above=15000.0,
        )
    )
    assert r_lux_glare["target_value"] == 75
    assert r_lux_glare["lux_value"] == 25000.0

    # hybrid before earliest_time -> closed even during sunny day
    r_hyb = asyncio.run(
        broker.async_control_covers(
            targets=["cover.study"],
            trigger_mode="hybrid",
            earliest_time="08:00",
            latest_time="20:00",
            now=datetime(2026, 6, 1, 6, 30),
        )
    )
    assert r_hyb["target_value"] == 0

    # hybrid inside window with high lux sensor -> glare tilt 75
    r_hyb_glare = asyncio.run(
        broker.async_control_covers(
            targets=["cover.study"],
            trigger_mode="hybrid",
            earliest_time="08:00",
            latest_time="20:00",
            lux_sensor="sensor.window_lux",
            lux_glare_above=15000.0,
            now=datetime(2026, 6, 1, 10, 0),
        )
    )
    assert r_hyb_glare["target_value"] == 75

    # invalid trigger mode
    r_bad = asyncio.run(broker.async_control_covers(targets=["cover.study"], trigger_mode="invalid"))
    assert r_bad["success"] is False


def test_autonomous_schedules_lifecycle_and_antifight():
    """Autonomous schedules stay off by default, react to rules updates, respect manual off, and clean up on stop()."""
    from unittest.mock import patch
    from custom_components.otis_ai.ambient_broker import AmbientBroker

    listeners: dict[str, list] = {}
    unsub_calls = []

    def fake_listen(event_name, cb):
        listeners.setdefault(event_name, []).append(cb)
        return lambda: unsub_calls.append(f"bus:{event_name}")

    state_map = {
        "sun.sun": SimpleNamespace(entity_id="sun.sun", state="below_horizon", attributes={"elevation": -5.0, "azimuth": 270.0}),
        "weather.home": SimpleNamespace(entity_id="weather.home", state="clear", attributes={}),
        "light.living": SimpleNamespace(entity_id="light.living", state="off", attributes={}),
        "cover.study": SimpleNamespace(entity_id="cover.study", state="open", attributes={"current_tilt_position": 50}),
    }
    rules = {
        "quiet_hours_enabled": False,
        "ambient_schedule_lighting_enabled": False,
        "ambient_schedule_lighting_profile": "inside_adaptive",
        "ambient_schedule_lighting_targets": ["light.living"],
        "ambient_schedule_lighting_interval_minutes": 5,
        "ambient_schedule_covers_enabled": False,
        "ambient_schedule_covers_type": "tilt",
        "ambient_schedule_covers_targets": ["cover.study"],
        "ambient_schedule_covers_interval_minutes": 10,
    }
    hass = _make_hass(state_map, bus=SimpleNamespace(async_listen=fake_listen))
    broker = AmbientBroker(hass, rules_manager=MagicMock(get_rules=lambda: rules))

    timer_unsubs = []
    with patch("custom_components.otis_ai.ambient_broker.async_track_time_interval", side_effect=lambda h, cb, td: (lambda: timer_unsubs.append(td))):
        broker.start()
        assert broker.get_summary()["schedule_lighting_active"] is False
        assert broker.get_summary()["schedule_covers_active"] is False

        # Enable schedules and fire otis_ai_rules_updated
        rules["ambient_schedule_lighting_enabled"] = True
        rules["ambient_schedule_covers_enabled"] = True
        for cb in listeners.get("otis_ai_rules_updated", []):
            cb(None)
        summary = broker.get_summary()
        assert summary["schedule_lighting_active"] is True
        assert summary["schedule_covers_active"] is True

        # Tick 1 (sun -5°): turns on light.living once
        r1 = asyncio.run(broker.async_run_scheduled_lighting_tick())
        assert r1 is not None and r1["executed_entities"] == ["light.living"]
        assert hass.services.async_call.call_count == 1

        # Simulate manual wall-switch off while still in "on" phase -> MUST NOT re-turn-on!
        state_map["light.living"].state = "off"
        r2 = asyncio.run(broker.async_run_scheduled_lighting_tick())
        assert r2 is not None
        assert hass.services.async_call.call_count == 1

        # Morning transition (sun +10°): turns off lights that are on
        state_map["sun.sun"].attributes["elevation"] = 10.0
        state_map["light.living"].state = "on"
        r3 = asyncio.run(broker.async_run_scheduled_lighting_tick())
        assert r3 is not None and r3["executed_entities"] == ["light.living"]
        assert hass.services.async_call.call_args.args[1] == "turn_off"

        # Covers tick moves cover.study to 50->50 (skipped) or night->0
        state_map["sun.sun"].attributes["elevation"] = -5.0
        rc = asyncio.run(broker.async_run_scheduled_covers_tick())
        assert rc is not None and rc["target_value"] == 0

        # stop() cleans up bus and both timers
        broker.stop()
        assert len(unsub_calls) == 1
        assert len(timer_unsubs) == 2


def test_rules_manager_sanitizes_chunk9_ambient_keys():
    """BehavioralRulesManager validates trigger modes, HH:MM clamps, sensor/target prefixes, intervals, and lux bounds."""
    from custom_components.otis_ai.rules_manager import BehavioralRulesManager

    hass = SimpleNamespace(config=SimpleNamespace(path=lambda *a: "/tmp/nonexistent"))
    rm = BehavioralRulesManager(hass)
    rm._store = SimpleNamespace(async_load=AsyncMock(return_value={}), async_save=AsyncMock())

    updated = asyncio.run(
        rm.async_save({
            "ambient_lighting_trigger_mode": "invalid",
            "ambient_lighting_earliest_time": "25:99",
            "ambient_lighting_latest_time": "20:30",
            "ambient_lighting_lux_sensor": "light.not_a_sensor",
            "ambient_lighting_lux_on_below": -10,
            "ambient_lighting_lux_off_above": 500000,
            "ambient_covers_trigger_mode": "HYBRID",
            "ambient_covers_lux_sensor": "sensor.window_lux",
            "ambient_covers_lux_glare_above": 10,
            "ambient_schedule_lighting_enabled": 1,
            "ambient_schedule_lighting_profile": "Cinema",
            "ambient_schedule_lighting_targets": "light.a, switch.nope, light.a, light.b",
            "ambient_schedule_lighting_interval_minutes": 999,
            "ambient_schedule_covers_type": "invalid",
            "ambient_schedule_covers_targets": ["cover.one", "light.wrong", "cover.one"],
            "ambient_schedule_covers_interval_minutes": 0,
        })
    )
    assert updated["ambient_lighting_trigger_mode"] == "sun_elevation"
    assert updated["ambient_lighting_earliest_time"] == ""
    assert updated["ambient_lighting_latest_time"] == "20:30"
    assert updated["ambient_lighting_lux_sensor"] == ""
    assert updated["ambient_lighting_lux_on_below"] == 0.0
    assert updated["ambient_lighting_lux_off_above"] == 100000.0
    assert updated["ambient_covers_trigger_mode"] == "hybrid"
    assert updated["ambient_covers_lux_sensor"] == "sensor.window_lux"
    assert updated["ambient_covers_lux_glare_above"] == 100.0
    assert updated["ambient_schedule_lighting_enabled"] is True
    assert updated["ambient_schedule_lighting_profile"] == "cinema"
    assert updated["ambient_schedule_lighting_targets"] == ["light.a", "light.b"]
    assert updated["ambient_schedule_lighting_interval_minutes"] == 60
    assert updated["ambient_schedule_covers_type"] == "tilt"
    assert updated["ambient_schedule_covers_targets"] == ["cover.one"]
    assert updated["ambient_schedule_covers_interval_minutes"] == 1


def test_chunk9_frontend_ui_translations_and_quickjs():
    """Chunk 9 UI controls, translations parity, version sync (0.7.0), and QuickJS parse check."""
    import quickjs

    manifest = json.loads((COMPONENT_DIR / "manifest.json").read_text(encoding="utf-8"))
    const_src = (COMPONENT_DIR / "const.py").read_text(encoding="utf-8")
    modals_js = (FRONTEND_DIR / "card-modals.js").read_text(encoding="utf-8")
    card_js = (FRONTEND_DIR / "otis-companion-card.js").read_text(encoding="utf-8")

    assert manifest["version"] == "0.7.0"
    assert 'INTEGRATION_VERSION = "0.7.0"' in const_src
    assert 'const CARD_VERSION = "0.7.0";' in card_js

    for token in (
        "ambient_lighting_trigger_mode",
        "ambient_lighting_earliest_time",
        "ambient_lighting_latest_time",
        "ambient_lighting_lux_sensor",
        "ambient_lighting_lux_on_below",
        "ambient_lighting_lux_off_above",
        "ambient_covers_trigger_mode",
        "ambient_covers_earliest_time",
        "ambient_covers_latest_time",
        "ambient_covers_lux_sensor",
        "ambient_covers_lux_glare_above",
        "ambient_schedule_lighting_enabled",
        "ambient_schedule_lighting_targets",
        "ambient_schedule_covers_enabled",
        "ambient_schedule_covers_targets",
        "rules-ambient-select",
        "rules-ambient-text",
        "rules-ambient-csv",
    ):
        assert token in modals_js, f"Missing {token} in card-modals.js"

    for cls in ("rules-ambient-select", "rules-ambient-text", "rules-ambient-csv"):
        assert card_js.count(cls) >= 2, f"Expected save + onchange wiring for {cls} in otis-companion-card.js"

    # Translations check across all 10 files
    expected_l_fields = {"trigger_mode", "earliest_time", "latest_time", "lux_sensor", "lux_on_below", "lux_off_above"}
    expected_c_fields = {"trigger_mode", "earliest_time", "latest_time", "lux_sensor", "lux_glare_above"}
    trans_files = sorted((COMPONENT_DIR / "translations").glob("*.json"))
    assert len(trans_files) == 10
    for tf in trans_files:
        data = json.loads(tf.read_text(encoding="utf-8"))
        assert expected_l_fields.issubset(set(data["services"]["ambient_lighting"]["fields"].keys())), tf.name
        assert expected_c_fields.issubset(set(data["services"]["ambient_covers"]["fields"].keys())), tf.name

    # QuickJS syntax check
    ctx = quickjs.Context()
    ctx.eval("""
      globalThis.window = { customCards: [], addEventListener: () => {}, location: { pathname: '/' } };
      globalThis.document = { createElement: () => ({ style: {}, setAttribute: () => {}, appendChild: () => {} }), querySelector: () => null, querySelectorAll: () => [] };
      globalThis.customElements = { get: () => undefined, define: () => {} };
    """)
    for js_file in ("card-modals.js", "otis-companion-card.js"):
        src = (FRONTEND_DIR / js_file).read_text(encoding="utf-8")
        # Strip ES module import/export syntax for QuickJS classic script compilation
        lines = []
        in_import = False
        for line in src.splitlines():
            s = line.lstrip()
            if s.startswith("import "):
                in_import = ";" not in line
                lines.append("// " + line)
            elif in_import:
                lines.append("// " + line)
                if ";" in line:
                    in_import = False
            elif s.startswith("export "):
                lines.append(line.replace("export ", "", 1))
            else:
                lines.append(line)
        cleaned = "\n".join(lines)
        # Validate syntax via Function constructor (does not execute)
        ctx.eval(f"new Function({json.dumps(cleaned)}); true;")
