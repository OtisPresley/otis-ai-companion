"""Pre-apply configuration snapshot storage for safe recommendation testing & 1-click revert.

Stores scrubbed previous/applied automation or script configs in HA's ``.storage/`` registry
so recommendations can be tested cleanly on Cloud Lab or local HA and reverted via HA's
official frontend Config REST API without Otis ever writing ``automations.yaml`` directly.
"""
from __future__ import annotations

import logging
import time
from typing import Any
import uuid

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .rules_manager import scrub_sensitive_rules

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = "otis_ai_apply_snapshots"
STORAGE_VERSION = 1
MAX_SNAPSHOTS = 50


class ConfigSnapshotManager:
    """Stores up to 50 scrubbed pre-apply automation/script snapshots for 1-click revert."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._loaded = False
        self._snapshots: list[dict[str, Any]] = []

    async def async_load(self) -> None:
        """Load persisted pre-apply snapshots from HA storage."""
        if self._loaded:
            return
        try:
            data = await self._store.async_load()
            if isinstance(data, dict) and isinstance(data.get("snapshots"), list):
                self._snapshots = [
                    self._scrub_entry(s)
                    for s in data["snapshots"]
                    if isinstance(s, dict) and s.get("snapshot_id")
                ][:MAX_SNAPSHOTS]
        except Exception as err:
            _LOGGER.debug("Could not load apply snapshots: %s", err)
            self._snapshots = []
        self._loaded = True

    async def _async_save(self) -> None:
        self._snapshots = self._snapshots[:MAX_SNAPSHOTS]
        try:
            await self._store.async_save({"snapshots": self._snapshots})
        except Exception as err:
            _LOGGER.debug("Could not persist apply snapshots: %s", err)

    @staticmethod
    def _scrub_entry(entry: dict[str, Any]) -> dict[str, Any]:
        clean = dict(entry)
        if isinstance(clean.get("previous_config"), dict):
            clean["previous_config"] = scrub_sensitive_rules(clean["previous_config"])
        if isinstance(clean.get("applied_config"), dict):
            clean["applied_config"] = scrub_sensitive_rules(clean["applied_config"])
        return clean

    async def async_save_snapshot(
        self,
        *,
        target_type: str,
        target_id: str,
        alias: str,
        suggestion_id: str = "",
        existed_before: bool = False,
        previous_config: dict[str, Any] | None = None,
        applied_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Persist a new scrubbed pre-apply snapshot and return it."""
        await self.async_load()
        norm_type = "script" if str(target_type or "").lower() == "script" else "automation"
        clean_id = str(target_id or "").strip()
        if not clean_id:
            return {"success": False, "error": "target_id is required"}

        snap_id = f"snap_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        record = self._scrub_entry({
            "snapshot_id": snap_id,
            "target_type": norm_type,
            "target_id": clean_id,
            "alias": str(alias or clean_id).strip(),
            "suggestion_id": str(suggestion_id or "").strip(),
            "existed_before": bool(existed_before),
            "previous_config": dict(previous_config) if isinstance(previous_config, dict) else None,
            "applied_config": dict(applied_config) if isinstance(applied_config, dict) else None,
            "created_at": time.time(),
            "reverted": False,
            "reverted_at": None,
        })
        self._snapshots.insert(0, record)
        self._snapshots = self._snapshots[:MAX_SNAPSHOTS]
        await self._async_save()
        return {"success": True, "snapshot": record}

    async def async_list_snapshots(
        self,
        *,
        include_reverted: bool = True,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        """Return recent snapshots newest-first."""
        await self.async_load()
        items = self._snapshots if include_reverted else [s for s in self._snapshots if not s.get("reverted")]
        safe_limit = max(1, min(int(limit or 25), MAX_SNAPSHOTS))
        return [dict(s) for s in items[:safe_limit]]

    async def async_get_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        """Look up a single snapshot by ID."""
        await self.async_load()
        sid = str(snapshot_id or "").strip()
        for snap in self._snapshots:
            if snap.get("snapshot_id") == sid:
                return dict(snap)
        return None

    async def async_mark_reverted(self, snapshot_id: str) -> dict[str, Any]:
        """Mark a snapshot as reverted after the frontend restored/deleted the config."""
        await self.async_load()
        sid = str(snapshot_id or "").strip()
        for snap in self._snapshots:
            if snap.get("snapshot_id") == sid:
                snap["reverted"] = True
                snap["reverted_at"] = time.time()
                await self._async_save()
                return {"success": True, "snapshot": dict(snap)}
        return {"success": False, "error": f"Snapshot '{sid}' not found"}

    async def async_delete_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        """Delete a stored snapshot by ID."""
        await self.async_load()
        sid = str(snapshot_id or "").strip()
        before = len(self._snapshots)
        self._snapshots = [s for s in self._snapshots if s.get("snapshot_id") != sid]
        if len(self._snapshots) == before:
            return {"success": False, "error": f"Snapshot '{sid}' not found"}
        await self._async_save()
        return {"success": True, "deleted": sid}

    async def async_get_summary(self) -> dict[str, Any]:
        """Return compact summary safe for capability_map."""
        recent = await self.async_list_snapshots(include_reverted=True, limit=15)
        active_count = sum(1 for s in self._snapshots if not s.get("reverted"))
        return {
            "total_count": len(self._snapshots),
            "active_count": active_count,
            "snapshots": recent,
        }
