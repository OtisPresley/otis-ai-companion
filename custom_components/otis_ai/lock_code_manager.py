"""Universal Lock Code Manager, Alarmo User Sync & Verified Keypad Fast-Disarm for Otis AI Companion.

Strict security guardrails:
- PIN codes are NEVER stored in plaintext, logged, emitted on the event bus, or returned in responses.
- Supports only verified lock integration service schemas (`schlage`, `zwave_js`, plus discovery for
  `lock_code_manager` and other lock platforms). Never invents unverified payloads.
- Fast door-unlock disarm accepts ONLY verified keypad/PIN unlock events — manual thumbturns,
  physical keys, RF/app/remote/auto unlocks, and ambiguous strings are ALWAYS rejected.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Callable

from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.storage import Store

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = "otis_ai_lock_codes"
STORAGE_VERSION = 1

DEFAULT_DISARM_MODES: tuple[str, ...] = (
    "armed_away",
    "armed_home",
    "armed_night",
    "armed_vacation",
    "pending",
)

_PIN_RE = re.compile(r"^\d{4,8}$")

# Tokens that indicate a non-keypad / manual / remote unlock — ALWAYS rejected for fast disarm.
_REJECTED_UNLOCK_TOKENS: tuple[str, ...] = (
    "thumbturn",
    "thumb turn",
    "manual",
    "inside",
    "interior",
    "knob",
    "lever",
    "physical",
    "cylinder",
    "one-touch",
    "1-touch",
    "auto",
    "app",
    "mobile",
    "cloud",
    "remote",
    "home assistant",
    "homeassistant",
    "hass",
    "rf ",
    "unknown",
    "unavailable",
    "none",
    "alexa",
    "google",
    "siri",
    "homekit",
    "matter",
    "button",
)

_KEYPAD_PREFIX_RE = re.compile(
    r"^(?:keypad\s+(?:unlock\s+)?(?:by|code|user|pin)?\s*:?|unlocked\s+via\s+keypad\s+by|pin\s*:)\s*(.+)$",
    re.I,
)
_UNLOCKED_BY_RE = re.compile(r"^(?:unlocked\s+by|code\s+used\s+by)\s+(.+)$", re.I)
_USER_SLOT_RE = re.compile(r"^(?:user|slot)\s+#?(\d+)$", re.I)


def _normalize_user_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name or "").strip().lower()).strip("_")


def validate_pin_code(code: str) -> bool:
    """Return True if code is strictly 4-8 ASCII digits."""
    return bool(_PIN_RE.fullmatch(str(code or "").strip()))


def parse_verified_keypad_unlock(
    changed_by: str | None = None,
    *,
    known_user_names: set[str] | frozenset[str] | None = None,
    zwave_event: dict[str, Any] | None = None,
) -> tuple[bool, str, str]:
    """Return (is_verified_keypad, user_label, source_method).

    Strictly rejects manual thumbturns, physical keys, app/cloud/HA unlocks, and ambiguous strings.
    """
    known_low = {str(n).strip().lower() for n in (known_user_names or set()) if str(n).strip()}

    # 1. Z-Wave JS notification event path (exact Access Control event label + positive userId)
    if isinstance(zwave_event, dict):
        label = str(zwave_event.get("event_label") or "").strip().lower()
        params = zwave_event.get("parameters") if isinstance(zwave_event.get("parameters"), dict) else {}
        user_id = params.get("userId", zwave_event.get("user_id"))
        if "keypad unlock" in label and not any(bad in label for bad in ("manual", "rf", "one-touch", "auto")):
            try:
                uid_int = int(user_id)
            except (TypeError, ValueError):
                uid_int = 0
            if uid_int > 0:
                return True, f"User {uid_int}", "zwave_keypad"
        return False, "", ""

    # 2. Entity `changed_by` attribute path
    raw = str(changed_by or "").strip()
    if not raw:
        return False, "", ""
    low = raw.lower()
    if low == "key" or low.startswith("key ") or " by key" in low or low == "rf":
        return False, "", ""
    if any(tok in low for tok in _REJECTED_UNLOCK_TOKENS):
        return False, "", ""

    m_kp = _KEYPAD_PREFIX_RE.match(raw)
    if m_kp:
        who = m_kp.group(1).strip(" -:")
        if who and who.lower() not in ("unknown", "none", "unavailable"):
            return True, who, "keypad_changed_by"
        return False, "", ""

    m_slot = _USER_SLOT_RE.match(raw)
    if m_slot and int(m_slot.group(1)) > 0:
        return True, f"User {int(m_slot.group(1))}", "keypad_slot"

    # Generic "Unlocked by <Name>" or bare "<Name>" is accepted ONLY if <Name> matches a known keypad user
    m_by = _UNLOCKED_BY_RE.match(raw)
    cand = m_by.group(1).strip(" -:") if m_by else raw
    if cand and cand.lower() in known_low:
        return True, cand, "known_keypad_user"

    return False, "", ""


class UniversalLockCodeManager:
    """Auto-discovers lock code backends, syncs Alarmo users (redacted), and runs fast keypad disarm."""

    def __init__(
        self,
        hass: HomeAssistant,
        rules_manager: Any = None,
        notification_broker: Any = None,
    ) -> None:
        self.hass = hass
        self.rules_manager = rules_manager
        self.notification_broker = notification_broker
        self._store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._loaded = False
        self._records: dict[str, dict[str, Any]] = {}
        self._cached_known_names: set[str] = set()
        self._unsubs: list[Callable[[], None]] = []

    async def async_load(self) -> None:
        """Load redacted lock-code metadata (zero PINs ever stored)."""
        if self._loaded:
            return
        try:
            data = await self._store.async_load()
            if isinstance(data, dict) and isinstance(data.get("codes"), dict):
                self._records = {
                    str(k): self._scrub_record(v)
                    for k, v in data["codes"].items()
                    if isinstance(v, dict)
                }
        except Exception as err:
            _LOGGER.debug("Could not load lock code metadata store: %s", err)
            self._records = {}
        self._refresh_known_names_cache()
        self._loaded = True

    async def _async_save(self) -> None:
        scrubbed = {k: self._scrub_record(v) for k, v in self._records.items()}
        self._records = scrubbed
        self._refresh_known_names_cache()
        try:
            await self._store.async_save({"codes": scrubbed})
        except Exception as err:
            _LOGGER.debug("Could not persist lock code metadata store: %s", err)

    @staticmethod
    def _scrub_record(rec: dict[str, Any]) -> dict[str, Any]:
        """Strip any accidental secret keys before storage or returning."""
        allowed = (
            "user_key",
            "name",
            "slot",
            "locks",
            "synced_to_alarmo",
            "enabled",
            "start_time",
            "end_time",
            "code_length",
        )
        return {k: rec[k] for k in allowed if k in rec}

    def _refresh_known_names_cache(self) -> None:
        names: set[str] = set()
        for rec in self._records.values():
            nm = str(rec.get("name") or "").strip()
            if nm and rec.get("enabled", True):
                names.add(nm)
        for u in self._get_alarmo_users_redacted():
            nm = str(u.get("name") or "").strip()
            if nm and u.get("enabled", True) and u.get("can_disarm", True):
                names.add(nm)
        self._cached_known_names = names

    def _get_rules(self) -> dict[str, Any]:
        if self.rules_manager and hasattr(self.rules_manager, "get_rules"):
            try:
                return self.rules_manager.get_rules() or {}
            except Exception:
                return {}
        return {}

    def _get_lock_platform(self, lock_eid: str) -> str:
        try:
            ent_reg = er.async_get(self.hass)
            entry = ent_reg.async_get(lock_eid)
            plat = getattr(entry, "platform", None) if entry else None
            if isinstance(plat, str) and plat.strip():
                return plat.strip().lower()
        except Exception:
            pass
        return ""

    def _get_services(self) -> dict[str, Any]:
        svc_api = getattr(self.hass, "services", None)
        if svc_api is None or not hasattr(svc_api, "async_services"):
            return {}
        try:
            return svc_api.async_services() or {}
        except Exception:
            return {}

    def _get_alarmo_coordinator(self) -> Any | None:
        hass_data = getattr(self.hass, "data", None)
        if not isinstance(hass_data, dict):
            return None
        alarmo_data = hass_data.get("alarmo")
        if isinstance(alarmo_data, dict):
            return alarmo_data.get("coordinator")
        return None

    def _get_alarmo_users_redacted(self) -> list[dict[str, Any]]:
        """Return Alarmo user metadata with zero codes/hashes."""
        coord = self._get_alarmo_coordinator()
        store = getattr(coord, "store", None) if coord is not None else None
        raw_users: list[Any] = []
        if store is not None and hasattr(store, "async_get_users"):
            try:
                res = store.async_get_users()
                raw_users = list(res.values()) if isinstance(res, dict) else list(res or [])
            except Exception:
                raw_users = []
        out: list[dict[str, Any]] = []
        for u in raw_users:
            if not isinstance(u, dict):
                continue
            out.append({
                "user_id": str(u.get("user_id") or ""),
                "name": str(u.get("name") or ""),
                "enabled": bool(u.get("enabled", True)),
                "can_arm": bool(u.get("can_arm", True)),
                "can_disarm": bool(u.get("can_disarm", True)),
                "code_length": int(u.get("code_length") or 0),
                "code": "[REDACTED]",
            })
        return out

    def _zwave_lock_supports_user_codes(self, lock_eid: str) -> tuple[bool, str]:
        """Inspect Z-Wave JS node command classes for User Code (CC 99 / 0x63) when available."""
        try:
            ent_reg = er.async_get(self.hass)
            ent = ent_reg.async_get(lock_eid)
            dev_id = getattr(ent, "device_id", None) if ent else None
            dev_reg = dr.async_get(self.hass)
            dev = dev_reg.async_get(dev_id) if dev_id and hasattr(dev_reg, "async_get") else None
            node_id = None
            home_id = None
            for domain_id in (getattr(dev, "identifiers", None) or ()):
                if isinstance(domain_id, tuple) and len(domain_id) >= 2 and domain_id[0] == "zwave_js":
                    parts = str(domain_id[1]).split("-")
                    if len(parts) >= 2:
                        try:
                            home_id = int(parts[0])
                            node_id = int(parts[1])
                        except (TypeError, ValueError):
                            continue
            if node_id is None:
                return True, "zwave_js_service"
            zw_data = (getattr(self.hass, "data", None) or {}).get("zwave_js")
            nodes_checked = 0
            if isinstance(zw_data, dict):
                for val in zw_data.values():
                    client = getattr(val, "client", None) or (val.get("client") if isinstance(val, dict) else None)
                    driver = getattr(client, "driver", None)
                    ctrl = getattr(driver, "controller", None)
                    nodes = getattr(ctrl, "nodes", None)
                    if not isinstance(nodes, dict):
                        continue
                    ctrl_home = getattr(ctrl, "home_id", None)
                    if home_id is not None and ctrl_home is not None and int(ctrl_home) != home_id:
                        continue
                    node = nodes.get(node_id)
                    if node is None:
                        continue
                    ccs = getattr(node, "command_classes", None)
                    if ccs is None:
                        continue
                    nodes_checked += 1
                    cc_ids: set[int] = set()
                    cc_iter = ccs.keys() if isinstance(ccs, dict) else ccs
                    for item in cc_iter:
                        try:
                            raw_id = getattr(item, "id", item)
                            cc_ids.add(int(raw_id))
                        except (TypeError, ValueError):
                            continue
                    if 99 in cc_ids:
                        return True, "zwave_user_code_cc99"
                    return False, "zwave_no_user_code_cc"
            if nodes_checked == 0:
                return True, "zwave_js_service"
        except Exception as err:
            _LOGGER.debug("Z-Wave JS CC 99 introspection fallback for %s: %s", lock_eid, err)
        return True, "zwave_js_service"

    def _allocate_next_slot(self, user_key: str) -> int:
        """Reuse existing slot for user_key or allocate the lowest unused positive slot."""
        existing = self._records.get(user_key) or {}
        if existing.get("slot") is not None:
            try:
                slot_int = int(existing["slot"])
                if slot_int > 0:
                    return slot_int
            except (TypeError, ValueError):
                pass
        used: set[int] = set()
        for rec in self._records.values():
            if rec.get("slot") is not None:
                try:
                    used.add(int(rec["slot"]))
                except (TypeError, ValueError):
                    pass
        rules = self._get_rules()
        try:
            reserved_guest_slot = int(rules.get("guest_mode_programmed_slot") or 9)
        except (TypeError, ValueError):
            reserved_guest_slot = 9
        used.add(reserved_guest_slot)
        cand = 1
        while cand in used:
            cand += 1
        return cand

    async def async_discover_locks(self) -> dict[str, Any]:
        """Auto-discover locks, supported code-management backends, and Alarmo availability."""
        await self.async_load()
        services = self._get_services()
        states_api = getattr(self.hass, "states", None)
        lock_states = list(states_api.async_all("lock") or []) if states_api and hasattr(states_api, "async_all") else []
        locks: list[dict[str, Any]] = []
        for st in lock_states:
            eid = str(getattr(st, "entity_id", "") or "")
            if not eid:
                continue
            attrs = getattr(st, "attributes", None) or {}
            fname = str(attrs.get("friendly_name") or eid)
            plat = self._get_lock_platform(eid)
            can_add = False
            can_delete = False
            can_list = False
            slot_based = False
            backend = "unsupported"
            capability_reason = "no_verified_code_service"
            supported = False
            if plat == "schlage":
                sc = services.get("schlage", {})
                can_add = "add_code" in sc
                can_delete = "delete_code" in sc
                can_list = "get_codes" in sc
                if can_add or can_delete:
                    backend = "schlage"
                    supported = True
                    capability_reason = "schlage_service"
            elif plat == "zwave_js":
                zw = services.get("zwave_js", {})
                can_add = "set_lock_usercode" in zw
                can_delete = "clear_lock_usercode" in zw
                slot_based = True
                if can_add or can_delete:
                    backend = "zwave_js"
                    zw_ok, zw_reason = self._zwave_lock_supports_user_codes(eid)
                    supported = zw_ok
                    capability_reason = zw_reason
            elif plat == "zha":
                zha_svcs = services.get("zha", {})
                can_add = "set_lock_user_code" in zha_svcs
                can_delete = "clear_lock_user_code" in zha_svcs
                slot_based = True
                if can_add or can_delete:
                    backend = "zha"
                    supported = True
                    capability_reason = "zha_service"
            elif plat == "matter" and "set_lock_user" in services.get("matter", {}):
                m_svc = services.get("matter", {}).get("set_lock_user")
                raw_schema = getattr(m_svc, "schema", None)
                schema_dict = getattr(raw_schema, "schema", raw_schema)
                if isinstance(schema_dict, dict):
                    m_fields = {str(getattr(k, "schema", k)) for k in schema_dict}
                elif isinstance(m_svc, dict):
                    m_fields = set((m_svc.get("fields") or {}).keys())
                else:
                    m_fields = set()
                if m_fields & {"code", "pin_code", "credential_data"}:
                    backend = "matter"
                    can_add = True
                    can_delete = "clear_lock_user" in services.get("matter", {})
                    slot_based = True
                    supported = True
                    capability_reason = "matter_pin_service"
                else:
                    backend = "matter_users_only"
                    supported = False
                    capability_reason = "matter_no_pin_field"
            elif "lock_code_manager" in services:
                backend = "lock_code_manager"
                supported = False
                capability_reason = "external_lock_code_manager"
            locks.append({
                "entity_id": eid,
                "name": fname,
                "state": str(getattr(st, "state", "") or "unknown"),
                "platform": plat or "unknown",
                "backend": backend,
                "code_management_supported": supported,
                "slot_based": slot_based,
                "capability_reason": capability_reason,
                "can_add": can_add,
                "can_delete": can_delete,
                "can_list": can_list,
            })

        alarm_states = (
            list(states_api.async_all("alarm_control_panel") or [])
            if states_api and hasattr(states_api, "async_all")
            else []
        )
        alarmo_panels = [
            str(st.entity_id)
            for st in alarm_states
            if self._get_lock_platform(str(st.entity_id)) == "alarmo" or "alarmo" in str(st.entity_id).lower()
        ]
        alarmo_coord = self._get_alarmo_coordinator()
        alarmo_users = self._get_alarmo_users_redacted()
        return {
            "locks": locks,
            "supported_locks_count": sum(1 for lk in locks if lk["code_management_supported"]),
            "alarmo_available": bool(alarmo_panels or alarmo_coord is not None or "alarmo" in services),
            "alarmo_panels": alarmo_panels,
            "alarmo_users_count": len(alarmo_users),
            "managed_codes": [self._scrub_record(r) for r in self._records.values()],
        }

    async def async_get_summary(self) -> dict[str, Any]:
        """Return strictly scrubbed summary safe for capability_map."""
        summary = await self.async_discover_locks()
        rules = self._get_rules()
        summary["alarmo_users"] = self._get_alarmo_users_redacted()
        summary["fast_unlock_disarm_enabled"] = bool(rules.get("fast_unlock_disarm_enabled", False))
        summary["fast_unlock_disarm_locks"] = list(rules.get("fast_unlock_disarm_locks") or [])
        summary["fast_unlock_disarm_allowed_users"] = list(rules.get("fast_unlock_disarm_allowed_users") or [])
        return summary

    async def async_list_codes(self, lock_entity_ids: list[str] | None = None) -> dict[str, Any]:
        """List discovered lock codes and Alarmo users with ALL PIN values strictly redacted."""
        await self.async_load()
        services = self._get_services()
        discovery = await self.async_discover_locks()
        target_set = set(lock_entity_ids) if lock_entity_ids else None
        per_lock: dict[str, list[dict[str, Any]]] = {}

        for lk in discovery["locks"]:
            eid = lk["entity_id"]
            if target_set is not None and eid not in target_set:
                continue
            if lk["backend"] == "schlage" and "get_codes" in services.get("schlage", {}):
                try:
                    resp = await self.hass.services.async_call(
                        "schlage",
                        "get_codes",
                        {},
                        target={"entity_id": eid},
                        blocking=True,
                        return_response=True,
                    )
                    lock_codes = self._redact_schlage_codes_response(eid, resp)
                    per_lock[eid] = lock_codes
                    for item in lock_codes:
                        if item.get("name"):
                            self._cached_known_names.add(str(item["name"]))
                except Exception as err:
                    _LOGGER.debug("Could not fetch codes for %s: %s", eid, err)
                    per_lock[eid] = []

        return {
            "success": True,
            "locks": per_lock,
            "managed_codes": [self._scrub_record(r) for r in self._records.values()],
            "alarmo_users": self._get_alarmo_users_redacted(),
        }

    @staticmethod
    def _redact_schlage_codes_response(lock_eid: str, resp: Any) -> list[dict[str, Any]]:
        if not isinstance(resp, dict):
            return []
        block = resp.get(lock_eid, resp)
        if not isinstance(block, dict):
            return []
        items = block.get("codes", block)
        out: list[dict[str, Any]] = []
        if isinstance(items, list):
            for entry in items:
                if not isinstance(entry, dict):
                    continue
                raw_code = str(entry.get("code") or entry.get("pin") or "")
                out.append({
                    "name": str(entry.get("name") or ""),
                    "code": "[REDACTED]",
                    "code_length": len(raw_code) if raw_code else 0,
                    "notify_on_use": bool(entry.get("notify_on_use", False)),
                })
        elif isinstance(items, dict):
            for name, val in items.items():
                if isinstance(val, dict):
                    raw_code = str(val.get("code") or val.get("pin") or "")
                    out.append({
                        "name": str(val.get("name") or name),
                        "code": "[REDACTED]",
                        "code_length": len(raw_code) if raw_code else 0,
                    })
                else:
                    raw_code = str(val or "")
                    out.append({
                        "name": str(name),
                        "code": "[REDACTED]",
                        "code_length": len(raw_code) if raw_code else 0,
                    })
        return out

    async def async_dispatch_verified_lock_code(
        self,
        lock_eid: str,
        services: dict[str, Any],
        action: str,
        *,
        name: str = "",
        code: str = "",
        code_slot: int | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        notify_on_use: bool = True,
        context: Context | None = None,
    ) -> bool:
        """Dispatch a verified lock code add/delete call for supported platforms only."""
        plat = self._get_lock_platform(lock_eid)
        try:
            if plat == "schlage":
                sc = services.get("schlage", {})
                if action == "add" and "add_code" in sc:
                    payload: dict[str, Any] = {
                        "name": str(name).strip(),
                        "code": str(code).strip(),
                        "notify_on_use": bool(notify_on_use),
                    }
                    if start_time and end_time:
                        add_svc = sc.get("add_code")
                        svc_fields = (
                            set((add_svc.get("fields") or {}).keys())
                            if isinstance(add_svc, dict)
                            else set()
                        )
                        if "start_time" in svc_fields and "start_datetime" not in svc_fields:
                            payload["start_time"] = str(start_time)
                            payload["end_time"] = str(end_time)
                        else:
                            payload["start_datetime"] = str(start_time)
                            payload["end_datetime"] = str(end_time)
                    await self.hass.services.async_call(
                        "schlage",
                        "add_code",
                        payload,
                        target={"entity_id": lock_eid},
                        blocking=True,
                        context=context,
                    )
                    return True
                if action == "delete" and "delete_code" in sc:
                    await self.hass.services.async_call(
                        "schlage",
                        "delete_code",
                        {"name": str(name).strip()},
                        target={"entity_id": lock_eid},
                        blocking=True,
                        context=context,
                    )
                    return True

            if plat == "zwave_js":
                zw = services.get("zwave_js", {})
                if code_slot is None:
                    return False
                if action == "add" and "set_lock_usercode" in zw:
                    await self.hass.services.async_call(
                        "zwave_js",
                        "set_lock_usercode",
                        {
                            "entity_id": lock_eid,
                            "code_slot": int(code_slot),
                            "usercode": str(code).strip(),
                        },
                        blocking=True,
                        context=context,
                    )
                    return True
                if action == "delete" and "clear_lock_usercode" in zw:
                    await self.hass.services.async_call(
                        "zwave_js",
                        "clear_lock_usercode",
                        {
                            "entity_id": lock_eid,
                            "code_slot": int(code_slot),
                        },
                        blocking=True,
                        context=context,
                    )
                    return True

            if plat == "zha":
                zha_svcs = services.get("zha", {})
                if code_slot is None:
                    return False
                if action == "add" and "set_lock_user_code" in zha_svcs:
                    await self.hass.services.async_call(
                        "zha",
                        "set_lock_user_code",
                        {
                            "entity_id": lock_eid,
                            "code_slot": int(code_slot),
                            "user_code": str(code).strip(),
                        },
                        blocking=True,
                        context=context,
                    )
                    return True
                if action == "delete" and "clear_lock_user_code" in zha_svcs:
                    await self.hass.services.async_call(
                        "zha",
                        "clear_lock_user_code",
                        {
                            "entity_id": lock_eid,
                            "code_slot": int(code_slot),
                        },
                        blocking=True,
                        context=context,
                    )
                    return True
        except Exception as err:
            _LOGGER.warning("Lock code %s failed on %s (%s): %s", action, lock_eid, plat, err)
        return False

    async def _async_sync_user_to_alarmo(
        self,
        name: str,
        code: str = "",
        *,
        action: str = "add",
        can_arm: bool = True,
        can_disarm: bool = True,
        context: Context | None = None,
    ) -> tuple[bool, str]:
        """Sync a user add/update/delete into Alarmo without hitting ATTR_OLD_CODE KeyError."""
        coord = self._get_alarmo_coordinator()
        clean_name = str(name or "").strip()
        if coord is not None and hasattr(coord, "async_update_user_config"):
            store = getattr(coord, "store", None)
            existing_id: str | None = None
            if store is not None and hasattr(store, "async_get_users"):
                raw_users = store.async_get_users()
                items = list(raw_users.values()) if isinstance(raw_users, dict) else list(raw_users or [])
                for u in items:
                    if isinstance(u, dict) and str(u.get("name") or "").strip().lower() == clean_name.lower():
                        existing_id = str(u.get("user_id") or "")
                        break
            if action == "delete":
                if not existing_id:
                    return True, "Alarmo user not present"
                err = await coord.async_update_user_config(existing_id, {"remove": True})
                return (err is None, err or "Deleted from Alarmo")
            if existing_id:
                # Delete & recreate avoids Alarmo's `del data[ATTR_OLD_CODE]` KeyError when updating PIN
                await coord.async_update_user_config(existing_id, {"remove": True})
            err = await coord.async_update_user_config(
                None,
                {
                    "name": clean_name,
                    "code": str(code).strip(),
                    "enabled": True,
                    "can_arm": bool(can_arm),
                    "can_disarm": bool(can_disarm),
                },
            )
            return (err is None, err or "Synced to Alarmo")

        # Fallback: Alarmo enable/disable service for delete
        services = self._get_services()
        if action == "delete" and "disable_user" in services.get("alarmo", {}):
            try:
                await self.hass.services.async_call(
                    "alarmo",
                    "disable_user",
                    {"name": clean_name},
                    blocking=True,
                    context=context,
                )
                return True, "Disabled in Alarmo"
            except Exception as err:
                return False, str(err)
        return False, "Alarmo coordinator unavailable"

    async def async_add_code(
        self,
        name: str,
        code: str,
        *,
        lock_entity_ids: list[str] | None = None,
        code_slot: int | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        sync_alarmo: bool = False,
        can_arm: bool = True,
        can_disarm: bool = True,
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Add/update a lock PIN across verified locks and optionally sync to Alarmo (zero PIN returned)."""
        await self.async_load()
        clean_name = str(name or "").strip()
        clean_code = str(code or "").strip()
        if not clean_name:
            return {"success": False, "error": "Code name is required."}
        if not validate_pin_code(clean_code):
            return {"success": False, "error": "PIN code must be 4 to 8 digits."}
        if bool(start_time) != bool(end_time):
            return {"success": False, "error": "Provide both start_time and end_time, or neither."}

        services = self._get_services()
        discovery = await self.async_discover_locks()
        disc_by_eid = {lk["entity_id"]: lk for lk in discovery["locks"]}
        target_eids = (
            list(lock_entity_ids)
            if lock_entity_ids
            else [lk["entity_id"] for lk in discovery["locks"] if lk["code_management_supported"]]
        )
        user_key = _normalize_user_key(clean_name)
        needs_slot = any(bool((disc_by_eid.get(eid) or {}).get("slot_based")) for eid in target_eids)
        eff_slot: int | None = (
            int(code_slot)
            if code_slot is not None
            else (self._allocate_next_slot(user_key) if needs_slot else None)
        )
        updated: list[str] = []
        failed: list[str] = []
        for lock_eid in target_eids:
            ok = await self.async_dispatch_verified_lock_code(
                lock_eid,
                services,
                "add",
                name=clean_name,
                code=clean_code,
                code_slot=eff_slot,
                start_time=start_time,
                end_time=end_time,
                context=context,
            )
            (updated if ok else failed).append(lock_eid)

        alarmo_synced = False
        alarmo_note = ""
        if sync_alarmo:
            alarmo_synced, alarmo_note = await self._async_sync_user_to_alarmo(
                clean_name,
                clean_code,
                action="add",
                can_arm=can_arm,
                can_disarm=can_disarm,
                context=context,
            )

        self._records[user_key] = self._scrub_record({
            "user_key": user_key,
            "name": clean_name,
            "slot": eff_slot,
            "locks": updated,
            "synced_to_alarmo": alarmo_synced,
            "enabled": True,
            "start_time": start_time,
            "end_time": end_time,
            "code_length": len(clean_code),
        })
        await self._async_save()

        success = bool(updated or alarmo_synced)
        return {
            "success": success,
            "name": clean_name,
            "code_length": len(clean_code),
            "locks_updated": updated,
            "locks_failed": failed,
            "alarmo_synced": alarmo_synced,
            "message": (
                f"Saved '{clean_name}' ({len(clean_code)}-digit PIN) on {len(updated)} lock(s)"
                + (f" — {alarmo_note}" if alarmo_note else "")
            ),
        }

    async def async_delete_code(
        self,
        name: str,
        *,
        lock_entity_ids: list[str] | None = None,
        code_slot: int | None = None,
        sync_alarmo: bool = False,
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Delete a lock PIN by name/slot across verified locks and optionally Alarmo."""
        await self.async_load()
        clean_name = str(name or "").strip()
        if not clean_name:
            return {"success": False, "error": "Code name is required."}

        services = self._get_services()
        discovery = await self.async_discover_locks()
        user_key = _normalize_user_key(clean_name)
        existing = self._records.get(user_key) or {}
        eff_slot = code_slot if code_slot is not None else existing.get("slot")
        target_eids = (
            list(lock_entity_ids)
            if lock_entity_ids
            else (
                list(existing.get("locks") or [])
                or [lk["entity_id"] for lk in discovery["locks"] if lk["code_management_supported"]]
            )
        )
        deleted: list[str] = []
        failed: list[str] = []
        for lock_eid in target_eids:
            ok = await self.async_dispatch_verified_lock_code(
                lock_eid,
                services,
                "delete",
                name=clean_name,
                code_slot=eff_slot,
                context=context,
            )
            (deleted if ok else failed).append(lock_eid)

        alarmo_removed = False
        alarmo_note = ""
        if sync_alarmo or existing.get("synced_to_alarmo"):
            alarmo_removed, alarmo_note = await self._async_sync_user_to_alarmo(
                clean_name,
                action="delete",
                context=context,
            )

        self._records.pop(user_key, None)
        await self._async_save()

        return {
            "success": bool(deleted or alarmo_removed),
            "name": clean_name,
            "locks_deleted": deleted,
            "locks_failed": failed,
            "alarmo_removed": alarmo_removed,
            "message": (
                f"Deleted '{clean_name}' from {len(deleted)} lock(s)"
                + (f" — {alarmo_note}" if alarmo_note else "")
            ),
        }

    async def async_sync_alarmo_metadata(self) -> dict[str, Any]:
        """Refresh known keypad user names from Alarmo and locks without ever copying secrets."""
        await self.async_load()
        listed = await self.async_list_codes()
        alarmo_users = listed.get("alarmo_users") or []
        lock_names: set[str] = set()
        for items in (listed.get("locks") or {}).values():
            for item in items:
                if item.get("name"):
                    lock_names.add(str(item["name"]))
        alarmo_names = {str(u["name"]) for u in alarmo_users if u.get("name")}
        self._cached_known_names.update(lock_names | alarmo_names)
        return {
            "success": True,
            "lock_code_names": sorted(lock_names),
            "alarmo_user_names": sorted(alarmo_names),
            "matched_names": sorted(lock_names & alarmo_names),
            "locks_only": sorted(lock_names - alarmo_names),
            "alarmo_only": sorted(alarmo_names - lock_names),
        }

    # ------------------------------------------------------------------
    # Fast Door-Unlock Disarm Watcher (verified keypad PIN ONLY)
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Subscribe to lock state changes and Z-Wave JS keypad unlock events."""
        self.stop()
        bus = getattr(self.hass, "bus", None)
        if bus is None or not hasattr(bus, "async_listen"):
            return
        self._unsubs.append(bus.async_listen("state_changed", self._on_state_changed))
        self._unsubs.append(bus.async_listen("zwave_js_notification", self._on_zwave_js_event))

    def stop(self) -> None:
        """Unsubscribe all lock watcher listeners."""
        for unsub in self._unsubs:
            if callable(unsub):
                try:
                    unsub()
                except Exception:
                    pass
        self._unsubs.clear()

    def _spawn(self, coro: Any, name: str) -> None:
        bg_fn = getattr(self.hass, "async_create_background_task", None)
        if callable(bg_fn):
            bg_fn(coro, name=name)
        elif hasattr(self.hass, "async_create_task"):
            self.hass.async_create_task(coro)

    @callback
    def _on_state_changed(self, event: Any) -> None:
        data = getattr(event, "data", None) or {}
        if not isinstance(data, dict):
            return
        eid = str(data.get("entity_id") or "")
        if not eid.startswith("lock."):
            return
        old_st = data.get("old_state")
        new_st = data.get("new_state")
        if new_st is None:
            return
        old_val = str(getattr(old_st, "state", "") or "").lower()
        new_val = str(getattr(new_st, "state", "") or "").lower()
        if new_val != "unlocked" or old_val not in ("locked", "unlocking"):
            return
        attrs = getattr(new_st, "attributes", None) or {}
        changed_by = attrs.get("changed_by")
        self._spawn(
            self._async_maybe_fast_disarm(
                eid,
                changed_by=str(changed_by) if changed_by is not None else None,
            ),
            name=f"otis_fast_disarm_{eid.replace('.', '_')}",
        )

    @callback
    def _on_zwave_js_event(self, event: Any) -> None:
        data = getattr(event, "data", None) or {}
        if not isinstance(data, dict):
            return
        eid = str(data.get("entity_id") or "")
        if not eid:
            return
        self._spawn(
            self._async_maybe_fast_disarm(eid, zwave_event=data),
            name="otis_fast_disarm_zwave",
        )

    async def _async_maybe_fast_disarm(
        self,
        lock_eid: str,
        *,
        changed_by: str | None = None,
        zwave_event: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Disarm active alarm panels ONLY after verified keypad PIN unlock."""
        rules = self._get_rules()
        if not rules.get("fast_unlock_disarm_enabled", False):
            return {"disarmed": False, "reason": "disabled"}

        allowed_locks = [str(x).strip() for x in (rules.get("fast_unlock_disarm_locks") or []) if str(x).strip()]
        if allowed_locks and lock_eid not in allowed_locks:
            return {"disarmed": False, "reason": "lock_not_selected"}

        allowed_users = [str(x).strip() for x in (rules.get("fast_unlock_disarm_allowed_users") or []) if str(x).strip()]
        known_names = set(self._cached_known_names) | set(allowed_users)
        is_verified, user_label, method = parse_verified_keypad_unlock(
            changed_by,
            known_user_names=known_names,
            zwave_event=zwave_event,
        )
        if not is_verified:
            return {"disarmed": False, "reason": "unverified_unlock"}

        if allowed_users and user_label.lower() not in {u.lower() for u in allowed_users}:
            return {"disarmed": False, "reason": "user_not_allowed"}

        disarm_modes = {
            str(m).strip().lower()
            for m in (rules.get("fast_unlock_disarm_disarm_modes") or DEFAULT_DISARM_MODES)
            if str(m).strip()
        }
        states_api = getattr(self.hass, "states", None)
        panels = list(states_api.async_all("alarm_control_panel") or []) if states_api and hasattr(states_api, "async_all") else []
        services = self._get_services()
        disarmed_panels: list[str] = []
        for panel in panels:
            p_eid = str(getattr(panel, "entity_id", "") or "")
            p_state = str(getattr(panel, "state", "") or "").lower()
            if p_state not in disarm_modes:
                continue
            try:
                if "disarm" in services.get("alarmo", {}):
                    await self.hass.services.async_call(
                        "alarmo",
                        "disarm",
                        {"entity_id": p_eid},
                        blocking=True,
                    )
                else:
                    await self.hass.services.async_call(
                        "alarm_control_panel",
                        "alarm_disarm",
                        {"entity_id": p_eid},
                        blocking=True,
                    )
                disarmed_panels.append(p_eid)
            except Exception as err:
                _LOGGER.warning("Fast unlock disarm failed for %s: %s", p_eid, err)

        if disarmed_panels and rules.get("fast_unlock_disarm_notify", True) and self.notification_broker is not None:
            lock_st = states_api.get(lock_eid) if states_api and hasattr(states_api, "get") else None
            door_name = str((getattr(lock_st, "attributes", None) or {}).get("friendly_name") or lock_eid)
            try:
                await self.notification_broker.async_notify(
                    title="Alarm Disarmed",
                    message=f"{door_name} unlocked via keypad by {user_label}",
                    severity="success",
                    icon="lock",
                    url="/command-center/security",
                    tts="never",
                    tag=f"fast_disarm_{lock_eid.replace('.', '_')}",
                    dedup_seconds=30,
                )
            except Exception:
                pass

        return {
            "disarmed": bool(disarmed_panels),
            "panels": disarmed_panels,
            "user": user_label,
            "method": method,
        }
