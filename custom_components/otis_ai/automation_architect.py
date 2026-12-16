"""Otis AI Companion: Professional Multi-Trigger Router Automation Architect (Phase 7).

Builds, normalizes, and validates Home Assistant 2026-compliant YAML automations:
- Modern plural top-level keys (`triggers:`, `conditions:`, `actions:`) and nested
  `trigger:` / `action:` syntax serialized via `SafeNoAliasDumper` (zero `&id001` anchors).
- `id:`-tagged multi-trigger `choose:` routers with proper `mode:` (`restart` / `queued`).
- Automatic state-guard conditions, sun-elevation & house-mode guards.
- Strict indicator LED & infrastructure light blacklists (`_led`, `ap_`, etc.).
- Explicit `from_area` / `to_area` attribute conditions on spatial migration routers.
- Dynamic discovery of user router scripts (`script.notify_router`, `script.smooth_brightness_ramp`).
"""

from __future__ import annotations

import copy
import re
from typing import Any

import yaml

from .const import SafeNoAliasDumper

VALID_AUTOMATION_MODES: frozenset[str] = frozenset({"single", "restart", "queued", "parallel"})

# Indicator / status / infrastructure LED tokens that must never be included in room lighting automations
_INDICATOR_LED_SUBSTRINGS: tuple[str, ...] = (
    "_led",
    "status_led",
    "power_led",
    "indicator_light",
    "indicator_led",
    "backlight",
    "keypad_led",
    "button_led",
    "charging_led",
    "logo_led",
    "camera_led",
    "router_led",
    "switch_led",
    "uap_",
    "unifi_",
)

_INDICATOR_LED_PREFIXES: tuple[str, ...] = (
    "ap_",
    "led_",
)


def is_blacklisted_indicator_light(entity_id: str, friendly_name: str = "") -> bool:
    """Return True if a light entity is an indicator/status/AP LED rather than ambient lighting."""
    eid = str(entity_id or "").strip().lower()
    if not eid:
        return True
    obj_id = eid.split(".", 1)[-1]
    fname = str(friendly_name or "").strip().lower()

    if any(obj_id.startswith(pref) for pref in _INDICATOR_LED_PREFIXES):
        return True
    if any(tok in obj_id for tok in _INDICATOR_LED_SUBSTRINGS):
        return True
    if obj_id.endswith("_indicator") or obj_id.endswith("_status"):
        return True
    if fname and any(tok in fname for tok in ("status led", "indicator led", "power led", "ap led", "backlight")):
        return True
    return False


def filter_room_lights(
    light_entities: list[str],
    hass: Any | None = None,
) -> list[str]:
    """Filter out indicator LEDs and non-light entities, preserving order and deduplicating."""
    filtered: list[str] = []
    seen: set[str] = set()
    states = getattr(hass, "states", None) if hass is not None else None
    for raw_eid in light_entities or []:
        eid = str(raw_eid or "").strip()
        if not eid or eid in seen or not eid.startswith("light."):
            continue
        fname = ""
        if states is not None and hasattr(states, "get"):
            st = states.get(eid)
            if st is not None:
                fname = str((st.attributes or {}).get("friendly_name") or "")
        if is_blacklisted_indicator_light(eid, fname):
            continue
        seen.add(eid)
        filtered.append(eid)
    return filtered


def _slugify_trigger_id(raw: str, fallback: str) -> str:
    slug = re.sub(r"[^a-z0-9_]+", "_", str(raw or "").strip().lower()).strip("_")
    return slug or fallback


def _normalize_trigger(trig: dict[str, Any], idx: int) -> dict[str, Any]:
    """Normalize a single trigger dict to HA 2026 syntax (`trigger:` instead of `platform:`)."""
    out = copy.deepcopy(trig)
    if "platform" in out and "trigger" not in out:
        out["trigger"] = out.pop("platform")
    elif "platform" in out and "trigger" in out:
        out.pop("platform", None)

    if not out.get("id"):
        t_type = str(out.get("trigger") or "event")
        to_val = out.get("to")
        if isinstance(to_val, str) and to_val.strip():
            out["id"] = _slugify_trigger_id(f"{t_type}_{to_val}", f"trigger_{idx + 1}")
        else:
            out["id"] = f"trigger_{idx + 1}"

    # Canonical key order: id, trigger, ...rest
    ordered: dict[str, Any] = {}
    ordered["id"] = str(out.pop("id"))
    if "trigger" in out:
        ordered["trigger"] = out.pop("trigger")
    ordered.update(out)
    return ordered


def _normalize_action(act: dict[str, Any]) -> dict[str, Any]:
    """Recursively normalize an action dict to HA 2026 syntax (`action:` instead of `service:`)."""
    out = copy.deepcopy(act)
    if "service" in out and "action" not in out:
        out["action"] = out.pop("service")
    elif "service" in out and "action" in out:
        out.pop("service", None)

    # Recursively normalize nested sequences
    if isinstance(out.get("choose"), list):
        new_choose = []
        for branch in out["choose"]:
            if isinstance(branch, dict):
                b_copy = copy.deepcopy(branch)
                if isinstance(b_copy.get("sequence"), list):
                    b_copy["sequence"] = [
                        _normalize_action(a) if isinstance(a, dict) else a
                        for a in b_copy["sequence"]
                    ]
                new_choose.append(b_copy)
            else:
                new_choose.append(branch)
        out["choose"] = new_choose

    for seq_key in ("default", "then", "else", "sequence", "parallel"):
        if isinstance(out.get(seq_key), list):
            out[seq_key] = [
                _normalize_action(a) if isinstance(a, dict) else a
                for a in out[seq_key]
            ]

    if isinstance(out.get("repeat"), dict) and isinstance(out["repeat"].get("sequence"), list):
        out["repeat"]["sequence"] = [
            _normalize_action(a) if isinstance(a, dict) else a
            for a in out["repeat"]["sequence"]
        ]

    # Put `action` first when present
    if "action" in out:
        ordered: dict[str, Any] = {"action": out.pop("action")}
        ordered.update(out)
        return ordered
    return out


def normalize_ha_2026_automation(
    config: dict[str, Any],
    default_mode: str = "restart",
) -> dict[str, Any]:
    """Normalize any automation dict into strict Home Assistant 2026 YAML schema."""
    raw = copy.deepcopy(config or {})

    raw_triggers = raw.pop("triggers", None)
    if raw_triggers is None:
        raw_triggers = raw.pop("trigger", [])
    else:
        raw.pop("trigger", None)
    if isinstance(raw_triggers, dict):
        raw_triggers = [raw_triggers]
    triggers = [
        _normalize_trigger(t, idx) if isinstance(t, dict) else t
        for idx, t in enumerate(raw_triggers or [])
    ]

    raw_conditions = raw.pop("conditions", None)
    if raw_conditions is None:
        raw_conditions = raw.pop("condition", [])
    else:
        raw.pop("condition", None)
    if isinstance(raw_conditions, dict):
        raw_conditions = [raw_conditions]
    conditions = list(raw_conditions or [])

    raw_actions = raw.pop("actions", None)
    if raw_actions is None:
        raw_actions = raw.pop("action", [])
    else:
        raw.pop("action", None)
    if isinstance(raw_actions, dict):
        raw_actions = [raw_actions]
    actions = [
        _normalize_action(a) if isinstance(a, dict) else a
        for a in (raw_actions or [])
    ]

    mode = str(raw.pop("mode", default_mode) or default_mode).strip().lower()
    if mode not in VALID_AUTOMATION_MODES:
        mode = default_mode if default_mode in VALID_AUTOMATION_MODES else "restart"

    alias = str(raw.pop("alias", "Otis Automation")).strip() or "Otis Automation"
    description = str(raw.pop("description", "")).strip()

    normalized: dict[str, Any] = {
        "alias": alias,
        "description": description,
        "triggers": triggers,
        "conditions": conditions,
        "actions": actions,
        "mode": mode,
    }
    if mode in ("queued", "parallel"):
        max_runs = raw.pop("max", 10)
        normalized["max"] = int(max_runs) if isinstance(max_runs, int) and max_runs > 0 else 10

    # Preserve any explicit variables or trace metadata without legacy keys
    for extra_key in ("variables", "trace"):
        if extra_key in raw:
            normalized[extra_key] = raw.pop(extra_key)

    return normalized


def dump_ha_2026_yaml(config: dict[str, Any], default_mode: str = "restart") -> str:
    """Normalize and serialize an automation dict to clean HA 2026 YAML with zero aliases/anchors."""
    normalized = normalize_ha_2026_automation(config, default_mode=default_mode)
    dumper = SafeNoAliasDumper if SafeNoAliasDumper is not None else yaml.SafeDumper
    return yaml.dump(
        normalized,
        Dumper=dumper,
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
    ).strip()


def discover_home_guards_and_routers(hass: Any | None) -> dict[str, Any]:
    """Dynamically discover sun, house-mode guards, and user router scripts from Home Assistant."""
    result: dict[str, Any] = {
        "has_sun": False,
        "house_mode_entity": None,
        "guest_mode_entity": None,
        "notify_router": None,
        "otis_notify": None,
        "smooth_brightness_ramp": None,
        "media_router": None,
    }
    if hass is None:
        return result

    states = getattr(hass, "states", None)
    services = getattr(hass, "services", None)

    def _has_script(script_name: str) -> bool:
        if services is not None and hasattr(services, "has_service"):
            try:
                if services.has_service("script", script_name):
                    return True
            except Exception:
                pass
        if states is not None and hasattr(states, "get"):
            try:
                if states.get(f"script.{script_name}") is not None:
                    return True
            except Exception:
                pass
        return False

    if _has_script("notify_router"):
        result["notify_router"] = "script.notify_router"
    if services is not None and hasattr(services, "has_service"):
        try:
            if services.has_service("otis_ai", "notify"):
                result["otis_notify"] = "otis_ai.notify"
        except Exception:
            pass
    if _has_script("smooth_brightness_ramp"):
        result["smooth_brightness_ramp"] = "script.smooth_brightness_ramp"
    if _has_script("media_router"):
        result["media_router"] = "script.media_router"

    if states is not None and hasattr(states, "get"):
        try:
            if states.get("sun.sun") is not None:
                result["has_sun"] = True
        except Exception:
            pass

    if states is not None and hasattr(states, "async_all"):
        try:
            for st in states.async_all():
                eid = str(getattr(st, "entity_id", "") or "").lower()
                if not result["house_mode_entity"] and eid.startswith(("input_select.", "select.")) and (
                    "house_mode" in eid or "home_mode" in eid
                ):
                    result["house_mode_entity"] = st.entity_id
                if not result["guest_mode_entity"] and eid.startswith(("input_boolean.", "switch.")) and (
                    "guest_mode" in eid or "vacation_mode" in eid
                ):
                    result["guest_mode_entity"] = st.entity_id
        except Exception:
            pass

    return result


def build_state_guard_condition(
    entity_ids: str | list[str],
    expected_state: str,
    *,
    attribute: str | None = None,
) -> dict[str, Any]:
    """Create a state-guard condition so actions never fire redundantly."""
    cond: dict[str, Any] = {
        "condition": "state",
        "entity_id": entity_ids if isinstance(entity_ids, str) else list(entity_ids),
        "state": expected_state,
    }
    if attribute:
        cond["attribute"] = attribute
    return cond


def build_sun_elevation_guard(below: float = 5.0) -> dict[str, Any]:
    """Create a sun-elevation guard condition for ambient lighting."""
    return {
        "condition": "numeric_state",
        "entity_id": "sun.sun",
        "attribute": "elevation",
        "below": below,
    }


def build_house_mode_guard(
    house_mode_entity: str,
    blocked_modes: tuple[str, ...] = ("Away", "Vacation", "Sleep"),
) -> dict[str, Any]:
    """Create a `not` house-mode guard preventing triggers during Away/Vacation/Sleep."""
    return {
        "condition": "not",
        "conditions": [
            {
                "condition": "state",
                "entity_id": house_mode_entity,
                "state": list(blocked_modes),
            }
        ],
    }


class AutomationArchitect:
    """Professional Home Assistant 2026 Multi-Trigger Router Automation Architect."""

    def __init__(self, hass: Any | None = None) -> None:
        """Initialize the Automation Architect."""
        self.hass = hass

    def discover(self) -> dict[str, Any]:
        """Discover available sun, house-mode, and user router scripts."""
        return discover_home_guards_and_routers(self.hass)

    def build_multi_trigger_router(
        self,
        *,
        alias: str,
        description: str,
        triggers: list[dict[str, Any]],
        branches: list[dict[str, Any]],
        global_conditions: list[dict[str, Any]] | None = None,
        mode: str = "restart",
        max_runs: int = 10,
    ) -> dict[str, Any]:
        """Build an `id:`-tagged multi-trigger `choose:` router automation."""
        choose_branches: list[dict[str, Any]] = []
        for br in branches:
            trig_id = str(br.get("trigger_id") or "").strip()
            br_conds: list[dict[str, Any]] = []
            if trig_id:
                br_conds.append({"condition": "trigger", "id": trig_id})
            for extra_c in br.get("conditions") or []:
                br_conds.append(copy.deepcopy(extra_c))
            choose_branches.append({
                "conditions": br_conds,
                "sequence": list(br.get("sequence") or []),
            })

        cfg: dict[str, Any] = {
            "alias": alias,
            "description": description,
            "triggers": triggers,
            "conditions": list(global_conditions or []),
            "actions": [{"choose": choose_branches}],
            "mode": mode,
        }
        if mode in ("queued", "parallel"):
            cfg["max"] = max_runs
        return normalize_ha_2026_automation(cfg, default_mode=mode)

    def build_presence_lighting_router(
        self,
        *,
        room_name: str,
        presence_entities: list[str],
        light_entities: list[str],
        vacancy_minutes: int = 5,
        sun_below_elevation: float | None = 5.0,
        brightness_pct: int = 85,
        include_house_mode_guard: bool = True,
    ) -> dict[str, Any]:
        """Build a multi-trigger occupancy lighting router with LED blacklist, sun/house-mode & state guards."""
        clean_lights = filter_room_lights(light_entities, self.hass)
        if not clean_lights:
            raise ValueError(f"No eligible ambient light entities found for {room_name} after filtering indicator LEDs.")
        clean_presence = [str(p).strip() for p in (presence_entities or []) if str(p).strip()]
        if not clean_presence:
            raise ValueError(f"At least one presence entity is required for {room_name}.")

        env = self.discover()
        triggers: list[dict[str, Any]] = [
            {
                "id": "occupied",
                "trigger": "state",
                "entity_id": clean_presence if len(clean_presence) > 1 else clean_presence[0],
                "to": "on",
            },
            {
                "id": "vacant",
                "trigger": "state",
                "entity_id": clean_presence if len(clean_presence) > 1 else clean_presence[0],
                "to": "off",
                "for": {"minutes": max(1, int(vacancy_minutes))},
            },
        ]

        on_conditions: list[dict[str, Any]] = [
            build_state_guard_condition(clean_lights[0] if len(clean_lights) == 1 else clean_lights, "off"),
        ]
        if sun_below_elevation is not None and (env["has_sun"] or self.hass is None):
            on_conditions.append(build_sun_elevation_guard(below=sun_below_elevation))
        if include_house_mode_guard and env["house_mode_entity"]:
            on_conditions.append(build_house_mode_guard(env["house_mode_entity"]))

        if env["smooth_brightness_ramp"]:
            on_action: dict[str, Any] = {
                "action": env["smooth_brightness_ramp"],
                "data": {
                    "target_lights": list(clean_lights),
                    "brightness_pct": brightness_pct,
                    "duration_seconds": 3,
                },
            }
        else:
            on_action = {
                "action": "light.turn_on",
                "target": {"entity_id": list(clean_lights)},
                "data": {"brightness_pct": brightness_pct, "transition": 2},
            }

        off_conditions: list[dict[str, Any]] = [
            build_state_guard_condition(clean_lights[0] if len(clean_lights) == 1 else clean_lights, "on"),
        ]
        off_action: dict[str, Any] = {
            "action": "light.turn_off",
            "target": {"entity_id": list(clean_lights)},
            "data": {"transition": 3},
        }

        return self.build_multi_trigger_router(
            alias=f"Otis: {room_name} Presence Lighting Router",
            description=(
                f"Multi-trigger occupancy lighting router for {room_name} with state guards, "
                "sun-elevation protection, and indicator LED exclusion."
            ),
            triggers=triggers,
            branches=[
                {"trigger_id": "occupied", "conditions": on_conditions, "sequence": [on_action]},
                {"trigger_id": "vacant", "conditions": off_conditions, "sequence": [off_action]},
            ],
            mode="restart",
        )

    def build_spatial_migration_router(
        self,
        *,
        source_area: str,
        target_area: str,
        migration_sensor_eid: str = "sensor.otis_spatial_migration",
        target_lights: list[str] | None = None,
        source_lights: list[str] | None = None,
        min_confidence: float = 0.65,
        sun_below_elevation: float | None = 5.0,
    ) -> dict[str, Any]:
        """Build a spatial migration automation with explicit from_area/to_area attribute conditions."""
        src_slug = str(source_area or "").strip().lower().replace(" ", "_")
        tgt_slug = str(target_area or "").strip().lower().replace(" ", "_")
        clean_target_lights = filter_room_lights(target_lights or [], self.hass)
        clean_source_lights = filter_room_lights(source_lights or [], self.hass)
        env = self.discover()

        triggers = [
            {
                "id": "spatial_migration_detected",
                "trigger": "state",
                "entity_id": migration_sensor_eid,
            }
        ]

        conditions: list[dict[str, Any]] = [
            {
                "condition": "state",
                "entity_id": migration_sensor_eid,
                "attribute": "from_area",
                "state": src_slug,
            },
            {
                "condition": "state",
                "entity_id": migration_sensor_eid,
                "attribute": "to_area",
                "state": tgt_slug,
            },
            {
                "condition": "numeric_state",
                "entity_id": migration_sensor_eid,
                "attribute": "confidence",
                "above": min_confidence,
            },
        ]
        if env["house_mode_entity"]:
            conditions.append(build_house_mode_guard(env["house_mode_entity"]))

        sequence: list[dict[str, Any]] = []
        if clean_target_lights:
            target_conds: list[dict[str, Any]] = [
                build_state_guard_condition(
                    clean_target_lights[0] if len(clean_target_lights) == 1 else clean_target_lights,
                    "off",
                )
            ]
            if sun_below_elevation is not None and (env["has_sun"] or self.hass is None):
                target_conds.append(build_sun_elevation_guard(below=sun_below_elevation))
            turn_on_act = (
                {
                    "action": env["smooth_brightness_ramp"],
                    "data": {"target_lights": list(clean_target_lights), "brightness_pct": 80, "duration_seconds": 3},
                }
                if env["smooth_brightness_ramp"]
                else {
                    "action": "light.turn_on",
                    "target": {"entity_id": list(clean_target_lights)},
                    "data": {"brightness_pct": 80, "transition": 2},
                }
            )
            sequence.append({"if": target_conds, "then": [turn_on_act]})

        if clean_source_lights:
            sequence.append({
                "if": [
                    build_state_guard_condition(
                        clean_source_lights[0] if len(clean_source_lights) == 1 else clean_source_lights,
                        "on",
                    )
                ],
                "then": [
                    {
                        "action": "light.turn_off",
                        "target": {"entity_id": list(clean_source_lights)},
                        "data": {"transition": 4},
                    }
                ],
            })

        if not sequence:
            notify_action_name = env["notify_router"] or env["otis_notify"] or "persistent_notification.create"
            notify_data: dict[str, Any] = {
                "title": f"Spatial Migration: {source_area} -> {target_area}",
                "message": f"Detected movement from {source_area} to {target_area}.",
            }
            if notify_action_name == "otis_ai.notify":
                notify_data["area"] = target_area
                notify_data["severity"] = "info"
                notify_data["icon"] = "motion"
            sequence.append({
                "action": notify_action_name,
                "data": notify_data,
            })

        return self.build_multi_trigger_router(
            alias=f"Otis Spatial Migration: {source_area.title()} to {target_area.title()}",
            description=(
                f"Coordinates lighting and room preconditioning when transitioning from "
                f"{source_area} to {target_area} (verified via from_area/to_area attributes)."
            ),
            triggers=triggers,
            branches=[{"trigger_id": "spatial_migration_detected", "conditions": conditions, "sequence": sequence}],
            mode="queued",
            max_runs=10,
        )

    def build_notification_router_automation(
        self,
        *,
        alias: str,
        description: str,
        triggers: list[dict[str, Any]],
        title: str,
        message: str,
        conditions: list[dict[str, Any]] | None = None,
        severity: str = "normal",
        area: str | None = None,
        icon: str | None = None,
        camera_entity_id: str | None = None,
        metric: str | None = None,
        tag: str | None = None,
        prefer_otis_notify: bool = False,
    ) -> dict[str, Any]:
        """Build a notification automation targeting script.notify_router, otis_ai.notify, or persistent_notification."""
        env = self.discover()
        use_otis = prefer_otis_notify or (not env["notify_router"] and bool(env.get("otis_notify")))
        if env["notify_router"] and not prefer_otis_notify:
            notify_action: dict[str, Any] = {
                "action": env["notify_router"],
                "data": {
                    "title": title,
                    "message": message,
                    "severity": severity,
                },
            }
        elif use_otis:
            otis_data: dict[str, Any] = {
                "title": title,
                "message": message,
                "severity": "info" if severity == "normal" else severity,
            }
            if area:
                otis_data["area"] = area
            if icon:
                otis_data["icon"] = icon
            if camera_entity_id:
                otis_data["camera_entity_id"] = camera_entity_id
            if metric:
                otis_data["metric"] = metric
            if tag:
                otis_data["tag"] = tag
            notify_action = {
                "action": "otis_ai.notify",
                "data": otis_data,
            }
        else:
            notify_action = {
                "action": "persistent_notification.create",
                "data": {
                    "title": title,
                    "message": message,
                },
            }

        norm_triggers = [
            _normalize_trigger(t, idx) for idx, t in enumerate(triggers or [])
        ]
        branches = [
            {
                "trigger_id": t["id"],
                "conditions": list(conditions or []),
                "sequence": [notify_action],
            }
            for t in norm_triggers
        ]
        return self.build_multi_trigger_router(
            alias=alias,
            description=description,
            triggers=norm_triggers,
            branches=branches,
            mode="queued",
            max_runs=10,
        )

    def build_habit_routine_router(
        self,
        *,
        alias: str,
        description: str,
        trigger_time: str,
        entity_ids: list[str],
        action_name: str,
        expected_prior_state: str | None = None,
        data: dict[str, Any] | None = None,
        include_house_mode_guard: bool = True,
    ) -> dict[str, Any]:
        """Build a scheduled habit routine automation with state and house-mode guards."""
        clean_eids = [str(e).strip() for e in (entity_ids or []) if str(e).strip()]
        if action_name.startswith("light."):
            clean_eids = filter_room_lights(clean_eids, self.hass)
        if not clean_eids:
            raise ValueError("No eligible target entities for habit routine automation.")

        env = self.discover()
        branch_conds: list[dict[str, Any]] = []
        if expected_prior_state:
            branch_conds.append(
                build_state_guard_condition(
                    clean_eids[0] if len(clean_eids) == 1 else clean_eids,
                    expected_prior_state,
                )
            )
        if include_house_mode_guard and env["house_mode_entity"]:
            branch_conds.append(build_house_mode_guard(env["house_mode_entity"]))

        act_payload: dict[str, Any] = {
            "action": action_name,
            "target": {"entity_id": list(clean_eids)},
        }
        if data:
            act_payload["data"] = copy.deepcopy(data)

        return self.build_multi_trigger_router(
            alias=alias,
            description=description,
            triggers=[{"id": "scheduled_habit", "trigger": "time", "at": trigger_time}],
            branches=[{"trigger_id": "scheduled_habit", "conditions": branch_conds, "sequence": [act_payload]}],
            mode="single",
        )

    def to_yaml(self, config: dict[str, Any], default_mode: str = "restart") -> str:
        """Serialize an automation config dict to HA 2026 YAML with zero anchors."""
        return dump_ha_2026_yaml(config, default_mode=default_mode)


def upgrade_proactive_automation_payload(
    hass: Any | None,
    payload: dict[str, Any],
    *,
    default_mode: str = "restart",
    prefer_otis_notify: bool = False,
    area: str | None = None,
) -> dict[str, Any]:
    """Upgrade any automation payload to HA 2026 syntax, filtering LEDs and wiring discovered user router scripts."""
    normalized = normalize_ha_2026_automation(payload, default_mode=default_mode)
    env = discover_home_guards_and_routers(hass)
    notify_router = env.get("notify_router")
    otis_notify = "otis_ai.notify" if (prefer_otis_notify or env.get("otis_notify")) else None
    smooth_ramp = env.get("smooth_brightness_ramp")

    def _upgrade_actions(actions_list: Any) -> Any:
        if not isinstance(actions_list, list):
            return actions_list
        upgraded: list[Any] = []
        for act in actions_list:
            if not isinstance(act, dict):
                upgraded.append(act)
                continue
            a = copy.deepcopy(act)
            act_name = str(a.get("action") or "").strip().lower()

            # 1. Filter blacklisted indicator LEDs from light.* action targets
            if act_name.startswith("light."):
                tgt = a.get("target")
                if isinstance(tgt, dict) and "entity_id" in tgt:
                    raw_eids = tgt["entity_id"]
                    eids_list = [raw_eids] if isinstance(raw_eids, str) else list(raw_eids or [])
                    cleaned_lights = filter_room_lights(eids_list, hass)
                    if cleaned_lights:
                        tgt["entity_id"] = cleaned_lights[0] if (isinstance(raw_eids, str) and len(cleaned_lights) == 1) else cleaned_lights
                # Upgrade light.turn_on to discovered script.smooth_brightness_ramp when brightness_pct is present
                if act_name == "light.turn_on" and smooth_ramp and isinstance(tgt, dict) and tgt.get("entity_id"):
                    raw_eids = tgt["entity_id"]
                    light_list = [raw_eids] if isinstance(raw_eids, str) else list(raw_eids)
                    data = dict(a.get("data") or {})
                    if "brightness_pct" in data:
                        a = {
                            "action": smooth_ramp,
                            "data": {
                                "target_lights": light_list,
                                "brightness_pct": data.get("brightness_pct", 80),
                                "duration_seconds": data.get("transition", 3),
                            },
                        }

            # 2. Route legacy persistent_notification / notify.* calls through script.notify_router or otis_ai.notify
            elif (
                act_name == "persistent_notification.create"
                or (otis_notify and (act_name == "notify.notify" or act_name.startswith("notify.mobile_app_")))
            ) and (notify_router or otis_notify):
                data = dict(a.get("data") or {})
                target_notify = otis_notify if (prefer_otis_notify or not notify_router) else notify_router
                if target_notify == "otis_ai.notify":
                    nested_data = data.get("data") if isinstance(data.get("data"), dict) else {}
                    new_data: dict[str, Any] = {
                        "title": data.get("title", "Otis AI Alert"),
                        "message": data.get("message", ""),
                        "severity": "info",
                    }
                    if area:
                        new_data["area"] = area
                    if nested_data.get("tag"):
                        new_data["tag"] = str(nested_data["tag"])
                    if act_name.startswith("notify.mobile_app_"):
                        new_data["targets"] = [act_name]
                    a = {"action": "otis_ai.notify", "data": new_data}
                else:
                    a = {
                        "action": notify_router,
                        "data": {
                            "title": data.get("title", "Otis AI Alert"),
                            "message": data.get("message", ""),
                        },
                    }

            # 3. Recurse into nested sequences
            if isinstance(a.get("choose"), list):
                for br in a["choose"]:
                    if isinstance(br, dict) and isinstance(br.get("sequence"), list):
                        br["sequence"] = _upgrade_actions(br["sequence"])
            for sub_key in ("default", "then", "else", "sequence", "parallel"):
                if isinstance(a.get(sub_key), list):
                    a[sub_key] = _upgrade_actions(a[sub_key])
            if isinstance(a.get("repeat"), dict) and isinstance(a["repeat"].get("sequence"), list):
                a["repeat"]["sequence"] = _upgrade_actions(a["repeat"]["sequence"])

            upgraded.append(a)
        return upgraded

    normalized["actions"] = _upgrade_actions(normalized.get("actions"))
    return normalized


def upgrade_notify_calls_surgically(
    auto_dict: dict[str, Any],
    *,
    area: str | None = None,
    area_registry: dict[str, str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Surgically replace ONLY legacy notify.* / persistent_notification.create calls with otis_ai.notify.

    Preserves every other key, trigger, condition, mode, light target, template, and action
    in the existing automation completely untouched. When ``area_registry`` (phrase -> canonical
    HA area_id slug) is provided, area inference is performed per notification call/branch so
    multi-branch automations never stamp one branch's room onto unrelated notifications.
    """
    upgraded = copy.deepcopy(auto_dict)
    changes: list[dict[str, Any]] = []

    # Pre-sort area phrases longest-first so "laundry room" matches "laundry_room" cleanly.
    sorted_areas: list[tuple[str, str]] = []
    if area_registry:
        sorted_areas = sorted(
            ((str(k).strip().lower(), str(v).strip()) for k, v in area_registry.items() if k and v),
            key=lambda kv: len(kv[0]),
            reverse=True,
        )

    def _match_area_in_text(text: str) -> str | None:
        if not text or not sorted_areas:
            return None
        hay = text.lower()
        for phrase, slug in sorted_areas:
            if re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", hay):
                return slug
        return None

    def _resolve_area(orig_data: dict[str, Any], branch_ctx: str) -> str | None:
        explicit = str(orig_data.get("area") or "").strip()
        if explicit:
            # Normalize explicit area against HA registry if possible
            return _match_area_in_text(explicit) or explicit
        step_text = " ".join(
            str(orig_data.get(k) or "")
            for k in ("title", "message", "tag", "url")
        )
        matched = _match_area_in_text(step_text)
        if matched:
            return matched
        if branch_ctx:
            matched_branch = _match_area_in_text(branch_ctx)
            if matched_branch:
                return matched_branch
        return area

    def _transform_step(step: Any, branch_ctx: str = "") -> Any:
        if not isinstance(step, dict):
            return step
        if step.get("enabled") is False:
            return step
        key_name = "action" if "action" in step else ("service" if "service" in step else None)
        if key_name:
            call_name = str(step.get(key_name) or "").strip().lower()
            is_notify_router = call_name == "script.notify_router" or (
                call_name.startswith("script.") and "notify_router" in call_name
            )
            if (
                call_name == "persistent_notification.create"
                or call_name == "notify.notify"
                or call_name.startswith("notify.mobile_app_")
                or is_notify_router
            ):
                orig_data = dict(step.get("data") or {})
                nested = orig_data.get("data") if isinstance(orig_data.get("data"), dict) else {}

                # Never convert Companion App device commands (command_*, clear_notification, etc.)
                raw_msg_str = str(orig_data.get("message") or "").strip().lower()
                if (
                    raw_msg_str.startswith("command_")
                    or raw_msg_str in ("clear_notification", "request_location_update")
                    or "command" in nested
                ):
                    return step

                raw_sev = str(orig_data.get("severity") or "").strip().lower()
                raw_prof = str(orig_data.get("profile") or "").strip().lower()
                if raw_sev in ("warning", "critical", "emergency", "success"):
                    sev_val = raw_sev
                elif raw_prof in ("critical", "emergency"):
                    sev_val = "critical"
                else:
                    sev_val = "auto" if is_notify_router else "info"

                new_data: dict[str, Any] = {
                    "title": orig_data.get("title", "Otis AI Alert"),
                    "message": orig_data.get("message", ""),
                    "severity": sev_val,
                }
                step_area = _resolve_area(orig_data, branch_ctx)
                if step_area:
                    new_data["area"] = step_area
                raw_tag = orig_data.get("tag") or nested.get("tag")
                if raw_tag:
                    new_data["tag"] = str(raw_tag)

                # Preserve cooldown_seconds -> dedup_seconds and respect_quiet_hours
                if "cooldown_seconds" in orig_data and orig_data["cooldown_seconds"] is not None:
                    new_data["dedup_seconds"] = orig_data["cooldown_seconds"]
                if "respect_quiet_hours" in orig_data and orig_data["respect_quiet_hours"] is not None:
                    new_data["respect_quiet_hours"] = orig_data["respect_quiet_hours"]

                # Map legacy profile / target -> audience or targets
                if raw_prof:
                    if raw_prof in ("admin", "admins", "system", "tech", "ops", "maintenance"):
                        new_data["audience"] = "admins"
                    elif raw_prof in ("home", "present"):
                        new_data["audience"] = "home"
                    elif raw_prof in ("all", "everyone", "household", "family"):
                        new_data["audience"] = "everyone"
                    elif raw_prof not in ("critical", "emergency", "default", "auto"):
                        new_data["audience"] = raw_prof
                if "target" in orig_data and orig_data["target"]:
                    raw_tgt = orig_data["target"]
                    if isinstance(raw_tgt, list):
                        new_data["targets"] = raw_tgt
                    elif isinstance(raw_tgt, str):
                        if raw_tgt.strip().lower().startswith("notify."):
                            new_data["targets"] = [raw_tgt.strip()]
                        elif "audience" not in new_data:
                            new_data["audience"] = raw_tgt.strip()

                # Preserve camera entity if passed via image
                raw_img = str(orig_data.get("image") or "").strip()
                if raw_img.startswith("camera."):
                    new_data["camera_entity_id"] = raw_img

                if is_notify_router:
                    announce_val = orig_data.get("announce", orig_data.get("audio"))
                    if announce_val is False:
                        new_data["tts"] = "never"
                    elif announce_val is True:
                        new_data["tts"] = "always"
                elif call_name.startswith("notify.mobile_app_") and "targets" not in new_data:
                    new_data["targets"] = [call_name]

                new_step = dict(step)
                new_step[key_name] = "otis_ai.notify"
                new_step["data"] = new_data
                changes.append({"before": call_name, "after": "otis_ai.notify"})
                return new_step

        # Recurse into nested action containers without altering structure or sibling keys
        if isinstance(step.get("choose"), list):
            for branch in step["choose"]:
                if isinstance(branch, dict) and isinstance(branch.get("sequence"), list):
                    b_ctx = " ".join(
                        str(x)
                        for x in (branch.get("alias") or "", branch.get("conditions") or "")
                    )
                    branch["sequence"] = [_transform_step(s, b_ctx or branch_ctx) for s in branch["sequence"]]
        for sub_key in ("default", "then", "else", "sequence", "parallel"):
            if isinstance(step.get(sub_key), list):
                step[sub_key] = [_transform_step(s, branch_ctx) for s in step[sub_key]]
        if isinstance(step.get("repeat"), dict) and isinstance(step["repeat"].get("sequence"), list):
            step["repeat"]["sequence"] = [_transform_step(s, branch_ctx) for s in step["repeat"]["sequence"]]
        return step

    for act_key in ("actions", "action"):
        if isinstance(upgraded.get(act_key), list):
            upgraded[act_key] = [_transform_step(s) for s in upgraded[act_key]]
        elif isinstance(upgraded.get(act_key), dict):
            upgraded[act_key] = _transform_step(upgraded[act_key])

    return upgraded, changes


def dump_raw_yaml(config: dict[str, Any]) -> str:
    """Serialize an automation dict verbatim without normalizing keys or emitting YAML anchors."""
    return yaml.dump(config, Dumper=SafeNoAliasDumper, sort_keys=False, allow_unicode=True).strip()


def validate_ha_2026_automation(config_or_yaml: dict[str, Any] | str) -> list[str]:
    """Validate an automation dict or YAML string against HA 2026 standards; returns list of issues."""
    issues: list[str] = []
    if isinstance(config_or_yaml, str):
        if "&id0" in config_or_yaml or "*id0" in config_or_yaml:
            issues.append("YAML contains alias/anchor tokens (&id001 / *id001).")
        try:
            data = yaml.safe_load(config_or_yaml)
        except Exception as err:
            return [f"Invalid YAML syntax: {err}"]
    else:
        data = config_or_yaml

    if not isinstance(data, dict):
        return ["Automation root must be a YAML mapping."]

    for legacy_top in ("trigger", "condition", "action"):
        if legacy_top in data:
            issues.append(f"Legacy top-level key '{legacy_top}:' found; use plural '{legacy_top}s:'.")

    for req_key in ("alias", "triggers", "actions"):
        if req_key not in data:
            issues.append(f"Missing required key '{req_key}'.")

    mode = data.get("mode")
    if mode not in VALID_AUTOMATION_MODES:
        issues.append(f"Invalid or missing mode '{mode}'.")

    triggers = data.get("triggers") or []
    if isinstance(triggers, list):
        for idx, t in enumerate(triggers):
            if isinstance(t, dict):
                if "platform" in t:
                    issues.append(f"Trigger #{idx + 1} uses legacy 'platform:' instead of 'trigger:'.")
                if len(triggers) > 1 and not t.get("id"):
                    issues.append(f"Multi-trigger #{idx + 1} is missing an 'id:' tag.")

    def _scan_actions(actions_list: Any) -> None:
        if not isinstance(actions_list, list):
            return
        for a in actions_list:
            if not isinstance(a, dict):
                continue
            if "service" in a:
                issues.append("Action uses legacy 'service:' instead of 'action:'.")
            # Check for blacklisted indicator LEDs in targets
            tgt = a.get("target") or {}
            eids = tgt.get("entity_id") if isinstance(tgt, dict) else None
            if isinstance(eids, str):
                eids = [eids]
            if isinstance(eids, list):
                for eid in eids:
                    if str(eid).startswith("light.") and is_blacklisted_indicator_light(str(eid)):
                        issues.append(f"Blacklisted indicator LED targeted: {eid}")
            for sub in ("sequence", "default", "then", "else", "parallel"):
                _scan_actions(a.get(sub))
            if isinstance(a.get("choose"), list):
                for br in a["choose"]:
                    if isinstance(br, dict):
                        _scan_actions(br.get("sequence"))
            if isinstance(a.get("repeat"), dict):
                _scan_actions(a["repeat"].get("sequence"))

    _scan_actions(data.get("actions"))
    return issues
