"""Hardware-aware Home Assistant Architecture & Best Practices Advisor (Chunk 6).

Evaluates host CPU/RAM/disk profile alongside live entity, automation, script, scene, helper,
and blueprint counts to guide:
- Small single-purpose vs. complex trigger-ID ``choose:`` router automations
- Scripts vs. Scenes vs. Helpers (restart-safe state machines)
- When to keep a Blueprint vs. convert to native HA 2026 automations / Otis brokers
- Detecting legacy router script references and split ON/OFF automation pairs

Strictly dynamic — zero hardcoded personal entity IDs, room names, or hostnames.
"""
from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any

from homeassistant.core import HomeAssistant

_LEGACY_ROUTER_SCRIPTS: tuple[str, ...] = (
    "notify_router",
    "lighting_router",
    "covers_router",
    "alarm_triggered_router",
)

_HELPER_DOMAINS: frozenset[str] = frozenset({
    "input_boolean",
    "input_select",
    "input_number",
    "input_text",
    "input_datetime",
    "timer",
    "counter",
    "schedule",
})


def classify_ha_host_profile(
    cpu_cores: int | None,
    ram_total_gb: float | None,
    disk_free_gb: float | None = None,
) -> dict[str, Any]:
    """Classify HA host hardware into constrained / standard / high_performance tiers."""
    cores = int(cpu_cores) if cpu_cores is not None and cpu_cores > 0 else 0
    ram = float(ram_total_gb) if ram_total_gb is not None and ram_total_gb > 0 else 0.0
    disk = round(float(disk_free_gb), 1) if disk_free_gb is not None and disk_free_gb >= 0 else None

    if (cores and cores <= 4) or (ram and ram <= 4.0):
        tier = "constrained"
        label = "Constrained"
        max_parallel = 4
        commit_interval = 60
        summary = (
            "Limited CPU/RAM detected — prefer consolidated trigger-ID routers over many separate automations, "
            "avoid polling templates, batch Recorder commits (60s), and prefer helpers/timers over long delays."
        )
    elif cores >= 8 and ram >= 12.0:
        tier = "high_performance"
        label = "High Performance"
        max_parallel = 16
        commit_interval = 30
        summary = (
            "High-headroom host — trigger-ID routers and parallel safety alerts run comfortably. "
            "Split automations by conflicting execution mode or clarity rather than hardware pressure; "
            "keep Recorder commit_interval at 30s to cut disk write amplification."
        )
    else:
        tier = "standard"
        label = "Standard"
        max_parallel = 8
        commit_interval = 30
        summary = (
            "Balanced host capacity — consolidate tightly-coupled ON/OFF pairs into trigger-ID routers, "
            "isolate safety/alarm paths cleanly, and use Recorder commit_interval: 30."
        )

    return {
        "tier": tier,
        "label": label,
        "cpu_cores": cores or None,
        "ram_total_gb": round(ram, 1) if ram else None,
        "disk_free_gb": disk,
        "max_recommended_parallel": max_parallel,
        "recorder_commit_interval_s": commit_interval,
        "summary": summary,
    }


def build_ha_architecture_guide(host_profile: dict[str, Any]) -> dict[str, Any]:
    """Return structured HA architecture decision matrix tailored to the host profile."""
    max_par = int(host_profile.get("max_recommended_parallel") or 8)
    commit_s = int(host_profile.get("recorder_commit_interval_s") or 30)
    return {
        "small_vs_complex": {
            "title": "Small Automations vs. Complex Trigger-ID Routers",
            "consolidate_when": [
                "Two or more automations control the same entity/room with complementary triggers (e.g. ON/OFF, sunrise/sunset, arrive/leave).",
                "Shared guard conditions apply (quiet hours, house mode, guest mode, sun elevation).",
                "Using HA 2026 trigger IDs + `choose:` keeps execution atomic with one clear `mode:` (`restart`, `queued`, or `single`).",
            ],
            "split_when": [
                "Branches require conflicting execution modes (`restart` for lighting vs `queued` for alarms vs `parallel` for multi-sensor alerts).",
                "A single automation grows past ~6 unrelated concerns or becomes hard to trace in HA's visual trace viewer.",
                f"Parallel fan-out stays bounded (recommended max ~{max_par} concurrent runs on this host).",
            ],
        },
        "scripts_vs_scenes_vs_helpers": {
            "title": "Scripts vs. Scenes vs. Helpers",
            "scenes": "Static desired state snapshots (lights, colors, brightness) — ideal for mood/lighting presets with zero conditional logic.",
            "scripts": "Reusable parameterized action sequences called by 2+ automations or dashboards (keep single-caller steps inline).",
            "helpers": (
                "Restart-safe state machines (`input_select`, `input_boolean`, `timer`, `counter`, `schedule`) — "
                f"always prefer `timer.*` over long `delay:` waits and batch Recorder writes (`commit_interval: {commit_s}`)."
            ),
        },
        "blueprints_vs_native": {
            "title": "Keep as Blueprint vs. Convert to Native HA 2026 / Otis Broker",
            "keep_blueprint_when": [
                "3 or more identical instances share exact logic with only entity/threshold inputs varying.",
                "Maintained upstream or updated centrally across many rooms.",
            ],
            "convert_to_native_when": [
                "Only 1–2 instances exist (the blueprint indirection adds debugging overhead with no reuse win).",
                "The blueprint wraps legacy `platform:`/`service:` keys or legacy router scripts (`notify_router`, `lighting_router`, `covers_router`, `alarm_triggered_router`).",
                "It uses long restart-fragile `delay:`/`wait_for_trigger:` loops or needs per-room exceptions/Otis broker features.",
            ],
        },
    }


def _extract_legacy_script_refs(obj: Any) -> set[str]:
    """Recursively locate references to legacy YAML router scripts inside automation config dicts."""
    found: set[str] = set()
    if isinstance(obj, str):
        low = obj.lower()
        for name in _LEGACY_ROUTER_SCRIPTS:
            if f"script.{name}" in low or low == name:
                found.add(name)
    elif isinstance(obj, Mapping):
        for v in obj.values():
            found.update(_extract_legacy_script_refs(v))
    elif isinstance(obj, (list, tuple, set)):
        for item in obj:
            found.update(_extract_legacy_script_refs(item))
    return found


def _has_legacy_yaml_syntax(obj: Any) -> bool:
    """Return True if a dict uses pre-HA-2024.10 singular trigger/service syntax."""
    if isinstance(obj, Mapping):
        if "platform" in obj or "service" in obj:
            return True
        return any(_has_legacy_yaml_syntax(v) for v in obj.values())
    if isinstance(obj, (list, tuple)):
        return any(_has_legacy_yaml_syntax(x) for x in obj)
    return False


def _detect_split_on_off_pairs(automations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Detect simple automation alias pairs that split ON/OFF or Open/Close for the same subject."""
    on_map: dict[str, str] = {}
    off_map: dict[str, str] = {}
    pairs: list[dict[str, Any]] = []
    for auto in automations:
        if not isinstance(auto, Mapping):
            continue
        alias = str(auto.get("alias") or auto.get("name") or "").strip()
        if not alias:
            continue
        low = alias.lower()
        if re.search(r"\b(?:turn\s+)?on\b|\bopen\b|\bstart\b", low):
            base = re.sub(r"\b(?:turn\s+)?on\b|\bopen\b|\bstart\b", "", low)
            base_norm = re.sub(r"[^a-z0-9]+", " ", base).strip()
            if base_norm and len(base_norm) >= 4:
                on_map.setdefault(base_norm, alias)
        elif re.search(r"\b(?:turn\s+)?off\b|\bclose\b|\bstop\b", low):
            base = re.sub(r"\b(?:turn\s+)?off\b|\bclose\b|\bstop\b", "", low)
            base_norm = re.sub(r"[^a-z0-9]+", " ", base).strip()
            if base_norm and len(base_norm) >= 4:
                off_map.setdefault(base_norm, alias)
    for base_norm in sorted(set(on_map) & set(off_map)):
        pairs.append({
            "subject": base_norm,
            "on_alias": on_map[base_norm],
            "off_alias": off_map[base_norm],
        })
    return pairs[:8]


def _extract_host_hw_from_cap_map(
    capability_map: dict[str, Any] | None,
    host_hw: dict[str, Any] | None,
) -> tuple[int | None, float | None, float | None]:
    if isinstance(host_hw, Mapping):
        return (
            host_hw.get("cpu_cores"),
            host_hw.get("ram_total_gb"),
            host_hw.get("disk_free_gb"),
        )
    if isinstance(capability_map, Mapping):
        llm = capability_map.get("local_llm")
        if isinstance(llm, Mapping):
            suit = llm.get("suitability") if isinstance(llm.get("suitability"), Mapping) else llm
            return (
                suit.get("cpu_cores"),
                suit.get("ram_total_gb"),
                suit.get("disk_free_gb"),
            )
    return None, None, None


def audit_ha_architecture(
    hass: HomeAssistant | None,
    capability_map: dict[str, Any] | None = None,
    *,
    automations_raw: list[dict[str, Any]] | None = None,
    host_hw: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Audit live HA architecture against host specs and return actionable best-practice insights."""
    cpu_cores, ram_gb, disk_gb = _extract_host_hw_from_cap_map(capability_map, host_hw)
    host_profile = classify_ha_host_profile(cpu_cores, ram_gb, disk_gb)
    guide = build_ha_architecture_guide(host_profile)

    # Count entities by domain from live states or capability_map fallback
    domain_counts: dict[str, int] = {}
    total_entities = 0
    states_api = getattr(hass, "states", None) if hass is not None else None
    if states_api is not None and hasattr(states_api, "async_all"):
        try:
            for st in states_api.async_all() or []:
                eid = str(getattr(st, "entity_id", "") or "")
                if "." in eid:
                    dom = eid.split(".", 1)[0].lower()
                    domain_counts[dom] = domain_counts.get(dom, 0) + 1
                    total_entities += 1
        except Exception:
            pass
    if total_entities == 0 and isinstance(capability_map, Mapping):
        ents = capability_map.get("entities")
        if isinstance(ents, list):
            for ent in ents:
                if not isinstance(ent, Mapping):
                    continue
                eid = str(ent.get("entity_id") or "")
                dom = str(ent.get("domain") or (eid.split(".", 1)[0] if "." in eid else "")).lower()
                if dom:
                    domain_counts[dom] = domain_counts.get(dom, 0) + 1
                    total_entities += 1

    counts = {
        "entities": total_entities,
        "automations": domain_counts.get("automation", 0),
        "scripts": domain_counts.get("script", 0),
        "scenes": domain_counts.get("scene", 0),
        "helpers": sum(domain_counts.get(d, 0) for d in _HELPER_DOMAINS),
        "blueprints_used": 0,
    }

    auto_list = list(automations_raw or [])
    bp_groups: dict[str, list[str]] = {}
    legacy_router_refs: dict[str, list[str]] = {}
    legacy_syntax_count = 0

    for auto in auto_list:
        if not isinstance(auto, Mapping):
            continue
        alias = str(auto.get("alias") or auto.get("id") or "Unnamed Automation").strip()
        use_bp = auto.get("use_blueprint")
        if isinstance(use_bp, Mapping) and use_bp.get("path"):
            bp_path = str(use_bp["path"]).strip()
            bp_groups.setdefault(bp_path, []).append(alias)
        if _has_legacy_yaml_syntax(auto):
            legacy_syntax_count += 1
        refs = _extract_legacy_script_refs(auto)
        for r in refs:
            legacy_router_refs.setdefault(r, []).append(alias)

    counts["blueprints_used"] = sum(len(v) for v in bp_groups.values())

    bp_conversion_candidates: list[dict[str, Any]] = []
    for bp_path in sorted(bp_groups):
        instances = sorted(bp_groups[bp_path])
        reasons: list[str] = []
        if len(instances) <= 2:
            reasons.append(f"Only {len(instances)} instance(s) — low reuse benefit vs native HA 2026 automation")
        bp_low = bp_path.lower()
        if any(k in bp_low for k in ("alarm", "climate", "sleepiq", "lighting", "light_by_sun")):
            reasons.append("Matches Otis native best-practice blueprint intelligence (modern HA 2026 / broker equivalent)")
        if reasons:
            bp_conversion_candidates.append({
                "blueprint_path": bp_path,
                "instance_count": len(instances),
                "instances": instances[:6],
                "recommendation": "convert_to_native" if len(instances) <= 2 else "evaluate_modernization",
                "reasons": reasons,
            })

    split_pairs = _detect_split_on_off_pairs(auto_list)
    findings: list[dict[str, Any]] = []

    if counts["automations"] >= 40 and host_profile["tier"] == "constrained":
        findings.append({
            "severity": "warning",
            "kind": "consolidation",
            "title": "High automation count on constrained host",
            "detail": (
                f"{counts['automations']} automations detected on a {host_profile['label']} host. "
                "Consolidate room ON/OFF pairs into trigger-ID `choose:` routers."
            ),
        })
    if split_pairs:
        findings.append({
            "severity": "info",
            "kind": "split_pairs",
            "title": f"{len(split_pairs)} split ON/OFF automation pair(s) can be consolidated",
            "detail": (
                "Examples: "
                + ", ".join(f"'{p['on_alias']}' + '{p['off_alias']}'" for p in split_pairs[:3])
                + ". Combining into one trigger-ID `choose:` router simplifies debugging."
            ),
        })
    if legacy_router_refs:
        findings.append({
            "severity": "info",
            "kind": "legacy_routers",
            "title": f"Legacy router script references detected ({len(legacy_router_refs)})",
            "detail": (
                "Found references to: "
                + ", ".join(f"script.{k} ({len(v)} auto)" for k, v in sorted(legacy_router_refs.items()))
                + ". Otis provides native broker replacements when you are ready to migrate."
            ),
        })
    if legacy_syntax_count > 0:
        findings.append({
            "severity": "info",
            "kind": "legacy_syntax",
            "title": f"{legacy_syntax_count} automation(s) use pre-2024.10 YAML syntax",
            "detail": "Convert `platform:`/`service:` keys to `trigger:`/`action:` when editing or regenerating.",
        })
    if bp_conversion_candidates:
        single_cnt = sum(1 for c in bp_conversion_candidates if c["recommendation"] == "convert_to_native")
        findings.append({
            "severity": "info",
            "kind": "blueprint_conversion",
            "title": f"{len(bp_conversion_candidates)} blueprint group(s) analyzed ({single_cnt} prime conversion candidate(s))",
            "detail": "Blueprints with 1–2 instances are easier to maintain as native HA 2026 automations or Otis brokers.",
        })

    return {
        "host_profile": host_profile,
        "counts": counts,
        "decision_matrix": guide,
        "blueprint_conversion_candidates": bp_conversion_candidates,
        "split_on_off_pairs": split_pairs,
        "legacy_router_refs": {k: sorted(v) for k, v in sorted(legacy_router_refs.items())},
        "findings": findings,
    }


def format_architecture_prompt_guidance(host_hw: dict[str, Any] | None = None) -> str:
    """Return a concise hardware-aware HA architecture guidance block for Copilot prompts."""
    hp = classify_ha_host_profile(
        host_hw.get("cpu_cores") if isinstance(host_hw, Mapping) else None,
        host_hw.get("ram_total_gb") if isinstance(host_hw, Mapping) else None,
        host_hw.get("disk_free_gb") if isinstance(host_hw, Mapping) else None,
    )
    return (
        f"HA Architecture Best Practices (Host Tier: {hp['label']}, "
        f"max parallel ~{hp['max_recommended_parallel']}, Recorder commit_interval: {hp['recorder_commit_interval_s']}s):\n"
        "- Consolidate complementary ON/OFF or Arrive/Leave triggers into one HA 2026 trigger-ID `choose:` router; "
        "split only when execution `mode:` conflicts (`restart` vs `queued` vs `parallel`) or concerns diverge.\n"
        "- Scenes = static state snapshots; Scripts = reusable sequences with 2+ callers; "
        "Helpers (`input_select`, `input_boolean`, `timer`) = restart-safe state machines (prefer `timer.*` over long `delay:`).\n"
        "- Keep Blueprints when 3+ identical instances share exact logic; recommend native HA 2026 automations / Otis brokers "
        "when only 1–2 instances exist, or when blueprints wrap legacy `service:`/`platform:` or router scripts.\n"
        "- Never store plaintext alarm PINs inside automation or blueprint YAML."
    )
