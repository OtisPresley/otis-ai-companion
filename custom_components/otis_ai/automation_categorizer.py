"""HA Native Automation Category Registry & Surgical Best-Practice Converter (Phase 12B).

Provides two HACS-compliant capabilities:
1. **Native Automation Categorizer**: Classifies existing ``automation.*`` entities into
   standardized Home Assistant categories using HA's official ``category_registry`` and
   ``entity_registry`` APIs (zero raw ``.storage`` writes).
2. **Surgical Best-Practice Converter**: Upgrades an existing automation config dict/YAML
   in-place (preserving all unrelated triggers, conditions, templates, delays, and actions):
   - Swaps raw PIR motion sensors (``binary_sensor.*_motion``) to fused
     ``binary_sensor.otis_presence_<area>`` when available.
   - Adds missing ``mode:`` (``restart`` for presence/lighting, ``single`` otherwise).
   - Appends missing ``input_boolean.guest_mode`` / ``input_select.house_mode`` guards
     where appropriate without overwriting existing conditions.
   - Optionally upgrades legacy ``notify.*`` calls via ``upgrade_notify_calls_surgically``.
   Never writes ``automations.yaml`` directly; returns clean copy-pasteable YAML +
   ``/config/automation/edit/<id>`` deep link.
"""
from __future__ import annotations

import copy
import re
from typing import Any

import yaml

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

try:
    from homeassistant.helpers import category_registry as cr
except ImportError:  # pragma: no cover - fallback for stripped test stubs
    cr = None  # type: ignore[assignment]

from .automation_architect import dump_raw_yaml, upgrade_notify_calls_surgically

AUTOMATION_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("Safety & Security", "mdi:shield-home"),
    ("Lighting", "mdi:lightbulb-auto"),
    ("Climate & Comfort", "mdi:thermostat-auto"),
    ("Presence & House Modes", "mdi:home-account"),
    ("Media & Audio", "mdi:speaker-wireless"),
    ("Appliances", "mdi:washing-machine"),
    ("Energy & Power", "mdi:flash"),
    ("Notifications & Alerts", "mdi:bell-ring"),
    ("System & Maintenance", "mdi:cog"),
)
CATEGORY_ICON_BY_NAME: dict[str, str] = dict(AUTOMATION_CATEGORIES)

_PIR_RE = re.compile(r"^binary_sensor\.(?!otis_presence_).*(?:_motion|_pir|_occupancy|_presence)$", re.IGNORECASE)


def _flatten_strings(obj: Any) -> list[str]:
    out: list[str] = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            out.extend(_flatten_strings(v))
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_flatten_strings(item))
    return out


def classify_automation_category(
    entity_id: str,
    *,
    alias: str = "",
    description: str = "",
    raw_config: dict[str, Any] | None = None,
) -> str:
    """Deterministically classify an automation into a canonical HA Automation Category."""
    tokens = [entity_id.lower(), alias.lower(), description.lower()]
    if isinstance(raw_config, dict):
        tokens.extend(s.lower() for s in _flatten_strings(raw_config))
    hay = " ".join(tokens)

    # Order matters: Safety/Security first so hazard alerts never fall into generic Notifications
    if any(
        k in hay
        for k in (
            "alarm_control_panel.", "lock.", "lockup", "_lock", " lock", "deadbolt",
            "smoke", "carbon_monoxide", "water_leak", "leak", "valve.close",
            "perimeter", "intrusion", "security", "siren.", "garage_door",
        )
    ):
        return "Safety & Security"
    if any(k in hay for k in ("climate.", "thermostat", "hvac", "humidifier.", "dehumidifier", "ceiling_fan", "fan.")):
        return "Climate & Comfort"
    if any(k in hay for k in ("light.", "_light", " light", "lighting", "chandelier", "sconce", "lamp", "porch_light", "dusk", "sunset")):
        return "Lighting"
    if any(k in hay for k in ("media_player.", "sonos", "matrix_amp", "apple_tv", "receiver", "speaker", "audio", "quiet_hours")):
        return "Media & Audio"
    if any(k in hay for k in ("washer", "dryer", "dishwasher", "oven", "vacuum.", "lawn_mower.", "appliance", "cycle_complete")):
        return "Appliances"
    if any(k in hay for k in ("solar", "inverter", "tariff", "energy", "peak_load", "load_shed", "ev_charger", "battery_low", "power_draw")):
        return "Energy & Power"
    if any(k in hay for k in ("house_mode", "guest_mode", "person.", "otis_presence_", "arrival", "departure", "away_mode", "night_mode")):
        return "Presence & House Modes"
    if any(k in hay for k in ("otis_ai.notify", "notify.", "persistent_notification.", "alert", "reminder")):
        return "Notifications & Alerts"
    return "System & Maintenance"


SUPPORTED_CATEGORY_SCOPES: tuple[str, ...] = ("automation", "script", "scene")


def _collect_scope_entries(hass: HomeAssistant, ent_reg: Any, scope: str) -> list[tuple[str, Any]]:
    """Collect entity registry entries deterministically for a given HA domain/scope."""
    prefix = f"{scope}."
    entries: list[tuple[str, Any]] = []
    ent_map = getattr(ent_reg, "entities", None)
    if isinstance(ent_map, dict):
        for eid, entry in sorted(ent_map.items()):
            if str(eid).startswith(prefix):
                entries.append((str(eid), entry))
    elif hasattr(hass, "states") and hasattr(hass.states, "async_all"):
        for st in sorted(hass.states.async_all(scope), key=lambda s: str(getattr(s, "entity_id", ""))):
            eid = str(getattr(st, "entity_id", ""))
            entry = ent_reg.async_get(eid) if hasattr(ent_reg, "async_get") else None
            if entry is not None:
                entries.append((eid, entry))
    return entries


def count_uncategorized_items(
    hass: HomeAssistant,
    *,
    scopes: tuple[str, ...] | list[str] = SUPPORTED_CATEGORY_SCOPES,
) -> dict[str, Any]:
    """Count automations, scripts, and scenes lacking a native HA category (read-only)."""
    if er is None or not hasattr(er, "async_get"):
        return {"total": 0, "by_scope": {}}
    try:
        ent_reg = er.async_get(hass)
    except Exception:
        return {"total": 0, "by_scope": {}}

    by_scope: dict[str, int] = {}
    total = 0
    for raw_scope in scopes:
        scope = str(raw_scope or "").strip().lower()
        if scope not in SUPPORTED_CATEGORY_SCOPES:
            continue
        uncat = 0
        for _eid, reg_ent in _collect_scope_entries(hass, ent_reg, scope):
            cur_cats = dict(getattr(reg_ent, "categories", None) or {})
            if not cur_cats.get(scope):
                uncat += 1
        by_scope[scope] = uncat
        total += uncat
    return {"total": total, "by_scope": by_scope}


async def async_categorize_automations(
    hass: HomeAssistant,
    *,
    dry_run: bool = False,
    overwrite_existing: bool = False,
    raw_configs: dict[str, dict[str, Any]] | None = None,
    scopes: tuple[str, ...] | list[str] = SUPPORTED_CATEGORY_SCOPES,
) -> dict[str, Any]:
    """Auto-assign HA native categories across automations, scripts, and scenes via ``category_registry`` + ``entity_registry``."""
    if cr is None:
        return {
            "success": False,
            "error": "Home Assistant category_registry is unavailable in this environment.",
        }

    cat_reg = cr.async_get(hass)
    ent_reg = er.async_get(hass)

    norm_scopes = [
        str(s or "").strip().lower()
        for s in (scopes or SUPPORTED_CATEGORY_SCOPES)
        if str(s or "").strip().lower() in SUPPORTED_CATEGORY_SCOPES
    ] or list(SUPPORTED_CATEGORY_SCOPES)

    categories_created: list[str] = []
    assignments: list[dict[str, Any]] = []
    categorized_count = 0
    skipped_count = 0
    total_automations = 0
    total_items = 0
    by_scope: dict[str, dict[str, int]] = {}

    for scope in norm_scopes:
        existing_cats: dict[str, str] = {}
        try:
            for cat in cat_reg.async_list_categories(scope=scope):
                name = str(getattr(cat, "name", "") or "").strip()
                cid = str(getattr(cat, "category_id", "") or "").strip()
                if name and cid:
                    existing_cats[name.lower()] = cid
        except Exception:
            existing_cats = {}

        scope_entries = _collect_scope_entries(hass, ent_reg, scope)
        if scope == "automation":
            total_automations = len(scope_entries)
        total_items += len(scope_entries)
        scope_categorized = 0
        scope_skipped = 0

        for eid, reg_ent in scope_entries:
            cur_cats = dict(getattr(reg_ent, "categories", None) or {})
            if cur_cats.get(scope) and not overwrite_existing:
                skipped_count += 1
                scope_skipped += 1
                continue

            st = hass.states.get(eid) if hasattr(hass, "states") and hasattr(hass.states, "get") else None
            alias = str((getattr(st, "attributes", None) or {}).get("friendly_name") or getattr(reg_ent, "name", None) or "")
            cfg = (raw_configs or {}).get(eid)
            cat_name = classify_automation_category(eid, alias=alias, raw_config=cfg)
            cat_key = cat_name.lower()

            cat_id = existing_cats.get(cat_key)
            if not cat_id:
                if dry_run:
                    cat_id = f"pending:{re.sub(r'[^a-z0-9]+', '_', cat_key).strip('_')}"
                    existing_cats[cat_key] = cat_id
                    if cat_name not in categories_created:
                        categories_created.append(cat_name)
                else:
                    created = cat_reg.async_create(
                        scope=scope,
                        name=cat_name,
                        icon=CATEGORY_ICON_BY_NAME.get(cat_name, "mdi:tag"),
                    )
                    cat_id = str(getattr(created, "category_id", ""))
                    existing_cats[cat_key] = cat_id
                    if cat_name not in categories_created:
                        categories_created.append(cat_name)

            if not dry_run:
                updated_cats = {**cur_cats, scope: cat_id}
                ent_reg.async_update_entity(eid, categories=updated_cats)

            categorized_count += 1
            scope_categorized += 1
            assignments.append({
                "entity_id": eid,
                "scope": scope,
                "alias": alias or eid,
                "category": cat_name,
                "category_id": cat_id,
            })

        by_scope[scope] = {
            "total": len(scope_entries),
            "categorized": scope_categorized,
            "skipped": scope_skipped,
        }

    return {
        "success": True,
        "dry_run": dry_run,
        "scopes_processed": norm_scopes,
        "total_automations": total_automations,
        "total_items": total_items,
        "categorized_count": categorized_count,
        "skipped_already_categorized": skipped_count,
        "by_scope": by_scope,
        "categories_created": categories_created,
        "assignments": assignments,
    }


def _discover_presence_and_guards(hass: HomeAssistant | None) -> tuple[dict[str, str], dict[str, bool]]:
    """Build ``(area_slug -> otis_presence_eid, available_guards)`` from live HA states."""
    presence_by_slug: dict[str, str] = {}
    guards = {"guest_mode": False, "house_mode": False}
    if hass is None or not hasattr(hass, "states") or not hasattr(hass.states, "async_all"):
        return presence_by_slug, guards
    for st in hass.states.async_all():
        eid = str(getattr(st, "entity_id", "") or "")
        if eid.startswith("binary_sensor.otis_presence_"):
            slug = eid.removeprefix("binary_sensor.otis_presence_").lower()
            if slug:
                presence_by_slug[slug] = eid
        elif eid == "input_boolean.guest_mode":
            guards["guest_mode"] = True
        elif eid == "input_select.house_mode":
            guards["house_mode"] = True
    return presence_by_slug, guards


def _match_otis_presence(pir_eid: str, presence_by_slug: dict[str, str]) -> str | None:
    """Match a raw PIR entity_id to a fused ``binary_sensor.otis_presence_<area>`` if present."""
    if not _PIR_RE.match(pir_eid):
        return None
    obj = pir_eid.split(".", 1)[-1].lower()
    # Match longest area slug first (e.g., master_bathroom before master)
    for slug in sorted(presence_by_slug.keys(), key=len, reverse=True):
        if slug in obj:
            return presence_by_slug[slug]
    return None


def upgrade_automation_best_practices_surgically(
    auto_config_or_yaml: dict[str, Any] | str,
    *,
    hass: HomeAssistant | None = None,
    presence_by_slug: dict[str, str] | None = None,
    available_guards: dict[str, bool] | None = None,
    upgrade_pir: bool = True,
    add_mode: bool = True,
    add_guards: bool = True,
    upgrade_notify: bool = False,
) -> dict[str, Any]:
    """Surgically apply HA best-practice upgrades without rewriting unrelated automation logic."""
    if isinstance(auto_config_or_yaml, str):
        parsed = yaml.safe_load(auto_config_or_yaml)
        if not isinstance(parsed, dict):
            return {"success": False, "error": "Automation YAML must parse to a mapping."}
        orig_dict = parsed
    elif isinstance(auto_config_or_yaml, dict):
        orig_dict = auto_config_or_yaml
    else:
        return {"success": False, "error": "Unsupported automation input type."}

    # Blueprint automations get their mode/triggers/conditions from the blueprint itself;
    # injecting top-level mode: or conditions: can override blueprint behavior or cause HA setup errors.
    if "use_blueprint" in orig_dict:
        return {
            "success": True,
            "changed": False,
            "changes": [],
            "upgraded_dict": copy.deepcopy(orig_dict),
            "upgraded_yaml": yaml.safe_dump(orig_dict, sort_keys=False, allow_unicode=True),
        }

    live_presence, live_guards = _discover_presence_and_guards(hass)
    pres_map = presence_by_slug if presence_by_slug is not None else live_presence
    guards_map = available_guards if available_guards is not None else live_guards

    upgraded = copy.deepcopy(orig_dict)
    changes: list[dict[str, Any]] = []

    # 1. Surgical PIR -> binary_sensor.otis_presence_<area> swap in triggers only
    trig_key = "triggers" if "triggers" in upgraded else ("trigger" if "trigger" in upgraded else None)
    if upgrade_pir and trig_key and pres_map:
        raw_trigs = upgraded[trig_key]
        trig_list = raw_trigs if isinstance(raw_trigs, list) else ([raw_trigs] if isinstance(raw_trigs, dict) else [])
        for trig in trig_list:
            if not isinstance(trig, dict) or "entity_id" not in trig:
                continue
            eid_val = trig["entity_id"]
            if isinstance(eid_val, str):
                replacement = _match_otis_presence(eid_val, pres_map)
                if replacement and replacement != eid_val:
                    trig["entity_id"] = replacement
                    changes.append({"kind": "pir_to_otis_presence", "before": eid_val, "after": replacement})
            elif isinstance(eid_val, list):
                new_list: list[str] = []
                for item in eid_val:
                    if isinstance(item, str):
                        replacement = _match_otis_presence(item, pres_map)
                        if replacement and replacement != item:
                            if replacement not in new_list:
                                new_list.append(replacement)
                            changes.append({"kind": "pir_to_otis_presence", "before": item, "after": replacement})
                            continue
                    if item not in new_list:
                        new_list.append(item)
                trig["entity_id"] = new_list

    # 2. Surgical missing mode: insertion
    hay = " ".join(s.lower() for s in _flatten_strings(upgraded))
    is_presence_or_lighting = any(k in hay for k in ("otis_presence_", "_motion", "_occupancy", "light."))
    if add_mode and not str(upgraded.get("mode") or "").strip():
        chosen_mode = "restart" if is_presence_or_lighting else "single"
        upgraded["mode"] = chosen_mode
        changes.append({"kind": "add_mode", "value": chosen_mode})

    # 3. Surgical Guest / House-Mode guard insertion (never overwrites existing conditions)
    # Strict safety filters so we NEVER break security/alarm, climate, outdoor, bedtime,
    # maintenance, or normal room lighting/fan automations when Guest Mode is ON or Away/Sleep.
    if add_guards:
        cond_key = "conditions" if "conditions" in upgraded else ("condition" if "condition" in upgraded else "conditions")
        existing_conds_raw = upgraded.get(cond_key)
        if isinstance(existing_conds_raw, list):
            cond_list = existing_conds_raw
        elif isinstance(existing_conds_raw, dict):
            cond_list = [existing_conds_raw]
        else:
            cond_list = []

        cond_hay = " ".join(s.lower() for s in _flatten_strings(cond_list))
        alias_low = str(upgraded.get("alias") or "").lower()
        trig_hay = " ".join(
            s.lower() for s in _flatten_strings(upgraded.get("triggers") or upgraded.get("trigger") or [])
        )
        act_hay = " ".join(
            s.lower() for s in _flatten_strings(upgraded.get("actions") or upgraded.get("action") or [])
        )

        # Never inject guest_mode/house_mode guards into security, alarm, climate, outdoor,
        # bedtime/sleep, maintenance/startup, or already guest-aware automations.
        is_excluded_domain = any(
            k in alias_low
            for k in (
                "security", "alarm", "guard", "watchdog", "lock",
                "climate", "thermostat", "sleep", "bed", "night",
                "outside", "outdoor", "exterior", "backyard", "frontyard", "driveway", "patio", "pool",
                "maintenance", "startup", "reboot", "backup", "update",
                "guest", "notify", "notification", "cover", "shade", "blind", "fan",
            )
        )
        # Only add guest_mode == off to genuine whole-house Away/Everyone-Left automations
        is_whole_house_away = (
            not is_excluded_domain
            and any(k in trig_hay for k in ("person.", "zone.home", "not_home", "everyone"))
            and any(k in act_hay for k in ("alarm_arm_away", "lock.lock", "light.turn_off"))
            and any(k in (alias_low + " " + trig_hay) for k in ("away", "not_home", "leave", "nobody", "empty"))
        )
        # Only add house_mode in [Home, Guest] to indoor motion/presence light turn-on automations
        is_indoor_motion_light_on = (
            not is_excluded_domain
            and any(k in trig_hay for k in ("otis_presence_", "_motion", "_occupancy"))
            and "light.turn_on" in act_hay
        )

        if guards_map.get("guest_mode") and is_whole_house_away and "input_boolean.guest_mode" not in cond_hay:
            cond_list.append({
                "condition": "state",
                "entity_id": "input_boolean.guest_mode",
                "state": "off",
            })
            upgraded[cond_key] = cond_list
            changes.append({"kind": "add_guest_mode_guard", "entity_id": "input_boolean.guest_mode"})
        elif guards_map.get("house_mode") and is_indoor_motion_light_on and "input_select.house_mode" not in cond_hay:
            cond_list.append({
                "condition": "state",
                "entity_id": "input_select.house_mode",
                "state": ["Home", "Guest"],
            })
            upgraded[cond_key] = cond_list
            changes.append({"kind": "add_house_mode_guard", "entity_id": "input_select.house_mode"})

    # 4. Optional surgical legacy notify.* -> otis_ai.notify upgrade
    if upgrade_notify:
        upgraded, notify_changes = upgrade_notify_calls_surgically(upgraded)
        for nc in notify_changes:
            changes.append({"kind": "upgrade_notify", **nc})

    auto_id = str(upgraded.get("id") or "").strip()
    alias = str(upgraded.get("alias") or "")
    suggested_category = classify_automation_category(
        f"automation.{re.sub(r'[^a-z0-9]+', '_', alias.lower()).strip('_')}",
        alias=alias,
        description=str(upgraded.get("description") or ""),
        raw_config=upgraded,
    )

    return {
        "success": True,
        "changed": len(changes) > 0,
        "changes": changes,
        "suggested_category": suggested_category,
        "edit_url": f"/config/automation/edit/{auto_id}" if auto_id else "/config/automation/dashboard",
        "upgraded_config": upgraded,
        "upgraded_yaml": dump_raw_yaml(upgraded),
    }


_CATEGORIZE_VERB_PATTERNS: tuple[str, ...] = (
    r"\b(?:auto[- ]?)?categoriz(?:e|ing)\b",
    r"\bre[- ]?categoriz(?:e|ing)\b",
    r"\bassign\s+(?:ha\s+|home\s+assistant\s+|native\s+)?categories\b",
    r"\borganize\s+(?:my\s+|all\s+|the\s+)?(?:automations?|scripts?|scenes?)\s+into\s+categories\b",
)

_CATEGORIZE_TARGET_WORDS: tuple[str, ...] = (
    "automation",
    "automations",
    "script",
    "scripts",
    "scene",
    "scenes",
    "uncategorized",
)


def is_categorize_automations_query(text: str) -> tuple[bool, dict[str, Any]]:
    """Detect deterministic chat requests to categorize HA automations/scripts/scenes."""
    low = (text or "").strip().lower()
    if not low or len(low) > 220:
        return False, {}
    if not any(re.search(pat, low) for pat in _CATEGORIZE_VERB_PATTERNS):
        return False, {}
    if not any(re.search(rf"\b{w}\b", low) for w in _CATEGORIZE_TARGET_WORDS):
        return False, {}

    scopes: list[str] = []
    if re.search(r"\bautomations?\b", low):
        scopes.append("automation")
    if re.search(r"\bscripts?\b", low):
        scopes.append("script")
    if re.search(r"\bscenes?\b", low):
        scopes.append("scene")
    if not scopes:
        scopes = list(SUPPORTED_CATEGORY_SCOPES)

    dry_run = bool(re.search(r"\b(dry[- ]?run|preview|without\s+applying|don'?t\s+apply|just\s+show)\b", low))
    overwrite = bool(re.search(r"\b(overwrite|re[- ]?categoriz(?:e|ing)?|replace\s+existing|all\s+existing)\b", low))
    return True, {
        "scopes": scopes,
        "dry_run": dry_run,
        "overwrite_existing": overwrite,
    }


def format_categorize_automations_response(result: dict[str, Any]) -> str:
    """Format an async_categorize_automations() result into a concise chat reply."""
    if not isinstance(result, dict) or not result.get("success"):
        err = (result or {}).get("error") if isinstance(result, dict) else "unknown error"
        return f"Could not categorize items: {err}"

    dry_run = bool(result.get("dry_run"))
    cat_count = int(result.get("categorized_count") or 0)
    skip_count = int(result.get("skipped_existing_count") or 0)
    created = result.get("created_categories") or []
    by_scope = result.get("by_scope") or {}
    scopes = result.get("scopes") or list(SUPPORTED_CATEGORY_SCOPES)

    scope_label = ", ".join(f"{s}s" for s in scopes)
    if cat_count == 0:
        return (
            f"All {scope_label} already have native Home Assistant categories assigned "
            f"({skip_count} existing item(s) preserved)."
        )

    verb = "Would assign" if dry_run else "Assigned"
    lines = [f"{verb} native Home Assistant categories for **{cat_count}** item(s) across {scope_label}."]
    if by_scope:
        scope_parts = [
            f"{s}s: {int(info.get('categorized') or 0)} updated, {int(info.get('skipped') or 0)} preserved"
            for s, info in by_scope.items()
            if isinstance(info, dict)
        ]
        if scope_parts:
            lines.append("- **By scope:** " + " | ".join(scope_parts))
    if created:
        lines.append(f"- **New categories created:** {', '.join(str(c) for c in created)}")
    if skip_count:
        lines.append(f"- **Existing categories preserved:** {skip_count}")
    if dry_run:
        lines.append("\nAsk me to apply them (without *preview* / *dry run*) when you're ready.")
    return "\n".join(lines)
