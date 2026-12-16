"""Conversation platform for Otis AI Companion."""
from __future__ import annotations

import logging
from typing import Any, Literal

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import intent
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Otis AI Companion conversation entity."""
    entity = OtisAIConversationEntity(hass, entry)
    async_add_entities([entity])
    _LOGGER.info("Registered Otis AI Companion conversation entity")


class OtisAIConversationEntity(conversation.ConversationEntity):
    """Otis AI Companion conversation entity backed by OtisAIConversationAgent."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        agent: Any = None,
    ) -> None:
        """Initialize the conversation entity."""
        self.hass = hass
        self._entry = entry
        self._agent = agent
        self._attr_unique_id = entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title or "Otis AI Companion",
            manufacturer="Otis AI",
            model="Local Edge AI Coordinator",
        )

    def _get_agent(self) -> Any:
        """Return the active OtisAIConversationAgent for this config entry."""
        if self._agent is not None:
            return self._agent
        domain_data = self.hass.data.get(DOMAIN, {}) if hasattr(self.hass, "data") else {}
        if not isinstance(domain_data, dict):
            return None
        entry_data = domain_data.get(self._entry.entry_id, {})
        if not isinstance(entry_data, dict):
            return None
        return entry_data.get("agent")

    @property
    def supported_languages(self) -> list[str] | Literal["*"]:
        """Return a list of supported languages."""
        agent = self._get_agent()
        if agent is not None and hasattr(agent, "supported_languages"):
            return agent.supported_languages
        return ["en"]

    async def async_process(
        self,
        user_input: conversation.ConversationInput,
    ) -> conversation.ConversationResult:
        """Process a sentence via the Otis AI Companion conversation agent."""
        agent = self._get_agent()
        if agent is not None:
            return await agent.async_process(user_input)

        intent_response = intent.IntentResponse(
            language=getattr(user_input, "language", "en") or "en"
        )
        intent_response.async_set_speech(
            "Otis AI Companion is still initializing. Please try again in a moment."
        )
        return conversation.ConversationResult(
            response=intent_response,
            conversation_id=getattr(user_input, "conversation_id", None) or "default",
        )
