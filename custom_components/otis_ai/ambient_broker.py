"""Unified Ambient Broker for adaptive lighting and glare-aware cover orchestration.

Replaces sprawling helper-backed ``lighting_router`` and ``covers_router`` scripts
with zero-hardcoding dynamic discovery of solar angles, weather, bed occupancy,
quiet hours, and Guest Mode state.
"""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
import logging
import re
import time
from typing import Any

from homeassistant.core import Context, Event, HomeAssistant, callback
try:
    from homeassistant.helpers.event import async_track_time_interval
except ImportError:  # pragma: no cover - minimal test stubs
    async_track_time_interval = None  # type: ignore[assignment]
try:
    from homeassistant.util import dt as dt_util
except ImportError:  # pragma: no cover - minimal test stubs
    dt_util = None  # type: ignore[assignment]

_LOGGER = logging.getLogger(__name__)

_VALID_TRIGGER_MODES = frozenset({"sun_elevation", "time_of_day", "hybrid", "lux"})
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

_CLOUDY_WEATHER_STATES = frozenset({
    "cloudy",
    "partlycloudy",
    "rainy",
    "pouring",
    "fog",
    "snowy",
    "snowy-rainy",
    "hail",
    "lightning",
    "lightning-rainy",
})

_BED_SENSOR_TOKENS = ("is_in_bed", "_in_bed", "bed_occupancy", "bed_presence")


class AmbientBroker:
    """Central decision and control broker for adaptive lighting and smart covers."""

    def __init__(self, hass: HomeAssistant, *, rules_manager: Any = None) -> None:
        """Initialize the Ambient Broker."""
        self.hass = hass
        self.rules_manager = rules_manager
        self._last_lighting_decision: dict[str, Any] | None = None
        self._last_cover_decision: dict[str, Any] | None = None
        self._decision_history: deque[dict[str, Any]] = deque(maxlen=20)
        self._unsub_rules_bus: Callable[[], None] | None = None
        self._unsub_lighting_timer: Callable[[], None] | None = None
        self._unsub_covers_timer: Callable[[], None] | None = None
        self._lighting_tick_running = False
        self._covers_tick_running = False
        self._last_schedule_lighting_phase: str | None = None
        self._schedule_lighting_last_run: float | None = None
        self._schedule_covers_last_run: float | None = None

    @staticmethod
    def _parse_hhmm(value: str | None) -> int | None:
        """Parse an HH:MM string into minutes since midnight (0..1439)."""
        raw = str(value or "").strip()
        if not raw or not _HHMM_RE.match(raw):
            return None
        hh, mm = (int(p) for p in raw.split(":", 1))
        return hh * 60 + mm

    @staticmethod
    def _now_local(now: datetime | None = None) -> datetime:
        """Return provided datetime or local HA datetime."""
        if isinstance(now, datetime):
            return now
        if dt_util is not None and hasattr(dt_util, "now"):
            try:
                val = dt_util.now()
                if isinstance(val, datetime):
                    return val
            except Exception:
                pass
        return datetime.now()

    @staticmethod
    def _is_in_time_window(cur_min: int, start_min: int, end_min: int) -> bool:
        """Return True if cur_min is within [start_min, end_min), supporting overnight wrap."""
        if start_min <= end_min:
            return start_min <= cur_min < end_min
        return cur_min >= start_min or cur_min < end_min

    def _discover_lux_sensors(self) -> list[str]:
        """Dynamically discover illuminance sensor entity IDs."""
        states = getattr(self.hass, "states", None)
        if not states or not hasattr(states, "async_all"):
            return []
        try:
            sensors = list(states.async_all("sensor") or [])
        except TypeError:
            try:
                sensors = [
                    s for s in states.async_all()
                    if str(getattr(s, "entity_id", "")).startswith("sensor.")
                ]
            except Exception:
                return []
        except Exception:
            return []
        found: list[str] = []
        for st in sensors:
            eid = str(getattr(st, "entity_id", "") or "").strip()
            if not eid.startswith("sensor."):
                continue
            attrs = getattr(st, "attributes", None) or {}
            dc = str(attrs.get("device_class") or "").strip().lower()
            unit = str(attrs.get("unit_of_measurement") or "").strip().lower()
            if dc == "illuminance" or unit in ("lx", "lux"):
                if eid not in found:
                    found.append(eid)
        return sorted(found)

    def _get_lux_reading(self, sensor_entity_id: str | None = None) -> tuple[float | None, str | None]:
        """Read current illuminance value from explicit or auto-discovered lux sensor."""
        states = getattr(self.hass, "states", None)
        if not states or not hasattr(states, "get"):
            return None, None
        candidates: list[str]
        explicit = str(sensor_entity_id or "").strip()
        if explicit:
            candidates = [explicit] if explicit.startswith("sensor.") else []
        else:
            candidates = self._discover_lux_sensors()
        for eid in candidates:
            st = states.get(eid)
            if st is None:
                continue
            raw = str(getattr(st, "state", "") or "").strip().lower()
            if raw in ("", "unknown", "unavailable", "none"):
                continue
            try:
                return float(raw), eid
            except (ValueError, TypeError):
                continue
        return None, (candidates[0] if candidates else None)

    def start(self) -> None:
        """Subscribe to rules updates and arm any enabled autonomous schedules."""
        bus = getattr(self.hass, "bus", None)
        if self._unsub_rules_bus is None and bus is not None and hasattr(bus, "async_listen"):
            @callback
            def _on_rules_updated(_event: Event) -> None:
                self.refresh_schedules()

            try:
                unsub = bus.async_listen("otis_ai_rules_updated", _on_rules_updated)
                if callable(unsub):
                    self._unsub_rules_bus = unsub
            except Exception as err:
                _LOGGER.debug("AmbientBroker could not subscribe to otis_ai_rules_updated: %s", err)
        self.refresh_schedules()

    def stop(self) -> None:
        """Unsubscribe from rules bus and cancel all autonomous schedule timers."""
        for attr in ("_unsub_rules_bus", "_unsub_lighting_timer", "_unsub_covers_timer"):
            unsub = getattr(self, attr, None)
            if callable(unsub):
                try:
                    unsub()
                except Exception:
                    pass
            setattr(self, attr, None)

    def refresh_schedules(self) -> None:
        """Re-arm optional autonomous evaluation timers based on current rules."""
        for attr in ("_unsub_lighting_timer", "_unsub_covers_timer"):
            unsub = getattr(self, attr, None)
            if callable(unsub):
                try:
                    unsub()
                except Exception:
                    pass
            setattr(self, attr, None)

        rules = self._get_rules()
        lighting_enabled = bool(rules.get("ambient_schedule_lighting_enabled", False))
        lighting_targets = self._normalize_targets(rules.get("ambient_schedule_lighting_targets"), "light")
        covers_enabled = bool(rules.get("ambient_schedule_covers_enabled", False))
        covers_targets = self._normalize_targets(rules.get("ambient_schedule_covers_targets"), "cover")

        if not lighting_enabled or not lighting_targets:
            self._last_schedule_lighting_phase = None

        if async_track_time_interval is None:
            return

        if lighting_enabled and lighting_targets:
            try:
                interval_m = max(1, min(60, int(rules.get("ambient_schedule_lighting_interval_minutes", 5))))
            except (ValueError, TypeError):
                interval_m = 5

            @callback
            def _on_lighting_timer(_now: datetime) -> None:
                create_task = getattr(self.hass, "async_create_task", None)
                if callable(create_task):
                    create_task(self.async_run_scheduled_lighting_tick(now=_now))

            try:
                unsub = async_track_time_interval(self.hass, _on_lighting_timer, timedelta(minutes=interval_m))
                if callable(unsub):
                    self._unsub_lighting_timer = unsub
            except Exception as err:
                _LOGGER.debug("AmbientBroker could not arm lighting schedule timer: %s", err)

        if covers_enabled and covers_targets:
            try:
                interval_m = max(1, min(60, int(rules.get("ambient_schedule_covers_interval_minutes", 10))))
            except (ValueError, TypeError):
                interval_m = 10

            @callback
            def _on_covers_timer(_now: datetime) -> None:
                create_task = getattr(self.hass, "async_create_task", None)
                if callable(create_task):
                    create_task(self.async_run_scheduled_covers_tick(now=_now))

            try:
                unsub = async_track_time_interval(self.hass, _on_covers_timer, timedelta(minutes=interval_m))
                if callable(unsub):
                    self._unsub_covers_timer = unsub
            except Exception as err:
                _LOGGER.debug("AmbientBroker could not arm covers schedule timer: %s", err)

    async def async_run_scheduled_lighting_tick(self, now: datetime | None = None) -> dict[str, Any] | None:
        """Execute one autonomous lighting evaluation tick with anti-fight phase transitions."""
        if self._lighting_tick_running:
            return None
        rules = self._get_rules()
        if not bool(rules.get("ambient_schedule_lighting_enabled", False)):
            return None
        targets = self._normalize_targets(rules.get("ambient_schedule_lighting_targets"), "light")
        if not targets:
            return None
        profile = str(rules.get("ambient_schedule_lighting_profile") or "inside_adaptive").strip().lower()
        self._lighting_tick_running = True
        try:
            self._schedule_lighting_last_run = time.time()
            on_eval = await self.async_evaluate_and_control_lighting(
                profile=profile,
                action="evaluate",
                source="autonomous_schedule",
                now=now,
                _record=False,
            )
            states = getattr(self.hass, "states", None)
            if on_eval.get("allowed"):
                if self._last_schedule_lighting_phase != "on":
                    off_targets = []
                    for eid in targets:
                        st = states.get(eid) if states and hasattr(states, "get") else None
                        if st is not None and str(getattr(st, "state", "") or "").lower() != "on":
                            off_targets.append(eid)
                    self._last_schedule_lighting_phase = "on"
                    if off_targets:
                        return await self.async_evaluate_and_control_lighting(
                            profile=profile,
                            action="turn_on",
                            target_lights=off_targets,
                            source="autonomous_schedule",
                            now=now,
                        )
                return on_eval

            off_eval = await self.async_evaluate_and_control_lighting(
                profile=profile,
                action="turn_off",
                target_lights=[],
                source="autonomous_schedule",
                now=now,
                _record=False,
            )
            if off_eval.get("allowed") and self._last_schedule_lighting_phase != "off":
                on_targets = []
                for eid in targets:
                    st = states.get(eid) if states and hasattr(states, "get") else None
                    if st is not None and str(getattr(st, "state", "") or "").lower() == "on":
                        on_targets.append(eid)
                self._last_schedule_lighting_phase = "off"
                if on_targets:
                    return await self.async_evaluate_and_control_lighting(
                        profile=profile,
                        action="turn_off",
                        target_lights=on_targets,
                        source="autonomous_schedule",
                        now=now,
                    )
            return off_eval
        finally:
            self._lighting_tick_running = False

    async def async_run_scheduled_covers_tick(self, now: datetime | None = None) -> dict[str, Any] | None:
        """Execute one autonomous glare-aware cover evaluation tick."""
        if self._covers_tick_running:
            return None
        rules = self._get_rules()
        if not bool(rules.get("ambient_schedule_covers_enabled", False)):
            return None
        targets = self._normalize_targets(rules.get("ambient_schedule_covers_targets"), "cover")
        if not targets:
            return None
        ctype = str(rules.get("ambient_schedule_covers_type") or "tilt").strip().lower()
        if ctype not in ("tilt", "position"):
            ctype = "tilt"
        self._covers_tick_running = True
        try:
            self._schedule_covers_last_run = time.time()
            return await self.async_control_covers(
                targets=targets,
                cover_type=ctype,
                profile="auto",
                now=now,
            )
        finally:
            self._covers_tick_running = False

    def _get_rules(self) -> dict[str, Any]:
        if self.rules_manager is not None and hasattr(self.rules_manager, "get_rules"):
            try:
                loaded = self.rules_manager.get_rules()
                if isinstance(loaded, dict):
                    return loaded
            except Exception:
                pass
        return {}

    def _get_sun_angles(self) -> tuple[float | None, float | None]:
        """Return (elevation, azimuth) from sun.sun or (None, None)."""
        states = getattr(self.hass, "states", None)
        if not states or not hasattr(states, "get"):
            return None, None
        sun_st = states.get("sun.sun")
        if sun_st is None:
            return None, None
        attrs = getattr(sun_st, "attributes", None) or {}
        elev = attrs.get("elevation")
        azim = attrs.get("azimuth")
        try:
            elev_f = float(elev) if elev is not None else None
        except (ValueError, TypeError):
            elev_f = None
        try:
            azim_f = float(azim) if azim is not None else None
        except (ValueError, TypeError):
            azim_f = None
        return elev_f, azim_f

    def _get_weather_condition(self) -> str:
        """Return the first active weather.* entity condition string."""
        states = getattr(self.hass, "states", None)
        if not states or not hasattr(states, "async_all"):
            return "unknown"
        try:
            weathers = list(states.async_all("weather") or [])
        except TypeError:
            try:
                weathers = [
                    s for s in states.async_all()
                    if str(getattr(s, "entity_id", "")).startswith("weather.")
                ]
            except Exception:
                return "unknown"
        except Exception:
            return "unknown"
        for st in weathers:
            val = str(getattr(st, "state", "") or "").strip().lower()
            if val and val not in ("unknown", "unavailable", "none"):
                return val
        return "unknown"

    def _get_bed_occupancy(self) -> tuple[bool, list[str]]:
        """Dynamically detect active bed-occupancy binary_sensors."""
        states = getattr(self.hass, "states", None)
        if not states or not hasattr(states, "async_all"):
            return False, []
        try:
            sensors = list(states.async_all("binary_sensor") or [])
        except TypeError:
            try:
                sensors = [
                    s for s in states.async_all()
                    if str(getattr(s, "entity_id", "")).startswith("binary_sensor.")
                ]
            except Exception:
                return False, []
        except Exception:
            return False, []
        active: list[str] = []
        for st in sensors:
            eid = str(getattr(st, "entity_id", "") or "").lower()
            if not any(tok in eid for tok in _BED_SENSOR_TOKENS):
                continue
            val = str(getattr(st, "state", "") or "").strip().lower()
            if val == "on":
                active.append(str(getattr(st, "entity_id", "")))
        return bool(active), sorted(active)

    def _is_quiet_hours(self, now: datetime | None = None) -> bool:
        """Evaluate quiet hours from Otis behavioral rules."""
        rules = self._get_rules()
        if not rules.get("quiet_hours_enabled", False):
            return False
        start_s = str(rules.get("quiet_hours_start") or "22:00").strip()
        end_s = str(rules.get("quiet_hours_end") or "07:00").strip()
        try:
            sh, sm = (int(x) for x in start_s.split(":", 1))
            eh, em = (int(x) for x in end_s.split(":", 1))
        except (ValueError, TypeError):
            return False
        cur = self._now_local(now)
        cur_min = cur.hour * 60 + cur.minute
        start_min = sh * 60 + sm
        end_min = eh * 60 + em
        return self._is_in_time_window(cur_min, start_min, end_min)

    def _is_guest_mode(self) -> bool:
        """Detect Guest Mode from Otis switch, any input_boolean.*guest_mode*, or rules."""
        states = getattr(self.hass, "states", None)
        if states and hasattr(states, "get"):
            sw = states.get("switch.otis_guest_mode")
            if sw and str(getattr(sw, "state", "")).lower() == "on":
                return True
        if states and hasattr(states, "async_all"):
            try:
                for st in states.async_all("input_boolean") or []:
                    eid = str(getattr(st, "entity_id", "") or "").lower()
                    if "guest_mode" in eid and str(getattr(st, "state", "")).lower() == "on":
                        return True
            except Exception:
                pass
        return bool(self._get_rules().get("guest_mode_enabled", False))

    @staticmethod
    def _normalize_targets(raw: list[str] | str | None, domain_prefix: str) -> list[str]:
        if not raw:
            return []
        items = [raw] if isinstance(raw, str) else list(raw)
        out: list[str] = []
        for item in items:
            eid = str(item or "").strip()
            if eid and eid.startswith(f"{domain_prefix}.") and eid not in out:
                out.append(eid)
        return out

    async def async_evaluate_and_control_lighting(
        self,
        *,
        profile: str = "inside_adaptive",
        action: str = "evaluate",
        target_lights: list[str] | str | None = None,
        source: str = "",
        sun_on_below: float | None = None,
        sun_off_above: float | None = None,
        cloudy_offset_deg: float | None = None,
        block_when_in_bed: bool | None = None,
        block_during_quiet_hours: bool | None = None,
        manual_override_active: bool = False,
        brightness_pct: int | None = None,
        trigger_mode: str | None = None,
        earliest_time: str | None = None,
        latest_time: str | None = None,
        lux_sensor: str | None = None,
        lux_on_below: float | None = None,
        lux_off_above: float | None = None,
        context: Context | None = None,
        now: datetime | None = None,
        _record: bool = True,
    ) -> dict[str, Any]:
        """Evaluate adaptive lighting rules and optionally execute light.turn_on/turn_off."""
        rules = self._get_rules()
        custom_profiles = rules.get("ambient_lighting_custom_profiles")
        custom_map = custom_profiles if isinstance(custom_profiles, dict) else {}
        prof = str(profile or "inside_adaptive").strip().lower()
        act = str(action or "evaluate").strip().lower()
        cur_dt = self._now_local(now)
        cur_min = cur_dt.hour * 60 + cur_dt.minute
        elev, _azim = self._get_sun_angles()
        weather = self._get_weather_condition()
        is_cloudy = weather in _CLOUDY_WEATHER_STATES
        in_bed, bed_sensors = self._get_bed_occupancy()
        quiet_active = self._is_quiet_hours(now=cur_dt)
        guest_mode = self._is_guest_mode()

        custom_cfg = next(
            (v for k, v in custom_map.items() if str(k).strip().lower() == prof and isinstance(v, dict)),
            None,
        )
        eff_trigger_mode = str(
            trigger_mode
            if trigger_mode is not None
            else (custom_cfg.get("trigger_mode") if custom_cfg and custom_cfg.get("trigger_mode") is not None else rules.get("ambient_lighting_trigger_mode", "sun_elevation"))
        ).strip().lower()
        eff_earliest = str(
            earliest_time
            if earliest_time is not None
            else (custom_cfg.get("earliest_time") if custom_cfg and custom_cfg.get("earliest_time") is not None else rules.get("ambient_lighting_earliest_time", ""))
        ).strip()
        eff_latest = str(
            latest_time
            if latest_time is not None
            else (custom_cfg.get("latest_time") if custom_cfg and custom_cfg.get("latest_time") is not None else rules.get("ambient_lighting_latest_time", ""))
        ).strip()
        eff_lux_sensor = str(
            lux_sensor
            if lux_sensor is not None
            else (custom_cfg.get("lux_sensor") if custom_cfg and custom_cfg.get("lux_sensor") is not None else rules.get("ambient_lighting_lux_sensor", ""))
        ).strip()
        eff_lux_on_below = float(
            lux_on_below
            if lux_on_below is not None
            else (custom_cfg.get("lux_on_below") if custom_cfg and custom_cfg.get("lux_on_below") is not None else rules.get("ambient_lighting_lux_on_below", 50.0))
        )
        eff_lux_off_above = float(
            lux_off_above
            if lux_off_above is not None
            else (custom_cfg.get("lux_off_above") if custom_cfg and custom_cfg.get("lux_off_above") is not None else rules.get("ambient_lighting_lux_off_above", 150.0))
        )
        lux_val: float | None = None
        resolved_lux_sensor: str | None = eff_lux_sensor or None
        eff_lux_threshold: float | None = (
            (eff_lux_off_above if act == "turn_off" else eff_lux_on_below)
            if eff_trigger_mode in ("lux", "hybrid")
            else None
        )

        valid_profiles = {"inside_adaptive", "outside_adaptive", "arrival", "bed_navigation"} | {
            str(k).strip().lower() for k in custom_map
        }
        if prof not in valid_profiles:
            decision = {
                "success": False,
                "allowed": False,
                "reason": f"Unsupported lighting profile '{prof}'",
                "blocked_by": "invalid_profile",
                "profile": prof,
                "action": act,
                "source": source,
                "trigger_mode": eff_trigger_mode,
                "earliest_time": eff_earliest,
                "latest_time": eff_latest,
                "lux_sensor": resolved_lux_sensor,
                "lux_value": lux_val,
                "lux_threshold": eff_lux_threshold,
                "sun_elevation": elev,
                "weather_condition": weather,
                "effective_threshold": None,
                "in_bed": in_bed,
                "quiet_hours": quiet_active,
                "guest_mode": guest_mode,
                "executed_entities": [],
                "timestamp": time.time(),
            }
            if _record:
                self._record_decision(decision, is_lighting=True)
            return decision

        if act not in ("evaluate", "turn_on", "turn_off"):
            decision = {
                "success": False,
                "allowed": False,
                "reason": f"Unsupported lighting action '{act}'",
                "blocked_by": "invalid_action",
                "profile": prof,
                "action": act,
                "source": source,
                "trigger_mode": eff_trigger_mode,
                "earliest_time": eff_earliest,
                "latest_time": eff_latest,
                "lux_sensor": resolved_lux_sensor,
                "lux_value": lux_val,
                "lux_threshold": eff_lux_threshold,
                "sun_elevation": elev,
                "weather_condition": weather,
                "effective_threshold": None,
                "in_bed": in_bed,
                "quiet_hours": quiet_active,
                "guest_mode": guest_mode,
                "executed_entities": [],
                "timestamp": time.time(),
            }
            if _record:
                self._record_decision(decision, is_lighting=True)
            return decision

        if eff_trigger_mode not in _VALID_TRIGGER_MODES:
            decision = {
                "success": False,
                "allowed": False,
                "reason": f"Unsupported trigger_mode '{eff_trigger_mode}'",
                "blocked_by": "invalid_trigger_mode",
                "profile": prof,
                "action": act,
                "source": source,
                "trigger_mode": eff_trigger_mode,
                "earliest_time": eff_earliest,
                "latest_time": eff_latest,
                "lux_sensor": resolved_lux_sensor,
                "lux_value": lux_val,
                "lux_threshold": eff_lux_threshold,
                "sun_elevation": elev,
                "weather_condition": weather,
                "effective_threshold": None,
                "in_bed": in_bed,
                "quiet_hours": quiet_active,
                "guest_mode": guest_mode,
                "executed_entities": [],
                "timestamp": time.time(),
            }
            if _record:
                self._record_decision(decision, is_lighting=True)
            return decision

        # Defaults per profile (admin-configurable via Rules UI + custom profiles)
        eff_cloudy_offset = float(
            rules.get("ambient_lighting_cloudy_offset_deg", 4.0) if cloudy_offset_deg is None else cloudy_offset_deg
        )
        if custom_cfg is not None:
            on_below = float(custom_cfg.get("sun_on_below", 0.0) if sun_on_below is None else sun_on_below)
            off_above = float(custom_cfg.get("sun_off_above", 5.0) if sun_off_above is None else sun_off_above)
            eff_block_bed = bool(custom_cfg.get("block_when_in_bed", True) if block_when_in_bed is None else block_when_in_bed)
            eff_block_quiet = bool(custom_cfg.get("block_during_quiet_hours", True) if block_during_quiet_hours is None else block_during_quiet_hours)
        elif prof == "inside_adaptive":
            on_below = float(rules.get("ambient_lighting_inside_on_below", 0.0) if sun_on_below is None else sun_on_below)
            off_above = float(rules.get("ambient_lighting_inside_off_above", 5.0) if sun_off_above is None else sun_off_above)
            eff_block_bed = bool(rules.get("ambient_lighting_block_in_bed", True) if block_when_in_bed is None else block_when_in_bed)
            eff_block_quiet = bool(rules.get("ambient_lighting_block_quiet_hours", True) if block_during_quiet_hours is None else block_during_quiet_hours)
        elif prof == "outside_adaptive":
            on_below = float(rules.get("ambient_lighting_outside_on_below", -1.0) if sun_on_below is None else sun_on_below)
            off_above = float(rules.get("ambient_lighting_outside_off_above", 3.0) if sun_off_above is None else sun_off_above)
            eff_block_bed = False if block_when_in_bed is None else bool(block_when_in_bed)
            eff_block_quiet = False if block_during_quiet_hours is None else bool(block_during_quiet_hours)
        elif prof == "arrival":
            on_below = 2.0 if sun_on_below is None else float(sun_on_below)
            off_above = 5.0 if sun_off_above is None else float(sun_off_above)
            eff_block_bed = False if block_when_in_bed is None else bool(block_when_in_bed)
            eff_block_quiet = False if block_during_quiet_hours is None else bool(block_during_quiet_hours)
        else:  # bed_navigation
            on_below = 0.0 if sun_on_below is None else float(sun_on_below)
            off_above = 5.0 if sun_off_above is None else float(sun_off_above)
            eff_block_bed = False if block_when_in_bed is None else bool(block_when_in_bed)
            eff_block_quiet = False if block_during_quiet_hours is None else bool(block_during_quiet_hours)

        eff_threshold: float | None = None
        if act == "turn_off":
            eff_threshold = off_above
        elif act in ("turn_on", "evaluate"):
            apply_cloudy = is_cloudy and (prof in ("inside_adaptive", "outside_adaptive") or custom_cfg is not None)
            eff_threshold = on_below + (eff_cloudy_offset if apply_cloudy else 0.0)

        if eff_trigger_mode == "lux" or (eff_trigger_mode == "hybrid" and eff_lux_sensor):
            lux_val, resolved_lux_sensor = self._get_lux_reading(eff_lux_sensor or None)

        earliest_min = self._parse_hhmm(eff_earliest)
        latest_min = self._parse_hhmm(eff_latest)

        allowed = True
        blocked_by: str | None = None
        reason = "Allowed by Ambient Broker"

        if manual_override_active:
            allowed, blocked_by, reason = False, "manual_override", "Blocked because manual override is active"
        elif act == "turn_on" and eff_block_bed and in_bed:
            allowed, blocked_by, reason = False, "in_bed", f"Blocked while resident is in bed ({', '.join(bed_sensors)})"
        elif act == "turn_on" and eff_block_quiet and quiet_active and not guest_mode:
            allowed, blocked_by, reason = False, "quiet_hours", "Blocked during quiet hours"
        elif prof == "bed_navigation":
            if act == "turn_on":
                allowed, blocked_by, reason = False, "bed_navigation_policy", "bed_navigation allows turn_off only unless overridden"
            else:
                reason = "Allowed bed_navigation turn_off"
        elif eff_trigger_mode == "time_of_day":
            cur_label = f"{cur_dt.hour:02d}:{cur_dt.minute:02d}"
            if earliest_min is None and latest_min is None:
                allowed = False
                blocked_by = "time_of_day"
                reason = "time_of_day trigger requires earliest_time and/or latest_time"
            elif earliest_min is not None and latest_min is not None:
                in_win = self._is_in_time_window(cur_min, earliest_min, latest_min)
                if act in ("turn_on", "evaluate"):
                    if not in_win:
                        allowed, blocked_by = False, "time_of_day"
                        reason = f"Current time {cur_label} is outside window {eff_earliest}–{eff_latest}"
                    else:
                        reason = f"Current time {cur_label} is inside window {eff_earliest}–{eff_latest}"
                elif in_win:
                    allowed, blocked_by = False, "time_of_day"
                    reason = f"Current time {cur_label} is still inside window {eff_earliest}–{eff_latest}"
                else:
                    reason = f"Current time {cur_label} is outside window {eff_earliest}–{eff_latest}; turn_off allowed"
            elif earliest_min is not None:
                if act in ("turn_on", "evaluate"):
                    if cur_min < earliest_min:
                        allowed, blocked_by = False, "time_of_day"
                        reason = f"Current time {cur_label} is before earliest_time {eff_earliest}"
                    else:
                        reason = f"Current time {cur_label} is at or after earliest_time {eff_earliest}"
                elif cur_min >= earliest_min:
                    allowed, blocked_by = False, "time_of_day"
                    reason = f"Current time {cur_label} is at or after earliest_time {eff_earliest}"
                else:
                    reason = f"Current time {cur_label} is before earliest_time {eff_earliest}; turn_off allowed"
            elif latest_min is not None:
                if act in ("turn_on", "evaluate"):
                    if cur_min >= latest_min:
                        allowed, blocked_by = False, "time_of_day"
                        reason = f"Current time {cur_label} is at or after latest_time {eff_latest}"
                    else:
                        reason = f"Current time {cur_label} is before latest_time {eff_latest}"
                elif cur_min < latest_min:
                    allowed, blocked_by = False, "time_of_day"
                    reason = f"Current time {cur_label} is before latest_time {eff_latest}"
                else:
                    reason = f"Current time {cur_label} is at or after latest_time {eff_latest}; turn_off allowed"
        elif eff_trigger_mode == "lux":
            if lux_val is not None:
                if act in ("turn_on", "evaluate"):
                    if lux_val > eff_lux_on_below:
                        allowed, blocked_by = False, "lux"
                        reason = f"Illuminance {lux_val:.1f} lx ({resolved_lux_sensor}) is above turn-on threshold {eff_lux_on_below:.1f} lx"
                    else:
                        reason = f"Illuminance {lux_val:.1f} lx ({resolved_lux_sensor}) satisfies turn-on threshold {eff_lux_on_below:.1f} lx"
                elif lux_val < eff_lux_off_above:
                    allowed, blocked_by = False, "lux"
                    reason = f"Illuminance {lux_val:.1f} lx ({resolved_lux_sensor}) is below turn-off threshold {eff_lux_off_above:.1f} lx"
                else:
                    reason = f"Illuminance {lux_val:.1f} lx ({resolved_lux_sensor}) satisfies turn-off threshold {eff_lux_off_above:.1f} lx"
            elif elev is not None and eff_threshold is not None:
                if act in ("turn_on", "evaluate") and elev > eff_threshold:
                    allowed, blocked_by = False, "sun_elevation"
                    reason = f"Lux unavailable; fallback sun elevation {elev:.1f}° is above {eff_threshold:.1f}°"
                elif act == "turn_off" and elev < eff_threshold:
                    allowed, blocked_by = False, "sun_elevation"
                    reason = f"Lux unavailable; fallback sun elevation {elev:.1f}° is below {eff_threshold:.1f}°"
                else:
                    reason = f"Lux unavailable; fallback sun elevation {elev:.1f}° satisfies threshold {eff_threshold:.1f}°"
            else:
                allowed, blocked_by = False, "lux_unavailable"
                reason = "No readable illuminance sensor or solar elevation available"
        elif eff_trigger_mode == "hybrid":
            cur_label = f"{cur_dt.hour:02d}:{cur_dt.minute:02d}"
            def _eval_hybrid_on_metric() -> tuple[bool, str | None, str]:
                sun_ok = elev is not None and eff_threshold is not None and elev <= eff_threshold
                lux_ok = bool(eff_lux_sensor) and lux_val is not None and lux_val <= eff_lux_on_below
                if sun_ok:
                    return True, None, f"Sun elevation {elev:.1f}° satisfies hybrid threshold {eff_threshold:.1f}°"
                if lux_ok:
                    return True, None, f"Illuminance {lux_val:.1f} lx ({resolved_lux_sensor}) satisfies hybrid threshold {eff_lux_on_below:.1f} lx"
                if elev is not None and eff_threshold is not None:
                    return False, "sun_elevation", f"Sun elevation {elev:.1f}° is above hybrid threshold {eff_threshold:.1f}°"
                if eff_lux_sensor and lux_val is not None:
                    return False, "lux", f"Illuminance {lux_val:.1f} lx ({resolved_lux_sensor}) is above hybrid threshold {eff_lux_on_below:.1f} lx"
                return True, None, "Allowed by hybrid mode (no solar/lux metric available)"

            if act in ("turn_on", "evaluate"):
                if earliest_min is not None and latest_min is not None and earliest_min <= latest_min:
                    if cur_min < earliest_min:
                        allowed, blocked_by = False, "time_clamp"
                        reason = f"Current time {cur_label} is before earliest_time clamp {eff_earliest}"
                    elif cur_min >= latest_min:
                        reason = f"Allowed by hybrid latest_time clamp ({cur_label} >= {eff_latest})"
                    else:
                        allowed, blocked_by, reason = _eval_hybrid_on_metric()
                elif earliest_min is not None and latest_min is not None and earliest_min > latest_min:
                    if not self._is_in_time_window(cur_min, earliest_min, latest_min):
                        allowed, blocked_by = False, "time_clamp"
                        reason = f"Current time {cur_label} is outside hybrid window {eff_earliest}–{eff_latest}"
                    else:
                        allowed, blocked_by, reason = _eval_hybrid_on_metric()
                elif earliest_min is not None:
                    if cur_min < earliest_min:
                        allowed, blocked_by = False, "time_clamp"
                        reason = f"Current time {cur_label} is before earliest_time clamp {eff_earliest}"
                    else:
                        allowed, blocked_by, reason = _eval_hybrid_on_metric()
                elif latest_min is not None:
                    if cur_min >= latest_min:
                        reason = f"Allowed by hybrid latest_time clamp ({cur_label} >= {eff_latest})"
                    else:
                        allowed, blocked_by, reason = _eval_hybrid_on_metric()
                else:
                    allowed, blocked_by, reason = _eval_hybrid_on_metric()
            else:  # turn_off in hybrid mode
                if (
                    earliest_min is not None
                    and latest_min is not None
                    and earliest_min > latest_min
                    and not self._is_in_time_window(cur_min, earliest_min, latest_min)
                ):
                    reason = f"Current time {cur_label} is outside hybrid window {eff_earliest}–{eff_latest}; turn_off allowed"
                elif elev is not None and eff_threshold is not None:
                    if elev < eff_threshold:
                        allowed, blocked_by = False, "sun_elevation"
                        reason = f"Sun elevation {elev:.1f}° is below turn-off threshold {eff_threshold:.1f}°"
                    else:
                        reason = f"Sun elevation {elev:.1f}° satisfies turn-off threshold {eff_threshold:.1f}°"
                elif eff_lux_sensor and lux_val is not None:
                    if lux_val < eff_lux_off_above:
                        allowed, blocked_by = False, "lux"
                        reason = f"Illuminance {lux_val:.1f} lx ({resolved_lux_sensor}) is below turn-off threshold {eff_lux_off_above:.1f} lx"
                    else:
                        reason = f"Illuminance {lux_val:.1f} lx ({resolved_lux_sensor}) satisfies turn-off threshold {eff_lux_off_above:.1f} lx"
        elif elev is not None and eff_threshold is not None:
            if act in ("turn_on", "evaluate") and elev > eff_threshold:
                allowed = False
                blocked_by = "sun_elevation"
                reason = f"Sun elevation {elev:.1f}° is above effective turn-on threshold {eff_threshold:.1f}°"
            elif act == "turn_off" and prof in ("inside_adaptive", "outside_adaptive") and elev < eff_threshold:
                allowed = False
                blocked_by = "sun_elevation"
                reason = f"Sun elevation {elev:.1f}° is below turn-off threshold {eff_threshold:.1f}°"
            else:
                reason = (
                    f"Sun elevation {elev:.1f}° satisfies {prof} threshold {eff_threshold:.1f}°"
                    + (" (cloudy offset applied)" if is_cloudy and act in ("turn_on", "evaluate") else "")
                )

        executed: list[str] = []
        if allowed and act in ("turn_on", "turn_off") and target_lights:
            valid_targets = self._normalize_targets(target_lights, "light")
            states = getattr(self.hass, "states", None)
            for eid in valid_targets:
                if states is not None and hasattr(states, "get") and states.get(eid) is None:
                    continue
                svc_data: dict[str, Any] = {"entity_id": eid}
                if act == "turn_on" and brightness_pct is not None:
                    svc_data["brightness_pct"] = max(1, min(100, int(brightness_pct)))
                await self.hass.services.async_call(
                    "light",
                    act,
                    svc_data,
                    blocking=True,
                    context=context,
                )
                executed.append(eid)

        decision = {
            "success": True,
            "allowed": allowed,
            "reason": reason,
            "blocked_by": blocked_by,
            "profile": prof,
            "action": act,
            "source": source,
            "trigger_mode": eff_trigger_mode,
            "earliest_time": eff_earliest,
            "latest_time": eff_latest,
            "lux_sensor": resolved_lux_sensor,
            "lux_value": round(lux_val, 2) if lux_val is not None else None,
            "lux_threshold": round(eff_lux_threshold, 2) if eff_lux_threshold is not None else None,
            "sun_elevation": elev,
            "weather_condition": weather,
            "effective_threshold": round(eff_threshold, 2) if eff_threshold is not None else None,
            "in_bed": in_bed,
            "quiet_hours": quiet_active,
            "guest_mode": guest_mode,
            "executed_entities": executed,
            "timestamp": time.time(),
        }
        if _record:
            self._record_decision(decision, is_lighting=True)
        return decision

    async def async_control_covers(
        self,
        *,
        targets: list[str] | str,
        cover_type: str = "tilt",
        profile: str = "auto",
        elevation_threshold: float | None = None,
        glare_azimuth_max: float | None = None,
        deadband_pct: int | None = None,
        open_tilt: int | None = None,
        glare_tilt: int | None = None,
        closed_tilt: int | None = None,
        open_position: int = 100,
        closed_position: int = 0,
        trigger_mode: str | None = None,
        earliest_time: str | None = None,
        latest_time: str | None = None,
        lux_sensor: str | None = None,
        lux_glare_above: float | None = None,
        now: datetime | None = None,
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Compute optimal glare-aware cover tilt/position and suppress redundant moves within deadband."""
        rules = self._get_rules()
        eff_elev_thresh = float(rules.get("ambient_covers_elevation_threshold", 35.0) if elevation_threshold is None else elevation_threshold)
        eff_azim_max = float(rules.get("ambient_covers_glare_azimuth_max", 180.0) if glare_azimuth_max is None else glare_azimuth_max)
        eff_deadband = int(rules.get("ambient_covers_deadband_pct", 10) if deadband_pct is None else deadband_pct)
        eff_open_tilt = int(rules.get("ambient_covers_open_tilt", 50) if open_tilt is None else open_tilt)
        eff_glare_tilt = int(rules.get("ambient_covers_glare_tilt", 75) if glare_tilt is None else glare_tilt)
        eff_closed_tilt = int(rules.get("ambient_covers_closed_tilt", 0) if closed_tilt is None else closed_tilt)
        eff_trigger_mode = str(
            trigger_mode if trigger_mode is not None else rules.get("ambient_covers_trigger_mode", "sun_elevation")
        ).strip().lower()
        eff_earliest = str(
            earliest_time if earliest_time is not None else rules.get("ambient_covers_earliest_time", "")
        ).strip()
        eff_latest = str(
            latest_time if latest_time is not None else rules.get("ambient_covers_latest_time", "")
        ).strip()
        eff_lux_sensor = str(
            lux_sensor if lux_sensor is not None else rules.get("ambient_covers_lux_sensor", "")
        ).strip()
        eff_lux_glare_above = float(
            lux_glare_above if lux_glare_above is not None else rules.get("ambient_covers_lux_glare_above", 15000.0)
        )

        cover_eids = self._normalize_targets(targets, "cover")
        ctype = str(cover_type or "tilt").strip().lower()
        prof = str(profile or "auto").strip().lower()
        elev, azim = self._get_sun_angles()
        weather = self._get_weather_condition()
        is_cloudy = weather in _CLOUDY_WEATHER_STATES
        cur_dt = self._now_local(now)
        cur_min = cur_dt.hour * 60 + cur_dt.minute
        earliest_min = self._parse_hhmm(eff_earliest)
        latest_min = self._parse_hhmm(eff_latest)
        lux_val: float | None = None
        resolved_lux_sensor: str | None = eff_lux_sensor or None

        if eff_trigger_mode not in _VALID_TRIGGER_MODES:
            decision = {
                "success": False,
                "target_value": None,
                "cover_type": ctype,
                "profile": prof,
                "reason": f"Unsupported cover trigger_mode '{eff_trigger_mode}'",
                "moved_entities": [],
                "skipped_deadband": [],
                "trigger_mode": eff_trigger_mode,
                "earliest_time": eff_earliest,
                "latest_time": eff_latest,
                "lux_sensor": resolved_lux_sensor,
                "lux_value": lux_val,
                "sun_elevation": elev,
                "sun_azimuth": azim,
                "weather_condition": weather,
                "is_cloudy": is_cloudy,
                "timestamp": time.time(),
            }
            self._record_decision(decision, is_lighting=False)
            return decision

        if eff_trigger_mode == "lux" or (eff_trigger_mode == "hybrid" and eff_lux_sensor):
            lux_val, resolved_lux_sensor = self._get_lux_reading(eff_lux_sensor or None)

        def _solar_auto_target() -> tuple[int, str]:
            if ctype == "tilt":
                if elev is not None and elev < 0:
                    return eff_closed_tilt, f"Nighttime (sun elevation {elev:.1f}° < 0°)"
                if is_cloudy:
                    return eff_open_tilt, "Cloudy weather"
                if (
                    elev is not None
                    and azim is not None
                    and elev < eff_elev_thresh
                    and azim < eff_azim_max
                ):
                    return eff_glare_tilt, f"Glare tracking (elevation {elev:.1f}° < {eff_elev_thresh}°, azimuth {azim:.1f}° < {eff_azim_max}°)"
                return eff_open_tilt, "Default daytime open tilt"
            if elev is not None and elev < 0:
                return int(closed_position), "Closed position"
            return int(open_position), "Open position"

        open_val = eff_open_tilt if ctype == "tilt" else int(open_position)
        closed_val = eff_closed_tilt if ctype == "tilt" else int(closed_position)
        glare_val = eff_glare_tilt if ctype == "tilt" else int(open_position)

        if prof == "closed":
            target_val, reason = closed_val, "Profile forced closed"
        elif prof == "open":
            target_val, reason = open_val, "Profile forced open"
        elif prof == "tilted" and ctype == "tilt":
            target_val, reason = eff_glare_tilt, "Profile forced glare tilt"
        elif eff_trigger_mode == "time_of_day":
            cur_label = f"{cur_dt.hour:02d}:{cur_dt.minute:02d}"
            if earliest_min is not None and latest_min is not None:
                if self._is_in_time_window(cur_min, earliest_min, latest_min):
                    target_val, reason = open_val, f"Within cover open window {eff_earliest}–{eff_latest} ({cur_label})"
                else:
                    target_val, reason = closed_val, f"Outside cover open window {eff_earliest}–{eff_latest} ({cur_label})"
            elif earliest_min is not None:
                if cur_min >= earliest_min:
                    target_val, reason = open_val, f"At or after cover open time {eff_earliest} ({cur_label})"
                else:
                    target_val, reason = closed_val, f"Before cover open time {eff_earliest} ({cur_label})"
            elif latest_min is not None:
                if cur_min < latest_min:
                    target_val, reason = open_val, f"Before cover close time {eff_latest} ({cur_label})"
                else:
                    target_val, reason = closed_val, f"At or after cover close time {eff_latest} ({cur_label})"
            else:
                target_val, reason = open_val, "No cover time window set; defaulting open"
        elif eff_trigger_mode == "lux":
            if lux_val is not None:
                if lux_val >= eff_lux_glare_above:
                    target_val, reason = glare_val, f"Illuminance glare ({lux_val:.0f} lx >= {eff_lux_glare_above:.0f} lx)"
                elif lux_val <= 20.0:
                    target_val, reason = closed_val, f"Low illuminance ({lux_val:.1f} lx <= 20 lx); closing covers"
                else:
                    target_val, reason = open_val, f"Moderate illuminance ({lux_val:.1f} lx); opening covers"
            else:
                target_val, s_reason = _solar_auto_target()
                reason = f"Lux unavailable; fallback: {s_reason}"
        elif eff_trigger_mode == "hybrid":
            cur_label = f"{cur_dt.hour:02d}:{cur_dt.minute:02d}"
            closed_by_time = False
            if earliest_min is not None and latest_min is not None and earliest_min > latest_min:
                if not self._is_in_time_window(cur_min, earliest_min, latest_min):
                    closed_by_time = True
                    target_val, reason = closed_val, f"Outside hybrid cover window {eff_earliest}–{eff_latest} ({cur_label})"
            else:
                if earliest_min is not None and cur_min < earliest_min:
                    closed_by_time = True
                    target_val, reason = closed_val, f"Before hybrid earliest_time {eff_earliest} ({cur_label})"
                elif latest_min is not None and cur_min >= latest_min:
                    closed_by_time = True
                    target_val, reason = closed_val, f"At or after hybrid latest_time {eff_latest} ({cur_label})"
            if not closed_by_time:
                if eff_lux_sensor and lux_val is not None and lux_val >= eff_lux_glare_above:
                    target_val, reason = glare_val, f"Hybrid illuminance glare ({lux_val:.0f} lx >= {eff_lux_glare_above:.0f} lx)"
                else:
                    target_val, reason = _solar_auto_target()
        else:
            target_val, reason = _solar_auto_target()

        target_val = max(0, min(100, target_val))
        moved: list[str] = []
        skipped_deadband: list[str] = []
        states = getattr(self.hass, "states", None)
        attr_key = "current_tilt_position" if ctype == "tilt" else "current_position"
        svc_name = "set_cover_tilt_position" if ctype == "tilt" else "set_cover_position"
        data_key = "tilt_position" if ctype == "tilt" else "position"

        for idx, eid in enumerate(cover_eids):
            st = states.get(eid) if states and hasattr(states, "get") else None
            if st is None:
                continue
            attrs = getattr(st, "attributes", None) or {}
            cur_raw = attrs.get(attr_key)
            if cur_raw is not None:
                try:
                    if abs(int(float(cur_raw)) - target_val) <= eff_deadband:
                        skipped_deadband.append(eid)
                        continue
                except (ValueError, TypeError):
                    pass
            await self.hass.services.async_call(
                "cover",
                svc_name,
                {"entity_id": eid, data_key: target_val},
                blocking=True,
                context=context,
            )
            moved.append(eid)
            if idx + 1 < len(cover_eids):
                await asyncio.sleep(0.2)

        decision = {
            "success": True,
            "target_value": target_val,
            "cover_type": ctype,
            "profile": prof,
            "reason": reason,
            "moved_entities": moved,
            "skipped_deadband": skipped_deadband,
            "trigger_mode": eff_trigger_mode,
            "earliest_time": eff_earliest,
            "latest_time": eff_latest,
            "lux_sensor": resolved_lux_sensor,
            "lux_value": round(lux_val, 2) if lux_val is not None else None,
            "sun_elevation": elev,
            "sun_azimuth": azim,
            "weather_condition": weather,
            "is_cloudy": is_cloudy,
            "timestamp": time.time(),
        }
        self._record_decision(decision, is_lighting=False)
        return decision

    def _record_decision(self, decision: dict[str, Any], *, is_lighting: bool) -> None:
        if is_lighting:
            self._last_lighting_decision = decision
        else:
            self._last_cover_decision = decision
        self._decision_history.append({
            "kind": "lighting" if is_lighting else "covers",
            "reason": decision.get("reason"),
            "allowed": decision.get("allowed"),
            "target_value": decision.get("target_value"),
            "timestamp": decision.get("timestamp"),
        })

    def get_summary(self) -> dict[str, Any]:
        """Return live ambient context and recent decisions for capability_map."""
        rules = self._get_rules()
        elev, azim = self._get_sun_angles()
        in_bed, bed_sensors = self._get_bed_occupancy()
        return {
            "sun_elevation": elev,
            "sun_azimuth": azim,
            "weather_condition": self._get_weather_condition(),
            "in_bed": in_bed,
            "bed_sensors": bed_sensors,
            "guest_mode": self._is_guest_mode(),
            "lighting_trigger_mode": str(rules.get("ambient_lighting_trigger_mode") or "sun_elevation"),
            "covers_trigger_mode": str(rules.get("ambient_covers_trigger_mode") or "sun_elevation"),
            "lux_sensors": self._discover_lux_sensors(),
            "schedule_lighting_enabled": bool(rules.get("ambient_schedule_lighting_enabled", False)),
            "schedule_lighting_active": self._unsub_lighting_timer is not None,
            "schedule_lighting_last_run": self._schedule_lighting_last_run,
            "schedule_lighting_phase": self._last_schedule_lighting_phase,
            "schedule_covers_enabled": bool(rules.get("ambient_schedule_covers_enabled", False)),
            "schedule_covers_active": self._unsub_covers_timer is not None,
            "schedule_covers_last_run": self._schedule_covers_last_run,
            "last_lighting_decision": self._last_lighting_decision,
            "last_cover_decision": self._last_cover_decision,
            "recent_decisions": list(self._decision_history)[-10:],
        }
