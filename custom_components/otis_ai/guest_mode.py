"""Otis AI Companion: Guest Mode Lifecycle, Overnight Occupancy, Account Access, Geofencing & Sync."""
from __future__ import annotations

import asyncio
from datetime import datetime, time, timedelta, timezone
import logging
import re
from typing import Any, Callable

from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

try:
    from homeassistant.config_entries import ConfigEntryDisabler
except ImportError:  # pragma: no cover - lightweight unit test stub
    class ConfigEntryDisabler:  # type: ignore[no-redef]
        USER = "user"

try:
    from homeassistant.helpers.event import async_call_later
except ImportError:  # pragma: no cover - lightweight unit test stub
    def async_call_later(hass: Any, delay: float, action: Callable[[Any], Any]) -> Callable[[], None]:
        loop = asyncio.get_running_loop()
        handle = loop.call_later(delay, lambda: asyncio.ensure_future(action(None)))
        return handle.cancel

try:
    from homeassistant.util import dt as dt_util
except ImportError:  # pragma: no cover - lightweight unit test stub
    dt_util = None  # type: ignore[assignment]

from .const import DOMAIN, GUEST_DASHBOARD_URL_PATH

_LOGGER = logging.getLogger(__name__)

DEFAULT_GUEST_LOCK_SLOT = 9
DEFAULT_GUEST_CODE_NAME = "Otis Guest"
OVERNIGHT_NOTIFY_COOLDOWN_SECONDS = 6 * 3600
OVERNIGHT_HIT_RETENTION_SECONDS = 4 * 3600

_CAMERA_PLATFORMS: frozenset[str] = frozenset({
    "reolink",
    "frigate",
    "unifiprotect",
    "amcrest",
    "hikvision",
    "dahua",
    "blink",
    "ring",
    "arlo",
    "wyze",
    "eufy",
    "tapo",
    "onvif",
})
_CAMERA_NOISE_TOKENS: tuple[str, ...] = (
    "_vehicle",
    "_car_",
    "_package_",
    "_animal",
    "_pet",
    "_all_occupancy",
    "_parcel",
    "_delivery",
)
_BED_SENSOR_TOKENS: tuple[str, ...] = ("is_in_bed", "_in_bed", "bed_occupancy", "bed_presence")
_AGGREGATE_BED_TOKENS: tuple[str, ...] = (
    "people_in_bed",
    "anyone_in_bed",
    "everyone_in_bed",
    "residents_in_bed",
    "all_in_bed",
    "household_in_bed",
)
_EXCLUDED_GUEST_SENSOR_TOKENS: tuple[str, ...] = (
    "_driving",
    "_smoke",
    "_connected",
    "_cloud_connection",
    "_overheated",
    "_is_life_end",
    "_mute_status",
    "_battery",
)
_EXCLUDED_GUEST_DEVICE_CLASSES: frozenset[str] = frozenset({
    "connectivity",
    "problem",
    "smoke",
    "safety",
    "battery",
})
_EXCLUDED_ACTIVITY_TOKENS: tuple[str, ...] = (
    "_led",
    "_auto_off",
    "_auto_update",
    "_do_not_disturb",
    "_dnd",
    "attic",
    "signal_level",
)
_KIOSK_APP_TOKENS: tuple[str, ...] = (
    "tablet",
    "kiosk",
    "wall",
    "panel",
    "kitchen",
    "theater",
    "display",
)
_GUEST_ACTIVITY_DOMAINS: tuple[str, ...] = ("binary_sensor", "light", "switch", "media_player")
_GUEST_ACTIVE_STATES: frozenset[str] = frozenset({"on", "playing"})
_GUEST_INACTIVE_STATES: frozenset[str] = frozenset({"off", "idle", "standby", "paused"})
_GUEST_WORD_RE = re.compile(r"(?:^|[^a-z0-9])guest(?:s)?(?:$|[^a-z0-9])", re.I)


def _now_local() -> datetime:
    """Return current local timezone-aware datetime."""
    if dt_util is not None and hasattr(dt_util, "now"):
        try:
            cur = dt_util.now()
            if isinstance(cur, datetime):
                return cur
        except Exception:
            pass
    return datetime.now(timezone.utc)


def _parse_hhmm(value: str, fallback: tuple[int, int]) -> time:
    """Parse HH:MM string into a datetime.time."""
    raw = str(value or "").strip()
    m = re.match(r"^(\d{1,2}):(\d{2})", raw)
    if m:
        hh, mm = int(m.group(1)), int(m.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return time(hour=hh, minute=mm)
    return time(hour=fallback[0], minute=fallback[1])


def is_in_overnight_window(now_dt: datetime, start_hhmm: str = "22:00", end_hhmm: str = "06:30") -> bool:
    """Return True when now_dt falls inside the overnight window (handles midnight wrap)."""
    start_t = _parse_hhmm(start_hhmm, (22, 0))
    end_t = _parse_hhmm(end_hhmm, (6, 30))
    cur_t = now_dt.time()
    if start_t > end_t:
        return cur_t >= start_t or cur_t <= end_t
    return start_t <= cur_t <= end_t


def is_guest_mode_active(hass: HomeAssistant) -> bool:
    """Return True if Otis Guest Mode switch or a guest_mode input_boolean is on."""
    if not hasattr(hass, "states"):
        return False
    otis_sw = hass.states.get("switch.otis_guest_mode")
    if otis_sw and str(getattr(otis_sw, "state", "") or "").lower() == "on":
        return True
    for st in hass.states.async_all("input_boolean"):
        eid_low = str(getattr(st, "entity_id", "") or "").lower()
        if ("guest_mode" in eid_low or "guest_visit" in eid_low) and str(
            getattr(st, "state", "") or ""
        ).lower() == "on":
            return True
    return False


def _is_guest_camera_sensor_allowed(entity_id: str, friendly_name: str, platform: str) -> bool:
    """Enforce camera object-class allowlist: reject generic/non-human camera sensors."""
    eid_low = entity_id.lower()
    name_low = friendly_name.lower()
    plat_low = platform.lower()

    if any(tok in eid_low for tok in _CAMERA_NOISE_TOKENS):
        return False

    is_cam_platform = plat_low in _CAMERA_PLATFORMS
    if is_cam_platform:
        # Only accept camera binary sensors explicitly classified as person/human
        return ("person" in eid_low or "human" in eid_low or "person" in name_low or "human" in name_low)
    return True


def _is_protected_user(user: Any) -> bool:
    """Return True if an HA auth user is owner, admin, or system-generated."""
    return bool(
        getattr(user, "is_owner", False)
        or getattr(user, "is_admin", False)
        or getattr(user, "system_generated", False)
    )


class GuestModeManager:
    """Coordinates automated Guest Mode lifecycle, occupancy detection, accounts, geofencing & sync."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        rules_manager: Any,
        *,
        dashboard_manager: Any = None,
        notification_broker: Any = None,
    ) -> None:
        """Initialize the Guest Mode Manager."""
        self.hass = hass
        self.entry_id = entry_id
        self.rules_manager = rules_manager
        self.dashboard_manager = dashboard_manager
        self.notification_broker = notification_broker
        self._auto_off_unsub: Callable[[], None] | None = None
        self._overnight_check_unsub: Callable[[], None] | None = None
        self._unsubs: list[Callable[[], None]] = []

        # Overnight occupancy tracking
        self._overnight_active_since: dict[str, datetime] = {}
        self._overnight_hits: list[tuple[datetime, str]] = []
        self._overnight_detected: bool = False
        self._overnight_detected_at: str = ""
        self._overnight_trigger_sensors: list[str] = []
        self._last_overnight_notify_at: datetime | None = None

        # Geofence & dashboard sync telemetry
        self._last_geofence_event: dict[str, Any] | None = None
        self._last_dashboard_sync: dict[str, Any] | None = None

    @property
    def overnight_occupancy_detected(self) -> bool:
        """Return True if overnight guest room occupancy has been confirmed."""
        return self._overnight_detected

    @property
    def overnight_detected_at(self) -> str:
        """Return ISO timestamp when overnight occupancy was last confirmed."""
        return self._overnight_detected_at

    @property
    def overnight_trigger_sensors(self) -> list[str]:
        """Return list of sensors that triggered overnight occupancy detection."""
        return list(self._overnight_trigger_sensors)

    def _get_rules(self) -> dict[str, Any]:
        """Safely retrieve current rules dict."""
        if self.rules_manager and hasattr(self.rules_manager, "get_rules"):
            try:
                res = self.rules_manager.get_rules()
                if isinstance(res, dict):
                    return res
            except Exception:
                pass
        return {}

    async def _async_load_rules(self) -> dict[str, Any]:
        """Load persisted rules asynchronously when available."""
        if self.rules_manager and hasattr(self.rules_manager, "async_load"):
            try:
                res = await self.rules_manager.async_load()
                if isinstance(res, dict):
                    return res
            except Exception:
                pass
        return self._get_rules()

    def _spawn(self, coro: Any, name: str) -> None:
        """Schedule a coroutine as a background task safely across HA and test stubs."""
        bg_fn = getattr(self.hass, "async_create_background_task", None)
        if callable(bg_fn) and type(bg_fn).__module__ != "unittest.mock":
            try:
                bg_fn(coro, name)
                return
            except TypeError:
                try:
                    bg_fn(coro, name=name)
                    return
                except Exception:
                    pass
            except Exception:
                pass
        create_task_fn = getattr(self.hass, "async_create_task", None)
        if callable(create_task_fn) and type(create_task_fn).__module__ != "unittest.mock":
            try:
                create_task_fn(coro)
                return
            except Exception:
                pass
        try:
            asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            if asyncio.iscoroutine(coro):
                coro.close()

    def start(self) -> None:
        """Subscribe to state_changed events for overnight occupancy and geofence automation."""
        self.stop()
        bus = getattr(self.hass, "bus", None)
        if bus is None or not hasattr(bus, "async_listen"):
            return
        self._unsubs.append(bus.async_listen("state_changed", self._on_state_changed))

    def stop(self) -> None:
        """Cancel all timers and unsubscribe event listeners."""
        self.cancel_auto_off_timer()
        self.cancel_overnight_timer()
        for unsub in self._unsubs:
            if callable(unsub):
                try:
                    unsub()
                except Exception:
                    pass
        self._unsubs.clear()

    def cancel_auto_off_timer(self) -> None:
        """Cancel any pending guest mode auto-off timer."""
        if self._auto_off_unsub is not None:
            try:
                self._auto_off_unsub()
            except Exception:
                pass
            self._auto_off_unsub = None

    def cancel_overnight_timer(self) -> None:
        """Cancel any pending overnight occupancy re-evaluation timer."""
        if self._overnight_check_unsub is not None:
            try:
                self._overnight_check_unsub()
            except Exception:
                pass
            self._overnight_check_unsub = None

    async def _on_state_changed(self, event: Any) -> None:
        """React to guest room sensor changes and resident/guest geofence transitions."""
        data = getattr(event, "data", None) or {}
        entity_id = str(data.get("entity_id") or "")
        if not entity_id:
            return
        old_obj = data.get("old_state")
        new_obj = data.get("new_state")
        old_state = str(getattr(old_obj, "state", "") or "").lower() if old_obj is not None else ""
        new_state = str(getattr(new_obj, "state", "") or "").lower() if new_obj is not None else ""
        if old_state == new_state:
            return

        rules = self._get_rules()
        dom = entity_id.split(".", 1)[0].lower()

        if dom in ("person", "device_tracker"):
            tracked_guests = {
                str(e).strip().lower() for e in (rules.get("guest_person_entities") or []) if str(e).strip()
            }
            if dom == "person" or entity_id.lower() in tracked_guests:
                if is_guest_mode_active(self.hass) and rules.get("guest_geofence_actions_enabled", True):
                    self._spawn(
                        self.async_evaluate_geofence(
                            changed_entity_id=entity_id,
                            old_state=old_state,
                            new_state=new_state,
                            execute_actions=True,
                        ),
                        "otis_ai_guest_geofence_eval",
                    )
            return

        if dom in _GUEST_ACTIVITY_DOMAINS and rules.get("guest_overnight_detection_enabled", True):
            if is_guest_mode_active(self.hass):
                return
            guest_sensor_ids = {s["entity_id"] for s in self.discover_guest_room_sensors(rules)}
            if entity_id in guest_sensor_ids:
                now_dt = _now_local()
                win_start = str(rules.get("guest_overnight_window_start") or "22:00")
                win_end = str(rules.get("guest_overnight_window_end") or "06:30")
                if not is_in_overnight_window(now_dt, win_start, win_end):
                    return
                if new_state in _GUEST_ACTIVE_STATES:
                    self._overnight_active_since.setdefault(entity_id, now_dt)
                    self._overnight_hits.append((now_dt, entity_id))
                    min_mins = max(5, int(rules.get("guest_overnight_min_minutes") or 20))
                    self._schedule_overnight_reeval(min_mins * 60.0)
                elif new_state in _GUEST_INACTIVE_STATES:
                    self._overnight_active_since.pop(entity_id, None)
                await self.async_evaluate_overnight_occupancy(now=now_dt, trigger_actions=True)

    def _schedule_overnight_reeval(self, delay_seconds: float) -> None:
        """Schedule a one-shot overnight occupancy confirmation check."""
        self.cancel_overnight_timer()

        async def _cb(_now: Any) -> None:
            self._overnight_check_unsub = None
            await self.async_evaluate_overnight_occupancy(trigger_actions=True)

        self._overnight_check_unsub = async_call_later(self.hass, max(1.0, delay_seconds), _cb)

    async def _async_notify_admins(self, title: str, message: str, *, priority: str = "normal") -> None:
        """Send an admin-targeted notification via NotificationBroker when available."""
        broker = self.notification_broker
        if broker is None and isinstance(getattr(self.hass, "data", None), dict):
            broker = self.hass.data.get(DOMAIN, {}).get("notification_broker")
        if broker is None or not hasattr(broker, "async_notify"):
            return
        try:
            await broker.async_notify(
                message=message,
                title=title,
                priority=priority,
                category="guest_mode",
                audience="admins",
            )
        except Exception as err:
            _LOGGER.debug("Guest Mode admin notification skipped: %s", err)

    async def async_sync_guest_accounts(self, enabled: bool | None = None) -> dict[str, Any]:
        """Reconcile configured guest HA user and guest mobile_app entries to Guest Mode state."""
        rules = await self._async_load_rules()
        eff_enabled = bool(rules.get("guest_mode_enabled", False)) if enabled is None else bool(enabled)
        res: dict[str, Any] = {"enabled": eff_enabled, "ha_user": None, "mobile_apps": []}
        if bool(rules.get("guest_ha_user_management_enabled", True)):
            res["ha_user"] = await self._async_set_guest_ha_user_active(eff_enabled, rules)
        if bool(rules.get("guest_mobile_app_management_enabled", True)):
            res["mobile_apps"] = await self._async_set_guest_mobile_apps_enabled(eff_enabled, rules)
        return res

    async def async_restore_timer_on_boot(self) -> None:
        """Sync switch state, reconcile guest accounts, and re-arm auto-off timer across restarts."""
        rules = await self._async_load_rules()
        guest_enabled = bool(rules.get("guest_mode_enabled", False))

        # Sync switch.otis_guest_mode entity state without re-running destructive side effects
        domain_data = self.hass.data.get(DOMAIN, {}) if isinstance(getattr(self.hass, "data", None), dict) else {}
        entry_data = domain_data.get(self.entry_id, {}) if isinstance(domain_data, dict) else {}
        entities = entry_data.get("entities", {}) if isinstance(entry_data, dict) else {}
        sw = entities.get("switch.otis_guest_mode")
        if sw and hasattr(sw, "async_set_state"):
            merged = dict(getattr(sw, "extra_state_attributes", None) or {})
            sw.async_set_state(guest_enabled, merged)

        if guest_enabled:
            auto_off_at_str = str(rules.get("guest_mode_auto_off_at") or "").strip()
            if auto_off_at_str:
                try:
                    target_dt = datetime.fromisoformat(auto_off_at_str)
                    if target_dt.tzinfo is None:
                        target_dt = target_dt.replace(tzinfo=timezone.utc)
                    remaining = (target_dt - datetime.now(timezone.utc)).total_seconds()
                    if remaining <= 0:
                        await self.async_deactivate_guest_mode()
                        return
                    self._schedule_auto_off_seconds(remaining, target_dt)
                except Exception as err:
                    _LOGGER.debug("Could not restore Guest Mode auto-off timer: %s", err)

        await self.async_sync_guest_accounts(enabled=guest_enabled)

    def _schedule_auto_off_seconds(self, delay_seconds: float, target_dt: datetime) -> None:
        """Schedule the auto-off callback after delay_seconds."""
        self.cancel_auto_off_timer()

        async def _auto_off_cb(_now: Any) -> None:
            self._auto_off_unsub = None
            _LOGGER.info("Otis Guest Mode auto-off timer expired; deactivating Guest Mode.")
            await self.async_deactivate_guest_mode()

        self._auto_off_unsub = async_call_later(self.hass, max(1.0, delay_seconds), _auto_off_cb)
        self._update_switch_attributes({"auto_off_at": target_dt.isoformat()})

    def _update_switch_attributes(self, attrs: dict[str, Any]) -> None:
        """Merge extra state attributes onto switch.otis_guest_mode if registered."""
        domain_data = self.hass.data.get(DOMAIN, {}) if isinstance(getattr(self.hass, "data", None), dict) else {}
        entry_data = domain_data.get(self.entry_id, {}) if isinstance(domain_data, dict) else {}
        entities = entry_data.get("entities", {}) if isinstance(entry_data, dict) else {}
        sw = entities.get("switch.otis_guest_mode")
        if sw and hasattr(sw, "async_set_state"):
            merged = dict(getattr(sw, "extra_state_attributes", None) or {})
            merged.update(attrs)
            sw.async_set_state(sw.is_on, merged)

    async def async_activate_guest_mode(
        self,
        *,
        auto_off_hours: int | None = None,
        reason: str = "manual",
    ) -> dict[str, Any]:
        """Turn on switch.otis_guest_mode and run ON transition."""
        if auto_off_hours is not None and self.rules_manager and hasattr(self.rules_manager, "async_save"):
            await self.rules_manager.async_save({"guest_mode_auto_off_hours": max(0, int(auto_off_hours))})
        domain_data = self.hass.data.get(DOMAIN, {}) if isinstance(getattr(self.hass, "data", None), dict) else {}
        entry_data = domain_data.get(self.entry_id, {}) if isinstance(domain_data, dict) else {}
        sw = (entry_data.get("entities") or {}).get("switch.otis_guest_mode") if isinstance(entry_data, dict) else None
        if sw and hasattr(sw, "async_turn_on"):
            await sw.async_turn_on()
            return {"success": True, "enabled": True, "reason": reason}
        if self.rules_manager and hasattr(self.rules_manager, "async_save"):
            await self.rules_manager.async_save({"guest_mode_enabled": True})
        summary = await self.async_handle_transition(True)
        summary["success"] = True
        summary["reason"] = reason
        return summary

    async def async_deactivate_guest_mode(self) -> dict[str, Any]:
        """Turn off switch.otis_guest_mode and run OFF transition."""
        domain_data = self.hass.data.get(DOMAIN, {}) if isinstance(getattr(self.hass, "data", None), dict) else {}
        entry_data = domain_data.get(self.entry_id, {}) if isinstance(domain_data, dict) else {}
        sw = (entry_data.get("entities") or {}).get("switch.otis_guest_mode") if isinstance(entry_data, dict) else None
        if sw and hasattr(sw, "async_turn_off"):
            await sw.async_turn_off()
            return {"success": True, "enabled": False}
        if self.rules_manager and hasattr(self.rules_manager, "async_save"):
            await self.rules_manager.async_save({"guest_mode_enabled": False})
        summary = await self.async_handle_transition(False)
        summary["success"] = True
        return summary

    # ------------------------------------------------------------------
    # Pillar 1: Guest Room Overnight Occupancy Detection
    # ------------------------------------------------------------------

    def _build_entity_area_and_platform_maps(self) -> tuple[set[str], dict[str, str], dict[str, str]]:
        """Return (guest_area_ids, ent_area_map, ent_platform_map) resolving both entity and device areas."""
        guest_area_ids: set[str] = set()
        ent_area_map: dict[str, str] = {}
        ent_platform_map: dict[str, str] = {}
        dev_area_map: dict[str, str] = {}
        try:
            area_reg = ar.async_get(self.hass)
            for area in area_reg.async_list_areas():
                if "guest" in str(getattr(area, "name", "") or "").lower() or "guest" in str(getattr(area, "id", "") or "").lower():
                    guest_area_ids.add(area.id)
        except Exception:
            pass
        try:
            dev_reg = dr.async_get(self.hass)
            dev_iter = getattr(dev_reg, "devices", None)
            iter_devs = dev_iter.values() if type(dev_iter) is dict else (dev_iter or ())
            for dev in iter_devs:
                d_id = getattr(dev, "id", None)
                d_aid = getattr(dev, "area_id", None)
                if d_id and d_aid:
                    dev_area_map[str(d_id)] = str(d_aid)
        except Exception:
            pass
        try:
            ent_reg = er.async_get(self.hass)
            for entry in ent_reg.entities.values():
                aid = getattr(entry, "area_id", None)
                if not aid:
                    dev_id = getattr(entry, "device_id", None)
                    if dev_id:
                        aid = dev_area_map.get(str(dev_id))
                if aid:
                    ent_area_map[entry.entity_id] = str(aid)
                if getattr(entry, "platform", None):
                    ent_platform_map[entry.entity_id] = str(entry.platform).lower()
        except Exception:
            pass
        return guest_area_ids, ent_area_map, ent_platform_map

    def discover_guest_room_sensors(self, rules: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Discover guest room presence, guest Wi-Fi, bed, and room activity signals (lights/switches/media)."""
        if not hasattr(self.hass, "states"):
            return []
        eff_rules = rules if rules is not None else self._get_rules()
        explicit = [
            str(e).strip()
            for e in (eff_rules.get("guest_overnight_sensors") or [])
            if str(e).strip().split(".", 1)[0] in _GUEST_ACTIVITY_DOMAINS
        ]

        guest_area_ids, ent_area_map, ent_platform_map = self._build_entity_area_and_platform_maps()

        results: list[dict[str, Any]] = []
        seen: set[str] = set()
        for dom in _GUEST_ACTIVITY_DOMAINS:
            for st in (self.hass.states.async_all(dom) or []):
                eid = str(getattr(st, "entity_id", "") or "")
                if not eid or eid in seen:
                    continue
                attrs = dict(getattr(st, "attributes", None) or {})
                fname = str(attrs.get("friendly_name") or eid)
                dev_cls = str(attrs.get("device_class") or "").lower()
                eid_low = eid.lower()
                fname_low = fname.lower()
                plat = ent_platform_map.get(eid, "")
                area_id = ent_area_map.get(eid, "")

                if explicit:
                    if eid not in explicit:
                        continue
                    if dom == "binary_sensor" and not _is_guest_camera_sensor_allowed(eid, fname, plat):
                        continue
                    kind = "custom"
                else:
                    # Strictly reject aggregate/whole-house bed sensors (e.g. binary_sensor.people_in_bed)
                    if any(tok in eid_low for tok in _AGGREGATE_BED_TOKENS) or (
                        plat == "template" and any(tok in fname_low for tok in ("people in bed", "anyone in bed", "everyone in bed"))
                    ):
                        continue

                    in_guest_area = area_id in guest_area_ids
                    is_guest_named = bool(_GUEST_WORD_RE.search(eid_low)) or bool(_GUEST_WORD_RE.search(fname_low))
                    if not (in_guest_area or is_guest_named):
                        continue

                    # Exclude diagnostic / safety / utility / non-room entities
                    if dev_cls in _EXCLUDED_GUEST_DEVICE_CLASSES:
                        continue
                    if any(tok in eid_low for tok in _EXCLUDED_GUEST_SENSOR_TOKENS):
                        continue
                    if any(tok in eid_low for tok in _EXCLUDED_ACTIVITY_TOKENS):
                        continue

                    if dom == "binary_sensor":
                        is_bed = any(tok in eid_low for tok in _BED_SENSOR_TOKENS)
                        is_otis_presence = "otis_presence" in eid_low
                        is_occ_cls = dev_cls in ("occupancy", "presence", "motion")
                        is_guest_wifi = (
                            is_guest_named
                            and any(tok in eid_low for tok in ("wi_fi", "wifi", "presence", "home"))
                            and not any(tok in eid_low for tok in ("_driving", "cloud_connection", "_connected"))
                        )
                        if not (is_bed or is_otis_presence or is_occ_cls or is_guest_wifi):
                            continue
                        if not is_bed and not is_guest_wifi and not _is_guest_camera_sensor_allowed(eid, fname, plat):
                            continue
                        # Non-guest resident bed sensors are excluded even if mis-assigned to guest area
                        if is_bed and not is_guest_named and not in_guest_area:
                            continue
                        kind = (
                            "bed"
                            if is_bed
                            else (
                                "guest_wifi"
                                if is_guest_wifi
                                else ("otis_presence" if is_otis_presence else (dev_cls or "occupancy"))
                            )
                        )
                    elif dom in ("light", "switch", "media_player"):
                        # Require entity to be physically in a guest area (avoids AP LEDs like light.ap_guest_closet_led elsewhere)
                        if not in_guest_area:
                            continue
                        if dom == "switch" and any(tok in fname_low for tok in ("led", "auto-off", "auto-update", "do not disturb")):
                            continue
                        kind = f"activity_{dom}"
                    else:
                        continue

                seen.add(eid)
                results.append({
                    "entity_id": eid,
                    "name": fname,
                    "state": str(getattr(st, "state", "") or "unknown"),
                    "area_id": area_id,
                    "platform": plat,
                    "kind": kind,
                })

        results.sort(key=lambda item: item["entity_id"])
        return results

    async def async_evaluate_overnight_occupancy(
        self,
        now: datetime | None = None,
        *,
        trigger_actions: bool = True,
    ) -> dict[str, Any]:
        """Evaluate guest room sensors inside the overnight window and alert/auto-activate."""
        rules = await self._async_load_rules()
        enabled = bool(rules.get("guest_overnight_detection_enabled", True))
        auto_activate = bool(rules.get("guest_overnight_auto_activate", False))
        win_start = str(rules.get("guest_overnight_window_start") or "22:00")
        win_end = str(rules.get("guest_overnight_window_end") or "06:30")
        try:
            min_minutes = max(5, int(rules.get("guest_overnight_min_minutes") or 20))
        except (TypeError, ValueError):
            min_minutes = 20

        now_dt = now if isinstance(now, datetime) else _now_local()
        sensors = self.discover_guest_room_sensors(rules)
        in_window = is_in_overnight_window(now_dt, win_start, win_end)
        guest_active = is_guest_mode_active(self.hass)

        if not enabled:
            return {
                "enabled": False,
                "in_window": in_window,
                "detected": False,
                "reason": "overnight_detection_disabled",
                "sensors": sensors,
                "auto_activated": False,
            }

        # Prune stale hits
        cutoff = now_dt - timedelta(seconds=OVERNIGHT_HIT_RETENTION_SECONDS)
        self._overnight_hits = [(ts, eid) for ts, eid in self._overnight_hits if ts >= cutoff]

        if not in_window:
            self._overnight_active_since.clear()
            return {
                "enabled": True,
                "in_window": False,
                "detected": self._overnight_detected,
                "reason": "outside_overnight_window",
                "window_start": win_start,
                "window_end": win_end,
                "sensors": sensors,
                "auto_activated": False,
            }

        # Sync active_since with current live sensor states
        active_now: list[str] = []
        for s in sensors:
            eid = s["entity_id"]
            if str(s.get("state") or "").lower() in _GUEST_ACTIVE_STATES:
                active_now.append(eid)
                self._overnight_active_since.setdefault(eid, now_dt)
                if not any(h_eid == eid and (now_dt - h_ts).total_seconds() < 60 for h_ts, h_eid in self._overnight_hits):
                    self._overnight_hits.append((now_dt, eid))
            else:
                self._overnight_active_since.pop(eid, None)

        min_secs = min_minutes * 60.0
        sustained_sensors = [
            eid
            for eid, started in self._overnight_active_since.items()
            if (now_dt - started).total_seconds() >= min_secs
        ]
        hit_span_ok = False
        if len(self._overnight_hits) >= 2:
            earliest = min(ts for ts, _ in self._overnight_hits)
            latest = max(ts for ts, _ in self._overnight_hits)
            hit_span_ok = (latest - earliest).total_seconds() >= min_secs

        confirmed = bool(sustained_sensors or hit_span_ok)
        trigger_sensors = sorted(set(sustained_sensors or [eid for _, eid in self._overnight_hits]))
        auto_activated = False
        notified = False

        if confirmed and not guest_active and trigger_actions:
            self._overnight_detected = True
            self._overnight_detected_at = now_dt.isoformat()
            self._overnight_trigger_sensors = trigger_sensors
            self._update_switch_attributes({
                "overnight_occupancy_detected": True,
                "overnight_detected_at": self._overnight_detected_at,
                "overnight_trigger_sensors": trigger_sensors,
            })

            cooldown_ok = (
                self._last_overnight_notify_at is None
                or (now_dt - self._last_overnight_notify_at).total_seconds() >= OVERNIGHT_NOTIFY_COOLDOWN_SECONDS
            )
            if auto_activate:
                await self.async_activate_guest_mode(reason="overnight_occupancy")
                auto_activated = True
                if cooldown_ok:
                    self._last_overnight_notify_at = now_dt
                    await self._async_notify_admins(
                        "👥 Guest Mode Auto-Activated",
                        f"Sustained overnight occupancy detected in the Guest Room ({', '.join(trigger_sensors)}). Guest Mode has been activated automatically.",
                        priority="normal",
                    )
                    notified = True
            elif cooldown_ok:
                self._last_overnight_notify_at = now_dt
                await self._async_notify_admins(
                    "👥 Overnight Guest Activity Detected",
                    f"Sustained overnight activity detected ({', '.join(trigger_sensors)}). Turn on Guest Mode if visitors are staying over.",
                    priority="normal",
                )
                notified = True

        return {
            "enabled": True,
            "in_window": True,
            "detected": confirmed or self._overnight_detected,
            "confirmed_now": confirmed,
            "active_sensors": active_now,
            "trigger_sensors": trigger_sensors,
            "min_minutes": min_minutes,
            "window_start": win_start,
            "window_end": win_end,
            "guest_mode_active": guest_active,
            "auto_activated": auto_activated,
            "notified": notified,
            "sensors": sensors,
        }

    # ------------------------------------------------------------------
    # Pillar 2: HA Guest User & Guest Mobile App Enable/Disable
    # ------------------------------------------------------------------

    async def async_discover_guest_accounts(self, rules: dict[str, Any] | None = None) -> dict[str, Any]:
        """Discover non-admin HA users and non-admin mobile_app entries safe to toggle."""
        eff_rules = rules if rules is not None else self._get_rules()
        selected_user_id = str(eff_rules.get("guest_ha_user_id") or "").strip()

        protected_user_ids: set[str] = set()
        eligible_users: list[dict[str, Any]] = []

        auth_mgr = getattr(self.hass, "auth", None)
        if auth_mgr is not None and hasattr(auth_mgr, "async_get_users"):
            try:
                raw_users = await auth_mgr.async_get_users()
            except Exception:
                raw_users = []
            for user in raw_users or []:
                uid = str(getattr(user, "id", "") or "")
                if not uid:
                    continue
                if _is_protected_user(user):
                    protected_user_ids.add(uid)
                    continue
                name = str(getattr(user, "name", "") or uid)
                auto_match = bool(_GUEST_WORD_RE.search(name.lower()))
                eligible_users.append({
                    "user_id": uid,
                    "name": name,
                    "is_active": bool(getattr(user, "is_active", True)),
                    "auto_matched": auto_match,
                })

        guest_user_ids = {
            u["user_id"] for u in eligible_users if u["auto_matched"] or (selected_user_id and u["user_id"] == selected_user_id)
        }

        # Map mobile_app config_entry_id -> linked to guest person OR protected owner/admin person
        guest_tracker_entry_ids: set[str] = set()
        protected_tracker_entry_ids: set[str] = set()
        if hasattr(self.hass, "states"):
            try:
                ent_reg = er.async_get(self.hass)
                for p_st in self.hass.states.async_all("person"):
                    p_eid = str(getattr(p_st, "entity_id", "") or "")
                    p_attrs = getattr(p_st, "attributes", None) or {}
                    p_name = str(p_attrs.get("friendly_name") or p_eid)
                    p_uid = str(p_attrs.get("user_id") or "")
                    is_protected_person = bool(p_uid and p_uid in protected_user_ids)
                    is_guest_person = (
                        p_uid in guest_user_ids
                        or bool(_GUEST_WORD_RE.search(p_eid.lower()))
                        or bool(_GUEST_WORD_RE.search(p_name.lower()))
                    )
                    if not is_protected_person and not is_guest_person:
                        continue
                    for dt_eid in (p_attrs.get("device_trackers") or []):
                        reg_ent = ent_reg.async_get(str(dt_eid))
                        ce_linked = getattr(reg_ent, "config_entry_id", None) if reg_ent else None
                        if ce_linked:
                            if is_protected_person:
                                protected_tracker_entry_ids.add(str(ce_linked))
                            if is_guest_person:
                                guest_tracker_entry_ids.add(str(ce_linked))
            except Exception:
                pass

        mobile_apps: list[dict[str, Any]] = []
        ce_mgr = getattr(self.hass, "config_entries", None)
        if ce_mgr is not None and hasattr(ce_mgr, "async_entries"):
            try:
                entries = list(ce_mgr.async_entries("mobile_app") or [])
            except Exception:
                entries = []
            for ce in entries:
                ce_id = str(getattr(ce, "entry_id", "") or "")
                if not ce_id:
                    continue
                ce_data = getattr(ce, "data", None) or {}
                ce_uid = str(ce_data.get("user_id") or "")
                # STRICT SAFETY GUARD: never expose owner/admin mobile apps or devices linked to owner/admin person entities
                if (ce_uid and ce_uid in protected_user_ids) or ce_id in protected_tracker_entry_ids:
                    continue
                title = str(getattr(ce, "title", "") or ce_id)
                title_low = title.lower()
                disabled_by = getattr(ce, "disabled_by", None)
                auto_match = bool(
                    (ce_uid and ce_uid in guest_user_ids)
                    or ce_id in guest_tracker_entry_ids
                    or _GUEST_WORD_RE.search(title_low)
                )
                category = (
                    "guest"
                    if auto_match
                    else ("kiosk" if any(tok in title_low for tok in _KIOSK_APP_TOKENS) else "other_user")
                )
                mobile_apps.append({
                    "entry_id": ce_id,
                    "title": title,
                    "user_id": ce_uid,
                    "disabled_by": str(disabled_by) if disabled_by is not None else None,
                    "is_enabled": disabled_by is None,
                    "auto_matched": auto_match,
                    "category": category,
                })

        return {
            "eligible_users": eligible_users,
            "mobile_apps": mobile_apps,
            "protected_user_ids_count": len(protected_user_ids),
        }

    async def _async_set_guest_ha_user_active(
        self,
        enabled: bool,
        rules: dict[str, Any],
    ) -> dict[str, Any]:
        """Enable or disable the configured/auto-matched non-admin HA guest user safely."""
        auth_mgr = getattr(self.hass, "auth", None)
        if auth_mgr is None or not hasattr(auth_mgr, "async_get_users") or not hasattr(auth_mgr, "async_update_user"):
            return {"changed": False, "skipped_reason": "auth_api_unavailable"}

        try:
            raw_users = await auth_mgr.async_get_users()
        except Exception as err:
            return {"changed": False, "skipped_reason": f"auth_lookup_failed: {err}"}

        users = list(raw_users or [])
        target_uid = str(rules.get("guest_ha_user_id") or "").strip()
        target_user = None
        if target_uid:
            target_user = next((u for u in users if str(getattr(u, "id", "")) == target_uid), None)
            if target_user is None:
                return {"changed": False, "skipped_reason": "configured_guest_user_not_found"}
        else:
            candidates = [
                u for u in users
                if not _is_protected_user(u) and _GUEST_WORD_RE.search(str(getattr(u, "name", "") or "").lower())
            ]
            if len(candidates) == 1:
                target_user = candidates[0]
            else:
                return {
                    "changed": False,
                    "skipped_reason": "no_unique_guest_user_found" if not candidates else "multiple_guest_users_select_explicitly",
                }

        # Double safety check: refuse to touch owner, admin, or system-generated users
        if _is_protected_user(target_user):
            _LOGGER.warning(
                "Refusing to change active state of protected HA user '%s' for Guest Mode.",
                getattr(target_user, "name", getattr(target_user, "id", "")),
            )
            return {
                "changed": False,
                "user_id": str(getattr(target_user, "id", "")),
                "skipped_reason": "protected_admin_or_owner_user",
            }

        cur_active = bool(getattr(target_user, "is_active", True))
        if cur_active == enabled:
            return {
                "changed": False,
                "user_id": str(getattr(target_user, "id", "")),
                "name": str(getattr(target_user, "name", "")),
                "is_active": cur_active,
                "skipped_reason": "already_in_desired_state",
            }

        try:
            await auth_mgr.async_update_user(target_user, is_active=enabled)
            return {
                "changed": True,
                "user_id": str(getattr(target_user, "id", "")),
                "name": str(getattr(target_user, "name", "")),
                "is_active": enabled,
            }
        except Exception as err:
            _LOGGER.debug("Failed updating HA guest user active=%s: %s", enabled, err)
            return {
                "changed": False,
                "user_id": str(getattr(target_user, "id", "")),
                "skipped_reason": f"update_failed: {err}",
            }

    async def _async_set_guest_mobile_apps_enabled(
        self,
        enabled: bool,
        rules: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Enable or disable non-admin guest mobile_app config entries safely."""
        ce_mgr = getattr(self.hass, "config_entries", None)
        if ce_mgr is None or not hasattr(ce_mgr, "async_entries") or not hasattr(ce_mgr, "async_set_disabled_by"):
            return []

        disc = await self.async_discover_guest_accounts(rules)
        allowed_map = {m["entry_id"]: m for m in disc["mobile_apps"]}

        explicit_ids = [
            str(e).strip() for e in (rules.get("guest_mobile_app_entry_ids") or []) if str(e).strip()
        ]
        target_ids = (
            explicit_ids
            if explicit_ids
            else [m["entry_id"] for m in disc["mobile_apps"] if m["auto_matched"]]
        )

        # Build protected user set for double safety check
        protected_user_ids: set[str] = set()
        auth_mgr = getattr(self.hass, "auth", None)
        if auth_mgr is not None and hasattr(auth_mgr, "async_get_users"):
            try:
                for u in await auth_mgr.async_get_users():
                    if _is_protected_user(u):
                        protected_user_ids.add(str(getattr(u, "id", "")))
            except Exception:
                pass

        entries_by_id = {
            str(getattr(ce, "entry_id", "")): ce
            for ce in (ce_mgr.async_entries("mobile_app") or [])
        }
        disabler_user = getattr(ConfigEntryDisabler, "USER", "user")

        results: list[dict[str, Any]] = []
        for ce_id in target_ids:
            ce = entries_by_id.get(ce_id)
            if ce is None or ce_id not in allowed_map:
                results.append({"entry_id": ce_id, "changed": False, "skipped_reason": "not_eligible_or_protected"})
                continue
            ce_uid = str((getattr(ce, "data", None) or {}).get("user_id") or "")
            if ce_uid and ce_uid in protected_user_ids:
                results.append({"entry_id": ce_id, "changed": False, "skipped_reason": "protected_admin_mobile_app"})
                continue
            cur_disabled = getattr(ce, "disabled_by", None)
            if (enabled and cur_disabled is None) or (not enabled and cur_disabled is not None):
                results.append({
                    "entry_id": ce_id,
                    "title": str(getattr(ce, "title", ce_id)),
                    "changed": False,
                    "is_enabled": cur_disabled is None,
                    "skipped_reason": "already_in_desired_state",
                })
                continue
            try:
                await ce_mgr.async_set_disabled_by(ce_id, None if enabled else disabler_user)
                results.append({
                    "entry_id": ce_id,
                    "title": str(getattr(ce, "title", ce_id)),
                    "changed": True,
                    "is_enabled": enabled,
                })
            except Exception as err:
                _LOGGER.warning("Failed setting mobile_app %s enabled=%s: %s", ce_id, enabled, err)
                results.append({
                    "entry_id": ce_id,
                    "title": str(getattr(ce, "title", ce_id)),
                    "changed": False,
                    "skipped_reason": f"update_failed: {err}",
                })
        return results

    # ------------------------------------------------------------------
    # Pillar 3: Geofencing-Aware Alarm & Lock Actions
    # ------------------------------------------------------------------

    def get_geofence_snapshot(self, rules: dict[str, Any] | None = None) -> dict[str, Any]:
        """Classify residents vs guests and inspect live alarm/lock states."""
        if not hasattr(self.hass, "states"):
            return {
                "residents_home": [],
                "residents_away": [],
                "residents_unknown": [],
                "guests_home": [],
                "guests_away": [],
                "guests_unknown": [],
                "any_resident_home": False,
                "any_guest_home": False,
                "everyone_away": False,
                "guests_only_home": False,
                "alarm_panels": [],
                "unlocked_locks": [],
            }

        eff_rules = rules if rules is not None else self._get_rules()
        explicit_guests = {
            str(e).strip().lower() for e in (eff_rules.get("guest_person_entities") or []) if str(e).strip()
        }
        guest_ha_uid = str(eff_rules.get("guest_ha_user_id") or "").strip()
        profiles = eff_rules.get("person_profiles") or {}

        residents_home: list[str] = []
        residents_away: list[str] = []
        residents_unknown: list[str] = []
        guests_home: list[str] = []
        guests_away: list[str] = []
        guests_unknown: list[str] = []
        seen_eids: set[str] = set()

        candidate_states = list(self.hass.states.async_all("person") or [])
        for g_eid in explicit_guests:
            if g_eid.startswith("device_tracker."):
                st = self.hass.states.get(g_eid)
                if st is not None:
                    candidate_states.append(st)

        for st in candidate_states:
            eid = str(getattr(st, "entity_id", "") or "")
            if not eid or eid in seen_eids:
                continue
            seen_eids.add(eid)
            state_val = str(getattr(st, "state", "") or "").lower()
            attrs = getattr(st, "attributes", None) or {}
            fname = str(attrs.get("friendly_name") or eid)
            uid = str(attrs.get("user_id") or "")
            pid = eid.split(".", 1)[-1].lower()
            prof = profiles.get(eid) or profiles.get(pid) or {}
            p_type = str(prof.get("entity_type") or "").lower() if isinstance(prof, dict) else ""
            if p_type in ("pet", "ignored"):
                continue

            is_guest = (
                eid.lower() in explicit_guests
                or (bool(guest_ha_uid) and uid == guest_ha_uid)
                or p_type == "guest"
                or bool(_GUEST_WORD_RE.search(eid.lower()))
                or bool(_GUEST_WORD_RE.search(fname.lower()))
            )
            if state_val in ("unknown", "unavailable", ""):
                (guests_unknown if is_guest else residents_unknown).append(eid)
                continue
            is_home = state_val == "home"
            if is_guest:
                (guests_home if is_home else guests_away).append(eid)
            else:
                (residents_home if is_home else residents_away).append(eid)

        alarm_panels = [
            {"entity_id": str(st.entity_id), "state": str(getattr(st, "state", "") or "unknown")}
            for st in (self.hass.states.async_all("alarm_control_panel") or [])
        ]
        unlocked_locks = [
            str(st.entity_id)
            for st in (self.hass.states.async_all("lock") or [])
            if str(getattr(st, "state", "") or "").lower() == "unlocked"
        ]

        total_tracked = len(residents_home) + len(residents_away) + len(guests_home) + len(guests_away)
        any_resident_home = bool(residents_home)
        any_guest_home = bool(guests_home)
        everyone_away = total_tracked > 0 and not any_resident_home and not any_guest_home
        guests_only_home = bool(not any_resident_home and any_guest_home)

        return {
            "residents_home": sorted(residents_home),
            "residents_away": sorted(residents_away),
            "residents_unknown": sorted(residents_unknown),
            "guests_home": sorted(guests_home),
            "guests_away": sorted(guests_away),
            "guests_unknown": sorted(guests_unknown),
            "any_resident_home": any_resident_home,
            "any_guest_home": any_guest_home,
            "everyone_away": everyone_away,
            "guests_only_home": guests_only_home,
            "alarm_panels": alarm_panels,
            "unlocked_locks": sorted(unlocked_locks),
        }

    async def async_evaluate_geofence(
        self,
        changed_entity_id: str | None = None,
        old_state: str | None = None,
        new_state: str | None = None,
        *,
        execute_actions: bool = True,
    ) -> dict[str, Any]:
        """Evaluate resident/guest presence for geofencing-aware alarm & lock actions."""
        rules = await self._async_load_rules()
        guest_active = is_guest_mode_active(self.hass)
        geofence_enabled = bool(rules.get("guest_geofence_actions_enabled", True))
        snap = self.get_geofence_snapshot(rules)
        actions_taken: list[str] = []
        decision = "no_action"

        changed_low = str(changed_entity_id or "").lower()
        old_low = str(old_state or "").lower()
        new_low = str(new_state or "").lower()
        guest_entities_low = {e.lower() for e in (snap["guests_home"] + snap["guests_away"])}
        resident_entities_low = {e.lower() for e in (snap["residents_home"] + snap["residents_away"])}
        is_guest_arrival = (
            bool(changed_low)
            and changed_low in guest_entities_low
            and old_low not in ("home", "unknown", "unavailable", "")
            and new_low == "home"
        )
        is_resident_departure = (
            bool(changed_low)
            and changed_low in resident_entities_low
            and old_low == "home"
            and new_low not in ("home", "unknown", "unavailable", "")
        )

        can_act = guest_active and geofence_enabled and execute_actions
        notify_enabled = bool(rules.get("guest_geofence_notify", True))

        # Case 3: Guest arrival (NEVER auto-unlock deadbolts on GPS geofence!)
        if is_guest_arrival:
            decision = "guest_arrived"
            if can_act and bool(rules.get("guest_geofence_disarm_on_guest_arrival", False)):
                disarmed_panels: list[str] = []
                for panel in snap["alarm_panels"]:
                    p_state = str(panel["state"]).lower()
                    # Only disarm armed_away or pending — NEVER triggered!
                    if p_state in ("armed_away", "pending"):
                        try:
                            await self.hass.services.async_call(
                                "alarm_control_panel",
                                "alarm_disarm",
                                {"entity_id": panel["entity_id"]},
                                blocking=False,
                            )
                            disarmed_panels.append(panel["entity_id"])
                            actions_taken.append(f"disarm:{panel['entity_id']}")
                        except Exception as err:
                            _LOGGER.debug("Guest arrival disarm failed on %s: %s", panel["entity_id"], err)
                if notify_enabled:
                    if disarmed_panels:
                        await self._async_notify_admins(
                            "👥 Guest Arrived — Alarm Disarmed",
                            f"{changed_entity_id} arrived home. Disarmed {', '.join(disarmed_panels)} (deadbolts kept locked for security).",
                            priority="normal",
                        )
                    else:
                        await self._async_notify_admins(
                            "👥 Guest Arrived Home",
                            f"{changed_entity_id} arrived home. Deadbolts remain locked; keypad PIN is ready.",
                            priority="normal",
                        )
            elif can_act and notify_enabled:
                await self._async_notify_admins(
                    "👥 Guest Arrived Home",
                    f"{changed_entity_id} arrived home. Deadbolts remain locked and alarm remains unchanged (use keypad PIN).",
                    priority="normal",
                )

        # Case 1: Residents left while guests remain home — suppress Armed Away
        elif snap["guests_only_home"]:
            decision = "suppress_away_guest_home"
            if can_act and is_resident_departure and notify_enabled:
                await self._async_notify_admins(
                    "👥 Away Arming Suppressed",
                    f"Residents left, but guest(s) remain home ({', '.join(snap['guests_home'])}). Away alarm arming suppressed.",
                    priority="normal",
                )

        # Case 2: Everyone away (residents AND guests)
        elif snap["everyone_away"]:
            decision = "everyone_away"
            if can_act:
                if bool(rules.get("guest_geofence_lock_on_all_away", True)) and snap["unlocked_locks"]:
                    wizard = rules.get("wizard_state") or {}
                    pref_locks = [
                        str(e).strip()
                        for e in (wizard.get("guestLockEntities") or [])
                        if str(e).strip().startswith("lock.")
                    ]
                    target_locks = (
                        [e for e in snap["unlocked_locks"] if e in pref_locks]
                        if pref_locks
                        else list(snap["unlocked_locks"])
                    )
                    for lock_eid in target_locks:
                        try:
                            await self.hass.services.async_call(
                                "lock",
                                "lock",
                                {"entity_id": lock_eid},
                                blocking=False,
                            )
                            actions_taken.append(f"lock:{lock_eid}")
                        except Exception as err:
                            _LOGGER.debug("Guest geofence lock failed on %s: %s", lock_eid, err)

                if bool(rules.get("guest_geofence_arm_away_on_all_away", False)):
                    for panel in snap["alarm_panels"]:
                        if str(panel["state"]).lower() == "disarmed":
                            try:
                                await self.hass.services.async_call(
                                    "alarm_control_panel",
                                    "alarm_arm_away",
                                    {"entity_id": panel["entity_id"]},
                                    blocking=False,
                                )
                                actions_taken.append(f"arm_away:{panel['entity_id']}")
                            except Exception as err:
                                _LOGGER.debug("Guest geofence arm_away failed on %s: %s", panel["entity_id"], err)

                if notify_enabled and actions_taken:
                    await self._async_notify_admins(
                        "🔒 Everyone Away (Guest Mode)",
                        f"All residents and guests are away. Executed: {', '.join(actions_taken)}.",
                        priority="normal",
                    )

        event_record = {
            "timestamp": _now_local().isoformat(),
            "decision": decision,
            "changed_entity_id": changed_entity_id,
            "actions_taken": actions_taken,
            "guest_mode_active": guest_active,
        }
        self._last_geofence_event = event_record
        return {
            **event_record,
            "snapshot": snap,
        }

    # ------------------------------------------------------------------
    # Lock codes & climate helpers (preserved from v0.6.x)
    # ------------------------------------------------------------------

    def _discover_guest_climates(self) -> list[str]:
        """Dynamically discover climate entities in guest-named areas (direct or via device) or with guest names."""
        if not hasattr(self.hass, "states"):
            return []
        guest_area_ids, ent_area_map, _ = self._build_entity_area_and_platform_maps()

        matched: list[str] = []
        for st in self.hass.states.async_all("climate"):
            eid = str(getattr(st, "entity_id", "") or "")
            fname = str((getattr(st, "attributes", {}) or {}).get("friendly_name", "") or "")
            if (
                ent_area_map.get(eid) in guest_area_ids
                or "guest" in eid.lower()
                or "guest" in fname.lower()
            ):
                matched.append(eid)
        return matched

    def _get_lock_platform(self, lock_eid: str) -> str | None:
        """Return the integration platform for a lock entity from entity_registry."""
        try:
            ent_reg = er.async_get(self.hass)
            entry = ent_reg.async_get(lock_eid)
            plat = getattr(entry, "platform", None) if entry else None
            if isinstance(plat, str) and plat.strip():
                return plat.strip().lower()
        except Exception:
            pass
        return None

    async def _async_dispatch_verified_lock_code(
        self,
        lock_eid: str,
        services: dict[str, Any],
        action: str,
        guest_code: str = "",
        code_slot: int = DEFAULT_GUEST_LOCK_SLOT,
    ) -> bool:
        """Call only lock usercode services with verified payloads for the lock's platform."""
        lcm = (self.hass.data.get(DOMAIN, {}) if isinstance(getattr(self.hass, "data", None), dict) else {}).get("lock_code_manager")
        if lcm is not None and hasattr(lcm, "async_dispatch_verified_lock_code"):
            return await lcm.async_dispatch_verified_lock_code(
                lock_eid,
                services,
                action,
                name=DEFAULT_GUEST_CODE_NAME,
                code=guest_code,
                code_slot=code_slot,
            )
        platform = self._get_lock_platform(lock_eid)
        try:
            if platform == "schlage" and (
                "add_code" in services.get("schlage", {})
                if action == "add"
                else "delete_code" in services.get("schlage", {})
            ):
                if action == "add":
                    await self.hass.services.async_call(
                        "schlage",
                        "add_code",
                        {
                            "name": DEFAULT_GUEST_CODE_NAME,
                            "code": guest_code,
                            "notify_on_use": True,
                        },
                        target={"entity_id": lock_eid},
                        blocking=False,
                    )
                else:
                    await self.hass.services.async_call(
                        "schlage",
                        "delete_code",
                        {"name": DEFAULT_GUEST_CODE_NAME},
                        target={"entity_id": lock_eid},
                        blocking=False,
                    )
                return True

            if platform == "zwave_js" and (
                "set_lock_usercode" in services.get("zwave_js", {})
                if action == "add"
                else "clear_lock_usercode" in services.get("zwave_js", {})
            ):
                if action == "add":
                    await self.hass.services.async_call(
                        "zwave_js",
                        "set_lock_usercode",
                        {
                            "entity_id": lock_eid,
                            "code_slot": code_slot,
                            "usercode": guest_code,
                        },
                        blocking=False,
                    )
                else:
                    await self.hass.services.async_call(
                        "zwave_js",
                        "clear_lock_usercode",
                        {
                            "entity_id": lock_eid,
                            "code_slot": code_slot,
                        },
                        blocking=False,
                    )
                return True

            if platform == "zha" and (
                "set_lock_user_code" in services.get("zha", {})
                if action == "add"
                else "clear_lock_user_code" in services.get("zha", {})
            ):
                if action == "add":
                    await self.hass.services.async_call(
                        "zha",
                        "set_lock_user_code",
                        {
                            "entity_id": lock_eid,
                            "code_slot": code_slot,
                            "user_code": guest_code,
                        },
                        blocking=False,
                    )
                else:
                    await self.hass.services.async_call(
                        "zha",
                        "clear_lock_user_code",
                        {
                            "entity_id": lock_eid,
                            "code_slot": code_slot,
                        },
                        blocking=False,
                    )
                return True
        except Exception as err:
            _LOGGER.debug(
                "Failed %s guest code on %s (%s): %s",
                action,
                lock_eid,
                platform,
                err,
            )
        return False

    async def _async_program_lock_codes(
        self,
        guest_code: str,
        selected_locks: list[str],
        code_slot: int,
    ) -> list[str]:
        """Program temporary guest code only on user-selected locks with verified platforms."""
        if (
            not guest_code
            or not selected_locks
            or not hasattr(self.hass, "services")
            or not hasattr(self.hass, "states")
        ):
            return []
        services = self.hass.services.async_services()
        available_locks = {
            st.entity_id
            for st in self.hass.states.async_all("lock")
            if st.state not in ("unavailable", "unknown")
        }
        programmed: list[str] = []
        for lock_eid in selected_locks:
            if lock_eid not in available_locks:
                continue
            if await self._async_dispatch_verified_lock_code(
                lock_eid, services, "add", guest_code, code_slot
            ):
                programmed.append(lock_eid)
        return programmed

    async def _async_clear_lock_codes(
        self,
        lock_eids: list[str],
        code_slot: int,
    ) -> list[str]:
        """Clear temporary guest code from previously programmed locks."""
        if not lock_eids or not hasattr(self.hass, "services"):
            return []
        services = self.hass.services.async_services()
        cleared: list[str] = []
        for lock_eid in lock_eids:
            if await self._async_dispatch_verified_lock_code(
                lock_eid, services, "delete", code_slot=code_slot
            ):
                cleared.append(lock_eid)
        return cleared

    async def _async_apply_guest_climate(self, existing_snapshot: dict[str, Any]) -> dict[str, Any]:
        """Snapshot guest-area thermostats and apply comfortable climate settings."""
        if not hasattr(self.hass, "services") or not hasattr(self.hass, "states"):
            return existing_snapshot
        guest_climates = self._discover_guest_climates()
        if not guest_climates:
            return existing_snapshot

        snapshot = dict(existing_snapshot or {})
        is_celsius = False
        try:
            temp_unit = str(getattr(self.hass.config.units, "temperature_unit", "°F") or "°F")
            is_celsius = "C" in temp_unit.upper()
        except Exception:
            pass
        comfort_temp = 21.0 if is_celsius else 70.0

        for eid in guest_climates:
            st = self.hass.states.get(eid)
            if not st:
                continue
            attrs = dict(getattr(st, "attributes", {}) or {})
            if eid not in snapshot:
                snapshot[eid] = {
                    "hvac_mode": st.state,
                    "temperature": attrs.get("temperature"),
                    "target_temp_high": attrs.get("target_temp_high"),
                    "target_temp_low": attrs.get("target_temp_low"),
                    "preset_mode": attrs.get("preset_mode"),
                }
            hvac_modes = [str(m).lower() for m in (attrs.get("hvac_modes") or [])]
            try:
                if str(st.state).lower() == "off" and hvac_modes:
                    target_mode = (
                        "heat_cool"
                        if "heat_cool" in hvac_modes
                        else ("auto" if "auto" in hvac_modes else next((m for m in hvac_modes if m != "off"), None))
                    )
                    if target_mode:
                        await self.hass.services.async_call(
                            "climate",
                            "set_hvac_mode",
                            {"entity_id": eid, "hvac_mode": target_mode},
                            blocking=False,
                        )
                preset = str(attrs.get("preset_mode") or "").lower()
                preset_modes = [str(p).lower() for p in (attrs.get("preset_modes") or [])]
                if preset == "eco" and "none" in preset_modes:
                    await self.hass.services.async_call(
                        "climate",
                        "set_preset_mode",
                        {"entity_id": eid, "preset_mode": "none"},
                        blocking=False,
                    )
                elif attrs.get("temperature") is not None:
                    await self.hass.services.async_call(
                        "climate",
                        "set_temperature",
                        {"entity_id": eid, "temperature": comfort_temp},
                        blocking=False,
                    )
            except Exception as err:
                _LOGGER.debug("Could not set guest climate comfort on %s: %s", eid, err)

        return snapshot

    async def _async_restore_guest_climate(self, snapshot: dict[str, Any]) -> None:
        """Restore snapshotted guest-area thermostats when Guest Mode ends."""
        if not snapshot or not hasattr(self.hass, "services"):
            return
        for eid, snap in snapshot.items():
            if not isinstance(snap, dict):
                continue
            try:
                hvac_mode = snap.get("hvac_mode")
                if hvac_mode and hvac_mode not in ("unknown", "unavailable"):
                    await self.hass.services.async_call(
                        "climate",
                        "set_hvac_mode",
                        {"entity_id": eid, "hvac_mode": hvac_mode},
                        blocking=False,
                    )
                if snap.get("preset_mode"):
                    await self.hass.services.async_call(
                        "climate",
                        "set_preset_mode",
                        {"entity_id": eid, "preset_mode": snap["preset_mode"]},
                        blocking=False,
                    )
                if snap.get("temperature") is not None:
                    await self.hass.services.async_call(
                        "climate",
                        "set_temperature",
                        {"entity_id": eid, "temperature": snap["temperature"]},
                        blocking=False,
                    )
                elif snap.get("target_temp_high") is not None and snap.get("target_temp_low") is not None:
                    await self.hass.services.async_call(
                        "climate",
                        "set_temperature",
                        {
                            "entity_id": eid,
                            "target_temp_high": snap["target_temp_high"],
                            "target_temp_low": snap["target_temp_low"],
                        },
                        blocking=False,
                    )
            except Exception as err:
                _LOGGER.debug("Could not restore guest climate %s: %s", eid, err)

    async def async_handle_transition(self, enabled: bool) -> dict[str, Any]:
        """Execute automated Guest Mode ON or OFF actions."""
        rules = await self._async_load_rules()
        wizard = rules.get("wizard_state") or {}
        summary: dict[str, Any] = {
            "enabled": enabled,
            "locks": [],
            "climates": [],
            "auto_off_hours": 0,
            "ha_user": None,
            "mobile_apps": [],
            "dashboard_sync": None,
        }

        # Clear any pending overnight detection alert flag on either transition
        self._overnight_detected = False
        self._overnight_detected_at = ""
        self._overnight_trigger_sensors = []
        self.cancel_overnight_timer()

        if enabled:
            guest_code = str(wizard.get("guestLockCode") or "").strip()
            selected_locks = [
                str(eid).strip()
                for eid in (wizard.get("guestLockEntities") or [])
                if str(eid).strip().startswith("lock.")
            ]
            if not selected_locks and guest_code:
                # Auto-detect all PIN-code-manageable locks when none are explicitly pinned
                lcm = (self.hass.data.get(DOMAIN, {}) if isinstance(getattr(self.hass, "data", None), dict) else {}).get("lock_code_manager")
                if lcm is not None and hasattr(lcm, "async_discover_locks"):
                    try:
                        disc_locks = await lcm.async_discover_locks()
                        selected_locks = [
                            str(lk["entity_id"])
                            for lk in (disc_locks.get("locks") or [])
                            if lk.get("code_management_supported") and lk.get("entity_id")
                        ]
                    except Exception as err:
                        _LOGGER.debug("Guest Mode lock auto-discovery fallback: %s", err)
                if not selected_locks and hasattr(self.hass, "states") and hasattr(self.hass, "services"):
                    svcs = self.hass.services.async_services()
                    for st in (self.hass.states.async_all("lock") or []):
                        eid = str(getattr(st, "entity_id", "") or "")
                        plat = self._get_lock_platform(eid)
                        if (
                            (plat == "schlage" and "add_code" in svcs.get("schlage", {}))
                            or (plat == "zwave_js" and "set_lock_usercode" in svcs.get("zwave_js", {}))
                            or (plat == "zha" and "set_lock_user_code" in svcs.get("zha", {}))
                        ):
                            selected_locks.append(eid)
            try:
                code_slot = max(1, int(wizard.get("guestLockSlot") or DEFAULT_GUEST_LOCK_SLOT))
            except (TypeError, ValueError):
                code_slot = DEFAULT_GUEST_LOCK_SLOT
            programmed_locks = await self._async_program_lock_codes(
                guest_code, selected_locks, code_slot
            )
            summary["locks"] = programmed_locks

            snapshot = dict(rules.get("guest_mode_climate_snapshot") or {})
            if wizard.get("guestClimateComfort", True):
                snapshot = await self._async_apply_guest_climate(snapshot)
                summary["climates"] = list(snapshot.keys())

            auto_off_hours = int(
                rules.get("guest_mode_auto_off_hours")
                or wizard.get("guestAutoOffHours")
                or 0
            )
            summary["auto_off_hours"] = auto_off_hours
            updates: dict[str, Any] = {
                "guest_mode_enabled": True,
                "guest_mode_programmed_locks": programmed_locks,
                "guest_mode_programmed_slot": code_slot,
                "guest_mode_climate_snapshot": snapshot,
            }
            if auto_off_hours > 0:
                target_dt = datetime.now(timezone.utc) + timedelta(hours=auto_off_hours)
                updates["guest_mode_auto_off_at"] = target_dt.isoformat()
                self._schedule_auto_off_seconds(auto_off_hours * 3600.0, target_dt)
            else:
                self.cancel_auto_off_timer()
                updates["guest_mode_auto_off_at"] = ""
                self._update_switch_attributes({
                    "auto_off_at": None,
                    "overnight_occupancy_detected": False,
                })

            if self.rules_manager and hasattr(self.rules_manager, "async_save"):
                await self.rules_manager.async_save(updates)
        else:
            self.cancel_auto_off_timer()
            programmed_locks = list(rules.get("guest_mode_programmed_locks") or [])
            try:
                code_slot = max(
                    1,
                    int(
                        rules.get("guest_mode_programmed_slot")
                        or wizard.get("guestLockSlot")
                        or DEFAULT_GUEST_LOCK_SLOT
                    ),
                )
            except (TypeError, ValueError):
                code_slot = DEFAULT_GUEST_LOCK_SLOT
            cleared_locks = await self._async_clear_lock_codes(programmed_locks, code_slot)
            summary["locks"] = cleared_locks

            snapshot = dict(rules.get("guest_mode_climate_snapshot") or {})
            await self._async_restore_guest_climate(snapshot)
            summary["climates"] = list(snapshot.keys())

            self._update_switch_attributes({
                "auto_off_at": None,
                "overnight_occupancy_detected": False,
            })
            if self.rules_manager and hasattr(self.rules_manager, "async_save"):
                await self.rules_manager.async_save(
                    {
                        "guest_mode_enabled": False,
                        "guest_mode_programmed_locks": [],
                        "guest_mode_climate_snapshot": {},
                        "guest_mode_auto_off_at": "",
                    }
                )

        # Pillar 2: HA Guest User & Guest Mobile App enable/disable
        if bool(rules.get("guest_ha_user_management_enabled", True)):
            summary["ha_user"] = await self._async_set_guest_ha_user_active(enabled, rules)
        if bool(rules.get("guest_mobile_app_management_enabled", True)):
            summary["mobile_apps"] = await self._async_set_guest_mobile_apps_enabled(enabled, rules)

        # Pillar 4: Guest <-> Admin Dashboard visibility & sync
        dm = self.dashboard_manager
        if dm is None and isinstance(getattr(self.hass, "data", None), dict):
            dm = self.hass.data.get(DOMAIN, {}).get("dashboard_manager")
        if bool(rules.get("guest_dashboard_sync_enabled", True)) and dm is not None and hasattr(dm, "async_sync_guest_dashboard"):
            try:
                sync_res = await dm.async_sync_guest_dashboard(
                    guest_mode_active=enabled,
                    direction="admin_to_guest",
                )
                self._last_dashboard_sync = sync_res
                summary["dashboard_sync"] = sync_res
            except Exception as err:
                _LOGGER.debug("Guest dashboard sync during transition failed: %s", err)

        _LOGGER.info(
            "Otis Guest Mode %s (locks=%d, climates=%d, mobile_apps=%d, dashboard_synced=%s)",
            "activated" if enabled else "deactivated",
            len(summary["locks"]),
            len(summary["climates"]),
            len(summary["mobile_apps"]),
            bool(summary["dashboard_sync"] and summary["dashboard_sync"].get("success")),
        )
        return summary

    # ------------------------------------------------------------------
    # Summary (strictly scrubbed for capability_map & UI)
    # ------------------------------------------------------------------

    async def async_get_summary(self) -> dict[str, Any]:
        """Return strictly scrubbed Guest Mode summary safe for capability_map."""
        rules = await self._async_load_rules()
        active = is_guest_mode_active(self.hass) or bool(rules.get("guest_mode_enabled", False))
        sensors = self.discover_guest_room_sensors(rules)
        accounts = await self.async_discover_guest_accounts(rules)
        geo_snap = self.get_geofence_snapshot(rules)
        guest_url_path = str(rules.get("guest_dashboard_url_path") or GUEST_DASHBOARD_URL_PATH)

        dm = self.dashboard_manager
        if dm is None and isinstance(getattr(self.hass, "data", None), dict):
            dm = self.hass.data.get(DOMAIN, {}).get("dashboard_manager")
        dash_exists = False
        if dm is not None and hasattr(dm, "_dashboard_file_exists"):
            try:
                dash_exists = bool(dm._dashboard_file_exists(guest_url_path))
            except Exception:
                dash_exists = False

        return {
            "active": active,
            "auto_off_at": str(rules.get("guest_mode_auto_off_at") or ""),
            "auto_off_hours": int(rules.get("guest_mode_auto_off_hours") or 0),
            "overnight_detection": {
                "enabled": bool(rules.get("guest_overnight_detection_enabled", True)),
                "auto_activate": bool(rules.get("guest_overnight_auto_activate", False)),
                "window_start": str(rules.get("guest_overnight_window_start") or "22:00"),
                "window_end": str(rules.get("guest_overnight_window_end") or "06:30"),
                "min_minutes": int(rules.get("guest_overnight_min_minutes") or 20),
                "in_window": is_in_overnight_window(
                    _now_local(),
                    str(rules.get("guest_overnight_window_start") or "22:00"),
                    str(rules.get("guest_overnight_window_end") or "06:30"),
                ),
                "detected": self._overnight_detected,
                "detected_at": self._overnight_detected_at,
                "trigger_sensors": list(self._overnight_trigger_sensors),
                "sensors": sensors,
            },
            "accounts": {
                "ha_user_management_enabled": bool(rules.get("guest_ha_user_management_enabled", True)),
                "mobile_app_management_enabled": bool(rules.get("guest_mobile_app_management_enabled", True)),
                "selected_ha_user_id": str(rules.get("guest_ha_user_id") or ""),
                "selected_mobile_app_entry_ids": list(rules.get("guest_mobile_app_entry_ids") or []),
                "eligible_users": accounts["eligible_users"],
                "mobile_apps": accounts["mobile_apps"],
            },
            "geofence": {
                "enabled": bool(rules.get("guest_geofence_actions_enabled", True)),
                "lock_on_all_away": bool(rules.get("guest_geofence_lock_on_all_away", True)),
                "arm_away_on_all_away": bool(rules.get("guest_geofence_arm_away_on_all_away", False)),
                "disarm_on_guest_arrival": bool(rules.get("guest_geofence_disarm_on_guest_arrival", False)),
                "notify": bool(rules.get("guest_geofence_notify", True)),
                "last_event": self._last_geofence_event,
                "snapshot": geo_snap,
            },
            "dashboard_sync": {
                "enabled": bool(rules.get("guest_dashboard_sync_enabled", True)),
                "url_path": guest_url_path,
                "hide_when_inactive": bool(rules.get("guest_dashboard_hide_when_inactive", True)),
                "allowed_areas": list(rules.get("guest_dashboard_allowed_areas") or []),
                "exists": dash_exists,
                "last_sync": self._last_dashboard_sync,
            },
        }
