"""Tests for the Otis AI Companion ConversationEntity platform."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


def test_conversation_platform_in_platforms():
    """Platform.CONVERSATION must be registered in PLATFORMS."""
    from custom_components.otis_ai.const import PLATFORMS

    assert any(str(p) == "conversation" for p in PLATFORMS)


@pytest.mark.asyncio
async def test_async_setup_entry_adds_conversation_entity():
    """async_setup_entry should register a single OtisAIConversationEntity."""
    from custom_components.otis_ai.const import DOMAIN
    from custom_components.otis_ai.conversation import (
        OtisAIConversationEntity,
        async_setup_entry,
    )

    hass = MagicMock()
    hass.data = {DOMAIN: {}}
    entry = SimpleNamespace(entry_id="entry_conv_1", title="Otis AI Companion")
    added: list = []

    await async_setup_entry(hass, entry, added.extend)

    assert len(added) == 1
    entity = added[0]
    assert isinstance(entity, OtisAIConversationEntity)
    assert entity._attr_unique_id == "entry_conv_1"
    assert entity.supported_languages == ["en"]


@pytest.mark.asyncio
async def test_conversation_entity_delegates_to_agent():
    """async_process should delegate to the entry's OtisAIConversationAgent."""
    from custom_components.otis_ai.const import DOMAIN
    from custom_components.otis_ai.conversation import OtisAIConversationEntity

    mock_result = SimpleNamespace(conversation_id="cid-1", response="ok")
    mock_agent = MagicMock()
    mock_agent.supported_languages = ["en", "fr"]
    mock_agent.async_process = AsyncMock(return_value=mock_result)

    hass = MagicMock()
    hass.data = {DOMAIN: {"entry_conv_2": {"agent": mock_agent}}}
    entry = SimpleNamespace(entry_id="entry_conv_2", title="Otis AI Companion")

    entity = OtisAIConversationEntity(hass, entry)
    assert entity.supported_languages == ["en", "fr"]

    user_input = SimpleNamespace(text="hello", language="en", conversation_id="cid-1")
    result = await entity.async_process(user_input)

    mock_agent.async_process.assert_awaited_once_with(user_input)
    assert result is mock_result


@pytest.mark.asyncio
async def test_conversation_entity_fallback_when_agent_not_ready():
    """async_process should return a graceful fallback if agent is not yet initialized."""
    from custom_components.otis_ai.const import DOMAIN
    from custom_components.otis_ai.conversation import OtisAIConversationEntity

    hass = MagicMock()
    hass.data = {DOMAIN: {"entry_conv_3": {}}}
    entry = SimpleNamespace(entry_id="entry_conv_3", title="Otis AI Companion")

    entity = OtisAIConversationEntity(hass, entry)
    user_input = SimpleNamespace(text="hello", language="en", conversation_id="cid-boot")
    result = await entity.async_process(user_input)

    assert result is not None
