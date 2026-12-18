"""Otis Dynamic Macro Orchestrator & Multi-Step Assist Pipelines.

Provides atomic multi-step sequence execution, pre-flight safety checks,
automatic prior state snapshotting, and 1-click state rollback.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any

from homeassistant.core import HomeAssistant

from .const import is_otis_entity_id, resolve_otis_entity_id

_LOGGER = logging.getLogger(__name__)

CRITICAL_SERVICES = {
    "lock.unlock",
    "alarm_control_panel.alarm_disarm",
    "cover.open_cover",
}

SAFE_DOMAINS = {
    "light",
    "media_player",
    "climate",
    "switch",
    "cover",
    "lock",
    "fan",
    "scene",
    "script",
    "alarm_control_panel",
}


class MacroManager:
    """Orchestrates multi-step smart home macros with atomic snapshots and rollback."""

    def __init__(self, hass: HomeAssistant, audio_manager: Any = None, rules_manager: Any = None) -> None:
        """Initialize the macro manager."""
        self.hass = hass
        self.audio_manager = audio_manager
        self.rules_manager = rules_manager
        self._history: list[dict[str, Any]] = []
        self._pending_macros: dict[str, dict[str, Any]] = {}
        self._active_preconditioning: dict[str, Any] | None = None
        self._watchdog_task: asyncio.Task | None = None
        self._migration_unsub: Any = None

    def set_rules_manager(self, rules_manager: Any) -> None:
        """Set the behavioral rules manager."""
        self.rules_manager = rules_manager

    def set_audio_manager(self, audio_manager: Any) -> None:
        """Set the audio handoff manager."""
        self.audio_manager = audio_manager

    def get_history(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return the execution history of macros."""
        return self._history[-limit:]

    def get_pending_macro(self, macro_id: str) -> dict[str, Any] | None:
        """Retrieve a pending macro waiting for confirmation."""
        return self._pending_macros.get(macro_id)

    def cancel_pending_macro(self, macro_id: str) -> bool:
        """Cancel a pending macro."""
        if macro_id in self._pending_macros:
            del self._pending_macros[macro_id]
            return True
        return False

    def inspect_safety(self, steps: list[dict[str, Any]]) -> dict[str, Any]:
        """Perform pre-flight safety check on proposed macro steps respecting user behavioral rules."""
        critical_steps: list[dict[str, Any]] = []
        warnings: list[str] = []

        rules = self.rules_manager.get_rules() if getattr(self, "rules_manager", None) else {}
        autonomy = str(rules.get("autonomy_level", "balanced")).lower()
        require_lock = rules.get("require_lock_confirmation", True)
        require_sec = rules.get("require_security_confirmation", True)

        for idx, step in enumerate(steps, start=1):
            domain = step.get("domain", "")
            service = step.get("service", "")
            full_call = f"{domain}.{service}".lower()
            label = step.get("name") or step.get("label") or f"{full_call} step {idx}"

            is_critical = False
            if full_call == "lock.unlock":
                if require_lock or autonomy == "strict":
                    warnings.append(f"⚠️ Step {idx} unlocks physical entry deadbolt(s).")
                    is_critical = True
            elif full_call in ("alarm_control_panel.alarm_disarm", "alarm_control_panel.alarm_arm_home", "alarm_control_panel.alarm_arm_away"):
                if require_sec or autonomy == "strict":
                    warnings.append(f"⚠️ Step {idx} disarms or changes the security alarm system.")
                    is_critical = True
            elif full_call in CRITICAL_SERVICES:
                if autonomy != "high":
                    warnings.append(f"⚠️ Step {idx} executes critical service: {full_call}.")
                    is_critical = True
            elif autonomy == "strict":
                warnings.append(f"⚠️ Step {idx} executes state change: {full_call}.")
                is_critical = True

            if is_critical:
                critical_steps.append({"step_index": idx, "label": label, "call": full_call})

        if autonomy == "high":
            requires_confirmation = any(
                (c["call"] == "lock.unlock" and require_lock) or
                ("alarm" in c["call"] and require_sec)
                for c in critical_steps
            )
        else:
            requires_confirmation = len(critical_steps) > 0

        return {
            "requires_confirmation": requires_confirmation,
            "critical_steps": critical_steps,
            "safety_warnings": warnings,
        }

    def _extract_target_entities(self, step: dict[str, Any]) -> list[str]:
        """Extract entity_ids targeted by a step."""
        entities: list[str] = []
        target = step.get("target") or {}
        if isinstance(target, dict):
            target_eid = target.get("entity_id")
            if isinstance(target_eid, list):
                entities.extend(target_eid)
            elif isinstance(target_eid, str):
                entities.append(target_eid)

        step_eid = step.get("entity_id")
        if isinstance(step_eid, list):
            entities.extend(step_eid)
        elif isinstance(step_eid, str) and step_eid not in entities:
            entities.append(step_eid)

        data = step.get("data") or {}
        if isinstance(data, dict) and "entity_id" in data:
            d_eid = data["entity_id"]
            if isinstance(d_eid, list):
                for e in d_eid:
                    if e not in entities:
                        entities.append(e)
            elif isinstance(d_eid, str) and d_eid not in entities:
                entities.append(d_eid)

        return entities

    def _capture_snapshot(self, steps: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Capture atomic snapshot of entity states before macro execution."""
        snapshot: dict[str, dict[str, Any]] = {}
        for step in steps:
            target_entities = self._extract_target_entities(step)
            for eid in target_entities:
                if eid in snapshot:
                    continue
                state_obj = self.hass.states.get(eid)
                if state_obj:
                    snapshot[eid] = {
                        "state": state_obj.state,
                        "attributes": dict(state_obj.attributes),
                    }
        return snapshot

    def _normalize_step(self, step: dict[str, Any], index: int) -> dict[str, Any]:
        """Normalize flexible step representations into canonical format."""
        domain = step.get("domain", "")
        service = step.get("service", "")

        if not domain and "." in service:
            parts = service.split(".", 1)
            domain = parts[0]
            service = parts[1]
        elif not domain and "call" in step and "." in step["call"]:
            parts = step["call"].split(".", 1)
            domain = parts[0]
            service = parts[1]

        target = step.get("target") or {}
        if not target and step.get("entity_id"):
            target = {"entity_id": step["entity_id"]}

        data = step.get("data") or {}
        if not isinstance(data, dict):
            data = {}

        name = step.get("name") or step.get("label")
        if not name:
            eids = self._extract_target_entities({"target": target, "entity_id": step.get("entity_id"), "data": data})
            target_label = ", ".join(eids) if eids else "system"
            name = f"{domain}.{service} ({target_label})"

        return {
            "step_index": index,
            "name": name,
            "domain": domain,
            "service": service,
            "target": target,
            "data": data,
        }

    async def async_execute_macro(
        self,
        macro_name: str,
        steps: list[dict[str, Any]],
        confirmed: bool = False,
        macro_id: str | None = None,
        context: Any = None,
        enforce_exposed: bool = False,
    ) -> dict[str, Any]:
        """Execute a multi-step macro pipeline with atomic snapshotting and safety checks."""
        if not steps:
            return {
                "success": False,
                "error": "No steps provided in macro pipeline.",
            }

        macro_id = macro_id or f"macro_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        normalized_steps = [self._normalize_step(s, i) for i, s in enumerate(steps, start=1)]

        # Pre-flight safety check
        safety = self.inspect_safety(normalized_steps)
        if safety["requires_confirmation"] and not confirmed:
            self._pending_macros[macro_id] = {
                "macro_id": macro_id,
                "name": macro_name,
                "steps": normalized_steps,
                "timestamp": time.time(),
                "safety": safety,
            }
            return {
                "success": False,
                "status": "requires_confirmation",
                "macro_id": macro_id,
                "name": macro_name,
                "steps": normalized_steps,
                "critical_steps": safety["critical_steps"],
                "safety_warnings": safety["safety_warnings"],
                "prompt": (
                    f"⚠️ Macro '{macro_name}' contains {len(safety['critical_steps'])} critical security/access step(s):\n"
                    + "\n".join(f"• {w}" for w in safety["safety_warnings"])
                    + "\n\nConfirm execution by saying 'yes' or 'confirm', or 'cancel'."
                ),
            }

        # Clear from pending if executing
        self._pending_macros.pop(macro_id, None)

        # 1. Capture atomic state snapshot prior to executing
        snapshot = self._capture_snapshot(normalized_steps)
        _LOGGER.debug(
            "Otis Macro Orchestrator: Captured snapshot for %d entities before running '%s'",
            len(snapshot),
            macro_name,
        )

        # 2. Execute steps sequentially
        executed_details: list[dict[str, Any]] = []
        all_success = True

        allowed_macro_domains = {
            "light", "switch", "fan", "cover", "climate", "media_player",
            "scene", "lock", "alarm_control_panel", "vacuum", "valve",
            "water_heater", "humidifier", "select", "input_boolean",
            "input_select", "input_number", "button", "input_button",
            "remote", "siren", "notify", "tts", "homeassistant",
        }
        for step in normalized_steps:
            domain = step["domain"]
            service = step["service"]
            if domain not in allowed_macro_domains or (
                domain == "homeassistant" and service not in ("turn_on", "turn_off", "toggle")
            ):
                executed_details.append({
                    "step_index": step["step_index"],
                    "name": step["name"],
                    "domain": domain,
                    "service": service,
                    "status": "failed",
                    "error": f"Disallowed macro service '{domain}.{service}'",
                })
                all_success = False
                continue
            target = step["target"]
            service_data = dict(step.get("data") or {})

            # Merge target into service_data if appropriate for async_call
            call_kwargs: dict[str, Any] = {"domain": domain, "service": service, "blocking": True}
            if context is not None:
                call_kwargs["context"] = context

            merged_data = dict(service_data)
            if target:
                if "entity_id" in target and "entity_id" not in merged_data:
                    merged_data["entity_id"] = target["entity_id"]
                if "area_id" in target and "area_id" not in merged_data:
                    merged_data["area_id"] = target["area_id"]
                if "device_id" in target and "device_id" not in merged_data:
                    merged_data["device_id"] = target["device_id"]

            if enforce_exposed and "entity_id" in merged_data:
                from .rules_manager import is_entity_exposed_to_assist

                raw_eids = merged_data["entity_id"]
                if isinstance(raw_eids, str):
                    if not is_entity_exposed_to_assist(self.hass, raw_eids):
                        executed_details.append({
                            "step_index": step["step_index"],
                            "name": step["name"],
                            "domain": domain,
                            "service": service,
                            "status": "skipped",
                            "error": f"Entity '{raw_eids}' is not exposed to Assist",
                        })
                        continue
                elif isinstance(raw_eids, (list, tuple)):
                    exposed_eids = [e for e in raw_eids if isinstance(e, str) and is_entity_exposed_to_assist(self.hass, e)]
                    if not exposed_eids:
                        executed_details.append({
                            "step_index": step["step_index"],
                            "name": step["name"],
                            "domain": domain,
                            "service": service,
                            "status": "skipped",
                            "error": "No target entities are exposed to Assist",
                        })
                        continue
                    merged_data["entity_id"] = exposed_eids

            call_kwargs["service_data"] = merged_data

            try:
                await self.hass.services.async_call(**call_kwargs)
                executed_details.append({
                    "step_index": step["step_index"],
                    "name": step["name"],
                    "domain": domain,
                    "service": service,
                    "status": "success",
                })
            except Exception as err:
                _LOGGER.error("Otis Macro error on step '%s': %s", step["name"], err)
                all_success = False
                executed_details.append({
                    "step_index": step["step_index"],
                    "name": step["name"],
                    "domain": domain,
                    "service": service,
                    "status": "failed",
                    "error": str(err),
                })

        record = {
            "macro_id": macro_id,
            "name": macro_name,
            "timestamp": time.time(),
            "steps_total": len(normalized_steps),
            "steps_executed": len([d for d in executed_details if d["status"] == "success"]),
            "snapshot": snapshot,
            "status": "executed" if all_success else "partial_failure",
            "details": executed_details,
        }
        self._history.append(record)

        return {
            "success": all_success,
            "macro_id": macro_id,
            "name": macro_name,
            "steps_executed": record["steps_executed"],
            "steps_total": record["steps_total"],
            "snapshot_entities_count": len(snapshot),
            "details": executed_details,
            "summary": (
                f"✅ Executed macro '{macro_name}' ({record['steps_executed']}/{record['steps_total']} steps succeeded)."
                if all_success
                else f"⚠️ Macro '{macro_name}' partially executed with {len(normalized_steps) - record['steps_executed']} errors."
            ),
        }

    async def async_rollback_macro(
        self,
        macro_id: str | None = None,
        context: Any = None,
        confirmed: bool = False,
        enforce_exposed: bool = False,
    ) -> dict[str, Any]:
        """Roll back an executed macro by restoring entities to their snapshotted states."""
        if not self._history:
            return {
                "success": False,
                "error": "No executed macros available in history to roll back.",
            }

        target_record: dict[str, Any] | None = None
        if macro_id:
            for rec in reversed(self._history):
                if rec.get("macro_id") == macro_id:
                    target_record = rec
                    break
            if not target_record:
                return {
                    "success": False,
                    "error": f"Macro execution record '{macro_id}' not found.",
                }
        else:
            # Pick latest non-rolled-back macro
            for rec in reversed(self._history):
                if rec.get("status") in ("executed", "partial_failure"):
                    target_record = rec
                    break
            if not target_record:
                target_record = self._history[-1]

        if target_record.get("status") == "rolled_back":
            return {
                "success": False,
                "error": f"Macro '{target_record.get('name')}' has already been rolled back.",
            }

        snapshot = target_record.get("snapshot") or {}
        if not snapshot:
            return {
                "success": False,
                "error": f"No state snapshot found for macro '{target_record.get('name')}'.",
            }

        # Pre-flight security check: require explicit confirmation before a rollback
        # that would unlock a door or disarm an alarm panel.
        rules = self.rules_manager.get_rules() if getattr(self, "rules_manager", None) else {}
        if not isinstance(rules, dict):
            rules = {}
        require_lock = rules.get("require_lock_confirmation", True)
        require_sec = rules.get("require_security_confirmation", True)
        sensitive_rollback_actions: list[str] = []
        for entity_id, snap in snapshot.items():
            domain = entity_id.split(".", 1)[0]
            prev_state = snap.get("state")
            if domain == "lock" and prev_state == "unlocked" and require_lock:
                sensitive_rollback_actions.append(f"lock.unlock ({entity_id})")
            elif domain == "alarm_control_panel" and prev_state == "disarmed" and require_sec:
                sensitive_rollback_actions.append(f"alarm_control_panel.alarm_disarm ({entity_id})")

        if sensitive_rollback_actions and not confirmed:
            return {
                "success": False,
                "requires_confirmation": True,
                "status": "requires_confirmation",
                "macro_id": target_record.get("macro_id"),
                "name": target_record.get("name"),
                "sensitive_actions": sensitive_rollback_actions,
                "error": (
                    f"Confirmation required before rolling back macro '{target_record.get('name')}' "
                    f"because it would execute sensitive security action(s): {', '.join(sensitive_rollback_actions)}."
                ),
            }

        restored_entities: list[str] = []
        skipped_unexposed: list[str] = []
        restore_errors: list[dict[str, Any]] = []

        ctx_kwargs: dict[str, Any] = {"blocking": True}
        if context is not None:
            ctx_kwargs["context"] = context

        from .rules_manager import is_entity_exposed_to_assist

        for entity_id, snap in snapshot.items():
            if enforce_exposed and not is_entity_exposed_to_assist(self.hass, entity_id):
                skipped_unexposed.append(entity_id)
                continue
            domain = entity_id.split(".", 1)[0]
            prev_state = snap.get("state")
            prev_attrs = snap.get("attributes") or {}

            try:
                if domain == "light":
                    if prev_state == "off":
                        await self.hass.services.async_call("light", "turn_off", {"entity_id": entity_id}, **ctx_kwargs)
                    else:
                        svc_data: dict[str, Any] = {"entity_id": entity_id}
                        if "brightness" in prev_attrs and prev_attrs["brightness"] is not None:
                            svc_data["brightness"] = prev_attrs["brightness"]
                        if "color_temp" in prev_attrs and prev_attrs["color_temp"] is not None:
                            svc_data["color_temp"] = prev_attrs["color_temp"]
                        elif "rgb_color" in prev_attrs and prev_attrs["rgb_color"] is not None:
                            svc_data["rgb_color"] = prev_attrs["rgb_color"]
                        await self.hass.services.async_call("light", "turn_on", svc_data, **ctx_kwargs)

                elif domain == "climate":
                    if "temperature" in prev_attrs and prev_attrs["temperature"] is not None:
                        await self.hass.services.async_call(
                            "climate",
                            "set_temperature",
                            {"entity_id": entity_id, "temperature": prev_attrs["temperature"]},
                            **ctx_kwargs,
                        )
                    if prev_state and prev_state not in ("unavailable", "unknown"):
                        await self.hass.services.async_call(
                            "climate",
                            "set_hvac_mode",
                            {"entity_id": entity_id, "hvac_mode": prev_state},
                            **ctx_kwargs,
                        )

                elif domain == "media_player":
                    if prev_state == "off":
                        await self.hass.services.async_call("media_player", "turn_off", {"entity_id": entity_id}, **ctx_kwargs)
                    else:
                        if prev_state in ("playing", "paused", "idle", "on"):
                            await self.hass.services.async_call("media_player", "turn_on", {"entity_id": entity_id}, **ctx_kwargs)
                            if "source" in prev_attrs and prev_attrs["source"]:
                                await self.hass.services.async_call(
                                    "media_player",
                                    "select_source",
                                    {"entity_id": entity_id, "source": prev_attrs["source"]},
                                    **ctx_kwargs,
                                )
                            if "volume_level" in prev_attrs and prev_attrs["volume_level"] is not None:
                                await self.hass.services.async_call(
                                    "media_player",
                                    "volume_set",
                                    {"entity_id": entity_id, "volume_level": prev_attrs["volume_level"]},
                                    **ctx_kwargs,
                                )

                elif domain == "cover":
                    curr_pos = prev_attrs.get("current_position")
                    if curr_pos is not None:
                        await self.hass.services.async_call(
                            "cover",
                            "set_cover_position",
                            {"entity_id": entity_id, "position": curr_pos},
                            **ctx_kwargs,
                        )
                    elif prev_state == "closed":
                        await self.hass.services.async_call("cover", "close_cover", {"entity_id": entity_id}, **ctx_kwargs)
                    elif prev_state == "open":
                        await self.hass.services.async_call("cover", "open_cover", {"entity_id": entity_id}, **ctx_kwargs)

                elif domain == "lock":
                    if prev_state == "locked":
                        await self.hass.services.async_call("lock", "lock", {"entity_id": entity_id}, **ctx_kwargs)
                    elif prev_state == "unlocked":
                        await self.hass.services.async_call("lock", "unlock", {"entity_id": entity_id}, **ctx_kwargs)

                elif domain == "switch":
                    if prev_state == "on":
                        await self.hass.services.async_call("switch", "turn_on", {"entity_id": entity_id}, **ctx_kwargs)
                    else:
                        await self.hass.services.async_call("switch", "turn_off", {"entity_id": entity_id}, **ctx_kwargs)

                else:
                    # Generic fallback
                    if prev_state == "on":
                        await self.hass.services.async_call("homeassistant", "turn_on", {"entity_id": entity_id}, **ctx_kwargs)
                    elif prev_state == "off":
                        await self.hass.services.async_call("homeassistant", "turn_off", {"entity_id": entity_id}, **ctx_kwargs)

                restored_entities.append(entity_id)
            except Exception as r_err:
                _LOGGER.error("Error restoring entity %s during rollback: %s", entity_id, r_err)
                restore_errors.append({"entity_id": entity_id, "error": str(r_err)})

        target_record["status"] = "rolled_back"
        target_record["rollback_ts"] = time.time()
        target_record["restored_entities"] = restored_entities

        return {
            "success": len(restore_errors) == 0,
            "macro_id": target_record.get("macro_id"),
            "name": target_record.get("name"),
            "restored_count": len(restored_entities),
            "restored_entities": restored_entities,
            "errors": restore_errors,
            "message": (
                f"↺ Successfully rolled back macro '{target_record.get('name')}' ({len(restored_entities)} entities restored)."
                if len(restore_errors) == 0
                else f"⚠️ Rolled back macro '{target_record.get('name')}' with {len(restore_errors)} errors."
            ),
        }

    def get_active_preconditioning(self) -> dict[str, Any] | None:
        """Return the active spatial migration pre-conditioning state if not expired."""
        if not self._active_preconditioning:
            return None
        if self._active_preconditioning.get("status") != "in_progress":
            return self._active_preconditioning
        if time.time() > float(self._active_preconditioning.get("expires_at", 0)):
            self._active_preconditioning["status"] = "expired"
        return self._active_preconditioning

    def _is_target_area_occupied(self, target_area: str) -> bool:
        """Check if target area currently has physical presence."""
        norm_target = target_area.lower().replace(" ", "_")
        if hasattr(self.hass, "states") and hasattr(self.hass.states, "get"):
            # 1. Direct room presence sensor
            st = self.hass.states.get(f"binary_sensor.otis_presence_{norm_target}")
            if st and st.state == "on":
                return True
            # 2. General household occupancy sensor occupied_areas list
            occ_st = self.hass.states.get("binary_sensor.otis_occupancy")
            if occ_st and occ_st.attributes:
                occ_areas = occ_st.attributes.get("occupied_areas") or []
                if any(norm_target == a.lower().replace(" ", "_") for a in occ_areas):
                    return True
        return False

    def _update_spatial_migration_sensor(self, preconditioning_state: str) -> None:
        """Update sensor.otis_spatial_migration with active pre-conditioning state and label."""
        if hasattr(self.hass, "states") and hasattr(self.hass.states, "get") and hasattr(self.hass.states, "async_set"):
            sensor_eid = resolve_otis_entity_id(self.hass, "sensor", "spatial_migration")
            st = self.hass.states.get(sensor_eid)
            state_val = st.state if st else "idle"
            attrs = dict(st.attributes) if st and st.attributes else {}
            attrs["preconditioning_state"] = preconditioning_state
            if self._active_preconditioning:
                attrs["preconditioning_label"] = self._active_preconditioning.get("label")
                attrs["preconditioning_macro_id"] = self._active_preconditioning.get("macro_id")
                attrs["preconditioning_expires_at"] = self._active_preconditioning.get("expires_at")
                attrs["action_summary"] = self._active_preconditioning.get("action_summary")
            try:
                from .sensor import async_update_entity_state
                async_update_entity_state(self.hass, sensor_eid, state_val, attrs)
            except Exception as err:
                _LOGGER.debug("Entity state update notice: %s", err)

    def _start_watchdog(
        self, target_area: str, macro_id: str, timeout_seconds: float = 600.0
    ) -> None:
        """Start auto-rollback watchdog if target area is not occupied within timeout."""
        if self._watchdog_task and not self._watchdog_task.done():
            self._watchdog_task.cancel()

        async def _watchdog_coro():
            try:
                await asyncio.sleep(timeout_seconds)
                if (
                    self._active_preconditioning
                    and self._active_preconditioning.get("macro_id") == macro_id
                    and self._active_preconditioning.get("status") == "in_progress"
                ):
                    if not self._is_target_area_occupied(target_area):
                        _LOGGER.info(
                            "Watchdog expired: area '%s' not occupied within %ds. Rolling back pre-conditioning macro %s",
                            target_area,
                            int(timeout_seconds),
                            macro_id,
                        )
                        if macro_id:
                            await self.async_rollback_macro(macro_id)
                        if self.audio_manager:
                            try:
                                await self.audio_manager.async_cancel_audio_migration()
                            except Exception as a_err:
                                _LOGGER.debug("Watchdog: Could not cancel audio migration: %s", a_err)
                        self._active_preconditioning["status"] = "rolled_back"
                        self._update_spatial_migration_sensor("rolled_back")
            except asyncio.CancelledError:
                pass
            except Exception as err:
                _LOGGER.error("Error in preconditioning watchdog: %s", err)

        coro = _watchdog_coro()
        bg_fn = getattr(self.hass, "async_create_background_task", None)
        if callable(bg_fn) and type(bg_fn).__module__ != "unittest.mock":
            task = bg_fn(coro, "otis_ai_macro_watchdog")
            if isinstance(task, asyncio.Task):
                self._watchdog_task = task
                return
        try:
            self._watchdog_task = asyncio.create_task(coro)
        except RuntimeError:
            coro.close()

    def stop(self) -> None:
        """Cancel active watchdog tasks and unsubscribe migration listeners on shutdown/unload."""
        if self._watchdog_task and not self._watchdog_task.done():
            try:
                self._watchdog_task.cancel()
            except Exception:
                pass
        self._watchdog_task = None
        unsub = getattr(self, "_migration_unsub", None)
        self._migration_unsub = None
        if callable(unsub):
            try:
                unsub()
            except Exception:
                pass

    async def async_cancel_preconditioning(self) -> dict[str, Any]:
        """Cancel active spatial migration pre-conditioning and cleanly roll back states."""
        if not self._active_preconditioning or self._active_preconditioning.get("status") != "in_progress":
            return {"success": False, "error": "No active pre-conditioning in progress to cancel."}

        macro_id = self._active_preconditioning.get("macro_id")
        if self._watchdog_task and not self._watchdog_task.done():
            self._watchdog_task.cancel()

        res = await self.async_rollback_macro(macro_id) if macro_id else {"success": True, "restored_count": 0}
        if self.audio_manager:
            try:
                await self.audio_manager.async_cancel_audio_migration()
            except Exception as a_err:
                _LOGGER.debug("Cancel preconditioning: Could not cancel audio migration: %s", a_err)

        self._active_preconditioning["status"] = "cancelled"
        self._update_spatial_migration_sensor("cancelled")
        return res

    async def async_process_spatial_migration(
        self,
        migration_intent: dict[str, Any] | None,
        occupied_areas: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """Process migration flow intent, executing soft pre-conditioning actions and starting watchdog."""
        now_ts = time.time()

        # 1. Check if occupied_areas confirms arrival for existing active preconditioning
        if self._active_preconditioning and self._active_preconditioning.get("status") == "in_progress":
            target = self._active_preconditioning.get("target_area")
            occupied_list = [a.lower().replace(" ", "_") for a in (occupied_areas or [])]
            if target and (target in occupied_list or self._is_target_area_occupied(target)):
                _LOGGER.info("Arrival confirmed in target area '%s'. Pre-conditioning validated.", target)
                if self._watchdog_task and not self._watchdog_task.done():
                    self._watchdog_task.cancel()
                if self.audio_manager:
                    try:
                        await self.audio_manager.async_finalize_audio_handoff()
                    except Exception as fa_err:
                        _LOGGER.debug("Could not finalize audio handoff on confirmed arrival: %s", fa_err)
                self._active_preconditioning["status"] = "confirmed"
                self._update_spatial_migration_sensor("confirmed")
                return self._active_preconditioning

        if not migration_intent or not isinstance(migration_intent, dict):
            return None

        if self.rules_manager is not None and not bool(
            self.rules_manager.get_rules().get("predictive_preconditioning_enabled", False)
        ):
            return None

        intent_name = migration_intent.get("intent")
        target_area = (migration_intent.get("target_area") or "").lower().replace(" ", "_")
        precond_state = migration_intent.get("preconditioning_state")

        if precond_state not in ("armed", "in_progress"):
            return None

        # Guard: Avoid duplicate execution for the same active intent
        if (
            self._active_preconditioning
            and self._active_preconditioning.get("status") == "in_progress"
            and self._active_preconditioning.get("intent") == intent_name
            and self._active_preconditioning.get("target_area") == target_area
        ):
            return self._active_preconditioning

        all_states = self.hass.states.async_all() if hasattr(self.hass.states, "async_all") else []

        # Intent 1: Movie Night (Target: Theater)
        if intent_name == "movie_night" or target_area == "theater":
            climates = [
                s.entity_id for s in all_states
                if s.entity_id.startswith("climate.") and s.state != "unavailable"
            ]
            target_clim = next((c for c in climates if "theater" in c or "cinema" in c), None)

            current_temp = 70.0
            if target_clim:
                clim_st = self.hass.states.get(target_clim) if hasattr(self.hass.states, "get") else None
                if clim_st and getattr(clim_st, "attributes", None):
                    val = clim_st.attributes.get("temperature")
                    if val is not None:
                        try:
                            current_temp = float(val)
                        except (ValueError, TypeError):
                            pass

            new_temp = round(current_temp - 1.0, 1)
            steps = []
            if target_clim:
                steps.append({
                    "name": f"Soft Pre-Cool Room ({target_clim} to {new_temp}°F)",
                    "domain": "climate",
                    "service": "set_temperature",
                    "target": {"entity_id": target_clim},
                    "data": {"temperature": new_temp},
                })

            if not steps and self.rules_manager is not None:
                return None

            macro_res = (
                await self.async_execute_macro(
                    macro_name=f"{target_area.title()} Pre-Cooling",
                    steps=steps,
                    confirmed=True,
                )
                if steps
                else {}
            )

            self._active_preconditioning = {
                "intent": "movie_night",
                "target_area": "theater",
                "macro_id": macro_res.get("macro_id"),
                "status": "in_progress",
                "started_at": now_ts,
                "expires_at": now_ts + 600.0,
                "label": "🎬 Theater Pre-Cooling in progress",
                "action_summary": f"Lowered temperature by -1°F (to {new_temp}°F)",
                "target_entity": target_clim,
            }
            if macro_res.get("macro_id"):
                self._start_watchdog(target_area="theater", macro_id=macro_res.get("macro_id"), timeout_seconds=600.0)
            self._update_spatial_migration_sensor("in_progress")
            return self._active_preconditioning

        # Intent 2: Sleep Bedtime (Target: Master Bedroom)
        elif intent_name == "sleep_bedtime" or target_area in ("master", "master_bedroom"):
            master_lights = [
                s.entity_id for s in all_states
                if s.entity_id.startswith("light.") and s.state != "unavailable" and any(k in s.entity_id for k in ("master", "bed", "nightstand"))
            ]
            white_noise = [
                s.entity_id for s in all_states
                if s.state != "unavailable" and any(k in s.entity_id for k in ("white_noise", "sound_machine"))
            ]

            steps = []
            if master_lights:
                steps.append({
                    "name": f"Staged Dim Ambient Lighting in Master ({len(master_lights[:2])} lights to 10%)",
                    "domain": "light",
                    "service": "turn_on",
                    "target": {"entity_id": master_lights[:2]},
                    "data": {"brightness_pct": 10},
                })
            if white_noise:
                wn_eid = white_noise[0]
                dom = wn_eid.split(".", 1)[0]
                steps.append({
                    "name": f"Pre-Arm White Noise Machine ({wn_eid})",
                    "domain": dom if dom in ("switch", "fan", "media_player") else "homeassistant",
                    "service": "turn_on",
                    "target": {"entity_id": wn_eid},
                })
            if not steps:
                return None

            macro_res = await self.async_execute_macro(
                macro_name="Master Bedroom Pre-Arming",
                steps=steps,
                confirmed=True,
            )

            self._active_preconditioning = {
                "intent": "sleep_bedtime",
                "target_area": "master",
                "macro_id": macro_res.get("macro_id"),
                "status": "in_progress",
                "started_at": now_ts,
                "expires_at": now_ts + 600.0,
                "label": "🌙 Master Bedroom Nighttime Pre-Arming in progress",
                "action_summary": "Staged dim ambient illumination & white noise pre-arming",
            }
            self._start_watchdog(target_area="master", macro_id=macro_res.get("macro_id"), timeout_seconds=600.0)
            self._update_spatial_migration_sensor("in_progress")
            return self._active_preconditioning

        return None

    def async_start_migration_listener(self) -> None:
        """Listen to state changes on sensor.otis_spatial_migration for autonomous pre-conditioning."""
        if getattr(self, "_migration_unsub", None):
            return

        async def _on_sensor_changed(event):
            if getattr(self, "_direct_vision_dispatch", False):
                return
            if self.rules_manager is not None and not bool(
                self.rules_manager.get_rules().get("predictive_preconditioning_enabled", False)
            ):
                return
            data = getattr(event, "data", {})
            if not is_otis_entity_id(data.get("entity_id"), "sensor", "spatial_migration"):
                return
            new_state = data.get("new_state")
            if not new_state:
                return
            attrs = new_state.attributes or {}
            intent_dict = {
                "intent": new_state.state,
                "target_area": attrs.get("target_area"),
                "source_area": attrs.get("source_area"),
                "preconditioning_state": attrs.get("preconditioning_state"),
                "lifestyle_macro": attrs.get("lifestyle_macro"),
            }
            await self.async_process_spatial_migration(intent_dict)

        if hasattr(self.hass, "bus") and hasattr(self.hass.bus, "async_listen"):
            try:
                from homeassistant.const import EVENT_STATE_CHANGED
            except ImportError:
                EVENT_STATE_CHANGED = "state_changed"

            self._migration_unsub = self.hass.bus.async_listen(
                EVENT_STATE_CHANGED, _on_sensor_changed
            )

    def build_smart_macro(
        self,
        template_name: str,
        capability_map: dict[str, Any] | None = None,
        area_name: str | None = None,
    ) -> dict[str, Any]:
        """Synthesize a dynamic multi-step macro tailored to home hardware topology."""
        template_slug = template_name.lower().strip()
        all_states = self.hass.states.async_all() if hasattr(self.hass.states, "async_all") else []

        # Categorize active entities
        lights = [s.entity_id for s in all_states if s.entity_id.startswith("light.") and s.state != "unavailable"]
        climates = [s.entity_id for s in all_states if s.entity_id.startswith("climate.") and s.state != "unavailable"]
        media_players = [s.entity_id for s in all_states if s.entity_id.startswith("media_player.") and s.state != "unavailable"]
        locks = [s.entity_id for s in all_states if s.entity_id.startswith("lock.") and s.state != "unavailable"]
        covers = [s.entity_id for s in all_states if s.entity_id.startswith("cover.") and s.state != "unavailable"]
        alarms = [s.entity_id for s in all_states if s.entity_id.startswith("alarm_control_panel.") and s.state != "unavailable"]

        media_topo = (capability_map or {}).get("media_topology", {})
        tv_cinemas = [p["entity_id"] for p in media_topo.get("tv_cinema_players", []) if "entity_id" in p]
        matrix_zones = [z["entity_id"] for z in media_topo.get("matrix_zones", []) if "entity_id" in z]
        matrix_inputs = [i.get("matched_source") for i in media_topo.get("matrix_input_players", []) if i.get("matched_source")]

        steps: list[dict[str, Any]] = []
        display_name = template_name.replace("_", " ").title()

        if any(w in template_slug for w in ("movie", "cinema", "theater")):
            display_name = "Movie Night Mode"
            dedicated_tokens = ("theater", "cinema", "media_room")
            fallback_tokens = ("living", "great_room", "family_room")
            cap_entities = (capability_map or {}).get("entities", []) or []
            cap_areas = (capability_map or {}).get("areas", {}) or {}

            if area_name:
                ent_area_tokens = (area_name.lower().replace(" ", "_"),)
            else:
                has_dedicated = any(
                    any(t in str(aid).lower() or t in str(ainfo.get("name", "")).lower() for t in dedicated_tokens)
                    for aid, ainfo in cap_areas.items()
                ) or any(
                    any(t in str(s.entity_id).lower() for t in dedicated_tokens)
                    for s in all_states
                )
                ent_area_tokens = dedicated_tokens if has_dedicated else fallback_tokens

            ent_area_eids = {
                e["entity_id"]
                for e in cap_entities
                if e.get("entity_id")
                and any(t in str(e.get("area_id") or "").lower() for t in ent_area_tokens)
            }

            def _in_ent_area(eid: str) -> bool:
                return eid in ent_area_eids or any(t in eid.lower() for t in ent_area_tokens)

            # 1. Dim entertainment/theater room lights
            target_lights = [lt for lt in lights if _in_ent_area(lt)]
            if target_lights:
                sample_lt = ", ".join(target_lights[:3]) + ("..." if len(target_lights) > 3 else "")
                steps.append({
                    "name": f"Dim Entertainment Lighting ({len(target_lights)} light(s): {sample_lt} → 15%)",
                    "domain": "light",
                    "service": "turn_on",
                    "target": {"entity_id": target_lights},
                    "data": {"brightness_pct": 15},
                })

            # 2. Power on TV / Cinema Display (only select_source if source_list exists)
            target_tv = next((p for p in tv_cinemas if _in_ent_area(p)), None) or (
                tv_cinemas[0] if tv_cinemas else next(
                    (m for m in media_players if _in_ent_area(m) and any(k in m for k in ("tv", "cinema", "projector", "display"))),
                    None,
                )
            )
            if target_tv:
                tv_state = next((s for s in all_states if s.entity_id == target_tv), None)
                tv_attrs = (tv_state.attributes or {}) if tv_state and isinstance(getattr(tv_state, "attributes", None), dict) else {}
                source_list = list(tv_attrs.get("source_list") or [])
                valid_source = next((s for s in matrix_inputs if s in source_list), None) or (source_list[0] if source_list else None)
                if valid_source:
                    steps.append({
                        "name": f"Set {target_tv} source to '{valid_source}'",
                        "domain": "media_player",
                        "service": "select_source",
                        "target": {"entity_id": target_tv},
                        "data": {"source": valid_source},
                    })
                elif tv_state and tv_state.state in ("off", "standby"):
                    steps.append({
                        "name": f"Power On {target_tv}",
                        "domain": "media_player",
                        "service": "turn_on",
                        "target": {"entity_id": target_tv},
                    })

            # 3. Adjust climate only if a thermostat is in the entertainment area (or single non-utility home thermostat)
            ent_climates = [c for c in climates if _in_ent_area(c)]
            non_util_climates = [
                c for c in climates
                if not any(k in c.lower() for k in ("pool", "spa", "hot_tub", "garage", "sleep", "bed"))
            ]
            target_clim = ent_climates[0] if ent_climates else (non_util_climates[0] if len(non_util_climates) == 1 else None)
            if target_clim:
                steps.append({
                    "name": f"Adjust {target_clim} to 68°F",
                    "domain": "climate",
                    "service": "set_temperature",
                    "target": {"entity_id": target_clim},
                    "data": {"temperature": 68},
                })

            # 4. Set AVR / Audio volume only for entertainment area players
            target_audio = next((z for z in matrix_zones if _in_ent_area(z)), None) or (
                next((m for m in media_players if _in_ent_area(m) and any(k in m for k in ("avr", "receiver", "amp", "soundbar"))), None)
            )
            if target_audio:
                steps.append({
                    "name": f"Set {target_audio} Volume to 45%",
                    "domain": "media_player",
                    "service": "volume_set",
                    "target": {"entity_id": target_audio},
                    "data": {"volume_level": 0.45},
                })

            # 5. Close shades/blinds only in the entertainment area
            room_covers = [c for c in covers if _in_ent_area(c)]
            if room_covers:
                sample_cov = ", ".join(room_covers[:3]) + ("..." if len(room_covers) > 3 else "")
                steps.append({
                    "name": f"Close Entertainment Blinds ({len(room_covers)} cover(s): {sample_cov})",
                    "domain": "cover",
                    "service": "close_cover",
                    "target": {"entity_id": room_covers},
                })

        elif any(w in template_slug for w in ("bedtime", "goodnight", "sleep")):
            display_name = "Goodnight Routine"

            # 1. Turn off common area lights
            common_lights = [lt for lt in lights if not any(k in lt for k in ("bed", "night", "master_bed"))]
            if not common_lights and lights:
                common_lights = lights
            if common_lights:
                steps.append({
                    "name": f"Extinguish Living & Common Lighting ({len(common_lights)} lights)",
                    "domain": "light",
                    "service": "turn_off",
                    "target": {"entity_id": common_lights},
                })

            # 2. Lock perimeter deadbolts
            if locks:
                steps.append({
                    "name": f"Engage Security Deadbolts ({len(locks)} locks)",
                    "domain": "lock",
                    "service": "lock",
                    "target": {"entity_id": locks},
                })

            # 3. Close exterior garage doors
            garage_covers = [c for c in covers if "garage" in c]
            if garage_covers:
                steps.append({
                    "name": f"Close Garage Exterior Doors ({len(garage_covers)} covers)",
                    "domain": "cover",
                    "service": "close_cover",
                    "target": {"entity_id": garage_covers},
                })

            # 4. Set Night Climate
            if climates:
                steps.append({
                    "name": "Set Night Comfort Temperature to 66°F",
                    "domain": "climate",
                    "service": "set_temperature",
                    "target": {"entity_id": climates[0]},
                    "data": {"temperature": 66},
                })

            # 5. Turn off all active media players
            if media_players:
                steps.append({
                    "name": f"Power Down Active Media Zones ({len(media_players)} players)",
                    "domain": "media_player",
                    "service": "turn_off",
                    "target": {"entity_id": media_players},
                })

            # 6. Arm Security Alarm in Home/Night mode
            if alarms:
                steps.append({
                    "name": "Arm Perimeter Alarm (Night Mode)",
                    "domain": "alarm_control_panel",
                    "service": "alarm_arm_home",
                    "target": {"entity_id": alarms[0]},
                })

        elif any(w in template_slug for w in ("party", "entertain", "social")):
            display_name = "Entertain & Party Mode"

            # 1. Turn on multi-zone matrix audio
            target_zones = matrix_zones if matrix_zones else media_players[:3]
            if target_zones:
                streamer = matrix_inputs[0] if matrix_inputs else "Bridge Streamer"
                steps.append({
                    "name": f"Broadcast Matrix Audio across {len(target_zones)} Zones (Source: '{streamer}')",
                    "domain": "media_player",
                    "service": "turn_on",
                    "target": {"entity_id": target_zones},
                })
                steps.append({
                    "name": "Set Multi-Room Ambient Volume to 35%",
                    "domain": "media_player",
                    "service": "volume_set",
                    "target": {"entity_id": target_zones},
                    "data": {"volume_level": 0.35},
                })

            # 2. Warm ambient lighting
            if lights:
                steps.append({
                    "name": f"Set Warm Social Ambience ({len(lights[:4])} lights to 70%)",
                    "domain": "light",
                    "service": "turn_on",
                    "target": {"entity_id": lights[:4]},
                    "data": {"brightness_pct": 70, "color_temp": 370},
                })

        elif any(w in template_slug for w in ("away", "lockdown", "leave")):
            display_name = "Away & Lockdown Mode"

            if lights:
                steps.append({
                    "name": f"Extinguish All Lighting ({len(lights)} lights)",
                    "domain": "light",
                    "service": "turn_off",
                    "target": {"entity_id": lights},
                })

            if locks:
                steps.append({
                    "name": f"Secure All Deadbolts ({len(locks)} locks)",
                    "domain": "lock",
                    "service": "lock",
                    "target": {"entity_id": locks},
                })

            garage_covers = [c for c in covers if "garage" in c]
            if garage_covers:
                steps.append({
                    "name": f"Close Garage Doors ({len(garage_covers)} covers)",
                    "domain": "cover",
                    "service": "close_cover",
                    "target": {"entity_id": garage_covers},
                })

            if media_players:
                steps.append({
                    "name": f"Power Down All Media ({len(media_players)} players)",
                    "domain": "media_player",
                    "service": "turn_off",
                    "target": {"entity_id": media_players},
                })

            if alarms:
                steps.append({
                    "name": "Arm Perimeter Alarm (Away Mode)",
                    "domain": "alarm_control_panel",
                    "service": "alarm_arm_away",
                    "target": {"entity_id": alarms[0]},
                })

        elif any(w in template_slug for w in ("welcome", "arrive", "arrival")):
            display_name = "Welcome Home Arrival"

            # Note: contains unlock/disarm steps which will trigger pre-flight safety check
            entry_lights = [lt for lt in lights if any(k in lt for k in ("entry", "foyer", "porch", "hall", "living"))]
            if not entry_lights and lights:
                entry_lights = lights[:2]
            if entry_lights:
                steps.append({
                    "name": f"Illuminate Entryway & Living Pathway ({len(entry_lights)} lights)",
                    "domain": "light",
                    "service": "turn_on",
                    "target": {"entity_id": entry_lights},
                    "data": {"brightness_pct": 80},
                })

            if climates:
                steps.append({
                    "name": "Restore Comfort Climate to 70°F",
                    "domain": "climate",
                    "service": "set_temperature",
                    "target": {"entity_id": climates[0]},
                    "data": {"temperature": 70},
                })

            front_lock = next((lk for lk in locks if any(k in lk for k in ("front", "entry", "main"))), None)
            if front_lock:
                steps.append({
                    "name": f"Unlock Entry Door ({front_lock})",
                    "domain": "lock",
                    "service": "unlock",
                    "target": {"entity_id": front_lock},
                })

            if alarms:
                steps.append({
                    "name": "Disarm Security Alarm System",
                    "domain": "alarm_control_panel",
                    "service": "alarm_disarm",
                    "target": {"entity_id": alarms[0]},
                })

        return {
            "name": display_name,
            "template": template_slug,
            "steps": steps,
        }
