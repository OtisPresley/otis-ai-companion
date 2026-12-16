"""Existing Dashboard Restyler & Broken-Entity Healer for Otis AI Companion.

Converts any existing Home Assistant storage dashboard into the Otis AI Companion
visual style (Phase 9 universal compact SVG device cards, semantic Sections/Tile
grouping, native view badges, and preserved third-party custom cards) strictly via
Home Assistant's official Lovelace APIs (zero raw ``.storage/lovelace.*`` I/O).

During conversion, every referenced entity is audited against live HA state and the
Entity Registry:
- Missing or unavailable entities with an unambiguous, high-confidence same-domain
  replacement are automatically healed and reported.
- Ambiguous or genuinely offline entities are never guessed; instead they are reported
  to the user (and optionally dispatched via ``otis_ai.notify``) so the user can fix them.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from difflib import SequenceMatcher
import json
import logging
import os
import re
import time
from typing import Any

from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

from .const import DOMAIN
from .room_canvas import build_unified_room_view

_LOGGER = logging.getLogger(__name__)

_ENTITY_ID_RE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
_UNHEALTHY_STATES = frozenset({"unavailable", "unknown"})
_PRESERVED_CARD_TYPES = frozenset({"picture-elements", "iframe", "markdown", "map", "history-graph", "statistics-graph", "energy-distribution"})
_OTIS_MANAGED_PATHS = frozenset({"otis-ai", "command-center"})
_HEAL_CONFIDENCE_THRESHOLD = 0.80
_HEAL_UNIQUENESS_MARGIN = 0.08


@dataclass(slots=True)
class EntityAuditResult:
    """Outcome of auditing and healing entities referenced by a dashboard view."""

    healed_map: dict[str, str] = field(default_factory=dict)
    healed: list[dict[str, Any]] = field(default_factory=list)
    unresolved: list[dict[str, Any]] = field(default_factory=list)
    healthy: list[str] = field(default_factory=list)


def _normalize_obj_id(obj_id: str) -> str:
    """Normalize an entity object_id, stripping trailing numeric clone suffixes like _2."""
    base = re.sub(r"[^a-z0-9]+", "_", str(obj_id or "").lower()).strip("_")
    return re.sub(r"_[0-9]+$", "", base) or base


def _tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", str(text or "").lower()) if t and not t.isdigit()}


def _similarity_score(
    broken_oid: str,
    broken_name: str,
    cand_oid: str,
    cand_name: str,
    *,
    same_device: bool = False,
    same_area: bool = False,
) -> float:
    """Compute a 0.0–1.0 confidence score between a broken entity and a healthy candidate."""
    b_norm = _normalize_obj_id(broken_oid)
    c_norm = _normalize_obj_id(cand_oid)
    if b_norm and b_norm == c_norm:
        base = 0.94
    else:
        seq_oid = SequenceMatcher(None, b_norm, c_norm).ratio()
        b_toks = _tokens(f"{broken_oid} {broken_name}")
        c_toks = _tokens(f"{cand_oid} {cand_name}")
        jaccard = (len(b_toks & c_toks) / len(b_toks | c_toks)) if (b_toks and c_toks) else 0.0
        seq_name = SequenceMatcher(None, broken_name.lower(), cand_name.lower()).ratio() if (broken_name and cand_name) else 0.0
        base = max(seq_oid, seq_name * 0.95, jaccard * 0.92)

    bonus = (0.18 if same_device else 0.0) + (0.08 if same_area else 0.0)
    return min(1.0, round(base + bonus, 4))


def extract_view_inventory(view_cfg: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    """Extract ordered unique entity_ids and preserved cards (custom, media, nav buttons, conditionals)."""
    entity_ids: list[str] = []
    seen_eids: set[str] = set()
    preserved_cards: list[dict[str, Any]] = []
    nav_buttons: list[dict[str, Any]] = []

    def _add_eid(val: Any) -> None:
        if isinstance(val, str):
            s = val.strip()
            if _ENTITY_ID_RE.match(s) and s not in seen_eids:
                seen_eids.add(s)
                entity_ids.append(s)
        elif isinstance(val, list):
            for item in val:
                _add_eid(item)

    def _collect_nested_eids(obj: Any) -> None:
        """Recursively collect entity_id strings from custom/conditional cards for auditing & healing."""
        if isinstance(obj, dict):
            for k in (
                "entity",
                "entity_id",
                "camera_image",
                "camera_entity",
                "remote_id",
                "media_player_id",
                "autofill_entity_id",
            ):
                if k in obj:
                    _add_eid(obj[k])
            for v in obj.values():
                if isinstance(v, (dict, list)):
                    _collect_nested_eids(v)
        elif isinstance(obj, list):
            for item in obj:
                if isinstance(item, str):
                    _add_eid(item)
                elif isinstance(item, (dict, list)):
                    _collect_nested_eids(item)

    def _is_preserved_leaf(card: dict[str, Any]) -> bool:
        ctype = str(card.get("type") or "").strip().lower()
        if ctype == "custom:otis-companion-card":
            # Preserve specialized Otis studio/floorplan/chat cards; only skip room_view to avoid double-wrapping
            return str(card.get("mode") or "").strip().lower() != "room_view"
        if ctype.startswith("custom:"):
            return True
        if ctype in _PRESERVED_CARD_TYPES:
            return True
        return False

    def _is_nav_or_action_button(card: dict[str, Any]) -> bool:
        ctype = str(card.get("type") or "").strip().lower()
        if ctype != "button":
            return False
        if card.get("entity"):
            return False
        for act_key in ("tap_action", "hold_action", "double_tap_action"):
            act = card.get(act_key)
            if isinstance(act, dict) and str(act.get("action") or "").lower() in (
                "navigate",
                "url",
                "call-service",
                "perform-action",
                "assist",
            ):
                return True
        return False

    def _walk_card(card: Any, *, top_level: bool = False) -> None:
        if not isinstance(card, dict):
            return
        ctype = str(card.get("type") or "").strip().lower()

        # Preserve conditional cards that wrap a preserved custom/specialized card intact
        if top_level and ctype == "conditional":
            inner = card.get("card")
            if isinstance(inner, dict) and (_is_preserved_leaf(inner) or _is_nav_or_action_button(inner)):
                _collect_nested_eids(card)
                preserved_cards.append(copy.deepcopy(card))
                return

        # Preserve navigation / service-action buttons so multi-view dashboards keep all subview links
        if top_level and _is_nav_or_action_button(card):
            _collect_nested_eids(card)
            nav_buttons.append(copy.deepcopy(card))
            return

        # Collect entity references regardless of card type
        for k in (
            "entity",
            "entity_id",
            "camera_image",
            "camera_entity",
            "remote_id",
            "media_player_id",
            "autofill_entity_id",
        ):
            _add_eid(card.get(k))
        for key in ("entities", "elements", "series"):
            items = card.get(key)
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, str):
                        _add_eid(item)
                    elif isinstance(item, dict):
                        _add_eid(item.get("entity"))
                        _add_eid(item.get("entity_id"))
        if isinstance(card.get("entities"), dict):
            for v in card["entities"].values():
                _add_eid(v)

        # Preserve third-party custom cards, specialized visual cards, & Otis studio cards intact
        if top_level and _is_preserved_leaf(card):
            _collect_nested_eids(card)
            preserved_cards.append(copy.deepcopy(card))
            return

        # Recurse into container cards (grid, stacks, conditional, etc.)
        for sub_key in ("cards", "card"):
            sub = card.get(sub_key)
            if isinstance(sub, list):
                for child in sub:
                    _walk_card(child, top_level=True)
            elif isinstance(sub, dict):
                _walk_card(sub, top_level=True)

    for badge in view_cfg.get("badges") or []:
        if isinstance(badge, str):
            _add_eid(badge)
        elif isinstance(badge, dict):
            _add_eid(badge.get("entity"))

    for sec in view_cfg.get("sections") or []:
        if isinstance(sec, dict):
            for card in sec.get("cards") or []:
                _walk_card(card, top_level=True)
    for card in view_cfg.get("cards") or []:
        _walk_card(card, top_level=True)

    # Group preserved navigation buttons into a clean multi-column grid at the top of preserved_cards
    if nav_buttons:
        nav_grid: dict[str, Any] = {
            "type": "grid",
            "columns": min(max(len(nav_buttons), 2), 4),
            "square": False,
            "cards": nav_buttons,
        }
        preserved_cards.insert(0, nav_grid)

    return entity_ids, preserved_cards


def _rewrite_dashboard_nav_paths(
    obj: Any,
    source_url_path: str | None,
    target_url_path: str | None,
) -> Any:
    """Rewrite internal dashboard navigation_path strings when cloning a dashboard."""
    src = str(source_url_path or "").strip().strip("/")
    dst = str(target_url_path or "").strip().strip("/")
    if not src or not dst or src == dst:
        return obj

    src_prefix = f"/{src}/"
    src_exact = f"/{src}"
    dst_prefix = f"/{dst}/"
    dst_exact = f"/{dst}"

    def _walk(node: Any) -> Any:
        if isinstance(node, str):
            if node == src_exact:
                return dst_exact
            if node.startswith(src_prefix):
                return dst_prefix + node[len(src_prefix):]
            return node
        if isinstance(node, list):
            return [_walk(v) for v in node]
        if isinstance(node, dict):
            return {k: _walk(v) for k, v in node.items()}
        return node

    return _walk(obj)


def _collect_nav_paths(obj: Any) -> set[str]:
    """Collect all navigation_path values present inside a preserved card tree."""
    paths: set[str] = set()
    if isinstance(obj, dict):
        nav = obj.get("navigation_path")
        if isinstance(nav, str) and nav.strip():
            paths.add(nav.strip())
        for v in obj.values():
            if isinstance(v, (dict, list)):
                paths.update(_collect_nav_paths(v))
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                paths.update(_collect_nav_paths(item))
    return paths


def _replace_entities_in_obj(obj: Any, replacements: dict[str, str]) -> Any:
    """Recursively swap healed entity_ids inside preserved custom card dicts."""
    if not replacements:
        return obj
    if isinstance(obj, str):
        return replacements.get(obj, obj)
    if isinstance(obj, list):
        return [_replace_entities_in_obj(v, replacements) for v in obj]
    if isinstance(obj, dict):
        return {k: _replace_entities_in_obj(v, replacements) for k, v in obj.items()}
    return obj


def audit_and_heal_entities(
    hass: HomeAssistant,
    entity_ids: list[str],
    *,
    view_title: str = "",
) -> EntityAuditResult:
    """Audit entity health, auto-healing unambiguous same-domain replacements only."""
    res = EntityAuditResult()
    if not entity_ids:
        return res

    ent_reg = None
    try:
        ent_reg = er.async_get(hass)
    except Exception:
        ent_reg = None

    # Index healthy states by domain once
    healthy_by_domain: dict[str, list[dict[str, Any]]] = {}
    all_states = []
    if hasattr(hass, "states") and hasattr(hass.states, "async_all"):
        try:
            all_states = list(hass.states.async_all() or [])
        except Exception:
            all_states = []

    for st in all_states:
        eid = str(getattr(st, "entity_id", "") or "")
        state_val = str(getattr(st, "state", "") or "").lower()
        if not eid or "." not in eid or state_val in _UNHEALTHY_STATES:
            continue
        dom, oid = eid.split(".", 1)
        attrs = getattr(st, "attributes", None) or {}
        reg_ent = ent_reg.async_get(eid) if ent_reg and hasattr(ent_reg, "async_get") else None
        healthy_by_domain.setdefault(dom, []).append({
            "entity_id": eid,
            "object_id": oid,
            "name": str(attrs.get("friendly_name") or oid.replace("_", " ")),
            "device_id": getattr(reg_ent, "device_id", None) if reg_ent else None,
            "area_id": getattr(reg_ent, "area_id", None) if reg_ent else None,
        })

    for eid in entity_ids:
        st = hass.states.get(eid) if hasattr(hass, "states") and hasattr(hass.states, "get") else None
        state_val = str(getattr(st, "state", "") or "").lower() if st is not None else "missing"

        if st is not None and state_val not in _UNHEALTHY_STATES:
            res.healthy.append(eid)
            continue

        # Entity is missing or unavailable -> attempt high-confidence same-domain match
        dom, broken_oid = eid.split(".", 1)
        reg_ent = ent_reg.async_get(eid) if ent_reg and hasattr(ent_reg, "async_get") else None
        broken_dev = getattr(reg_ent, "device_id", None) if reg_ent else None
        broken_area = getattr(reg_ent, "area_id", None) if reg_ent else None
        broken_name = str(
            (getattr(st, "attributes", None) or {}).get("friendly_name")
            or (getattr(reg_ent, "name", None) if reg_ent else None)
            or (getattr(reg_ent, "original_name", None) if reg_ent else None)
            or broken_oid.replace("_", " ")
        )

        candidates = [c for c in healthy_by_domain.get(dom, []) if c["entity_id"] != eid]
        scored: list[tuple[float, dict[str, Any]]] = []
        for cand in candidates:
            score = _similarity_score(
                broken_oid,
                broken_name,
                cand["object_id"],
                cand["name"],
                same_device=bool(broken_dev and cand["device_id"] == broken_dev),
                same_area=bool(broken_area and cand["area_id"] == broken_area),
            )
            scored.append((score, cand))
        scored.sort(key=lambda item: item[0], reverse=True)

        best_score = scored[0][0] if scored else 0.0
        second_score = scored[1][0] if len(scored) > 1 else 0.0
        is_confident = best_score >= _HEAL_CONFIDENCE_THRESHOLD and (best_score - second_score) >= _HEAL_UNIQUENESS_MARGIN

        if is_confident and scored:
            winner = scored[0][1]
            replacement = winner["entity_id"]
            res.healed_map[eid] = replacement
            res.healed.append({
                "original": eid,
                "replacement": replacement,
                "status": state_val,
                "confidence": round(best_score, 3),
                "view": view_title,
                "reason": (
                    "Matched active same-domain replacement"
                    + (" on same device" if (broken_dev and winner["device_id"] == broken_dev) else "")
                ),
            })
            if replacement not in res.healthy:
                res.healthy.append(replacement)
        else:
            top_hints = [
                {"entity_id": c["entity_id"], "confidence": round(sc, 2)}
                for sc, c in scored[:3]
                if sc >= 0.45
            ]
            res.unresolved.append({
                "entity_id": eid,
                "status": state_val,
                "view": view_title,
                "suggestions": top_hints,
            })

    return res


def _build_entity_dicts(hass: HomeAssistant, entity_ids: list[str]) -> tuple[list[dict[str, Any]], dict[str, dict[str, str]]]:
    """Resolve entity_ids into normalized entity dicts + device metadata for appliance_cards."""
    ent_reg = None
    dev_reg = None
    try:
        ent_reg = er.async_get(hass)
    except Exception:
        ent_reg = None
    try:
        dev_reg = dr.async_get(hass)
    except Exception:
        dev_reg = None

    entities: list[dict[str, Any]] = []
    device_meta: dict[str, dict[str, str]] = {}
    for eid in entity_ids:
        st = hass.states.get(eid) if hasattr(hass, "states") and hasattr(hass.states, "get") else None
        attrs = dict(getattr(st, "attributes", None) or {}) if st is not None else {}
        reg_ent = ent_reg.async_get(eid) if ent_reg and hasattr(ent_reg, "async_get") else None
        dev_id = getattr(reg_ent, "device_id", None) if reg_ent else None
        dom = eid.split(".", 1)[0]
        entities.append({
            "entity_id": eid,
            "domain": dom,
            "name": attrs.get("friendly_name") or (getattr(reg_ent, "name", None) if reg_ent else None) or eid.split(".", 1)[-1].replace("_", " ").title(),
            "state": str(getattr(st, "state", "unknown")) if st is not None else "unknown",
            "device_id": str(dev_id) if dev_id else None,
            "area_id": getattr(reg_ent, "area_id", None) if reg_ent else None,
            "platform": getattr(reg_ent, "platform", None) if reg_ent else None,
            "entity_category": str(getattr(reg_ent, "entity_category", "") or "").lower() or None,
            "device_class": attrs.get("device_class") or (getattr(reg_ent, "device_class", None) if reg_ent else None),
            "attributes": attrs,
        })
        if dev_id and str(dev_id) not in device_meta and dev_reg and hasattr(dev_reg, "async_get"):
            dev = dev_reg.async_get(dev_id)
            if dev is not None:
                device_meta[str(dev_id)] = {
                    "name": str(getattr(dev, "name_by_user", None) or getattr(dev, "name", "") or ""),
                    "model": str(getattr(dev, "model", "") or ""),
                    "manufacturer": str(getattr(dev, "manufacturer", "") or ""),
                }
    return entities, device_meta


def _extract_nav_shortcuts_from_preserved(
    preserved_cards: list[dict[str, Any]],
    view_title_by_path: dict[str, str],
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    """Convert raw stock HA navigation button grids into Otis nav_shortcuts pills."""
    shortcuts: list[dict[str, str]] = []
    remaining: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    def _infer_label(btn: dict[str, Any], nav_path: str) -> str:
        raw_name = str(btn.get("name") or "").strip()
        if raw_name:
            return raw_name
        tail = nav_path.rstrip("/").rsplit("/", 1)[-1]
        if tail in view_title_by_path:
            return view_title_by_path[tail]
        if tail:
            return tail.replace("dashboard-", "").replace("-", " ").replace("_", " ").title()
        return "View"

    for card in preserved_cards:
        if (
            isinstance(card, dict)
            and card.get("type") == "grid"
            and isinstance(card.get("cards"), list)
            and all(isinstance(c, dict) and c.get("type") == "button" for c in card["cards"])
        ):
            non_nav_btns: list[dict[str, Any]] = []
            for btn in card["cards"]:
                tap = btn.get("tap_action") if isinstance(btn.get("tap_action"), dict) else {}
                if str(tap.get("action") or "").lower() == "navigate" and tap.get("navigation_path"):
                    npath = str(tap["navigation_path"]).strip()
                    if npath not in seen_paths:
                        seen_paths.add(npath)
                        shortcuts.append({
                            "name": _infer_label(btn, npath),
                            "icon": str(btn.get("icon") or "mdi:view-dashboard"),
                            "path": npath,
                        })
                else:
                    non_nav_btns.append(btn)
            if non_nav_btns:
                rem_grid = dict(card)
                rem_grid["cards"] = non_nav_btns
                rem_grid["columns"] = min(max(len(non_nav_btns), 2), 4)
                remaining.append(rem_grid)
        else:
            remaining.append(card)

    return shortcuts, remaining


def restyle_dashboard_config(
    hass: HomeAssistant,
    source_config: dict[str, Any],
    *,
    layout_style: str = "modern_sections",
    theme: str | None = None,
    source_url_path: str | None = None,
    target_url_path: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Convert an existing Lovelace dashboard config into the unified Otis custom canvas."""
    _ = layout_style  # Kept for API compatibility; views now render on unified type: panel canvas.
    source_views = list(source_config.get("views") or [])
    new_views: list[dict[str, Any]] = []
    all_healed: list[dict[str, Any]] = []
    all_unresolved: list[dict[str, Any]] = []

    # Resolve live controllable domains & cameras once for all views
    controllable_domains: set[str] = set()
    try:
        svc_map = hass.services.async_services() if hasattr(hass, "services") else {}
        if isinstance(svc_map, dict):
            controllable_domains = {d for d, svcs in svc_map.items() if svcs}
    except Exception:
        controllable_domains = set()

    all_camera_states: list[Any] | None = None
    try:
        if hasattr(hass, "states") and hasattr(hass.states, "async_all"):
            all_camera_states = list(hass.states.async_all("camera"))
    except Exception:
        all_camera_states = None

    # Map area names for area-id matching
    area_by_name: dict[str, str] = {}
    try:
        area_reg = ar.async_get(hass)
        for a in area_reg.async_list_areas():
            if getattr(a, "name", None):
                area_by_name[str(a.name).lower()] = str(getattr(a, "id", "") or "")
    except Exception:
        pass

    eff_target_path = str(target_url_path or source_url_path or "").strip().strip("/")

    # Pre-compute normalized view paths/titles so view 0 can ensure every subview stays reachable
    view_meta_list: list[tuple[str, str, str, bool]] = []
    for idx, view in enumerate(source_views):
        if not isinstance(view, dict):
            continue
        raw_path = str(view.get("path") or "").strip()
        fallback_title = raw_path.replace("-", " ").replace("_", " ").title() if raw_path else f"View {idx + 1}"
        v_title = str(view.get("title") or fallback_title)
        v_path = raw_path or re.sub(r"[^a-z0-9]+", "_", v_title.lower()).strip("_") or f"view_{idx + 1}"
        v_icon = str(view.get("icon") or "mdi:view-dashboard")
        v_subview = bool(view.get("subview", False))
        view_meta_list.append((v_title, v_path, v_icon, v_subview))

    view_title_by_path = {v_path: v_title for v_title, v_path, _v_icon, _v_sub in view_meta_list}
    first_view_path = view_meta_list[0][1] if view_meta_list else ""
    home_back_path = (
        f"/{eff_target_path}/{first_view_path}"
        if eff_target_path and first_view_path
        else (f"/{eff_target_path}" if eff_target_path else None)
    )

    meta_idx = 0
    for view in source_views:
        if not isinstance(view, dict):
            continue
        view_title, view_path, view_icon, is_subview = view_meta_list[meta_idx]
        cur_idx = meta_idx
        meta_idx += 1

        raw_eids, preserved_cards = extract_view_inventory(view)
        audit = audit_and_heal_entities(hass, raw_eids, view_title=view_title)
        all_healed.extend(audit.healed)
        all_unresolved.extend(audit.unresolved)

        # Apply healed entity swaps and internal dashboard path rewrites to preserved cards
        healed_preserved = [
            _rewrite_dashboard_nav_paths(
                _replace_entities_in_obj(c, audit.healed_map),
                source_url_path,
                target_url_path,
            )
            for c in preserved_cards
        ]

        # Convert stock HA navigation button grids into sleek Otis nav_shortcuts inside room_data
        view_nav_shortcuts, healed_preserved = _extract_nav_shortcuts_from_preserved(
            healed_preserved, view_title_by_path
        )

        # On the primary view (index 0), guarantee every subview in this dashboard has an Otis nav shortcut
        if cur_idx == 0 and len(view_meta_list) > 1:
            existing_navs = _collect_nav_paths(healed_preserved) | {sc["path"] for sc in view_nav_shortcuts}
            for sub_title, sub_path, sub_icon, sub_flag in view_meta_list[1:]:
                if not sub_flag:
                    continue
                target_nav = f"/{eff_target_path}/{sub_path}" if eff_target_path else sub_path
                if target_nav not in existing_navs and sub_path not in existing_navs and f"/{sub_path}" not in existing_navs:
                    view_nav_shortcuts.append({
                        "name": sub_title,
                        "icon": sub_icon,
                        "path": target_nav,
                    })
                    existing_navs.add(target_nav)

        # Build normalized entity metadata for all healthy/healed entities on this view
        entities, device_meta = _build_entity_dicts(hass, audit.healthy)
        matched_area_id = area_by_name.get(view_title.lower()) or view_path

        new_view = build_unified_room_view(
            area_id=matched_area_id,
            area_name=view_title,
            slug=view_path,
            icon=view_icon,
            active_entities=entities,
            device_meta=device_meta,
            path=view_path,
            subview=is_subview,
            dashboard_url_path=eff_target_path or "command-center",
            back_path=home_back_path if is_subview else None,
            nav_shortcuts=view_nav_shortcuts or None,
            explicit_theme=str(theme or "").strip(),
            controllable_domains=controllable_domains,
            all_camera_states=all_camera_states,
            include_leftover_status=True,
            allow_infra_appliances=True,
            preserved_cards=healed_preserved or None,
        )
        # Preserve extra view-level config (e.g. wallpanel, kiosk_mode, visible, background, theme)
        _structural_view_keys = {
            "title", "path", "icon", "subview", "back_path",
            "type", "cards", "sections", "max_columns", "layout", "badges",
        }
        for v_key, v_val in view.items():
            if v_key in _structural_view_keys:
                continue
            if v_key == "theme" and str(theme or "").strip():
                continue
            if v_key not in new_view:
                new_view[v_key] = copy.deepcopy(v_val)
        new_views.append(new_view)

    # Preserve extra top-level dashboard config (e.g. wallpanel, kiosk_mode, swipe_nav, templates)
    restyled: dict[str, Any] = {
        k: copy.deepcopy(v)
        for k, v in source_config.items()
        if k not in ("title", "views")
    }
    restyled["title"] = source_config.get("title") or "Otis Styled Dashboard"
    restyled["views"] = new_views
    report = {
        "views_converted": len(new_views),
        "healed_count": len(all_healed),
        "unresolved_count": len(all_unresolved),
        "healed_entities": all_healed,
        "unresolved_entities": all_unresolved,
    }
    return restyled, report


class DashboardRestyler:
    """Orchestrates non-destructive conversion, backup/rollback, and broken-entity notifications."""

    def __init__(
        self,
        hass: HomeAssistant,
        dashboard_manager: Any,
        notification_broker: Any = None,
    ) -> None:
        """Initialize the dashboard restyler."""
        self.hass = hass
        self.dashboard_manager = dashboard_manager
        self.notification_broker = notification_broker

    @property
    def backups_dir(self) -> str:
        """Return private .storage backup directory for original dashboards before in-place replace."""
        return self.hass.config.path(f".storage/{DOMAIN}/dashboard_backups")

    def list_convertible_dashboards(self) -> list[dict[str, Any]]:
        """List user storage dashboards available for Otis restyling via official Lovelace memory."""
        ll_data = self.dashboard_manager._get_lovelace_data()
        if ll_data is None:
            return []
        dashboards = getattr(ll_data, "dashboards", None)
        if not isinstance(dashboards, dict):
            return []

        existing_keys = {"lovelace" if k is None else str(k) for k in dashboards}
        items: list[dict[str, Any]] = []
        for url_path, dash_obj in dashboards.items():
            key = "lovelace" if url_path is None else str(url_path)
            if key in _OTIS_MANAGED_PATHS or key.endswith("-otis"):
                continue
            target_path = f"{'overview' if key == 'lovelace' else key}-otis"
            if target_path in existing_keys:
                continue
            cfg_meta = getattr(dash_obj, "config", None) or {}
            title = str(cfg_meta.get("title") or ("Overview" if url_path is None else key.replace("-", " ").title()))
            mode = str(getattr(dash_obj, "mode", None) or cfg_meta.get("mode") or "storage")
            items.append({
                "url_path": key,
                "raw_key": url_path,
                "title": title,
                "mode": mode,
                "target_url_path": target_path,
            })
        items.sort(key=lambda d: d["url_path"])
        return items

    async def _async_save_backup(self, url_path: str, original_config: dict[str, Any]) -> str:
        """Save a JSON snapshot of the original dashboard in private .storage (non-blocking)."""
        slug = re.sub(r"[^a-z0-9_-]+", "_", str(url_path or "overview").lower()).strip("_") or "overview"
        filename = f"{slug}_{int(time.time())}.json"
        bdir = self.backups_dir
        full_path = os.path.join(bdir, filename)

        def _write() -> None:
            os.makedirs(bdir, exist_ok=True)
            with open(full_path, "w", encoding="utf-8") as fh:
                json.dump(original_config, fh, indent=2)

        await self.hass.async_add_executor_job(_write)
        return full_path

    async def async_restyle_dashboard(
        self,
        source_url_path: str,
        *,
        apply_in_place: bool = False,
        layout_style: str = "modern_sections",
        theme: str | None = None,
        notify_broken: bool = True,
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Restyle an existing dashboard, healing broken entities and notifying on unresolved ones."""
        lookup_key: Any = None if source_url_path in ("lovelace", "", None) else source_url_path
        source_cfg = await self.dashboard_manager._async_load_dashboard_config(lookup_key)
        if source_cfg is None and lookup_key is None:
            source_cfg = await self.dashboard_manager._async_load_dashboard_config("lovelace")
        if not isinstance(source_cfg, dict):
            return {"success": False, "error": f"Dashboard '{source_url_path}' not found or could not be loaded."}

        slug = "overview" if source_url_path in ("lovelace", "", None) else str(source_url_path)
        target_url_path = slug if apply_in_place else f"{slug}-otis"
        target_title = str(source_cfg.get("title") or slug.replace("-", " ").title())
        if not apply_in_place and not target_title.endswith("(Otis)"):
            target_title = f"{target_title} (Otis)"

        restyled_cfg, report = restyle_dashboard_config(
            self.hass,
            source_cfg,
            layout_style=layout_style,
            theme=theme,
            source_url_path=slug,
            target_url_path=target_url_path,
        )

        backup_path: str | None = None
        if apply_in_place:
            backup_path = await self._async_save_backup(slug, source_cfg)

        # Persist strictly through official Lovelace APIs
        if apply_in_place:
            ll_data = self.dashboard_manager._get_lovelace_data()
            dash_obj = ll_data.dashboards.get(lookup_key) if ll_data else None
            if dash_obj is not None and hasattr(dash_obj, "async_save"):
                await dash_obj.async_save(restyled_cfg)
        else:
            await self.dashboard_manager._async_register_and_save_dashboard(
                item={
                    "id": target_url_path.replace("-", "_"),
                    "url_path": target_url_path,
                    "title": target_title,
                    "icon": "mdi:creation",
                    "require_admin": False,
                    "show_in_sidebar": True,
                    "mode": "storage",
                },
                dashboard_config=restyled_cfg,
                overwrite_config=True,
                force_regenerate=True,
            )

        # Notify user if any broken/unavailable entities could not be auto-healed
        notification_result: dict[str, Any] | None = None
        if notify_broken and report["unresolved_count"] > 0 and self.notification_broker is not None:
            broken_list = [u["entity_id"] for u in report["unresolved_entities"][:5]]
            extra = report["unresolved_count"] - len(broken_list)
            broken_preview = ", ".join(broken_list) + (f" (+{extra} more)" if extra > 0 else "")
            notification_result = await self.notification_broker.async_notify(
                title=f"Dashboard Conversion: {report['unresolved_count']} Broken Entit{'y' if report['unresolved_count'] == 1 else 'ies'}",
                message=(
                    f"Converted '{target_title}' with {report['healed_count']} auto-healed entity swap(s). "
                    f"Please review unavailable/missing entities: {broken_preview}."
                ),
                severity="warning",
                icon="alert",
                metric=f"{report['unresolved_count']} Unresolved",
                metric_label="Broken Entities",
                url=f"/{target_url_path}",
                tag=f"dash_restyle_{slug}",
                context=context,
            )

        return {
            "success": True,
            "source_url_path": slug,
            "target_url_path": target_url_path,
            "target_title": target_title,
            "apply_in_place": apply_in_place,
            "backup_path": backup_path,
            "notification": notification_result,
            **report,
        }

    async def async_restore_backup(
        self,
        url_path: str,
        *,
        backup_filename: str | None = None,
    ) -> dict[str, Any]:
        """Restore a dashboard from its latest (or specified) private JSON backup."""
        slug = "overview" if url_path in ("lovelace", "", None) else str(url_path)
        safe_slug = re.sub(r"[^a-z0-9_-]+", "_", slug.lower()).strip("_") or "overview"
        bdir = self.backups_dir

        def _find_and_load() -> tuple[str | None, dict[str, Any] | None]:
            if not os.path.isdir(bdir):
                return None, None
            if backup_filename:
                safe_name = os.path.basename(str(backup_filename))
                if safe_name != backup_filename or ".." in safe_name or not safe_name.endswith(".json"):
                    return None, None
                target = os.path.join(bdir, safe_name)
                if not os.path.isfile(target):
                    return None, None
            else:
                matches = sorted(
                    (f for f in os.listdir(bdir) if f.startswith(f"{safe_slug}_") and f.endswith(".json")),
                    reverse=True,
                )
                if not matches:
                    return None, None
                target = os.path.join(bdir, matches[0])
            with open(target, encoding="utf-8") as fh:
                return target, json.load(fh)

        backup_file, cfg = await self.hass.async_add_executor_job(_find_and_load)
        if not backup_file or not isinstance(cfg, dict):
            return {"success": False, "error": f"No backup snapshot found for '{slug}'."}

        lookup_key: Any = None if url_path in ("lovelace", "", None) else url_path
        ll_data = self.dashboard_manager._get_lovelace_data()
        dash_obj = ll_data.dashboards.get(lookup_key) if ll_data else None
        if dash_obj is None and lookup_key is None and ll_data:
            dash_obj = ll_data.dashboards.get("lovelace")
        if dash_obj is None or not hasattr(dash_obj, "async_save"):
            return {"success": False, "error": f"Dashboard '{slug}' is not writable via Lovelace API."}

        await dash_obj.async_save(cfg)
        return {
            "success": True,
            "url_path": slug,
            "restored_from": os.path.basename(backup_file),
            "views_restored": len(cfg.get("views") or []),
        }
