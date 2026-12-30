"""Unified Local System Broker for Otis AI Companion.

Provides a single, permission-scoped, secret-scrubbed grounding and tool-execution
layer shared by Local LLMs (Ollama), Cloud HA Conversation Agents, and the
Multi-Agent Orchestrator. Eliminates local entity/state hallucinations and cloud
"I do not have access to your local system" refusals.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import logging
import re
from typing import Any
import uuid

from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

from .local_llm import ALLOWED_SERVICE_DOMAINS
from .log_monitor import sanitize_log_data
from .rules_manager import is_entity_exposed_to_assist, scrub_sensitive_rules

_LOGGER = logging.getLogger(__name__)

# Tier character budgets for the [LOCAL_SYSTEM_BROKER_SNAPSHOT] packet
TIER_BUDGETS: dict[str, int] = {
    "local_small": 3000,
    "cloud_free": 4800,
    "cloud_standard": 10000,
    "cloud_paid": 14000,
}

# Known Home Assistant entity domains for prose hallucination detection
KNOWN_ENTITY_DOMAINS: frozenset[str] = frozenset({
    "alarm_control_panel",
    "automation",
    "binary_sensor",
    "button",
    "calendar",
    "camera",
    "climate",
    "cover",
    "device_tracker",
    "event",
    "fan",
    "group",
    "humidifier",
    "image",
    "input_boolean",
    "input_button",
    "input_datetime",
    "input_number",
    "input_select",
    "input_text",
    "lawn_mower",
    "light",
    "lock",
    "media_player",
    "number",
    "person",
    "remote",
    "scene",
    "script",
    "select",
    "sensor",
    "siren",
    "sun",
    "switch",
    "timer",
    "todo",
    "update",
    "vacuum",
    "valve",
    "water_heater",
    "weather",
    "zone",
})

# Attributes that are safe and informative to surface in live state snapshots
SAFE_LIVE_ATTRIBUTES: tuple[str, ...] = (
    "unit_of_measurement",
    "device_class",
    "current_temperature",
    "temperature",
    "target_temp_high",
    "target_temp_low",
    "hvac_action",
    "hvac_mode",
    "brightness",
    "percentage",
    "current_position",
    "source",
    "media_title",
    "media_artist",
    "app_name",
    "volume_level",
    "is_volume_muted",
    "battery_level",
    "options",
)

# Sensitive attribute name substrings stripped from all Broker state outputs
_SENSITIVE_ATTR_SUBSTRINGS: tuple[str, ...] = (
    "token",
    "secret",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "pin",
    "code",
    "credential",
    "webhook",
    "cookie",
    "auth",
    "bearer",
    "entity_picture",
)

# Cloud model refusal signatures indicating the agent thinks it cannot see HA
_CLOUD_REFUSAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:do not|don't|cannot|can't|unable to)\s+(?:have\s+)?(?:direct\s+)?access\s+(?:to\s+)?(?:your\s+)?(?:local|home assistant|system|smart home|devices|entities|logs|files|configuration|network|sensors)\b", re.IGNORECASE),
    re.compile(r"\bno\s+exposed\s+entities\b", re.IGNORECASE),
    re.compile(r"\b(?:not|aren't|are not)\s+exposed\s+to\s+(?:me|assist|the assistant)\b", re.IGNORECASE),
    re.compile(r"\bas\s+an?\s+(?:ai|cloud|language)\s+(?:model|assistant)\b.*\b(?:cannot|can't|do not|don't)\s+(?:access|see|read|check|control|inspect)\b", re.IGNORECASE),
    re.compile(r"\bi\s+(?:cannot|can't|am unable to)\s+(?:directly\s+)?(?:inspect|read|access|view|check|query)\s+(?:your\s+)?(?:local|live|home assistant|system|ha)\b", re.IGNORECASE),
)

# Pattern matching pink-elephant negative entity instructions that prime small LLMs
_NEGATIVE_ENTITY_INSTRUCTION_RE = re.compile(
    r"^\s*Entity\s+['\"`][^'\"`]+['\"`]\s+does\s+not\s+exist\b",
    re.IGNORECASE,
)

# Pattern for extracting <broker_call>...</broker_call> blocks
_BROKER_CALL_RE = re.compile(
    r"<broker_call>\s*(\{[\s\S]*?\})\s*</broker_call>",
    re.IGNORECASE,
)

# Pattern for domain.object_id tokens in prose
_ENTITY_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_./:-])([a-z][a-z0-9_]*\.[a-z0-9_]{2,})(?![A-Za-z0-9_./])"
)

# Domain keyword hints used to select relevant entities for query-scoped packets
_DOMAIN_QUERY_HINTS: dict[str, tuple[str, ...]] = {
    "light": ("light", "lights", "lamp", "lamps", "bulb", "dim", "brightness", "chandelier", "sconce"),
    "climate": ("thermostat", "temp", "temperature", "heat", "cool", "hvac", "ac", "warm", "cold", "humidity", "ecobee"),
    "fan": ("fan", "fans", "ceiling fan", "exhaust", "vent"),
    "cover": ("blind", "blinds", "shade", "shades", "curtain", "garage", "cover", "covers"),
    "lock": ("lock", "locks", "unlock", "deadbolt", "door"),
    "alarm_control_panel": ("alarm", "security", "armed", "disarm", "alarmo", "perimeter"),
    "camera": ("camera", "cameras", "doorbell", "frigate", "reolink", "snapshot", "yard", "driveway", "porch"),
    "media_player": ("tv", "media", "music", "speaker", "speakers", "audio", "volume", "play", "matrix", "sonos", "alexa", "yamaha", "projector", "shield", "bravia"),
    "vacuum": ("vacuum", "vacuums", "mop", "dreame", "clean"),
    "sensor": ("dryer", "washer", "laundry", "dishwasher", "oven", "power", "energy", "watt", "kwh", "battery", "ups", "pool", "spa", "chlorine", "ph", "cpu", "memory", "disk", "temp", "temperature", "humidity", "progress", "completion", "status", "health", "network", "switch", "snmp", "diffuser"),
    "binary_sensor": ("motion", "occupancy", "presence", "occupied", "vacant", "door", "window", "leak", "water", "smoke", "person", "pet", "dog", "cat", "dryer", "washer", "lock", "power"),
    "select": ("dryer", "washer", "cycle", "mode", "preset", "dsp", "input", "diffuser"),
    "switch": ("switch", "plug", "outlet", "pool", "pump", "wrinkle", "power", "otis"),
    "person": ("who", "home", "away", "resident", "person", "people", "family", "guest"),
    "automation": ("automation", "automations", "trigger", "triggered", "fired", "routine", "rule"),
    "script": ("script", "scripts", "router", "notify"),
}

BROKER_TOOL_PROTOCOL_PROMPT = (
    "LOCAL SYSTEM BROKER ACCESS:\n"
    "You have live, authoritative access to this local Home Assistant system via Otis's Local System Broker.\n"
    "1. Live entity states, sensors, areas, and system facts are provided in [LOCAL_SYSTEM_BROKER_SNAPSHOT].\n"
    "2. NEVER say you lack access to the local system or cannot see unexposed entities. "
    "Use ONLY exact entity_ids verified in [LOCAL_SYSTEM_BROKER_SNAPSHOT] or returned by a broker call.\n"
    "3. If you need live entity states, area details, system logs, automations, or to execute a verified service call "
    "not already in the snapshot, emit a single JSON tool call wrapped in <broker_call>...</broker_call>:\n"
    '   - <broker_call>{"tool": "get_area_snapshot", "args": {"area": "Laundry Room"}}</broker_call>\n'
    '   - <broker_call>{"tool": "get_entity_states", "args": {"entity_ids": ["sensor.example"]}}</broker_call>\n'
    '   - <broker_call>{"tool": "search_entities", "args": {"query": "dryer", "domain": "sensor"}}</broker_call>\n'
    '   - <broker_call>{"tool": "get_system_health", "args": {}}</broker_call>\n'
    '   - <broker_call>{"tool": "get_recent_logs", "args": {"limit": 15}}</broker_call>\n'
    '   - <broker_call>{"tool": "get_automations", "args": {"query": "study"}}</broker_call>\n'
    '   - <broker_call>{"tool": "call_verified_service", "args": {"domain": "light", "service": "turn_on", "entity_id": "light.example", "data": {}}}</broker_call>\n'
    "4. If all facts needed to answer accurately are already in [LOCAL_SYSTEM_BROKER_SNAPSHOT], answer directly and concisely."
)


@dataclass(slots=True)
class BrokerCaller:
    """Resolved caller identity and RBAC privileges for a Broker operation."""

    user_id: str | None = None
    is_admin: bool = False
    ha_user: Any | None = None
    context: Any | None = None


@dataclass(slots=True)
class BrokerFactPacket:
    """Structured, budget-bounded local system snapshot for LLM grounding."""

    text: str
    verified_entity_ids: set[str] = field(default_factory=set)
    matched_areas: list[str] = field(default_factory=list)
    matched_domains: list[str] = field(default_factory=list)
    entity_count: int = 0
    truncated: bool = False


def make_ephemeral_conversation_id() -> str:
    """Create a fresh ephemeral conversation_id for foreign HA conversation calls.

    Prevents foreign cloud integrations from accumulating mega-prompt ChatLog bloat
    or repeating sticky prior access refusals across turns.
    """
    return f"otis_broker_{uuid.uuid4().hex[:16]}"


def filter_negative_learned_instructions(instructions: list[Any] | None) -> list[str]:
    """Remove negative 'Entity X does not exist' entries that prime small LLMs to hallucinate."""
    if not instructions:
        return []
    cleaned: list[str] = []
    for item in instructions:
        text = str(item or "").strip()
        if not text:
            continue
        if _NEGATIVE_ENTITY_INSTRUCTION_RE.match(text):
            continue
        cleaned.append(text)
    return cleaned


def is_cloud_access_refusal(speech: str | None) -> bool:
    """Return True if a model reply claims it lacks access to the local HA system."""
    if not speech or not isinstance(speech, str):
        return False
    text = speech.strip()
    if not text:
        return False
    return any(pat.search(text) for pat in _CLOUD_REFUSAL_PATTERNS)


def extract_broker_calls(text: str | None) -> list[dict[str, Any]]:
    """Extract structured JSON tool calls wrapped in <broker_call>...</broker_call>."""
    if not text or not isinstance(text, str):
        return []
    calls: list[dict[str, Any]] = []
    for match in _BROKER_CALL_RE.finditer(text):
        raw = match.group(1).strip()
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if isinstance(parsed, dict) and isinstance(parsed.get("tool"), str):
            tool_name = parsed["tool"].strip()
            args = parsed.get("args")
            if not isinstance(args, dict):
                args = {}
            if tool_name:
                calls.append({"tool": tool_name, "args": args})
    return calls


def strip_broker_calls(text: str | None) -> str:
    """Strip any raw <broker_call>...</broker_call> markup before showing text to a user."""
    if not text or not isinstance(text, str):
        return ""
    return _BROKER_CALL_RE.sub("", text).strip()


def scrub_broker_payload(data: Any) -> Any:
    """Recursively scrub secrets, tokens, PINs, and log credentials from broker payloads."""
    scrubbed = scrub_sensitive_rules(data)
    if isinstance(scrubbed, str):
        return sanitize_log_data(scrubbed)
    if isinstance(scrubbed, dict):
        result: dict[str, Any] = {}
        for k, v in scrubbed.items():
            k_low = str(k).lower()
            if any(tok in k_low for tok in _SENSITIVE_ATTR_SUBSTRINGS):
                continue
            result[k] = scrub_broker_payload(v)
        return result
    if isinstance(scrubbed, list):
        return [scrub_broker_payload(item) for item in scrubbed]
    return scrubbed


def validate_prose_entity_references(
    speech: str | None,
    valid_entity_ids: set[str],
    valid_domains: frozenset[str] = KNOWN_ENTITY_DOMAINS,
    valid_services: set[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    """Validate every domain.object_id token mentioned in assistant prose against live HA entities."""
    if not speech or not isinstance(speech, str):
        return {"valid": True, "hallucinated_entities": [], "verified_entities": []}

    # Strip fenced code blocks (YAML snippets have their own validator and may propose new helpers)
    prose_only = re.sub(r"```[\s\S]*?```", " ", speech)

    valid_lower = {str(eid).lower() for eid in valid_entity_ids if eid}
    svc_lower = {str(s).lower() for s in (valid_services or ()) if s}
    common_service_verbs = frozenset({
        "turn_on", "turn_off", "toggle", "set_temperature", "set_hvac_mode",
        "set_preset_mode", "select_option", "set_value", "press", "lock",
        "unlock", "open_cover", "close_cover", "stop_cover", "open_valve",
        "close_valve", "volume_set", "volume_mute", "select_source",
        "media_play", "media_pause", "media_play_pause", "media_stop",
        "alarm_arm_home", "alarm_arm_away", "alarm_disarm", "set_percentage",
        "reload", "notify", "create",
    })
    verified: list[str] = []
    hallucinated: list[str] = []
    seen: set[str] = set()

    for match in _ENTITY_TOKEN_RE.finditer(prose_only):
        token = match.group(1).lower()
        if token in seen:
            continue
        domain, obj = token.split(".", 1)
        if domain not in valid_domains:
            continue
        if token in svc_lower or obj in common_service_verbs:
            continue
        seen.add(token)
        if token in valid_lower:
            verified.append(token)
        else:
            hallucinated.append(token)

    return {
        "valid": len(hallucinated) == 0,
        "hallucinated_entities": hallucinated,
        "verified_entities": verified,
    }


def _scrub_state_attributes(attrs: dict[str, Any] | None) -> dict[str, Any]:
    """Extract a compact, secret-scrubbed subset of live HA state attributes."""
    if not isinstance(attrs, dict):
        return {}
    out: dict[str, Any] = {}
    for key in SAFE_LIVE_ATTRIBUTES:
        if key not in attrs:
            continue
        val = attrs[key]
        if val is None or val == "":
            continue
        if key == "options" and isinstance(val, (list, tuple)):
            out[key] = [str(o) for o in val[:10]]
        elif isinstance(val, (str, int, float, bool)):
            out[key] = sanitize_log_data(val) if isinstance(val, str) else val
    return out


class LocalSystemBroker:
    """Unified, permission-scoped broker providing grounded local HA facts and verified tool execution."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        rules_manager: Any = None,
        log_monitor: Any = None,
        automation_manager: Any = None,
        sentinel_manager: Any = None,
        rag_manager: Any = None,
    ) -> None:
        """Initialize the Local System Broker."""
        self.hass = hass
        self.rules_manager = rules_manager
        self.log_monitor = log_monitor
        self.automation_manager = automation_manager
        self.sentinel_manager = sentinel_manager
        self.rag_manager = rag_manager

    async def async_resolve_caller(self, context: Any | None) -> BrokerCaller:
        """Resolve HA user object and admin status strictly from ConversationInput.context."""
        user_id = getattr(context, "user_id", None) if context is not None else None
        if not isinstance(user_id, str) or not user_id.strip():
            return BrokerCaller(user_id=None, is_admin=False, ha_user=None, context=context)

        ha_user = None
        auth = getattr(self.hass, "auth", None)
        if auth and hasattr(auth, "async_get_user"):
            try:
                ha_user = await auth.async_get_user(user_id)
            except Exception as err:
                _LOGGER.debug("Broker could not resolve user %s: %s", user_id, err)

        is_admin = bool(
            ha_user is not None
            and (getattr(ha_user, "is_admin", False) or getattr(ha_user, "is_owner", False))
        )
        return BrokerCaller(
            user_id=user_id,
            is_admin=is_admin,
            ha_user=ha_user,
            context=context,
        )

    def can_read_entity(self, caller: BrokerCaller, entity_id: str) -> bool:
        """Return True if the caller has permission to read the given entity_id."""
        if caller.is_admin:
            return True
        if caller.ha_user is None:
            return False
        perms = getattr(caller.ha_user, "permissions", None)
        if perms is not None and hasattr(perms, "check_entity"):
            try:
                return bool(perms.check_entity(entity_id, "read"))
            except Exception:
                return False
        return False

    def can_control_entity(self, caller: BrokerCaller, entity_id: str) -> bool:
        """Return True if the caller has permission to control/mutate the given entity_id."""
        if caller.is_admin:
            return True
        if caller.ha_user is None:
            return False
        perms = getattr(caller.ha_user, "permissions", None)
        if perms is not None and hasattr(perms, "check_entity"):
            try:
                return bool(perms.check_entity(entity_id, "control"))
            except Exception:
                return False
        return False

    def _build_area_maps(self) -> tuple[dict[str, str], dict[str, str]]:
        """Return (area_id -> area_name, entity_id -> area_id) maps from HA registries."""
        area_names: dict[str, str] = {}
        ent_to_area: dict[str, str] = {}

        try:
            area_reg = ar.async_get(self.hass)
            if area_reg and hasattr(area_reg, "async_list_areas"):
                for a in area_reg.async_list_areas():
                    if getattr(a, "id", None):
                        area_names[a.id] = getattr(a, "name", a.id) or a.id
        except Exception:
            pass

        dev_to_area: dict[str, str] = {}
        try:
            dev_reg = dr.async_get(self.hass)
            if dev_reg and hasattr(dev_reg, "devices"):
                raw_devs = dev_reg.devices
                dev_iter = raw_devs.values() if type(raw_devs) is dict else raw_devs
                for dev in dev_iter:
                    dev_id = getattr(dev, "id", None)
                    aid = getattr(dev, "area_id", None)
                    if dev_id and aid:
                        dev_to_area[dev_id] = aid
        except Exception:
            pass

        try:
            ent_reg = er.async_get(self.hass)
            if ent_reg and hasattr(ent_reg, "entities"):
                for ent in ent_reg.entities.values():
                    eid = getattr(ent, "entity_id", None)
                    if not eid:
                        continue
                    aid = getattr(ent, "area_id", None) or dev_to_area.get(getattr(ent, "device_id", "") or "")
                    if aid:
                        ent_to_area[eid] = aid
        except Exception:
            pass

        return area_names, ent_to_area

    def _format_entity_line(
        self,
        state_obj: Any,
        area_name: str = "",
    ) -> str:
        """Format a single verified live entity row for the Broker Fact Packet."""
        eid = getattr(state_obj, "entity_id", "")
        raw_state = str(getattr(state_obj, "state", "unknown"))
        attrs = getattr(state_obj, "attributes", None) or {}
        fname = sanitize_log_data(str(attrs.get("friendly_name") or eid))
        unit = str(attrs.get("unit_of_measurement") or "").strip()
        state_disp = f"{raw_state} {unit}".strip() if unit and raw_state not in ("unknown", "unavailable") else raw_state

        extras: list[str] = []
        safe_attrs = _scrub_state_attributes(attrs)
        for k in ("current_temperature", "temperature", "hvac_action", "brightness", "percentage", "source", "media_title", "app_name", "options"):
            if k in safe_attrs:
                val = safe_attrs[k]
                if k == "options" and isinstance(val, list):
                    extras.append(f"options=[{', '.join(val[:6])}]")
                else:
                    extras.append(f"{k}={val}")

        area_part = f" | area={area_name}" if area_name else ""
        extra_part = f" | {'; '.join(extras)}" if extras else ""
        return f"- {eid} ({fname}){area_part}: {state_disp}{extra_part}"

    def _match_query_areas_and_domains(
        self,
        query: str,
        area_names: dict[str, str],
        session_areas: list[str] | None = None,
    ) -> tuple[list[str], list[str], list[str]]:
        """Identify matched area IDs, domain hints, and salient keywords from the user query."""
        q_low = str(query or "").lower()
        matched_areas: list[str] = []
        for aid, aname in area_names.items():
            aname_l = aname.lower()
            aid_words = aid.lower().replace("_", " ")
            if (aname_l and re.search(rf"\b{re.escape(aname_l)}\b", q_low)) or (
                aid_words and re.search(rf"\b{re.escape(aid_words)}\b", q_low)
            ):
                matched_areas.append(aid)

        # Carry forward session area on pronoun follow-ups ("turn it off", "what's the temp in there?")
        if not matched_areas and session_areas:
            if any(tok in q_low for tok in ("in there", "that room", "this room", " turn it ", " its ", "there")):
                matched_areas = [a for a in session_areas if a in area_names][:2]

        matched_domains: list[str] = []
        for dom, hints in _DOMAIN_QUERY_HINTS.items():
            if any(re.search(rf"\b{re.escape(h)}\b", q_low) for h in hints):
                matched_domains.append(dom)

        keywords = [
            w for w in re.findall(r"[a-z0-9_]{3,}", q_low)
            if w not in {
                "the", "and", "for", "with", "that", "this", "what", "how", "why",
                "when", "where", "who", "are", "was", "were", "can", "could", "should",
                "would", "please", "tell", "show", "check", "does", "have", "has",
                "from", "into", "about", "currently", "right", "now", "home", "assistant",
            }
        ]
        return matched_areas, matched_domains, keywords

    async def async_build_fact_packet(
        self,
        query: str,
        caller: BrokerCaller,
        *,
        tier: str = "cloud_standard",
        capability_map: dict[str, Any] | None = None,
        session_areas: list[str] | None = None,
        include_rag: bool = True,
    ) -> BrokerFactPacket:
        """Build a query-scoped, permission-filtered, secret-scrubbed live fact packet."""
        budget = TIER_BUDGETS.get(tier, TIER_BUDGETS["cloud_standard"])
        area_names, ent_to_area = self._build_area_maps()

        # Supplement area_names from capability_map when HA registries are mocked/minimal
        if capability_map and isinstance(capability_map.get("areas"), dict):
            for aid, ainfo in capability_map["areas"].items():
                if aid not in area_names:
                    area_names[aid] = (ainfo.get("name") if isinstance(ainfo, dict) else None) or aid

        matched_areas, matched_domains, keywords = self._match_query_areas_and_domains(
            query, area_names, session_areas=session_areas
        )
        matched_area_set = set(matched_areas)
        matched_domain_set = set(matched_domains)

        all_states = self.hass.states.async_all() if hasattr(self.hass.states, "async_all") else []
        scored_states: list[tuple[int, Any, str]] = []
        verified_eids: set[str] = set()

        for st in all_states:
            eid = getattr(st, "entity_id", "")
            if not eid or not self.can_read_entity(caller, eid):
                continue
            verified_eids.add(eid.lower())

            domain = eid.split(".", 1)[0]
            aid = ent_to_area.get(eid, "")
            aname = area_names.get(aid, "")
            attrs = getattr(st, "attributes", None) or {}
            fname_l = str(attrs.get("friendly_name") or "").lower()
            eid_l = eid.lower()
            state_val = str(getattr(st, "state", "")).lower()

            score = 0
            # Direct entity_id mention gets top priority
            if eid_l in query.lower():
                score += 100
            if aid and aid in matched_area_set:
                score += 45
            elif matched_area_set:
                for maid in matched_area_set:
                    mslug = maid.lower()
                    if f".{mslug}_" in eid_l or eid_l.endswith(f"_{mslug}"):
                        score += 35
                        aname = aname or area_names.get(maid, maid)
                        break

            if domain in matched_domain_set:
                score += 18

            kw_hits = sum(1 for kw in keywords if kw in eid_l or kw in fname_l)
            score += min(30, kw_hits * 12)

            # Active/interesting states get a mild relevance bump
            if state_val in ("on", "playing", "running", "open", "unlocked", "problem", "detected", "home"):
                score += 4
            elif state_val in ("unavailable", "unknown"):
                score -= 6

            if score > 0:
                scored_states.append((score, st, aname))

        scored_states.sort(key=lambda item: (-item[0], getattr(item[1], "entity_id", "")))

        sections: list[str] = ["[LOCAL_SYSTEM_BROKER_SNAPSHOT]"]
        if area_names:
            sections.append(f"Areas ({len(area_names)}): {', '.join(sorted(area_names.values())[:30])}")
        sections.append(
            f"Caller Role: {'admin' if caller.is_admin else 'standard_user'} | Readable Entities: {len(verified_eids)}"
        )

        # Selected live entities with actual states & units
        max_entities = 24 if tier == "local_small" else (40 if tier == "cloud_free" else 75)
        entity_lines: list[str] = []
        for _score, st, aname in scored_states[:max_entities]:
            entity_lines.append(self._format_entity_line(st, area_name=aname))

        if entity_lines:
            sections.append("Verified Live Entities:\n" + "\n".join(entity_lines))

        # Optional RAG knowledge grounding (previously omitted from local LLM compact_prompt!)
        if include_rag and self.rag_manager and hasattr(self.rag_manager, "query"):
            try:
                rag_hits = self.rag_manager.query(query, top_k=3 if tier == "local_small" else 5)
                if rag_hits:
                    rag_lines = []
                    for hit in rag_hits:
                        snippet = sanitize_log_data(str(hit.get("text") or hit.get("content") or hit)[:240])
                        if snippet:
                            rag_lines.append(f"- {snippet}")
                    if rag_lines:
                        sections.append("Local Knowledge & Architecture:\n" + "\n".join(rag_lines))
            except Exception as err:
                _LOGGER.debug("Broker RAG query skipped: %s", err)

        # Optional sanitized logs / sentinel health for admin diagnostic queries
        q_low = query.lower()
        if caller.is_admin and any(w in q_low for w in ("log", "error", "warning", "crash", "health", "issue", "problem", "broken", "fail")):
            if self.log_monitor and hasattr(self.log_monitor, "async_get_recent_errors"):
                try:
                    errs = await self.log_monitor.async_get_recent_errors(limit=8)
                    if errs:
                        err_lines = [f"- {sanitize_log_data(str(e)[:200])}" for e in errs[:8]]
                        sections.append("Recent Sanitized System Logs:\n" + "\n".join(err_lines))
                except Exception as err:
                    _LOGGER.debug("Broker log digest skipped: %s", err)

        # Assemble within budget on clean line boundaries
        full_text = "\n\n".join(sections) + "\n[/LOCAL_SYSTEM_BROKER_SNAPSHOT]"
        truncated = False
        if len(full_text) > budget:
            truncated = True
            closing = "\n... (additional entities available via <broker_call>)\n[/LOCAL_SYSTEM_BROKER_SNAPSHOT]"
            keep = max(200, budget - len(closing))
            cut = full_text[:keep]
            last_nl = cut.rfind("\n")
            if last_nl > keep // 2:
                cut = cut[:last_nl]
            full_text = cut + closing

        return BrokerFactPacket(
            text=full_text,
            verified_entity_ids=verified_eids,
            matched_areas=[area_names.get(a, a) for a in matched_areas],
            matched_domains=matched_domains,
            entity_count=len(entity_lines),
            truncated=truncated,
        )

    async def async_execute_broker_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        caller: BrokerCaller,
    ) -> dict[str, Any]:
        """Execute a Local System Broker tool call with RBAC, allowlists, and state verification."""
        tool = str(tool_name or "").strip().lower()
        safe_args = args if isinstance(args, dict) else {}

        if tool == "get_entity_states":
            return self._tool_get_entity_states(safe_args, caller)
        if tool == "search_entities":
            return self._tool_search_entities(safe_args, caller)
        if tool == "get_area_snapshot":
            return self._tool_get_area_snapshot(safe_args, caller)
        if tool == "get_system_health":
            return self._tool_get_system_health(caller)
        if tool == "get_recent_logs":
            return await self._tool_get_recent_logs(safe_args, caller)
        if tool == "get_automations":
            return await self._tool_get_automations(safe_args, caller)
        if tool == "call_verified_service":
            return await self._tool_call_verified_service(safe_args, caller)

        return {"success": False, "error": f"Unknown broker tool '{tool_name}'."}

    def _tool_get_entity_states(
        self, args: dict[str, Any], caller: BrokerCaller
    ) -> dict[str, Any]:
        raw_ids = args.get("entity_ids") or []
        if isinstance(raw_ids, str):
            raw_ids = [raw_ids]
        results: dict[str, Any] = {}
        for raw_eid in list(raw_ids)[:30]:
            eid = str(raw_eid or "").strip()
            if not eid:
                continue
            if not self.can_read_entity(caller, eid):
                results[eid] = {"exists": False, "error": "permission_denied"}
                continue
            st = self.hass.states.get(eid) if hasattr(self.hass.states, "get") else None
            if st is None:
                results[eid] = {"exists": False}
            else:
                attrs = getattr(st, "attributes", None) or {}
                results[eid] = {
                    "exists": True,
                    "state": str(st.state),
                    "friendly_name": sanitize_log_data(str(attrs.get("friendly_name") or eid)),
                    "attributes": _scrub_state_attributes(attrs),
                }
        return {"success": True, "entities": results}

    def _tool_search_entities(
        self, args: dict[str, Any], caller: BrokerCaller
    ) -> dict[str, Any]:
        query_l = str(args.get("query") or "").strip().lower()
        dom_filter = str(args.get("domain") or "").strip().lower()
        area_filter = str(args.get("area") or "").strip().lower()
        area_names, ent_to_area = self._build_area_maps()

        matches: list[dict[str, Any]] = []
        all_states = self.hass.states.async_all() if hasattr(self.hass.states, "async_all") else []
        for st in all_states:
            eid = getattr(st, "entity_id", "")
            if not eid or not self.can_read_entity(caller, eid):
                continue
            dom = eid.split(".", 1)[0]
            if dom_filter and dom != dom_filter:
                continue
            aid = ent_to_area.get(eid, "")
            aname = area_names.get(aid, "")
            if area_filter and area_filter not in aname.lower() and area_filter not in aid.lower():
                continue
            attrs = getattr(st, "attributes", None) or {}
            fname = str(attrs.get("friendly_name") or eid)
            if query_l and query_l not in eid.lower() and query_l not in fname.lower():
                continue
            matches.append({
                "entity_id": eid,
                "friendly_name": sanitize_log_data(fname),
                "area": aname,
                "state": str(st.state),
                "attributes": _scrub_state_attributes(attrs),
            })
            if len(matches) >= 25:
                break
        return {"success": True, "count": len(matches), "matches": matches}

    def _tool_get_area_snapshot(
        self, args: dict[str, Any], caller: BrokerCaller
    ) -> dict[str, Any]:
        target = str(args.get("area") or args.get("area_id") or "").strip().lower()
        if not target:
            return {"success": False, "error": "Area name or ID is required."}
        area_names, ent_to_area = self._build_area_maps()

        matched_aid = None
        for aid, aname in area_names.items():
            if target == aid.lower() or target == aname.lower() or target in aname.lower():
                matched_aid = aid
                break

        if not matched_aid:
            return {
                "success": False,
                "error": f"Area '{target}' not found.",
                "available_areas": sorted(area_names.values()),
            }

        entities: list[dict[str, Any]] = []
        all_states = self.hass.states.async_all() if hasattr(self.hass.states, "async_all") else []
        for st in all_states:
            eid = getattr(st, "entity_id", "")
            if not eid or not self.can_read_entity(caller, eid):
                continue
            if ent_to_area.get(eid) != matched_aid:
                continue
            attrs = getattr(st, "attributes", None) or {}
            entities.append({
                "entity_id": eid,
                "friendly_name": sanitize_log_data(str(attrs.get("friendly_name") or eid)),
                "state": str(st.state),
                "attributes": _scrub_state_attributes(attrs),
            })
        return {
            "success": True,
            "area_id": matched_aid,
            "area_name": area_names.get(matched_aid, matched_aid),
            "entity_count": len(entities),
            "entities": entities[:60],
        }

    def _tool_get_system_health(self, caller: BrokerCaller) -> dict[str, Any]:
        all_states = self.hass.states.async_all() if hasattr(self.hass.states, "async_all") else []
        readable = [s for s in all_states if self.can_read_entity(caller, getattr(s, "entity_id", ""))]
        unavailable = [
            s.entity_id for s in readable
            if str(getattr(s, "state", "")).lower() == "unavailable"
        ]
        summary: dict[str, Any] = {
            "success": True,
            "readable_entity_count": len(readable),
            "unavailable_count": len(unavailable),
            "sample_unavailable": unavailable[:15],
        }
        if caller.is_admin and self.sentinel_manager and hasattr(self.sentinel_manager, "get_active_anomalies"):
            try:
                anomalies = self.sentinel_manager.get_active_anomalies()
                summary["active_anomalies"] = scrub_broker_payload(anomalies[:10])
            except Exception:
                pass
        return summary

    async def _tool_get_recent_logs(
        self, args: dict[str, Any], caller: BrokerCaller
    ) -> dict[str, Any]:
        if not caller.is_admin:
            return {"success": False, "error": "Admin privileges required to inspect system logs."}
        limit = max(1, min(30, int(args.get("limit") or 15)))
        if not self.log_monitor or not hasattr(self.log_monitor, "async_get_recent_errors"):
            return {"success": True, "entries": [], "note": "LogMonitor not initialized."}
        try:
            entries = await self.log_monitor.async_get_recent_errors(limit=limit)
            return {
                "success": True,
                "count": len(entries),
                "entries": [sanitize_log_data(str(e)[:300]) for e in entries[:limit]],
            }
        except Exception as err:
            return {"success": False, "error": str(err)}

    async def _tool_get_automations(
        self, args: dict[str, Any], caller: BrokerCaller
    ) -> dict[str, Any]:
        query_l = str(args.get("query") or "").strip().lower()
        all_states = self.hass.states.async_all() if hasattr(self.hass.states, "async_all") else []
        autos: list[dict[str, Any]] = []
        for st in all_states:
            eid = getattr(st, "entity_id", "")
            if not eid.startswith(("automation.", "script.")):
                continue
            if not self.can_read_entity(caller, eid):
                continue
            attrs = getattr(st, "attributes", None) or {}
            fname = str(attrs.get("friendly_name") or eid)
            if query_l and query_l not in eid.lower() and query_l not in fname.lower():
                continue
            autos.append({
                "entity_id": eid,
                "name": sanitize_log_data(fname),
                "state": str(st.state),
                "last_triggered": str(attrs.get("last_triggered") or ""),
            })
            if len(autos) >= 30:
                break
        return {"success": True, "count": len(autos), "items": autos}

    async def _tool_call_verified_service(
        self, args: dict[str, Any], caller: BrokerCaller
    ) -> dict[str, Any]:
        domain = str(args.get("domain") or "").strip().lower()
        service = str(args.get("service") or "").strip().lower()
        raw_top_eid = args.get("entity_id")
        service_data = dict(args.get("data") or {}) if isinstance(args.get("data"), dict) else {}

        if not caller.is_admin and (
            caller.ha_user is None
            or not isinstance(caller.user_id, str)
            or not caller.user_id.strip()
        ):
            return {
                "success": False,
                "error": "Authenticated user context is required for broker service execution.",
            }

        if not domain or not service:
            return {"success": False, "error": "Both 'domain' and 'service' are required."}
        if domain == "otis_ai" or domain not in ALLOWED_SERVICE_DOMAINS:
            return {
                "success": False,
                "error": f"Domain '{domain}' is not permitted for broker service execution.",
            }

        # Guard sensitive lock/alarm mutations per rules_manager
        rules = self.rules_manager.get_rules() if self.rules_manager and hasattr(self.rules_manager, "get_rules") else {}
        if domain == "lock" and rules.get("require_lock_confirmation", True):
            return {
                "success": False,
                "requires_confirmation": True,
                "error": "Lock control requires explicit user confirmation.",
            }
        if domain == "alarm_control_panel" and rules.get("require_security_confirmation", True):
            return {
                "success": False,
                "requires_confirmation": True,
                "error": "Alarm panel control requires explicit user confirmation.",
            }

        # Collect all target entity IDs from top-level args AND nested service_data
        target_eids: list[str] = []
        for candidate in (raw_top_eid, service_data.get("entity_id")):
            if isinstance(candidate, str) and candidate.strip():
                eid_s = candidate.strip()
                if eid_s not in target_eids:
                    target_eids.append(eid_s)
            elif isinstance(candidate, (list, tuple)):
                for item in candidate:
                    if isinstance(item, str) and item.strip():
                        eid_s = item.strip()
                        if eid_s not in target_eids:
                            target_eids.append(eid_s)

        if not target_eids and domain == "script" and service not in ("turn_on", "turn_off", "toggle", "reload"):
            target_eids.append(f"script.{service}")

        if not target_eids and not caller.is_admin:
            return {
                "success": False,
                "error": "Admin privileges or an explicit permitted entity_id are required.",
            }

        # Verify every target entity exists in HA state machine and caller has control permission
        state_before: str | None = None
        entity_id = target_eids[0] if target_eids else ""
        for idx, t_eid in enumerate(target_eids):
            if not is_entity_exposed_to_assist(self.hass, t_eid):
                return {"success": False, "error": f"Entity '{t_eid}' is not exposed to Assist."}
            if not self.can_control_entity(caller, t_eid):
                return {"success": False, "error": f"Permission denied for '{t_eid}'."}
            st_before = self.hass.states.get(t_eid) if hasattr(self.hass.states, "get") else None
            if st_before is None:
                return {
                    "success": False,
                    "error": f"Entity '{t_eid}' does not exist in Home Assistant.",
                }
            if idx == 0:
                state_before = str(st_before.state)

        if isinstance(raw_top_eid, str) and raw_top_eid.strip():
            service_data["entity_id"] = raw_top_eid.strip()
        elif isinstance(raw_top_eid, (list, tuple)) and target_eids:
            service_data["entity_id"] = list(target_eids)

        try:
            await self.hass.services.async_call(
                domain,
                service,
                service_data,
                blocking=True,
                context=caller.context,
            )
        except Exception as err:
            return {
                "success": False,
                "domain": domain,
                "service": service,
                "entity_id": entity_id,
                "error": str(err),
            }

        state_after: str | None = None
        if entity_id:
            st_after = self.hass.states.get(entity_id) if hasattr(self.hass.states, "get") else None
            state_after = str(st_after.state) if st_after is not None else None

        return {
            "success": True,
            "domain": domain,
            "service": service,
            "entity_id": entity_id,
            "state_before": state_before,
            "state_after": state_after,
            "verified_changed": (
                state_before is not None
                and state_after is not None
                and state_before != state_after
            ),
        }


# ---------------------------------------------------------------------------
# Phase 13B-3: Instant Deterministic Composite Appliance Status Fast Path
# ---------------------------------------------------------------------------

_APPLIANCE_QUERY_EXCLUDE: tuple[str, ...] = (
    "automation",
    "automate",
    "blueprint",
    "yaml",
    "create a ",
    "create an ",
    "write a ",
    "write an ",
    "turn on ",
    "turn off ",
    "switch on ",
    "switch off ",
    "start the ",
    "stop the ",
    "pause the ",
    "set the ",
    "set ",
    "audit ",
    "categoriz",
)

_APPLIANCE_STATUS_CUES: tuple[str, ...] = (
    "status",
    "state",
    "running",
    "done",
    "finished",
    "cycle",
    "job",
    "remaining",
    "time left",
    "how much time",
    "how long",
    "progress",
    "temp",
    "temperature",
    "mode",
    "check",
    "what is",
    "what's",
    "how is",
    "how's",
    "is the ",
    "is my ",
    "are the ",
    "?",
)

# (canonical_key, display_label, query_phrases, entity_match_tokens)
_COMPOSITE_APPLIANCE_SPECS: tuple[tuple[str, str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("dryer", "Dryer", ("tumble dryer", "dryer"), ("dryer",)),
    ("washer", "Washer", ("washing machine", "washer"), ("washer", "washing_machine")),
    ("dishwasher", "Dishwasher", ("dishwasher",), ("dishwasher",)),
    ("pool", "Pool / Spa", ("pool heater", "pool pump", "hot tub", "pool", "spa"), ("pool", "spa", "pentair", "hayward", "jandy", "aqualink")),
    ("oven", "Oven / Range", ("oven", "range", "stove"), ("oven", "range", "stove")),
    ("refrigerator", "Refrigerator / Freezer", ("refrigerator", "fridge", "freezer"), ("refrigerator", "fridge", "freezer")),
    ("ev_charger", "EV Charger", ("ev charger", "car charger", "wallbox", "wall connector", "chargepoint"), ("ev_charger", "wallbox", "chargepoint", "wall_connector", "car_charger")),
    ("smart_bed", "Smart Bed", ("sleep number", "sleepnumber", "eight sleep", "smart bed", "bed"), ("sleep_number", "sleepnumber", "eight_sleep", "smart_bed", "sleepiq")),
    ("projector", "Projector", ("projector",), ("projector",)),
    ("vacuum", "Vacuum", ("robot vacuum", "roomba", "roborock", "vacuum"), ("vacuum", "roomba", "roborock")),
)

_APPLIANCE_PRIORITY_TOKENS: tuple[str, ...] = (
    "machine_state",
    "job_state",
    "cycle",
    "completion",
    "remaining",
    "time_left",
    "status",
    "state",
    "temperature",
    "temp",
    "power",
    "mode",
    "heater",
    "pump",
    "filter",
    "sleep_number",
    "foot_warmer",
)


_STATUS_QUERY_STOP_WORDS: frozenset[str] = frozenset({
    "a", "an", "the", "my", "our", "your", "is", "are", "was", "were", "be", "been",
    "what", "whats", "what's", "how", "hows", "how's", "check", "show", "tell", "me",
    "get", "give", "status", "state", "mode", "running", "done", "finished", "left",
    "time", "remaining", "much", "long", "progress", "temp", "temperature", "of",
    "for", "in", "on", "at", "to", "do", "does", "currently", "right", "now", "today",
    "please", "can", "you", "about", "any", "all",
    "and", "or", "but", "with", "many", "which", "ones", "there", "their", "this",
    "that", "have", "has",
})

_GENERIC_DOMAIN_QUERY_TOKENS: frozenset[str] = frozenset({
    "light", "lights", "lamp", "lamps", "bulb", "bulbs",
    "door", "doors", "window", "windows", "lock", "locks",
    "alarm", "armed", "disarmed", "security",
    "thermostat", "thermostats", "climate", "hvac",
    "camera", "cameras", "blind", "blinds", "shade", "shades", "cover", "covers",
    "fan", "fans", "switch", "switches", "speaker", "speakers",
    "sensor", "sensors", "house", "home", "room", "rooms",
    "upstairs", "downstairs", "inside", "outside",
    "open", "opened", "closed", "count",
    "anyone", "everyone", "people", "person", "guest",
    "weather", "sunrise", "sunset",
})


def is_device_status_query(text: str) -> bool:
    """Return True if ``text`` looks like a status/state inquiry for a home device."""
    from .local_fast_path import is_reasoning_or_troubleshooting_query

    q = str(text or "").strip().lower()
    if not q or is_reasoning_or_troubleshooting_query(q) or any(p in q for p in _APPLIANCE_QUERY_EXCLUDE):
        return False
    return any(cue in q for cue in _APPLIANCE_STATUS_CUES)


def _extract_device_query_tokens(text: str) -> set[str]:
    """Extract meaningful noun tokens from a status query for live device_registry matching."""
    q = str(text or "").strip().lower()
    raw = re.findall(r"[a-z0-9]+", q)
    return {tok for tok in raw if len(tok) >= 3 and tok not in _STATUS_QUERY_STOP_WORDS}


def match_composite_appliance_query(
    text: str,
) -> tuple[str, str, tuple[str, ...]] | None:
    """Return ``(canonical_key, display_label, match_tokens)`` for a composite appliance status query."""
    if not is_device_status_query(text):
        return None
    q = str(text or "").strip().lower()

    for key, label, phrases, tokens in _COMPOSITE_APPLIANCE_SPECS:
        for phrase in phrases:
            if re.search(rf"\b{re.escape(phrase)}\b", q):
                return key, label, tokens
    return None


async def async_query_composite_appliance_status(
    broker: LocalSystemBroker,
    text: str,
    context: Any | None = None,
) -> tuple[str, str] | None:
    """Deterministically read live composite device entities via archetype or live device_registry discovery."""
    if not is_device_status_query(text):
        return None

    matched = match_composite_appliance_query(text)
    dynamic_query_tokens = _extract_device_query_tokens(text)
    if matched is not None:
        _, display_label, match_tokens = matched
    else:
        q_low = str(text or "").strip().lower()
        if not dynamic_query_tokens:
            return None
        if re.search(r"\b(how many|are any|is any|which\b|what\s+\w+\s+are\b)", q_low):
            return None
        if dynamic_query_tokens & _GENERIC_DOMAIN_QUERY_TOKENS:
            return None
        display_label = " ".join(sorted(dynamic_query_tokens)).title()
        match_tokens = ()

    caller = await broker.async_resolve_caller(context)
    area_names, ent_to_area = broker._build_area_maps()

    # Map device_id -> device display name from device_registry (HA 2027.9 safe)
    dev_names: dict[str, str] = {}
    matching_dev_ids: set[str] = set()
    try:
        dev_reg = dr.async_get(broker.hass)
        if dev_reg and hasattr(dev_reg, "devices"):
            raw_devs = dev_reg.devices
            dev_iter = raw_devs.values() if type(raw_devs) is dict else raw_devs
            for dev in dev_iter:
                dev_id = getattr(dev, "id", None)
                if not dev_id:
                    continue
                d_name = str(getattr(dev, "name_by_user", None) or getattr(dev, "name", None) or "").strip()
                d_meta = " ".join(
                    str(v or "")
                    for v in (d_name, getattr(dev, "model", None), getattr(dev, "manufacturer", None))
                ).lower()
                if d_name:
                    dev_names[dev_id] = d_name
                if match_tokens:
                    if any(tok in d_meta for tok in match_tokens):
                        matching_dev_ids.add(dev_id)
                elif dynamic_query_tokens:
                    d_words = set(re.findall(r"[a-z0-9]+", d_meta))
                    overlap = dynamic_query_tokens & d_words
                    if (
                        (len(dynamic_query_tokens) <= 2 and overlap == dynamic_query_tokens)
                        or (len(dynamic_query_tokens) >= 3 and len(overlap) >= len(dynamic_query_tokens) - 1 and len(overlap) >= 2)
                    ):
                        matching_dev_ids.add(dev_id)
    except Exception:
        pass

    # If this was a purely dynamic (non-archetype) query and no live device matched, return None
    # so normal HA Assist / LLM handles it cleanly.
    if not match_tokens and not matching_dev_ids:
        return None

    # Group entity IDs by device_id
    ent_to_dev: dict[str, str] = {}
    disabled_eids: set[str] = set()
    try:
        ent_reg = er.async_get(broker.hass)
        if ent_reg and hasattr(ent_reg, "entities"):
            for ent in ent_reg.entities.values():
                eid = getattr(ent, "entity_id", None)
                if not eid:
                    continue
                if getattr(ent, "disabled_by", None) is not None:
                    disabled_eids.add(eid)
                    continue
                did = getattr(ent, "device_id", None)
                if did:
                    ent_to_dev[eid] = did
    except Exception:
        pass

    states_api = getattr(broker.hass, "states", None)
    all_states = list(states_api.async_all()) if states_api and hasattr(states_api, "async_all") else []

    grouped: dict[str, list[Any]] = {}
    for st in all_states:
        eid = str(getattr(st, "entity_id", ""))
        if not eid or eid in disabled_eids:
            continue
        domain = eid.split(".", 1)[0]
        if domain in ("automation", "script", "scene", "person", "zone", "sun", "device_tracker", "update", "button"):
            continue
        if not broker.can_read_entity(caller, eid):
            continue
        attrs = getattr(st, "attributes", None) or {}
        fname_low = str(attrs.get("friendly_name") or "").lower()
        eid_low = eid.lower()
        did = ent_to_dev.get(eid)

        is_match = (did in matching_dev_ids) or (
            bool(match_tokens) and any(tok in eid_low or tok in fname_low for tok in match_tokens)
        )
        if not is_match:
            continue

        group_key = dev_names.get(did, "") if did else ""
        if not group_key:
            group_key = display_label
        grouped.setdefault(group_key, []).append(st)

    if not grouped:
        if not match_tokens:
            return None
        return (
            f"I couldn't find any live **{display_label}** entities in Home Assistant.",
            f"Checked live entities for {display_label} via LocalSystemBroker (0 found)",
        )

    def _priority_key(st: Any) -> tuple[int, int, str]:
        raw_s = str(getattr(st, "state", "unknown")).lower()
        unavail_rank = 1 if raw_s in ("unknown", "unavailable", "none", "") else 0
        eid_l = str(getattr(st, "entity_id", "")).lower()
        dom = eid_l.split(".", 1)[0]
        if any(tok in eid_l for tok in _APPLIANCE_PRIORITY_TOKENS):
            sig_rank = 0
        elif dom in ("climate", "vacuum", "water_heater", "humidifier", "fan"):
            sig_rank = 1
        elif dom in ("sensor", "binary_sensor", "select", "switch", "number"):
            sig_rank = 2
        else:
            sig_rank = 3
        return (unavail_rank, sig_rank, eid_l)

    lines: list[str] = [f"🔧 **{display_label} Status (Live):**"]
    total_shown = 0
    for grp_name in sorted(grouped.keys()):
        grp_states = sorted(grouped[grp_name], key=_priority_key)
        live_states = [s for s in grp_states if str(getattr(s, "state", "")).lower() not in ("unknown", "unavailable")]
        display_states = live_states or grp_states
        area_lbl = ""
        for s in display_states:
            aid = ent_to_area.get(str(getattr(s, "entity_id", "")))
            if aid and aid in area_names:
                area_lbl = f" ({area_names[aid]})"
                break
        lines.append("")
        lines.append(f"**{sanitize_log_data(grp_name)}{area_lbl}**")
        for s in display_states[:10]:
            lines.append(broker._format_entity_line(s))
            total_shown += 1
        if len(display_states) > 10:
            lines.append(f"- *…and {len(display_states) - 10} more entities.*")

    return (
        "\n".join(lines),
        f"Read {total_shown} live {display_label} entities across {len(grouped)} device group(s) via LocalSystemBroker",
    )
