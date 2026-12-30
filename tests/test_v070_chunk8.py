"""Unit tests for Otis AI Companion v0.7.0 Chunk 8: Guest Home Nav Fix & Lighting Effects Studio."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock


REPO_ROOT = Path(__file__).resolve().parent.parent
COMPONENT_DIR = REPO_ROOT / "custom_components" / "otis_ai"
FRONTEND_DIR = COMPONENT_DIR / "frontend"


def _make_state(entity_id: str, state: str, **attrs):
    return SimpleNamespace(entity_id=entity_id, state=state, attributes=dict(attrs))


class _FakeStates:
    def __init__(self, states_list):
        self._map = {s.entity_id: s for s in states_list}

    def get(self, eid: str):
        return self._map.get(eid)

    def async_all(self, domain: str | None = None):
        if domain is None:
            return list(self._map.values())
        prefix = f"{domain}."
        return [s for eid, s in self._map.items() if eid.startswith(prefix)]


class _FakeStore:
    def __init__(self, _hass, _version, _key):
        self._data = None

    async def async_load(self):
        return self._data

    async def async_save(self, data):
        self._data = json.loads(json.dumps(data))


class _FakeHass:
    def __init__(self, states_list=None, *, auth_active: bool = False):
        self.states = _FakeStates(states_list or [])
        self.services = MagicMock()
        self.services.async_call = AsyncMock()
        self.services.has_service = MagicMock(return_value=True)
        self.data = {}
        self.bus = MagicMock()
        if auth_active:
            self.auth = SimpleNamespace(async_get_user=AsyncMock(return_value=None))


def test_guest_dashboard_nav_rewrite_and_bare_studio_paths(monkeypatch):
    """Guest dashboard sanitizer rewrites dashboard_url_path/back_path/root paths and avoids double prefixes."""
    from custom_components.otis_ai import dashboard_manager as dm_mod

    sample_card = {
        "type": "custom:otis-companion-card",
        "mode": "room_view",
        "title": "Theater",
        "dashboard_url_path": "otis-ai",
        "back_path": "/otis-ai/home",
        "tap_action": {"action": "navigate", "navigation_path": "/otis-ai"},
    }
    sanitized, _ = dm_mod.DashboardManager._sanitize_guest_card_tree(
        sample_card, guest_url_path="otis-guest", allowed_slugs={"theater"}
    )
    assert sanitized["dashboard_url_path"] == "otis-guest"
    assert sanitized["guest_mode_view"] is True
    assert sanitized["back_path"] == "/otis-guest/home"
    assert sanitized["tap_action"]["navigation_path"] == "/otis-guest"

    # Admin-only studio links are still stripped
    admin_link = {
        "type": "button",
        "tap_action": {"action": "navigate", "navigation_path": "/otis-ai/security"},
    }
    sanitized_btn, cnt = dm_mod.DashboardManager._sanitize_guest_card_tree(
        admin_link, guest_url_path="otis-guest"
    )
    assert "tap_action" not in sanitized_btn
    assert cnt >= 1
    direct_dropped, d_cnt = dm_mod.DashboardManager._sanitize_guest_card_tree(
        {"action": "navigate", "navigation_path": "/otis-ai/security"},
        guest_url_path="otis-guest",
    )
    assert direct_dropped is None
    assert d_cnt >= 1

    # Round-trip guest_to_admin clears guest_mode_view and rewrites back to target dashboard
    admin_rt, _ = dm_mod.DashboardManager._sanitize_guest_card_tree(
        sanitized,
        guest_url_path="otis-ai",
        is_guest_target=False,
        source_url_paths=("otis-guest",),
    )
    assert "guest_mode_view" not in admin_rt
    assert admin_rt["dashboard_url_path"] == "otis-ai"
    assert admin_rt["back_path"] == "/otis-ai/home"

    # async_ensure_guest_dashboard emits bare studio paths (no '/otis-guest/media' inside path field)
    class _FakeDashObj:
        def __init__(self, cfg):
            self.config = cfg

        async def async_load(self, _force=False):
            return self.config

        async def async_save(self, cfg):
            self.config = cfg

    dashboards = {
        "otis-ai": _FakeDashObj({"views": [{"path": "area_theater", "cards": [dict(sample_card)]}]}),
        "command-center": _FakeDashObj({"views": [{"path": "area_theater", "cards": [{**sample_card, "dashboard_url_path": "command-center", "back_path": "/command-center/home"}]}]}),
        "otis-guest": _FakeDashObj({}),
    }
    fake_hass = _FakeHass([_make_state("light.theater_strip", "on", friendly_name="Theater Strip")])
    fake_hass.data["lovelace"] = SimpleNamespace(
        dashboards=dashboards,
        _store=SimpleNamespace(data={"items": []}),
    )
    dm = dm_mod.DashboardManager(fake_hass)
    monkeypatch.setattr(dm, "_collect_guest_areas", lambda _cm=None: [
        {"id": "theater", "name": "Theater", "slug": "theater", "entities": [{"entity_id": "light.theater_strip", "domain": "light"}]}
    ])
    monkeypatch.setattr(dm, "_get_active_studios", lambda _cm=None: [
        {"key": "floorplan", "name": "Floor Plan", "path": "floorplan", "icon": "mdi:floor-plan"},
        {"key": "media", "name": "Media Studio", "path": "media", "icon": "mdi:speaker-multiple"},
        {"key": "climate", "name": "Climate", "path": "climate", "icon": "mdi:thermostat"},
        {"key": "security", "name": "Security", "path": "security", "icon": "mdi:shield"},
    ])
    monkeypatch.setattr(dm, "_get_user_rules", lambda: {"guest_dashboard_allowed_areas": ["theater"]})
    monkeypatch.setattr(dm, "_async_register_and_save_dashboard", AsyncMock(side_effect=lambda item, dashboard_config, **kw: dashboards["otis-guest"].__setattr__("config", dashboard_config) or {"success": True}))

    res = asyncio.run(dm.async_ensure_guest_dashboard(guest_mode_active=True))
    assert res["success"] is True
    home_card = dashboards["otis-guest"].config["views"][0]["cards"][0]
    studio_paths = [s["path"] for s in home_card["home_data"]["studios"]]
    assert studio_paths == ["media", "climate"]
    theater_view = next(v for v in dashboards["otis-guest"].config["views"] if v["path"] == "area_theater")
    assert theater_view["cards"][0]["dashboard_url_path"] == "otis-guest"
    assert theater_view["cards"][0]["back_path"] == "/otis-guest/home"
    assert theater_view["cards"][0]["guest_mode_view"] is True


def test_discover_heterogeneous_light_capabilities(monkeypatch):
    """Dynamic discovery classifies strips with effects, RGB, tunable white, dimmable, and on/off accurately."""
    from custom_components.otis_ai import lighting_effects as le_mod

    monkeypatch.setattr(le_mod, "Store", _FakeStore)
    monkeypatch.setattr(le_mod.ar, "async_get", lambda _h: SimpleNamespace(
        async_list_areas=lambda: [
            SimpleNamespace(id="room_a", name="Media Room"),
            SimpleNamespace(id="room_b", name="Kitchen Area"),
        ]
    ))
    monkeypatch.setattr(le_mod.dr, "async_get", lambda _h: SimpleNamespace(
        devices={
            "dev_strip_1": SimpleNamespace(id="dev_strip_1", area_id="room_a", manufacturer="TP-Link", model="KL430"),
            "dev_ble_1": SimpleNamespace(id="dev_ble_1", area_id="room_b", manufacturer="ELK-BLEDOM", model="BLE"),
        }
    ))
    entries = {
        "light.strip_alpha": SimpleNamespace(entity_id="light.strip_alpha", area_id=None, device_id="dev_strip_1", platform="tplink", name="Alpha Strip"),
        "light.strip_beta": SimpleNamespace(entity_id="light.strip_beta", area_id=None, device_id="dev_ble_1", platform="elkbledom_fastlink", name="Beta BLE Strip"),
        "light.bulb_rgb": SimpleNamespace(entity_id="light.bulb_rgb", area_id="room_a", device_id=None, platform="hue", name="RGB Bulb"),
        "light.bulb_tw": SimpleNamespace(entity_id="light.bulb_tw", area_id="room_b", device_id=None, platform="hue", name="Tunable Bulb"),
        "light.bulb_dim": SimpleNamespace(entity_id="light.bulb_dim", area_id="room_b", device_id=None, platform="lutron", name="Dim Bulb"),
        "light.relay_onoff": SimpleNamespace(entity_id="light.relay_onoff", area_id="room_b", device_id=None, platform="zwave_js", name="Relay Light"),
    }
    monkeypatch.setattr(le_mod.er, "async_get", lambda _h: SimpleNamespace(entities=entries, async_get=entries.get))

    hass = _FakeHass([
        _make_state("light.strip_alpha", "on", friendly_name="Alpha Strip", supported_color_modes=["hs", "color_temp"], supported_features=36, effect_list=["Aurora", "Rainbow", "Candy Cane"], effect="Aurora"),
        _make_state("light.strip_beta", "off", friendly_name="Beta BLE Strip", supported_color_modes=["rgb"], supported_features=4, effect_list=["Jump Seven", "Crossfade Red Green"]),
        _make_state("light.bulb_rgb", "on", friendly_name="RGB Bulb", supported_color_modes=["xy", "color_temp"], supported_features=32, brightness=180, rgb_color=[255, 100, 50]),
        _make_state("light.bulb_tw", "on", friendly_name="Tunable Bulb", supported_color_modes=["color_temp"], supported_features=32, min_color_temp_kelvin=2200, max_color_temp_kelvin=6500, color_temp_kelvin=3000),
        _make_state("light.bulb_dim", "on", friendly_name="Dim Bulb", supported_color_modes=["brightness"], supported_features=32, brightness=120),
        _make_state("light.relay_onoff", "off", friendly_name="Relay Light", supported_color_modes=["onoff"], supported_features=0),
    ])
    mgr = le_mod.LightingEffectsManager(hass)
    caps = mgr.discover_lighting_capabilities()
    by_id = {light["entity_id"]: light for light in caps["lights"]}

    assert caps["summary"]["total_lights"] == 6
    assert caps["summary"]["rgb_lights"] == 3
    assert caps["summary"]["native_effect_lights"] == 2
    assert caps["summary"]["tunable_white_lights"] == 3
    assert by_id["light.strip_alpha"]["area_id"] == "room_a"
    assert by_id["light.strip_alpha"]["capability_tier"] == "strip_with_effects"
    assert by_id["light.strip_alpha"]["supports_transition"] is True
    assert by_id["light.strip_beta"]["capability_tier"] == "strip_with_effects"
    assert by_id["light.strip_beta"]["supports_transition"] is False
    assert by_id["light.bulb_rgb"]["capability_tier"] == "rgb_color"
    assert by_id["light.bulb_tw"]["capability_tier"] == "tunable_white"
    assert by_id["light.bulb_dim"]["capability_tier"] == "dimmable"
    assert by_id["light.relay_onoff"]["capability_tier"] == "onoff"


def test_synthesize_apply_phase_stagger_restore_and_stop(monkeypatch):
    """Synthesis, capability-aware dispatch, phased wave step 0, snapshot/restore, and stop() cleanup work cleanly."""
    from custom_components.otis_ai import lighting_effects as le_mod

    monkeypatch.setattr(le_mod, "Store", _FakeStore)
    monkeypatch.setattr(le_mod.ar, "async_get", lambda _h: SimpleNamespace(async_list_areas=lambda: [SimpleNamespace(id="lounge", name="Lounge")]))
    monkeypatch.setattr(le_mod.dr, "async_get", lambda _h: SimpleNamespace(devices={}))
    entries = {
        "light.lounge_1": SimpleNamespace(entity_id="light.lounge_1", area_id="lounge", device_id=None, platform="tplink"),
        "light.lounge_2": SimpleNamespace(entity_id="light.lounge_2", area_id="lounge", device_id=None, platform="elkbledom_fastlink"),
        "light.lounge_tw": SimpleNamespace(entity_id="light.lounge_tw", area_id="lounge", device_id=None, platform="hue"),
        "light.lounge_dim": SimpleNamespace(entity_id="light.lounge_dim", area_id="lounge", device_id=None, platform="lutron"),
        "light.lounge_sw": SimpleNamespace(entity_id="light.lounge_sw", area_id="lounge", device_id=None, platform="zwave_js"),
    }
    monkeypatch.setattr(le_mod.er, "async_get", lambda _h: SimpleNamespace(entities=entries, async_get=entries.get))

    hass = _FakeHass([
        _make_state("light.lounge_1", "on", supported_color_modes=["rgb"], supported_features=36, brightness=200, rgb_color=[255, 255, 255], effect_list=["Aurora", "Party"]),
        _make_state("light.lounge_2", "off", supported_color_modes=["rgb"], supported_features=4, effect_list=["Jump Seven"]),
        _make_state("light.lounge_tw", "on", supported_color_modes=["color_temp"], supported_features=32, brightness=150, color_temp_kelvin=3500, min_color_temp_kelvin=2700, max_color_temp_kelvin=6500),
        _make_state("light.lounge_dim", "on", supported_color_modes=["brightness"], supported_features=0, brightness=100),
        _make_state("light.lounge_sw", "off", supported_color_modes=["onoff"], supported_features=0),
    ])

    async def _run():
        mgr = le_mod.LightingEffectsManager(hass)
        gen = await mgr.async_generate_and_save_effect(
            "Slow aurora borealis wave in emerald, cyan and violet at 70%",
            name="Lounge Aurora",
        )
        assert gen["success"] is True
        eff = gen["effect"]
        assert eff["motion"] == "wave"
        assert eff["speed"] == "slow"
        assert eff["brightness_pct"] == 70
        assert "ha_scene_yaml" in eff and "&id001" not in eff["ha_scene_yaml"]
        assert "ha_script_yaml" in eff and "&id001" not in eff["ha_script_yaml"]

        # Apply explicitly across all 5 lounge lights in sequencer mode
        applied = await mgr.async_apply_effect(
            eff["effect_id"],
            entity_ids=["light.lounge_1", "light.lounge_2", "light.lounge_tw", "light.lounge_dim", "light.lounge_sw"],
            engine_mode="sequencer",
        )
        assert applied["success"] is True
        assert applied["animated"] is True
        assert len(applied["applied_lights"]) == 5

        calls_by_eid = {c.args[2]["entity_id"]: c.args[2] for c in hass.services.async_call.call_args_list}
        # Phased wave gives strip 1 and strip 2 different colors on step 0!
        assert calls_by_eid["light.lounge_1"]["rgb_color"] != calls_by_eid["light.lounge_2"]["rgb_color"]
        assert "transition" in calls_by_eid["light.lounge_1"]
        assert "transition" not in calls_by_eid["light.lounge_2"]
        # Tunable white gets color_temp_kelvin (never rgb_color)
        assert "color_temp_kelvin" in calls_by_eid["light.lounge_tw"]
        assert "rgb_color" not in calls_by_eid["light.lounge_tw"]
        # Dimmable gets brightness_pct only (no rgb_color, no transition)
        assert "brightness_pct" in calls_by_eid["light.lounge_dim"]
        assert "rgb_color" not in calls_by_eid["light.lounge_dim"]
        assert "transition" not in calls_by_eid["light.lounge_dim"]
        # On/off gets bare entity_id only
        assert set(calls_by_eid["light.lounge_sw"].keys()) == {"entity_id"}

        # Stop with restore=True restores exact prior on/off states
        hass.services.async_call.reset_mock()
        bad_stop = await mgr.async_stop_effect(run_id="nonexistent")
        assert bad_stop["success"] is False

        stopped = await mgr.async_stop_effect(run_id=applied["run_id"], restore=True)
        assert stopped["success"] is True
        assert applied["run_id"] in stopped["stopped_runs"]
        assert len(stopped["restored_lights"]) == 5
        off_restored = [c.args[2]["entity_id"] for c in hass.services.async_call.call_args_list if c.args[1] == "turn_off"]
        assert "light.lounge_2" in off_restored
        assert "light.lounge_sw" in off_restored

        # Native mode matches strip's built-in effect_list
        hass.services.async_call.reset_mock()
        nat = await mgr.async_apply_effect("aurora_borealis", entity_ids=["light.lounge_1"], engine_mode="native")
        assert nat["success"] is True
        assert nat["native_applied"] == {"light.lounge_1": "Aurora"}
        mgr.stop()
        assert len(mgr._active_runs) == 0

    asyncio.run(_run())


def test_lighting_effects_crud_and_fast_path_security(monkeypatch):
    """CRUD persists/deletes, fast path blocks non-admin create, enforces exposure, and fails closed without context."""
    import sys
    import types
    from custom_components.otis_ai import lighting_effects as le_mod
    from custom_components.otis_ai import local_fast_path as lfp_mod

    fake_ha_pkg = types.ModuleType("homeassistant.components.homeassistant")
    fake_exp_mod = types.ModuleType("homeassistant.components.homeassistant.exposed_entities")
    fake_exp_mod.async_should_expose = lambda _h, _d, eid: eid == "light.exposed_strip"
    fake_ha_pkg.exposed_entities = fake_exp_mod
    monkeypatch.setitem(sys.modules, "homeassistant.components.homeassistant", fake_ha_pkg)
    monkeypatch.setitem(sys.modules, "homeassistant.components.homeassistant.exposed_entities", fake_exp_mod)

    monkeypatch.setattr(le_mod, "Store", _FakeStore)
    monkeypatch.setattr(le_mod.ar, "async_get", lambda _h: SimpleNamespace(async_list_areas=lambda: []))
    monkeypatch.setattr(le_mod.dr, "async_get", lambda _h: SimpleNamespace(devices={}))
    monkeypatch.setattr(le_mod.er, "async_get", lambda _h: SimpleNamespace(entities={}, async_get=lambda _e: None))

    hass = _FakeHass([
        _make_state("light.exposed_strip", "on", supported_color_modes=["rgb"], supported_features=32),
        _make_state("light.hidden_strip", "on", supported_color_modes=["rgb"], supported_features=32),
    ], auth_active=True)

    assert lfp_mod.is_lighting_effect_query("list lighting effects")
    assert lfp_mod.is_lighting_effect_query("start aurora lighting effect")
    assert lfp_mod.is_lighting_effect_query("stop lighting effects and restore")
    assert lfp_mod.is_lighting_effect_query("create a neon purple lighting effect")
    assert not lfp_mod.is_lighting_effect_query("create an automation for lighting effects")

    async def _run():
        mgr = le_mod.LightingEffectsManager(hass)
        non_admin = SimpleNamespace(id="u_guest", is_admin=False)
        admin = SimpleNamespace(id="u_admin", is_admin=True)
        guest_ctx = SimpleNamespace(user_id="u_guest")
        admin_ctx = SimpleNamespace(user_id="u_admin")

        # Non-admin blocked from creating custom effects
        msg, _ = await lfp_mod.async_handle_lighting_effect_fast_path(
            hass, "create a cyberpunk neon lighting effect", lighting_effects_manager=mgr, context=guest_ctx, ha_user=non_admin
        )
        assert "administrators" in msg.lower()
        assert await mgr.async_list_effects() == []

        # Admin succeeds creating & saving
        msg, _ = await lfp_mod.async_handle_lighting_effect_fast_path(
            hass, "create a cyberpunk neon lighting effect", lighting_effects_manager=mgr, context=admin_ctx, ha_user=admin
        )
        assert "Saved custom lighting effect" in msg
        listed = await mgr.async_list_effects()
        assert len(listed) == 1
        eff_id = listed[0]["effect_id"]

        # Fail closed when auth is active and context is None
        blocked = await mgr.async_apply_effect("aurora_borealis", entity_ids=["light.exposed_strip"], context=None)
        assert blocked["success"] is False

        # Fast-path apply strictly filters to Assist-exposed lights only
        hass.services.async_call.reset_mock()
        msg_apply, _ = await lfp_mod.async_handle_lighting_effect_fast_path(
            hass, "start aurora lighting effect", lighting_effects_manager=mgr, context=admin_ctx, ha_user=admin
        )
        assert "1** light(s)" in msg_apply
        touched = [c.args[2]["entity_id"] for c in hass.services.async_call.call_args_list]
        assert touched == ["light.exposed_strip"]
        mgr.stop()

        assert await mgr.async_delete_effect(eff_id) is True
        assert await mgr.async_list_effects() == []

    asyncio.run(_run())


def test_frontend_chunk8_quickjs_versions_and_translations():
    """All modified JS modules parse cleanly in QuickJS, Guest nav has no double prefix, Lighting modal renders, versions match 0.7.0, and 10 translations match."""
    import quickjs

    manifest = json.loads((COMPONENT_DIR / "manifest.json").read_text(encoding="utf-8"))
    const_src = (COMPONENT_DIR / "const.py").read_text(encoding="utf-8")
    card_src = (FRONTEND_DIR / "otis-companion-card.js").read_text(encoding="utf-8")
    assert manifest["version"] == "0.7.0"
    assert 'INTEGRATION_VERSION = "0.7.0"' in const_src
    assert 'const CARD_VERSION = "0.7.0";' in card_src

    # Translations parity check across all 10 files
    expected_svcs = {
        "generate_lighting_effect",
        "apply_lighting_effect",
        "stop_lighting_effect",
        "list_lighting_effects",
        "delete_lighting_effect",
    }
    tdir = COMPONENT_DIR / "translations"
    tfiles = sorted(tdir.glob("*.json"))
    assert len(tfiles) == 10
    for tf in tfiles:
        tdata = json.loads(tf.read_text(encoding="utf-8"))
        assert expected_svcs.issubset(set((tdata.get("services") or {}).keys())), f"Missing services in {tf.name}"

    ctx = quickjs.Context()
    ctx.eval("""
      globalThis.window = {
        location: { pathname: '/otis-guest/home' },
        localStorage: { getItem: () => null, setItem: () => {} },
        history: { pushState: () => {} },
        addEventListener: () => {},
        removeEventListener: () => {},
        dispatchEvent: () => {},
        matchMedia: () => ({ matches: false, addEventListener: () => {} }),
        customCards: [],
      };
      globalThis.document = {
        createElement: () => ({ setAttribute: () => {}, appendChild: () => {}, style: {} }),
        querySelector: () => null,
        querySelectorAll: () => [],
      };
      globalThis.customElements = { get: () => null, define: () => {} };
      globalThis.HTMLElement = class HTMLElement {};
      globalThis.CSS = { supports: () => true };
      globalThis.console = { log: () => {}, info: () => {}, warn: () => {}, error: () => {}, debug: () => {} };
    """)
    for fname in ("card-styles.js", "card-modals.js", "card-tabs.js", "otis-companion-card.js"):
        src = (FRONTEND_DIR / fname).read_text(encoding="utf-8")
        if fname == "card-styles.js":
            cleaned = src.replace("export const CARD_STYLES =", "const CARD_STYLES =", 1)
        elif fname == "card-modals.js":
            cleaned = src.replace("export const modalsMixin =", "globalThis.__MODALS =", 1)
        elif fname == "card-tabs.js":
            cleaned = src.replace("export const tabsMixin =", "globalThis.__TABS =", 1)
        else:
            cleaned = "\n".join(
                line for line in src.splitlines()
                if not line.lstrip().startswith("import ")
            )
            cleaned = "const floorplanMixin = {};\nconst modalsMixin = globalThis.__MODALS;\nconst tabsMixin = globalThis.__TABS;\n" + cleaned
        ctx.eval(cleaned)

    # Verify Guest Home does not double-prefix studios & Guest room/studio nav omits admin studios
    home_html = ctx.eval("""
      (() => {
        const fake = Object.assign({
          _config: {
            dashboard_url_path: 'otis-guest',
            guest_mode_view: true,
            title: 'Guest Home',
            home_data: {
              studios: [{ key: 'media', name: 'Media Studio', path: '/otis-guest/media' }, { key: 'climate', name: 'Climate', path: 'climate' }],
              rooms: [{ id: 'theater', name: 'Theater', slug: 'theater', lights: [] }],
              people: [],
            },
          },
          _hass: { states: {}, user: { is_admin: false } },
          _userRules: {},
          _escapeHtml: (s) => String(s ?? ''),
          _roomGlyphSvg: () => '<svg></svg>',
        }, globalThis.__TABS);
        return fake._renderHomeOverview();
      })()
    """)
    assert "/otis-guest//otis-guest/" not in home_html
    assert 'data-nav-path="/otis-guest/media"' in home_html
    assert 'data-nav-path="/otis-guest/climate"' in home_html

    room_html = ctx.eval("""
      (() => {
        const fake = Object.assign({
          _config: {
            dashboard_url_path: 'otis-ai',
            guest_mode_view: true,
            show_studio_nav: true,
            title: 'Theater',
            room_data: { area_id: 'theater', lights: ['light.s1'] },
          },
          _hass: {
            states: {
              'light.s1': { state: 'on', attributes: { friendly_name: 'Strip 1', supported_color_modes: ['rgb'], effect_list: ['Aurora', 'Party'], effect: 'Aurora' } },
            },
            user: { is_admin: false },
          },
          _escapeHtml: (s) => String(s ?? ''),
          _roomGlyphSvg: () => '<svg></svg>',
        }, globalThis.__TABS);
        return fake._renderRoomView();
      })()
    """)
    assert 'data-nav-path="/otis-guest/home"' in room_html
    assert "security" not in room_html.lower()
    assert "room-light-effect-select" in room_html
    assert "btn-open-room-lighting-effects" in room_html

    # Verify Lighting Effects Studio Modal renders with presets, custom effects, active banner, seasonal card, and native launcher
    modal_html = ctx.eval("""
      (() => {
        const fake = Object.assign({
          _hass: { user: { is_admin: true } },
          _capabilityMap: {
            lighting_effects: {
              capabilities: {
                lights: [
                  { entity_id: 'light.s1', name: 'Strip 1', area_id: 'theater', area_name: 'Theater', platform: 'tplink', available: true, capability_tier: 'strip_with_effects', effect_capable: true, is_indicator: false, is_group: false, effect_list: ['Aurora', 'Candy Cane'], current_effect: 'Aurora' },
                  { entity_id: 'light.ap_guest_led', name: 'AP Guest LED', area_id: 'guest', area_name: 'Guest', platform: 'unifi', available: true, capability_tier: 'onoff', effect_capable: false, is_indicator: true, is_group: false, effect_list: [] },
                  { entity_id: 'light.relay_1', name: 'Porch Relay', area_id: 'porch', area_name: 'Porch', platform: 'zwave_js', available: true, capability_tier: 'onoff', effect_capable: false, is_indicator: false, is_group: false, effect_list: [] },
                  { entity_id: 'light.cabinets', name: 'Cabinets', area_id: 'kitchen', area_name: 'Kitchen', platform: 'group', available: true, capability_tier: 'rgb_color', effect_capable: false, is_indicator: false, is_group: true, effect_list: [] },
                ],
                areas: {
                  theater: { area_id: 'theater', area_name: 'Theater', total_lights: 1, effect_capable_lights: 1 },
                  porch: { area_id: 'porch', area_name: 'Porch', total_lights: 1, effect_capable_lights: 0 },
                },
                summary: { total_lights: 4, effect_capable_lights: 1, native_effect_lights: 1, rgb_lights: 1, active_runs_count: 1 },
              },
              seasonal_today: { effect_id: 'seasonal_auto', name: 'December Winter Solstice Glow', motion: 'wave', brightness_pct: 70, palette: ['#0f766e', '#fbbf24'], is_holiday: false, holiday_name: null, month_name: 'December' },
              presets: [{ key: 'aurora_borealis', name: 'Aurora Borealis', description: 'Emerald wave', motion: 'wave', brightness_pct: 75, palette: ['#10b981', '#06b6d4'] }],
              custom_effects: [{ effect_id: 'otis_fx_demo', name: 'Demo Wave', motion: 'wave', speed: 'slow', brightness_pct: 70, palette: ['#a855f7', '#06b6d4'] }],
              active_runs: [{ run_id: 'fx_1234', name: 'Aurora Borealis', target_entity_ids: ['light.s1'] }],
            },
          },
          _lightingSelectedArea: '',
          _lightingSelectedEntities: [],
          _lightingEngineMode: 'auto',
          _lightingBrightness: 80,
          _lightingSpeed: 'medium',
          _lightingShowAllLights: false,
          _draftLightingPrompt: '',
          _generatingLightingEffect: false,
          _escapeHtml: (s) => String(s ?? ''),
          _safeCssColor: (c, fb) => (String(c || '').startsWith('#') ? c : fb),
        }, globalThis.__MODALS);
        return fake._renderLightingEffectsModal();
      })()
    """)
    assert "Dynamic AI Lighting Effects Studio" in modal_html
    assert "1 effect-capable lights" in modal_html
    assert "Strip 1" in modal_html
    assert "AP Guest LED" not in modal_html
    assert "Porch Relay" not in modal_html
    assert "December Winter Solstice Glow" in modal_html
    assert "seasonal_auto" in modal_html
    assert "Aurora Borealis" in modal_html
    assert "Demo Wave" in modal_html
    assert "Native Hardware Effects Quick-Launcher" in modal_html
    assert "Stop &amp; Turn Off" in modal_html
    assert "Stop &amp; Restore" in modal_html


def test_capable_only_group_expansion_and_shelf_lamp_targeting(monkeypatch):
    """Indicators/groups excluded from effect_capable; light groups expand recursively; Shelf Lamp matches ONLY Shelf Lamp."""
    import sys
    import types
    from custom_components.otis_ai import lighting_effects as le_mod
    from custom_components.otis_ai import local_fast_path as lfp_mod

    fake_ha_pkg = types.ModuleType("homeassistant.components.homeassistant")
    fake_exp_mod = types.ModuleType("homeassistant.components.homeassistant.exposed_entities")
    fake_exp_mod.async_should_expose = lambda _h, _d, _eid: True
    fake_ha_pkg.exposed_entities = fake_exp_mod
    monkeypatch.setitem(sys.modules, "homeassistant.components.homeassistant", fake_ha_pkg)
    monkeypatch.setitem(sys.modules, "homeassistant.components.homeassistant.exposed_entities", fake_exp_mod)

    monkeypatch.setattr(le_mod, "Store", _FakeStore)
    monkeypatch.setattr(le_mod.ar, "async_get", lambda _h: SimpleNamespace(async_list_areas=lambda: []))
    monkeypatch.setattr(le_mod.dr, "async_get", lambda _h: SimpleNamespace(devices={}))
    entries = {
        "light.ap_guest_led": SimpleNamespace(entity_id="light.ap_guest_led", area_id=None, device_id=None, platform="unifi"),
    }
    monkeypatch.setattr(le_mod.er, "async_get", lambda _h: SimpleNamespace(entities=entries, async_get=entries.get))

    hass = _FakeHass([
        _make_state("light.ap_guest_led", "on", friendly_name="AP Guest LED", supported_color_modes=["rgb"]),
        _make_state("light.shelf_lamp", "on", friendly_name="Shelf Lamp", supported_color_modes=["hs", "color_temp"], supported_features=32),
        _make_state("light.shelf_lamp_left", "on", friendly_name="Shelf Lamp Left", supported_color_modes=["hs", "color_temp"], supported_features=32),
        _make_state("light.shelf_lamp_right", "on", friendly_name="Shelf Lamp Right", supported_color_modes=["hs", "color_temp"], supported_features=32),
        SimpleNamespace(entity_id="light.shelf_lamps", state="on", attributes={"friendly_name": "Shelf Lamps", "supported_color_modes": ["hs", "color_temp"], "entity_id": ["light.shelf_lamp_left", "light.shelf_lamp_right"]}),
        _make_state("light.cabinet_1", "on", friendly_name="Cabinet 1", supported_color_modes=["hs"], supported_features=36, effect_list=["Icicle", "Christmas"]),
        _make_state("light.cabinet_2", "on", friendly_name="Cabinet 2", supported_color_modes=["hs"], supported_features=36, effect_list=["Icicle", "Christmas"]),
        SimpleNamespace(entity_id="light.cabinets", state="on", attributes={"friendly_name": "Cabinets", "supported_color_modes": ["hs"], "entity_id": ["light.cabinet_1", "light.cabinet_2"]}),
        SimpleNamespace(entity_id="light.all_bulbs", state="on", attributes={"friendly_name": "All Bulbs", "supported_color_modes": ["hs"], "entity_id": ["light.shelf_lamps", "light.shelf_lamp"]}),
    ])

    async def _run():
        mgr = le_mod.LightingEffectsManager(hass)
        caps = mgr.discover_lighting_capabilities()
        by_id = {light["entity_id"]: light for light in caps["lights"]}
        assert by_id["light.ap_guest_led"]["is_indicator"] is True
        assert by_id["light.ap_guest_led"]["effect_capable"] is False
        assert by_id["light.cabinets"]["is_group"] is True
        assert by_id["light.cabinets"]["effect_capable"] is False
        assert by_id["light.shelf_lamp"]["effect_capable"] is True

        # Recursive group expansion combines strips + nested bulb groups with zero duplicates
        expanded = mgr._expand_entity_ids(["light.cabinets", "light.all_bulbs"], caps)
        assert expanded == [
            "light.cabinet_1",
            "light.cabinet_2",
            "light.shelf_lamp_left",
            "light.shelf_lamp_right",
            "light.shelf_lamp",
        ]

        # Test #5 fix: "on Shelf Lamp" targets ONLY light.shelf_lamp (never all lights!)
        ctx_admin = SimpleNamespace(user_id="admin")
        admin_user = SimpleNamespace(id="admin", is_admin=True)
        msg, _ = await lfp_mod.async_handle_lighting_effect_fast_path(
            hass,
            "start sunset horizon lighting effect on Shelf Lamp",
            lighting_effects_manager=mgr,
            context=ctx_admin,
            ha_user=admin_user,
        )
        assert "1** light(s)" in msg
        touched = [c.args[2]["entity_id"] for c in hass.services.async_call.call_args_list]
        assert touched == ["light.shelf_lamp"]

        # Plural "Shelf Lamps" targets ONLY the group's 2 leaf bulbs
        hass.services.async_call.reset_mock()
        msg_pl, _ = await lfp_mod.async_handle_lighting_effect_fast_path(
            hass,
            "start sunset horizon lighting effect on Shelf Lamps",
            lighting_effects_manager=mgr,
            context=ctx_admin,
            ha_user=admin_user,
        )
        assert "2** light(s)" in msg_pl
        touched_pl = [c.args[2]["entity_id"] for c in hass.services.async_call.call_args_list]
        assert touched_pl == ["light.shelf_lamp_left", "light.shelf_lamp_right"]

        # Unmatched explicit target refuses to fall back to all lights!
        hass.services.async_call.reset_mock()
        msg_bad, _ = await lfp_mod.async_handle_lighting_effect_fast_path(
            hass,
            "start sunset horizon lighting effect on Nonexistent Lamp",
            lighting_effects_manager=mgr,
            context=ctx_admin,
            ha_user=admin_user,
        )
        assert "Could not find" in msg_bad
        assert hass.services.async_call.call_count == 0
        mgr.stop()

    asyncio.run(_run())


def test_external_off_watchdog_and_stop_turn_off(monkeypatch):
    """Turning a light off externally drops it & cleans up; stop_lighting_effect(turn_off=True) turns off lights."""
    import sys
    import types
    from custom_components.otis_ai import lighting_effects as le_mod

    captured_cb = {}
    unsub_called = {"count": 0}

    def _fake_track(_hass, _eids, cb):
        captured_cb["fn"] = cb
        def _unsub():
            unsub_called["count"] += 1
        return _unsub

    fake_evt_mod = types.ModuleType("homeassistant.helpers.event")
    fake_evt_mod.async_track_state_change_event = _fake_track
    monkeypatch.setitem(sys.modules, "homeassistant.helpers.event", fake_evt_mod)

    monkeypatch.setattr(le_mod, "Store", _FakeStore)
    monkeypatch.setattr(le_mod.ar, "async_get", lambda _h: SimpleNamespace(async_list_areas=lambda: []))
    monkeypatch.setattr(le_mod.dr, "async_get", lambda _h: SimpleNamespace(devices={}))
    monkeypatch.setattr(le_mod.er, "async_get", lambda _h: SimpleNamespace(entities={}, async_get=lambda _e: None))

    hass = _FakeHass([
        _make_state("light.strip_1", "on", supported_color_modes=["rgb"], supported_features=32),
        _make_state("light.strip_2", "on", supported_color_modes=["rgb"], supported_features=32),
    ])

    async def _run():
        mgr = le_mod.LightingEffectsManager(hass)
        res = await mgr.async_apply_effect("aurora_borealis", entity_ids=["light.strip_1", "light.strip_2"])
        assert res["success"] is True
        run_id = res["run_id"]
        assert run_id in mgr._active_runs
        assert "fn" in captured_cb

        # Turn off strip_1 externally -> dropped from run, strip_2 still active
        captured_cb["fn"](SimpleNamespace(data={
            "entity_id": "light.strip_1",
            "old_state": SimpleNamespace(state="on"),
            "new_state": SimpleNamespace(state="off"),
        }))
        assert mgr._active_runs[run_id].target_entity_ids == ["light.strip_2"]

        # Turn off strip_2 externally -> run auto-cancelled & listener unsubscribed!
        captured_cb["fn"](SimpleNamespace(data={
            "entity_id": "light.strip_2",
            "old_state": SimpleNamespace(state="on"),
            "new_state": SimpleNamespace(state="off"),
        }))
        assert run_id not in mgr._active_runs
        assert unsub_called["count"] >= 1

        # Stop & Turn Off single-step service behavior
        res2 = await mgr.async_apply_effect("sunset_horizon", entity_ids=["light.strip_1", "light.strip_2"])
        hass.services.async_call.reset_mock()
        stop_res = await mgr.async_stop_effect(run_id=res2["run_id"], turn_off=True)
        assert stop_res["success"] is True
        assert set(stop_res["turned_off_lights"]) == {"light.strip_1", "light.strip_2"}
        assert all(c.args[1] == "turn_off" for c in hass.services.async_call.call_args_list)

    asyncio.run(_run())


def test_seasonal_auto_exact_holidays_and_monthly_themes():
    """Holidays trigger ONLY on exact holiday/eve; non-holiday dates return accurate monthly themes."""
    from custom_components.otis_ai.lighting_effects import resolve_seasonal_lighting_theme

    # Exact holidays & eves
    for iso, expected_holiday in (
        ("2026-01-01", "New Year's Day"),
        ("2026-12-31", "New Year's Eve"),
        ("2026-02-14", "Valentine's Day"),
        ("2026-03-17", "St. Patrick's Day"),
        ("2026-04-05", "Easter Sunday"),
        ("2026-05-25", "Memorial Day"),
        ("2026-06-19", "Juneteenth"),
        ("2026-07-04", "Fourth of July"),
        ("2026-09-07", "Labor Day"),
        ("2026-10-31", "Halloween"),
        ("2026-11-11", "Veterans Day"),
        ("2026-11-26", "Thanksgiving"),
        ("2026-12-24", "Christmas Eve"),
        ("2026-12-25", "Christmas Day"),
    ):
        theme = resolve_seasonal_lighting_theme(iso)
        assert theme["is_holiday"] is True, f"Expected holiday on {iso}"
        assert theme["holiday_name"] == expected_holiday

    # Non-holiday days MUST return monthly theme (NOT holiday!)
    for iso, month_token in (
        ("2026-01-15", "January"),
        ("2026-02-10", "February"),
        ("2026-03-10", "March"),
        ("2026-04-15", "April"),
        ("2026-05-10", "May"),
        ("2026-06-10", "June"),
        ("2026-07-12", "July"),
        ("2026-08-15", "August"),
        ("2026-09-20", "September"),
        ("2026-10-15", "October"),
        ("2026-11-18", "November"),
        ("2026-12-10", "December"),
    ):
        theme = resolve_seasonal_lighting_theme(iso)
        assert theme["is_holiday"] is False, f"Did not expect holiday on {iso}"
        assert theme["holiday_name"] is None
        assert month_token in theme["name"]

