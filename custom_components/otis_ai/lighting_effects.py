"""Dynamic AI Lighting Effects Studio & Multi-Light Sequencer for Otis AI Companion.

Discovers heterogeneous light capabilities across Home Assistant (RGB/RGBW/XY bulbs,
tunable-white fixtures, dimmers, and native ``effect_list`` strips such as TP-Link/Kasa
or BLE controllers) with zero hardcoded entity IDs. Synthesizes cohesive multi-color
effects from natural language prompts or curated presets, sequences phased wave/chase
animations safely with rate-limit clamping, snapshots and restores prior light states,
and exports Home Assistant Scene/Script YAML.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import json
import logging
import re
import time
from typing import Any
import uuid
import yaml

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.storage import Store

from .const import SafeNoAliasDumper

_LOGGER = logging.getLogger(__name__)

LIGHTING_EFFECTS_STORAGE_KEY = "otis_ai_lighting_effects"
LIGHTING_EFFECTS_STORAGE_VERSION = 1
LIGHTING_EFFECTS_RUNS_STORAGE_KEY = "otis_ai_lighting_effects_runs"
LIGHTING_EFFECTS_RUNS_STORAGE_VERSION = 1

MIN_STEP_INTERVAL_S = 1.0
DEFAULT_MAX_RUN_MINUTES = 120
DEFAULT_BRIGHTNESS_PCT = 80

LIGHT_FEATURE_EFFECT = 4
LIGHT_FEATURE_TRANSITION = 32
COLOR_CAPABLE_MODES = frozenset({"hs", "rgb", "rgbw", "rgbww", "xy"})

_VALID_MOTIONS = frozenset({"static", "breathe", "wave", "flicker", "chase"})
_VALID_ENGINE_MODES = frozenset({"auto", "sequencer", "native"})

_SPEED_TIMINGS: dict[str, tuple[float, float]] = {
    "slow": (5.5, 4.0),
    "medium": (3.5, 2.0),
    "fast": (1.5, 0.8),
}

_NAMED_COLORS_HEX: dict[str, str] = {
    "red": "#ef4444",
    "crimson": "#dc2626",
    "scarlet": "#e11d48",
    "rose": "#f43f5e",
    "pink": "#ec4899",
    "magenta": "#d946ef",
    "fuchsia": "#e879f9",
    "purple": "#a855f7",
    "violet": "#8b5cf6",
    "lavender": "#c4b5fd",
    "indigo": "#6366f1",
    "blue": "#3b82f6",
    "navy": "#1d4ed8",
    "royal": "#2563eb",
    "sky": "#38bdf8",
    "cyan": "#06b6d4",
    "aqua": "#00f0ff",
    "turquoise": "#2dd4bf",
    "teal": "#14b8a6",
    "mint": "#34d399",
    "emerald": "#10b981",
    "green": "#22c55e",
    "lime": "#84cc16",
    "yellow": "#eab308",
    "gold": "#fbbf24",
    "amber": "#f59e0b",
    "orange": "#f97316",
    "coral": "#fb7185",
    "peach": "#fdba74",
    "white": "#f8fafc",
    "warm white": "#ffd7a3",
    "cool white": "#dbeafe",
    "ice": "#bae6fd",
    "silver": "#cbd5e1",
}

_THEME_SYNTHESIS_RULES: list[tuple[tuple[str, ...], dict[str, Any]]] = [
    (
        ("aurora", "northern lights", "borealis"),
        {
            "title": "Aurora Borealis",
            "motion": "wave",
            "brightness_pct": 75,
            "palette": ["#10b981", "#06b6d4", "#6366f1", "#a855f7"],
            "native_keywords": ["aurora", "northern", "rainbow", "ocean"],
            "kelvin": 4200,
        },
    ),
    (
        ("cinema", "movie", "theater", "film", "tv night"),
        {
            "title": "Cinema Ambient",
            "motion": "breathe",
            "brightness_pct": 25,
            "palette": ["#1e3a8a", "#4338ca", "#0f766e", "#f59e0b"],
            "native_keywords": ["movie", "cinema", "deep", "calm", "soft"],
            "kelvin": 2400,
        },
    ),
    (
        ("fireplace", "hearth", "candle", "ember", "campfire", "bonfire"),
        {
            "title": "Hearth Fireplace",
            "motion": "flicker",
            "brightness_pct": 55,
            "palette": ["#dc2626", "#ea580c", "#f59e0b", "#fbbf24"],
            "native_keywords": ["fire", "candle", "fireplace", "flame", "warm"],
            "kelvin": 2200,
        },
    ),
    (
        ("sunset", "sunrise", "golden hour", "dusk", "horizon"),
        {
            "title": "Sunset Horizon",
            "motion": "wave",
            "brightness_pct": 70,
            "palette": ["#f43f5e", "#f97316", "#fbbf24", "#a855f7"],
            "native_keywords": ["sunset", "sunrise", "warm", "amber"],
            "kelvin": 2700,
        },
    ),
    (
        ("cyberpunk", "synthwave", "vaporwave", "neon", "retro", "arcade"),
        {
            "title": "Cyberpunk Pulse",
            "motion": "chase",
            "brightness_pct": 90,
            "palette": ["#00f0ff", "#ec4899", "#a855f7", "#3b82f6"],
            "native_keywords": ["cyber", "neon", "strobe", "pulse", "jump"],
            "kelvin": 5000,
        },
    ),
    (
        ("ocean", "beach", "coastal", "sea", "wave", "aqua"),
        {
            "title": "Deep Ocean",
            "motion": "wave",
            "brightness_pct": 65,
            "palette": ["#0369a1", "#06b6d4", "#14b8a6", "#38bdf8"],
            "native_keywords": ["ocean", "water", "blue", "cyan", "aqua"],
            "kelvin": 4800,
        },
    ),
    (
        ("forest", "nature", "spa", "zen", "jungle", "garden", "bamboo"),
        {
            "title": "Forest Canopy",
            "motion": "breathe",
            "brightness_pct": 60,
            "palette": ["#166534", "#22c55e", "#84cc16", "#14b8a6"],
            "native_keywords": ["forest", "green", "nature", "spring"],
            "kelvin": 3800,
        },
    ),
    (
        ("christmas", "holiday", "xmas", "festive"),
        {
            "title": "Holiday Classic",
            "motion": "chase",
            "brightness_pct": 85,
            "palette": ["#ef4444", "#22c55e", "#fbbf24", "#f8fafc"],
            "native_keywords": ["christmas", "holiday", "xmas", "candy", "festival"],
            "kelvin": 2700,
        },
    ),
    (
        ("halloween", "spooky", "haunted", "pumpkin"),
        {
            "title": "Spooky Glow",
            "motion": "flicker",
            "brightness_pct": 70,
            "palette": ["#f97316", "#a855f7", "#84cc16", "#dc2626"],
            "native_keywords": ["halloween", "haunted", "spooky", "flicker"],
            "kelvin": 2400,
        },
    ),
    (
        ("valentine", "romantic", "romance", "date night"),
        {
            "title": "Romantic Rose",
            "motion": "breathe",
            "brightness_pct": 45,
            "palette": ["#e11d48", "#ec4899", "#f43f5e", "#a855f7"],
            "native_keywords": ["romance", "romantic", "pink", "valentine", "love"],
            "kelvin": 2300,
        },
    ),
    (
        ("patriotic", "july 4", "fourth of july", "america", "firework"),
        {
            "title": "Patriotic Spark",
            "motion": "chase",
            "brightness_pct": 85,
            "palette": ["#ef4444", "#f8fafc", "#2563eb"],
            "native_keywords": ["july", "america", "patriotic", "firework"],
            "kelvin": 4500,
        },
    ),
    (
        ("party", "disco", "rave", "club", "dance", "rainbow"),
        {
            "title": "Party Prism",
            "motion": "chase",
            "brightness_pct": 95,
            "palette": ["#ef4444", "#f59e0b", "#22c55e", "#06b6d4", "#a855f7", "#ec4899"],
            "native_keywords": ["party", "rainbow", "disco", "flash", "jump", "color"],
            "kelvin": 5000,
        },
    ),
    (
        ("storm", "lightning", "thunder", "rain"),
        {
            "title": "Thunderstorm",
            "motion": "flicker",
            "brightness_pct": 55,
            "palette": ["#1e3a8a", "#38bdf8", "#64748b", "#e2e8f0"],
            "native_keywords": ["lightning", "storm", "thunder", "rain"],
            "kelvin": 5800,
        },
    ),
    (
        ("galaxy", "space", "cosmos", "nebula", "star"),
        {
            "title": "Cosmic Nebula",
            "motion": "wave",
            "brightness_pct": 65,
            "palette": ["#312e81", "#7c3aed", "#ec4899", "#06b6d4"],
            "native_keywords": ["galaxy", "star", "nebula", "purple"],
            "kelvin": 4200,
        },
    ),
    (
        ("tropical", "paradise", "island", "tiki"),
        {
            "title": "Tropical Sunset",
            "motion": "wave",
            "brightness_pct": 80,
            "palette": ["#f97316", "#ec4899", "#14b8a6", "#eab308"],
            "native_keywords": ["tropical", "summer", "coral", "warm"],
            "kelvin": 3200,
        },
    ),
    (
        ("lava", "volcano", "magma"),
        {
            "title": "Lava Flow",
            "motion": "wave",
            "brightness_pct": 75,
            "palette": ["#991b1b", "#dc2626", "#f97316", "#f59e0b"],
            "native_keywords": ["lava", "fire", "magma", "red"],
            "kelvin": 2200,
        },
    ),
    (
        ("arctic", "winter", "snow", "glacier", "frost"),
        {
            "title": "Arctic Frost",
            "motion": "breathe",
            "brightness_pct": 70,
            "palette": ["#e0f2fe", "#7dd3fc", "#38bdf8", "#818cf8"],
            "native_keywords": ["ice", "snow", "winter", "frost", "cool"],
            "kelvin": 6000,
        },
    ),
    (
        ("focus", "reading", "study", "work", "circadian", "morning", "energiz"),
        {
            "title": "Focus Circadian",
            "motion": "static",
            "brightness_pct": 90,
            "palette": ["#dbeafe", "#e0f2fe", "#f8fafc"],
            "native_keywords": ["reading", "work", "focus", "daylight", "cool"],
            "kelvin": 5000,
        },
    ),
    (
        ("cozy", "warm", "relax", "lounge", "chill", "evening"),
        {
            "title": "Cozy Lounge",
            "motion": "breathe",
            "brightness_pct": 45,
            "palette": ["#f59e0b", "#fb923c", "#fde68a"],
            "native_keywords": ["relax", "warm", "cozy", "soft", "candle"],
            "kelvin": 2700,
        },
    ),
]


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    """Convert #RRGGBB or #RGB hex string to (R, G, B) integers."""
    cleaned = str(hex_color or "").strip().lstrip("#")
    if len(cleaned) == 3:
        cleaned = "".join(ch * 2 for ch in cleaned)
    if len(cleaned) != 6:
        return (56, 189, 248)
    try:
        return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
    except ValueError:
        return (56, 189, 248)


def _rgb_to_kelvin_estimate(rgb: list[int] | tuple[int, int, int], min_k: int, max_k: int) -> int:
    """Map RGB warmth (red vs blue balance) cleanly onto a light's [min_k, max_k] range."""
    r, _g, b = int(rgb[0]), int(rgb[1]), int(rgb[2])
    warmth = (b - r) / 255.0  # -1 (very warm/red) .. +1 (very cool/blue)
    ratio = max(0.0, min(1.0, (warmth + 1.0) / 2.0))
    lo = max(1500, int(min_k or 2200))
    hi = max(lo, int(max_k or 6500))
    return int(round(lo + ratio * (hi - lo)))


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")
    return slug[:48] or "custom_effect"


def _build_keyframes_from_palette(
    palette: list[str],
    *,
    motion: str = "wave",
    brightness_pct: int = DEFAULT_BRIGHTNESS_PCT,
    transition_s: float = 2.0,
    hold_s: float = 3.5,
    kelvin: int | None = None,
) -> list[dict[str, Any]]:
    """Expand a hex palette into normalized sequencer keyframes."""
    colors = [c for c in palette if re.match(r"^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})$", str(c))]
    if not colors:
        colors = ["#38bdf8", "#a855f7", "#10b981"]

    keyframes: list[dict[str, Any]] = []
    if motion == "flicker":
        # Alternating warm dips simulate organic candle/fire/lightning flicker
        for idx, col in enumerate(colors):
            dip = 0.65 if idx % 2 == 1 else 1.0
            bri = max(10, min(100, int(round(brightness_pct * dip))))
            keyframes.append({
                "rgb_color": list(_hex_to_rgb(col)),
                "color_temp_kelvin": kelvin,
                "brightness_pct": bri,
                "transition_s": round(max(0.4, min(transition_s, 1.5)), 2),
                "hold_s": round(max(MIN_STEP_INTERVAL_S, min(hold_s, 2.2)), 2),
            })
        return keyframes

    if motion == "breathe" and len(colors) >= 1:
        for idx, col in enumerate(colors):
            high_bri = max(15, min(100, int(brightness_pct)))
            low_bri = max(10, min(high_bri, int(round(high_bri * 0.45))))
            keyframes.append({
                "rgb_color": list(_hex_to_rgb(col)),
                "color_temp_kelvin": kelvin,
                "brightness_pct": high_bri if idx % 2 == 0 else low_bri,
                "transition_s": round(max(0.5, transition_s), 2),
                "hold_s": round(max(MIN_STEP_INTERVAL_S, hold_s), 2),
            })
        return keyframes

    for col in colors:
        keyframes.append({
            "rgb_color": list(_hex_to_rgb(col)),
            "color_temp_kelvin": kelvin,
            "brightness_pct": max(5, min(100, int(brightness_pct))),
            "transition_s": round(max(0.0, transition_s), 2),
            "hold_s": round(max(MIN_STEP_INTERVAL_S, hold_s), 2),
        })
    return keyframes


def _make_preset(
    key: str,
    name: str,
    description: str,
    *,
    motion: str,
    palette: list[str],
    brightness_pct: int,
    transition_s: float,
    hold_s: float,
    loop: bool,
    native_keywords: list[str],
    kelvin: int | None = None,
) -> dict[str, Any]:
    return {
        "key": key,
        "effect_id": key,
        "name": name,
        "description": description,
        "motion": motion,
        "palette": palette,
        "brightness_pct": brightness_pct,
        "transition_s": transition_s,
        "hold_s": hold_s,
        "loop": loop,
        "kelvin": kelvin,
        "native_keywords": native_keywords,
        "keyframes": _build_keyframes_from_palette(
            palette,
            motion=motion,
            brightness_pct=brightness_pct,
            transition_s=transition_s,
            hold_s=hold_s,
            kelvin=kelvin,
        ),
    }


LIGHTING_EFFECT_PRESETS: dict[str, dict[str, Any]] = {
    "aurora_borealis": _make_preset(
        "aurora_borealis",
        "Aurora Borealis",
        "Slow emerald, cyan, indigo, and violet wave across strips and color bulbs.",
        motion="wave",
        palette=["#10b981", "#06b6d4", "#6366f1", "#a855f7"],
        brightness_pct=75,
        transition_s=3.5,
        hold_s=5.0,
        loop=True,
        native_keywords=["aurora", "northern", "rainbow", "ocean"],
        kelvin=4200,
    ),
    "cinema_ambient": _make_preset(
        "cinema_ambient",
        "Cinema Ambient",
        "Low-glare deep blue, indigo, and warm amber bias glow for movie nights.",
        motion="breathe",
        palette=["#1e3a8a", "#4338ca", "#0f766e", "#f59e0b"],
        brightness_pct=25,
        transition_s=3.0,
        hold_s=5.0,
        loop=True,
        native_keywords=["movie", "cinema", "deep", "calm", "soft"],
        kelvin=2400,
    ),
    "sunset_horizon": _make_preset(
        "sunset_horizon",
        "Sunset Horizon",
        "Warm coral, orange, gold, and dusk violet rolling slowly across fixtures.",
        motion="wave",
        palette=["#f43f5e", "#f97316", "#fbbf24", "#a855f7"],
        brightness_pct=70,
        transition_s=3.0,
        hold_s=4.5,
        loop=True,
        native_keywords=["sunset", "sunrise", "warm", "amber"],
        kelvin=2700,
    ),
    "cyberpunk_pulse": _make_preset(
        "cyberpunk_pulse",
        "Cyberpunk Pulse",
        "High-contrast neon cyan, hot pink, violet, and electric blue chase.",
        motion="chase",
        palette=["#00f0ff", "#ec4899", "#a855f7", "#3b82f6"],
        brightness_pct=90,
        transition_s=1.0,
        hold_s=1.8,
        loop=True,
        native_keywords=["cyber", "neon", "strobe", "pulse", "jump"],
        kelvin=5000,
    ),
    "hearth_fireplace": _make_preset(
        "hearth_fireplace",
        "Hearth Fireplace",
        "Cozy flickering crimson, ember orange, and golden amber warmth.",
        motion="flicker",
        palette=["#dc2626", "#ea580c", "#f59e0b", "#fbbf24"],
        brightness_pct=55,
        transition_s=0.8,
        hold_s=1.5,
        loop=True,
        native_keywords=["fire", "candle", "fireplace", "flame"],
        kelvin=2200,
    ),
    "deep_ocean": _make_preset(
        "deep_ocean",
        "Deep Ocean",
        "Calming cerulean, cyan, teal, and sky wave inspired by coastal tides.",
        motion="wave",
        palette=["#0369a1", "#06b6d4", "#14b8a6", "#38bdf8"],
        brightness_pct=65,
        transition_s=3.5,
        hold_s=5.0,
        loop=True,
        native_keywords=["ocean", "water", "blue", "cyan", "aqua"],
        kelvin=4800,
    ),
    "forest_canopy": _make_preset(
        "forest_canopy",
        "Forest Canopy",
        "Restorative woodland greens, sage lime, and misty teal breathing cycle.",
        motion="breathe",
        palette=["#166534", "#22c55e", "#84cc16", "#14b8a6"],
        brightness_pct=60,
        transition_s=3.0,
        hold_s=4.5,
        loop=True,
        native_keywords=["forest", "green", "nature", "spring"],
        kelvin=3800,
    ),
    "party_prism": _make_preset(
        "party_prism",
        "Party Prism",
        "Energetic full-spectrum chase staggered across every color strip and bulb.",
        motion="chase",
        palette=["#ef4444", "#f59e0b", "#22c55e", "#06b6d4", "#a855f7", "#ec4899"],
        brightness_pct=95,
        transition_s=0.8,
        hold_s=1.5,
        loop=True,
        native_keywords=["party", "rainbow", "disco", "flash", "jump"],
        kelvin=5000,
    ),
    "focus_circadian": _make_preset(
        "focus_circadian",
        "Focus Circadian",
        "Crisp static daylight white with gentle cool sky tint for productivity.",
        motion="static",
        palette=["#dbeafe", "#e0f2fe", "#f8fafc"],
        brightness_pct=90,
        transition_s=1.5,
        hold_s=3.5,
        loop=False,
        native_keywords=["reading", "work", "focus", "daylight", "cool"],
        kelvin=5000,
    ),
    "cozy_lounge": _make_preset(
        "cozy_lounge",
        "Cozy Lounge",
        "Soft amber and honey tones breathing gently for relaxed evenings.",
        motion="breathe",
        palette=["#f59e0b", "#fb923c", "#fde68a"],
        brightness_pct=45,
        transition_s=3.0,
        hold_s=5.0,
        loop=True,
        native_keywords=["relax", "warm", "cozy", "soft", "candle"],
        kelvin=2700,
    ),
}


_TIER_SORT_ORDER: dict[str, int] = {
    "strip_with_effects": 0,
    "rgb_color": 1,
    "tunable_white": 2,
    "dimmable": 3,
    "onoff": 4,
}

_INDICATOR_LED_RE = re.compile(
    r"(?:status_led|indicator_led|led_ring|power_led|nightlight_led|keypad_led|(?:^|_)ap(?:_|\b).*led|led.*(?:^|_)ap(?:_|\b))",
    re.IGNORECASE,
)

_EXPLICIT_TARGET_RE = re.compile(
    r"\b(?:on|in|for|to)\s+(?:the\s+|my\s+|our\s+)?([a-z0-9][a-z0-9\s'_-]{1,40}?)(?:\s+(?:at|with|using|for|and|slowly|quickly|brightness|speed|mode|effect|lights?|lamps?|strips?)\b|[,.!?]|$)",
    re.IGNORECASE,
)

_NON_TARGET_STOPWORDS = frozenset({
    "all", "my", "the", "a", "an", "this", "that", "these", "those",
    "slow", "medium", "fast", "wave", "chase", "breathe", "flicker", "static",
    "dim", "bright", "vivid", "subtle", "low", "full", "warm", "cool", "soft",
    "auto", "native", "sequencer", "default", "preset", "effect", "effects",
    "seasonal", "holiday", "monthly", "month", "today", "now", "tonight",
    "minutes", "minute", "hours", "hour", "seconds", "second", "percent",
    "restore", "revert", "back", "off", "on", "house", "home", "everything",
})

_MONTH_NAMES: tuple[str, ...] = (
    "",
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)

_MONTHLY_SEASONAL_THEMES: dict[int, dict[str, Any]] = {
    1: {
        "name": "January Winter Frost",
        "description": "Crisp glacial blue, frost cyan, and icy white winter shimmer.",
        "motion": "wave",
        "palette": ["#bae6fd", "#38bdf8", "#0ea5e9", "#e0f2fe"],
        "brightness_pct": 68,
        "transition_s": 3.5,
        "hold_s": 5.0,
        "loop": True,
        "kelvin": 5600,
        "native_keywords": ["icicle", "ice", "frost", "snow", "winter", "cyan"],
    },
    2: {
        "name": "February Winter Twilight",
        "description": "Soft lavender-blue twilight and cool rose winter warmth.",
        "motion": "breathe",
        "palette": ["#6366f1", "#a78bfa", "#38bdf8", "#f472b6"],
        "brightness_pct": 65,
        "transition_s": 3.5,
        "hold_s": 5.0,
        "loop": True,
        "kelvin": 4200,
        "native_keywords": ["twilight", "soft", "fade", "calm", "winter"],
    },
    3: {
        "name": "March Spring Awakening",
        "description": "Fresh sprout green, soft mint, and sunlit daffodil tones.",
        "motion": "wave",
        "palette": ["#4ade80", "#34d399", "#a3e635", "#fde047"],
        "brightness_pct": 72,
        "transition_s": 3.0,
        "hold_s": 4.5,
        "loop": True,
        "kelvin": 4300,
        "native_keywords": ["spring", "green", "fresh", "nature", "morning"],
    },
    4: {
        "name": "April Spring Blossoms",
        "description": "Delicate cherry blossom pink, lilac, butter yellow, and fresh leaf green.",
        "motion": "wave",
        "palette": ["#f9a8d4", "#c4b5fd", "#fde68a", "#86efac"],
        "brightness_pct": 70,
        "transition_s": 3.5,
        "hold_s": 5.0,
        "loop": True,
        "kelvin": 4000,
        "native_keywords": ["blossom", "spring", "pink", "pastel", "magenta"],
    },
    5: {
        "name": "May Wildflower Meadow",
        "description": "Lush emerald, teal, sunlit gold, and soft violet garden breeze.",
        "motion": "breathe",
        "palette": ["#22c55e", "#14b8a6", "#facc15", "#a78bfa"],
        "brightness_pct": 72,
        "transition_s": 3.0,
        "hold_s": 4.5,
        "loop": True,
        "kelvin": 4100,
        "native_keywords": ["meadow", "spring", "green", "garden", "fade"],
    },
    6: {
        "name": "June Early Summer Sunshine",
        "description": "Warm sky blue, bright aqua, and golden solstice sunshine.",
        "motion": "wave",
        "palette": ["#38bdf8", "#2dd4bf", "#fbbf24", "#fef08a"],
        "brightness_pct": 78,
        "transition_s": 3.0,
        "hold_s": 4.5,
        "loop": True,
        "kelvin": 4800,
        "native_keywords": ["summer", "smooth", "sun", "rainbow", "ocean"],
    },
    7: {
        "name": "July High Summer Coast",
        "description": "Vibrant turquoise waves, ocean azure, coral, and sunlit sand.",
        "motion": "wave",
        "palette": ["#06b6d4", "#0ea5e9", "#fb7185", "#fde68a"],
        "brightness_pct": 78,
        "transition_s": 2.8,
        "hold_s": 4.0,
        "loop": True,
        "kelvin": 4600,
        "native_keywords": ["ocean", "coastal", "summer", "beach", "aqua"],
    },
    8: {
        "name": "August Late Summer Golden Hour",
        "description": "Sun-drenched honey gold, warm peach, amber, and sunset coral.",
        "motion": "breathe",
        "palette": ["#f59e0b", "#fb923c", "#fb7185", "#fde047"],
        "brightness_pct": 74,
        "transition_s": 3.5,
        "hold_s": 5.0,
        "loop": True,
        "kelvin": 3100,
        "native_keywords": ["sunset", "golden", "summer", "warm", "amber"],
    },
    9: {
        "name": "September Early Autumn",
        "description": "Warm harvest gold, cinnamon amber, sage green, and soft cream.",
        "motion": "wave",
        "palette": ["#f59e0b", "#d97706", "#84cc16", "#fed7aa"],
        "brightness_pct": 68,
        "transition_s": 3.5,
        "hold_s": 5.0,
        "loop": True,
        "kelvin": 2900,
        "native_keywords": ["autumn", "fall", "harvest", "warm", "yellow"],
    },
    10: {
        "name": "October Crisp Autumn Foliage",
        "description": "Rich maple crimson, burnt orange, golden ochre, and deep amber.",
        "motion": "wave",
        "palette": ["#b91c1c", "#ea580c", "#f59e0b", "#fbbf24"],
        "brightness_pct": 66,
        "transition_s": 3.2,
        "hold_s": 4.8,
        "loop": True,
        "kelvin": 2500,
        "native_keywords": ["autumn", "fall", "warm", "fire", "amber"],
    },
    11: {
        "name": "November Cozy Autumn Hearth",
        "description": "Fireside amber, russet copper, warm honey, and soft candlelight.",
        "motion": "breathe",
        "palette": ["#c2410c", "#ea580c", "#f59e0b", "#fde68a"],
        "brightness_pct": 60,
        "transition_s": 3.8,
        "hold_s": 5.2,
        "loop": True,
        "kelvin": 2300,
        "native_keywords": ["cozy", "warm", "candle", "hearth", "relax"],
    },
    12: {
        "name": "December Winter Solstice Glow",
        "description": "Evergreen pine, champagne gold, frost blue, and warm hearth white.",
        "motion": "wave",
        "palette": ["#0f766e", "#fbbf24", "#bae6fd", "#fef3c7"],
        "brightness_pct": 70,
        "transition_s": 3.5,
        "hold_s": 5.0,
        "loop": True,
        "kelvin": 3200,
        "native_keywords": ["winter", "snow", "warm", "icicle", "glow"],
    },
}


def _gregorian_easter(year: int) -> date:
    """Compute Western Easter Sunday using the Meeus/Jones/Butcher algorithm."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l_val = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_val) // 451
    month = (h + l_val - 7 * m + 114) // 31
    day = ((h + l_val - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> date:
    """Return the nth (1-indexed) occurrence of weekday (0=Mon..6=Sun) in a month."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (n - 1) * 7)


def _last_weekday_of_month(year: int, month: int, weekday: int) -> date:
    """Return the last occurrence of weekday (0=Mon..6=Sun) in a month."""
    nxt = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    last = nxt - timedelta(days=1)
    offset = (last.weekday() - weekday) % 7
    return last - timedelta(days=offset)


def resolve_seasonal_lighting_theme(
    target_date: date | str | None = None,
) -> dict[str, Any]:
    """Resolve today's exact holiday override (holiday/eve only) or accurate monthly theme."""
    if isinstance(target_date, str) and target_date.strip():
        try:
            dt = date.fromisoformat(target_date.strip()[:10])
        except ValueError:
            dt = datetime.now().date()
    elif isinstance(target_date, datetime):
        dt = target_date.date()
    elif isinstance(target_date, date):
        dt = target_date
    else:
        dt = datetime.now().date()

    y, m, d = dt.year, dt.month, dt.day
    easter = _gregorian_easter(y)
    memorial_day = _last_weekday_of_month(y, 5, 0)
    labor_day = _nth_weekday_of_month(y, 9, 0, 1)
    thanksgiving = _nth_weekday_of_month(y, 11, 3, 4)

    holiday_spec: dict[str, Any] | None = None
    holiday_name: str | None = None

    if (m, d) in ((12, 31), (1, 1)):
        holiday_name = "New Year's Eve" if (m, d) == (12, 31) else "New Year's Day"
        holiday_spec = {
            "name": f"{holiday_name} Sparkle",
            "description": "Festive champagne gold, crisp silver, electric cyan, and white celebration chase.",
            "motion": "chase",
            "palette": ["#fbbf24", "#f8fafc", "#38bdf8", "#a855f7"],
            "brightness_pct": 88,
            "transition_s": 1.0,
            "hold_s": 1.8,
            "loop": True,
            "kelvin": 4500,
            "native_keywords": ["new year", "party", "sparkle", "rainbow", "jump"],
        }
    elif (m, d) == (2, 14):
        holiday_name = "Valentine's Day"
        holiday_spec = {
            "name": "Valentine's Day Romance",
            "description": "Romantic rose red, blush pink, magenta, and soft warm violet glow.",
            "motion": "breathe",
            "palette": ["#e11d48", "#ec4899", "#f43f5e", "#c084fc"],
            "brightness_pct": 62,
            "transition_s": 3.0,
            "hold_s": 4.5,
            "loop": True,
            "kelvin": 2400,
            "native_keywords": ["valentine", "romance", "romantic", "red", "pink"],
        }
    elif (m, d) == (3, 17):
        holiday_name = "St. Patrick's Day"
        holiday_spec = {
            "name": "St. Patrick's Day Shamrock",
            "description": "Vibrant emerald green, shamrock clover, lime, and leprechaun gold wave.",
            "motion": "wave",
            "palette": ["#16a34a", "#22c55e", "#84cc16", "#fbbf24"],
            "brightness_pct": 80,
            "transition_s": 2.2,
            "hold_s": 3.5,
            "loop": True,
            "kelvin": 3800,
            "native_keywords": ["green", "emerald", "spring", "gold", "shamrock"],
        }
    elif dt == easter:
        holiday_name = "Easter Sunday"
        holiday_spec = {
            "name": "Easter Pastel Morning",
            "description": "Cheerful pastel lavender, sky blue, mint green, rose pink, and butter yellow.",
            "motion": "wave",
            "palette": ["#c4b5fd", "#7dd3fc", "#86efac", "#f9a8d4", "#fef08a"],
            "brightness_pct": 75,
            "transition_s": 3.0,
            "hold_s": 4.2,
            "loop": True,
            "kelvin": 4200,
            "native_keywords": ["easter", "pastel", "spring", "rainbow", "soft"],
        }
    elif dt == memorial_day:
        holiday_name = "Memorial Day"
        holiday_spec = {
            "name": "Memorial Day Tribute",
            "description": "Respectful red, crisp white, and deep patriotic blue breathing tribute.",
            "motion": "breathe",
            "palette": ["#dc2626", "#f8fafc", "#1d4ed8"],
            "brightness_pct": 72,
            "transition_s": 3.5,
            "hold_s": 5.0,
            "loop": True,
            "kelvin": 4400,
            "native_keywords": ["american", "patriotic", "red", "blue", "memorial"],
        }
    elif (m, d) == (6, 19):
        holiday_name = "Juneteenth"
        holiday_spec = {
            "name": "Juneteenth Freedom",
            "description": "Radiant crimson red, harvest gold, and emerald green celebratory wave.",
            "motion": "wave",
            "palette": ["#dc2626", "#fbbf24", "#16a34a"],
            "brightness_pct": 80,
            "transition_s": 2.8,
            "hold_s": 4.0,
            "loop": True,
            "kelvin": 3600,
            "native_keywords": ["red", "gold", "green", "festival", "freedom"],
        }
    elif (m, d) == (7, 4):
        holiday_name = "Fourth of July"
        holiday_spec = {
            "name": "Fourth of July Fireworks",
            "description": "Classic red, white, and royal blue patriotic celebration chase.",
            "motion": "chase",
            "palette": ["#ef4444", "#f8fafc", "#2563eb"],
            "brightness_pct": 88,
            "transition_s": 1.0,
            "hold_s": 1.8,
            "loop": True,
            "kelvin": 4500,
            "native_keywords": ["american", "july", "patriotic", "firework", "festival"],
        }
    elif dt == labor_day:
        holiday_name = "Labor Day"
        holiday_spec = {
            "name": "Labor Day Finale",
            "description": "Late-summer red, crisp white, and deep navy blue wave.",
            "motion": "wave",
            "palette": ["#ef4444", "#f8fafc", "#1e40af"],
            "brightness_pct": 78,
            "transition_s": 2.8,
            "hold_s": 4.2,
            "loop": True,
            "kelvin": 4400,
            "native_keywords": ["american", "patriotic", "summer", "blue"],
        }
    elif (m, d) == (10, 31):
        holiday_name = "Halloween"
        holiday_spec = {
            "name": "Halloween Haunted Flicker",
            "description": "Eerie pumpkin orange, witching purple, slime green, and blood crimson flicker.",
            "motion": "flicker",
            "palette": ["#f97316", "#a855f7", "#84cc16", "#dc2626"],
            "brightness_pct": 76,
            "transition_s": 0.8,
            "hold_s": 1.6,
            "loop": True,
            "kelvin": 2400,
            "native_keywords": ["halloween", "haunted", "spooky", "pumpkin", "flicker"],
        }
    elif (m, d) == (11, 11):
        holiday_name = "Veterans Day"
        holiday_spec = {
            "name": "Veterans Day Honor",
            "description": "Dignified red, white, and royal blue honor tribute.",
            "motion": "breathe",
            "palette": ["#dc2626", "#f8fafc", "#1d4ed8"],
            "brightness_pct": 74,
            "transition_s": 3.5,
            "hold_s": 5.0,
            "loop": True,
            "kelvin": 4400,
            "native_keywords": ["american", "patriotic", "veteran", "blue"],
        }
    elif dt == thanksgiving:
        holiday_name = "Thanksgiving"
        holiday_spec = {
            "name": "Thanksgiving Harvest Glow",
            "description": "Rich pumpkin amber, cranberry crimson, cinnamon copper, and candle gold.",
            "motion": "breathe",
            "palette": ["#ea580c", "#b91c1c", "#f59e0b", "#fde68a"],
            "brightness_pct": 70,
            "transition_s": 3.5,
            "hold_s": 5.0,
            "loop": True,
            "kelvin": 2300,
            "native_keywords": ["thanksgiving", "harvest", "autumn", "hearth", "warm"],
        }
    elif (m, d) in ((12, 24), (12, 25)):
        holiday_name = "Christmas Eve" if (m, d) == (12, 24) else "Christmas Day"
        holiday_spec = {
            "name": f"{holiday_name} Classic",
            "description": "Timeless holly red, evergreen pine, warm gold, and snow white holiday wave.",
            "motion": "wave",
            "palette": ["#ef4444", "#22c55e", "#fbbf24", "#f8fafc"],
            "brightness_pct": 82,
            "transition_s": 2.4,
            "hold_s": 3.8,
            "loop": True,
            "kelvin": 2700,
            "native_keywords": ["christmas", "holiday", "xmas", "candy", "festival"],
        }

    chosen = holiday_spec if holiday_spec is not None else _MONTHLY_SEASONAL_THEMES[m]
    speed = "fast" if chosen["motion"] == "chase" else ("medium" if chosen["motion"] == "flicker" else "slow")
    keyframes = _build_keyframes_from_palette(
        list(chosen["palette"]),
        motion=str(chosen["motion"]),
        brightness_pct=int(chosen["brightness_pct"]),
        transition_s=float(chosen["transition_s"]),
        hold_s=float(chosen["hold_s"]),
        kelvin=chosen.get("kelvin"),
    )
    return {
        "effect_id": "seasonal_auto",
        "key": "seasonal_auto",
        "name": str(chosen["name"]),
        "description": str(chosen["description"]),
        "motion": str(chosen["motion"]),
        "speed": speed,
        "engine_mode": "auto",
        "palette": list(chosen["palette"]),
        "brightness_pct": int(chosen["brightness_pct"]),
        "transition_s": float(chosen["transition_s"]),
        "hold_s": float(chosen["hold_s"]),
        "loop": bool(chosen["loop"]),
        "kelvin": chosen.get("kelvin"),
        "native_keywords": list(chosen.get("native_keywords") or []),
        "keyframes": keyframes,
        "is_holiday": holiday_name is not None,
        "holiday_name": holiday_name,
        "month_name": _MONTH_NAMES[m],
        "resolved_date": dt.isoformat(),
    }


def _is_indicator_light(entity_id: str, name: str, platform: str) -> bool:
    """Return True for AP/router/device status indicator LEDs that should never receive room effects."""
    hay = f"{entity_id} {name}".lower()
    if _INDICATOR_LED_RE.search(hay):
        return True
    plat = str(platform or "").lower()
    if plat in ("unifi", "omada", "meraki", "ubiquiti") and "led" in hay:
        return True
    return False


@dataclass
class _ActiveEffectRun:
    """In-memory handle for a running multi-light effect animation."""

    run_id: str
    effect_id: str
    name: str
    target_entity_ids: list[str]
    native_applied: dict[str, str]
    sequenced_entity_ids: list[str]
    snapshots: dict[str, dict[str, Any]]
    started_at: float
    expires_at: float
    motion: str
    engine_mode: str
    expires_at_wall: float = 0.0
    keyframes: list[dict[str, Any]] = field(default_factory=list)
    loop: bool = True
    respect_external_off: bool = True
    startup_grace_until: float = 0.0
    seen_on_entities: set[str] = field(default_factory=set)
    task: asyncio.Task[None] | None = field(default=None, repr=False)
    unsub_state_listener: Callable[[], None] | None = field(default=None, repr=False)

    def to_public_dict(self) -> dict[str, Any]:
        exp_ts = self.expires_at_wall if self.expires_at_wall > 0 else self.expires_at
        return {
            "run_id": self.run_id,
            "effect_id": self.effect_id,
            "name": self.name,
            "target_entity_ids": list(self.target_entity_ids),
            "native_applied": dict(self.native_applied),
            "sequenced_entity_ids": list(self.sequenced_entity_ids),
            "motion": self.motion,
            "engine_mode": self.engine_mode,
            "started_at": datetime.fromtimestamp(self.started_at, tz=timezone.utc).isoformat(),
            "expires_at": datetime.fromtimestamp(exp_ts, tz=timezone.utc).isoformat(),
            "animated": self.task is not None and not self.task.done(),
        }

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "effect_id": self.effect_id,
            "name": self.name,
            "target_entity_ids": list(self.target_entity_ids),
            "native_applied": dict(self.native_applied),
            "sequenced_entity_ids": list(self.sequenced_entity_ids),
            "snapshots": dict(self.snapshots),
            "started_at": self.started_at,
            "expires_at_wall": self.expires_at_wall,
            "motion": self.motion,
            "engine_mode": self.engine_mode,
            "respect_external_off": self.respect_external_off,
            "keyframes": [dict(kf) for kf in self.keyframes],
            "loop": self.loop,
        }


def _is_auth_active(hass: HomeAssistant) -> bool:
    """Return True when HA has real authentication configured."""
    auth = getattr(hass, "auth", None)
    if auth is None:
        return False
    return callable(getattr(auth, "async_get_user", None)) and type(auth).__module__ != "unittest.mock"


def _yaml_dump(data: Any) -> str:
    """Dump YAML cleanly without anchors/aliases."""
    if SafeNoAliasDumper is not None:
        return yaml.dump(data, Dumper=SafeNoAliasDumper, sort_keys=False, default_flow_style=False)
    return yaml.dump(data, sort_keys=False, default_flow_style=False)


class LightingEffectsManager:
    """Manages dynamic light discovery, AI effect synthesis, sequencing, and restore."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        local_llm_manager: Any = None,
    ) -> None:
        """Initialize the Lighting Effects Manager."""
        self.hass = hass
        self.local_llm_manager = local_llm_manager
        self._store = Store(hass, LIGHTING_EFFECTS_STORAGE_VERSION, LIGHTING_EFFECTS_STORAGE_KEY)
        self._runs_store = Store(hass, LIGHTING_EFFECTS_RUNS_STORAGE_VERSION, LIGHTING_EFFECTS_RUNS_STORAGE_KEY)
        self._effects_cache: dict[str, dict[str, Any]] | None = None
        self._active_runs: dict[str, _ActiveEffectRun] = {}
        self._shutting_down = False
        self._unsub_ha_started: Callable[[], None] | None = None

    # ------------------------------------------------------------------
    # Active Run Persistence & Restart Resume
    # ------------------------------------------------------------------

    async def _async_save_active_runs(self) -> None:
        """Persist active runs so effects resume safely after HA restart."""
        if self._shutting_down:
            return
        payload = {"runs": [run.to_storage_dict() for run in self._active_runs.values()]}
        try:
            await self._runs_store.async_save(payload)
        except Exception as err:
            _LOGGER.debug("Could not persist active lighting effect runs: %s", err)

    def _schedule_save_active_runs(self) -> None:
        """Schedule async persistence of active runs without blocking callbacks."""
        if self._shutting_down:
            return
        create_task = getattr(self.hass, "async_create_task", None)
        if callable(create_task):
            try:
                create_task(self._async_save_active_runs())
            except Exception as err:
                _LOGGER.debug("Could not schedule lighting effect save: %s", err)
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._async_save_active_runs())
        except RuntimeError:
            pass

    def start(self) -> None:
        """Register boot-time resume hook (or resume immediately on reload)."""
        self._shutting_down = False
        if getattr(self.hass, "is_running", False) is True:
            create_task = getattr(self.hass, "async_create_task", None)
            if callable(create_task):
                create_task(self.async_resume_active_runs())
            return
        bus = getattr(self.hass, "bus", None)
        if bus is not None and hasattr(bus, "async_listen_once"):
            from homeassistant.const import EVENT_HOMEASSISTANT_STARTED

            @callback
            def _on_ha_started(_event: Any) -> None:
                self._unsub_ha_started = None
                create_task = getattr(self.hass, "async_create_task", None)
                if callable(create_task):
                    create_task(self.async_resume_active_runs())

            try:
                unsub = bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _on_ha_started)
                if callable(unsub):
                    self._unsub_ha_started = unsub
            except Exception as err:
                _LOGGER.debug("Could not attach lighting effects resume listener: %s", err)

    async def async_resume_active_runs(self, *, retry_delay_s: float = 5.0) -> dict[str, Any]:
        """Resume persisted active runs after HA restart only for lights still turned on."""
        try:
            loaded = await self._runs_store.async_load()
        except Exception as err:
            _LOGGER.debug("Could not load persisted lighting effect runs: %s", err)
            return {"resumed": [], "pruned": []}
        saved_runs = loaded.get("runs") if isinstance(loaded, dict) else None
        if not isinstance(saved_runs, list) or not saved_runs:
            return {"resumed": [], "pruned": []}

        resumed_ids: list[str] = []
        pruned_ids: list[str] = []
        now_wall = time.time()
        states = getattr(self.hass, "states", None)
        waited_once = False

        caps = self.discover_lighting_capabilities()
        lights_by_eid = {
            str(item.get("entity_id") or ""): item
            for item in (caps.get("lights") or [])
            if item.get("entity_id")
        }

        for raw in saved_runs:
            if not isinstance(raw, dict):
                continue
            run_id = str(raw.get("run_id") or "").strip()
            if not run_id:
                continue
            try:
                exp_wall = float(raw.get("expires_at_wall") or 0.0)
            except (TypeError, ValueError):
                exp_wall = 0.0
            if exp_wall <= now_wall:
                pruned_ids.append(run_id)
                continue
            target_eids = [str(e).strip() for e in (raw.get("target_entity_ids") or []) if str(e).strip()]
            if not target_eids or states is None or not hasattr(states, "get"):
                pruned_ids.append(run_id)
                continue

            if not waited_once and retry_delay_s > 0:
                needs_wait = False
                for eid in target_eids:
                    st = states.get(eid)
                    sval = str(getattr(st, "state", "") or "").lower() if st is not None else "unavailable"
                    if sval in ("unavailable", "unknown", ""):
                        needs_wait = True
                        break
                if needs_wait:
                    waited_once = True
                    await asyncio.sleep(retry_delay_s)
                    now_wall = time.time()
                    if exp_wall <= now_wall:
                        pruned_ids.append(run_id)
                        continue
                    caps = self.discover_lighting_capabilities()
                    lights_by_eid = {
                        str(item.get("entity_id") or ""): item
                        for item in (caps.get("lights") or [])
                        if item.get("entity_id")
                    }

            still_on = [
                eid for eid in target_eids
                if (st := states.get(eid)) is not None and str(getattr(st, "state", "") or "").lower() == "on"
            ]
            if not still_on:
                pruned_ids.append(run_id)
                continue

            still_on_set = set(still_on)
            seq_eids = [
                str(e).strip()
                for e in (raw.get("sequenced_entity_ids") or [])
                if str(e).strip() in still_on_set
            ]
            native_applied = {
                str(k): str(v)
                for k, v in (raw.get("native_applied") or {}).items()
                if str(k) in still_on_set
            }
            snapshots = {
                str(k): dict(v)
                for k, v in (raw.get("snapshots") or {}).items()
                if str(k) in still_on_set and isinstance(v, dict)
            }
            keyframes = [dict(kf) for kf in (raw.get("keyframes") or []) if isinstance(kf, dict)]
            motion = str(raw.get("motion") or "wave").lower()
            loop_flag = bool(raw.get("loop", True))
            remaining_s = max(60.0, exp_wall - now_wall)
            now_mono = time.monotonic()

            run = _ActiveEffectRun(
                run_id=run_id,
                effect_id=str(raw.get("effect_id") or "custom"),
                name=str(raw.get("name") or "Lighting Effect"),
                target_entity_ids=still_on,
                native_applied=native_applied,
                sequenced_entity_ids=seq_eids,
                snapshots=snapshots,
                started_at=float(raw.get("started_at") or now_wall),
                expires_at=now_mono + remaining_s,
                expires_at_wall=exp_wall,
                motion=motion,
                engine_mode=str(raw.get("engine_mode") or "auto"),
                keyframes=keyframes,
                loop=loop_flag,
                respect_external_off=bool(raw.get("respect_external_off", True)),
                startup_grace_until=now_mono + 2.5,
                seen_on_entities=set(still_on),
            )
            self._active_runs[run_id] = run
            self._attach_external_off_listener(run)

            seq_targets = [lights_by_eid[eid] for eid in seq_eids if eid in lights_by_eid]
            should_animate = (
                loop_flag
                and motion != "static"
                and len(keyframes) > 1
                and any(t.get("capability_tier") != "onoff" for t in seq_targets)
            )
            if should_animate:
                bg_fn = getattr(self.hass, "async_create_background_task", None)
                coro = self._async_sequence_loop(run, seq_targets, keyframes)
                if callable(bg_fn):
                    run.task = bg_fn(coro, name=f"otis_lighting_effect_{run_id}")
                else:
                    run.task = asyncio.create_task(coro)
            resumed_ids.append(run_id)

        await self._async_save_active_runs()
        if resumed_ids:
            _LOGGER.info(
                "Resumed %d active lighting effect run(s) after restart (pruned %d)",
                len(resumed_ids),
                len(pruned_ids),
            )
        return {"resumed": resumed_ids, "pruned": pruned_ids}

    # ------------------------------------------------------------------
    # Dynamic Light Capability Discovery (Zero Hardcoded Entity IDs)
    # ------------------------------------------------------------------

    def discover_lighting_capabilities(self) -> dict[str, Any]:
        """Discover all light entities, areas, platforms, color modes, and native effect lists."""
        states = getattr(self.hass, "states", None)
        if states is None or not hasattr(states, "async_all"):
            return {
                "lights": [],
                "areas": {},
                "summary": {
                    "total_lights": 0,
                    "available_lights": 0,
                    "rgb_lights": 0,
                    "native_effect_lights": 0,
                    "tunable_white_lights": 0,
                    "dimmable_lights": 0,
                    "active_runs_count": len(self._active_runs),
                },
            }

        area_map: dict[str, str] = {}
        try:
            area_reg = ar.async_get(self.hass)
            for area in area_reg.async_list_areas():
                area_map[str(area.id)] = str(area.name)
        except Exception:
            pass

        dev_reg = None
        dev_stub_map: dict[str, Any] = {}
        try:
            dev_reg = dr.async_get(self.hass)
            if dev_reg is not None and not callable(getattr(dev_reg, "async_get", None)):
                raw_devs = getattr(dev_reg, "devices", None)
                if type(raw_devs) is dict:
                    dev_stub_map = raw_devs
                elif raw_devs is not None:
                    for d_item in raw_devs:
                        d_id = getattr(d_item, "id", None)
                        if d_id:
                            dev_stub_map[str(d_id)] = d_item
        except Exception:
            pass

        ent_reg = None
        try:
            ent_reg = er.async_get(self.hass)
        except Exception:
            pass

        try:
            light_states = list(states.async_all("light") or [])
        except TypeError:
            light_states = [
                st for st in states.async_all()
                if str(getattr(st, "entity_id", "")).startswith("light.")
            ]
        except Exception:
            light_states = []

        lights: list[dict[str, Any]] = []
        areas_rollup: dict[str, dict[str, Any]] = {}
        counts = {
            "total_lights": 0,
            "available_lights": 0,
            "effect_capable_lights": 0,
            "rgb_lights": 0,
            "native_effect_lights": 0,
            "tunable_white_lights": 0,
            "dimmable_lights": 0,
        }

        for st in light_states:
            eid = str(getattr(st, "entity_id", "") or "")
            if not eid.startswith("light."):
                continue
            attrs = dict(getattr(st, "attributes", None) or {})
            state_val = str(getattr(st, "state", "unknown") or "unknown")
            available = state_val not in ("unavailable", "unknown")

            entry = None
            if ent_reg is not None:
                if hasattr(ent_reg, "async_get"):
                    entry = ent_reg.async_get(eid)
                elif hasattr(ent_reg, "entities") and isinstance(ent_reg.entities, dict):
                    entry = ent_reg.entities.get(eid)

            dev = None
            area_id = ""
            platform = ""
            manufacturer = ""
            model = ""
            if entry is not None:
                platform = str(getattr(entry, "platform", "") or "")
                area_id = str(getattr(entry, "area_id", "") or "")
                dev_id = getattr(entry, "device_id", None)
                if dev_id:
                    if dev_reg is not None and callable(getattr(dev_reg, "async_get", None)):
                        dev = dev_reg.async_get(dev_id)
                    else:
                        dev = dev_stub_map.get(dev_id)
                    if dev is not None:
                        if not area_id:
                            area_id = str(getattr(dev, "area_id", "") or "")
                        manufacturer = str(getattr(dev, "manufacturer", "") or "")
                        model = str(getattr(dev, "model", "") or "")

            area_name = area_map.get(area_id, area_id.replace("_", " ").title() if area_id else "Unassigned")

            raw_modes = attrs.get("supported_color_modes") or []
            supported_modes = [str(m).lower() for m in raw_modes if m]
            supports_color = any(m in COLOR_CAPABLE_MODES for m in supported_modes)
            supports_color_temp = (
                "color_temp" in supported_modes
                or attrs.get("color_temp_kelvin") is not None
                or attrs.get("min_color_temp_kelvin") is not None
            )
            supports_brightness = (
                supports_color
                or supports_color_temp
                or "brightness" in supported_modes
                or "white" in supported_modes
                or attrs.get("brightness") is not None
            )

            try:
                supported_features = int(attrs.get("supported_features") or 0)
            except (TypeError, ValueError):
                supported_features = 0

            raw_effects = attrs.get("effect_list") or []
            effect_list = [str(eff) for eff in raw_effects if str(eff).strip()]
            supports_native_effects = bool(
                effect_list or (supported_features & LIGHT_FEATURE_EFFECT)
            )
            supports_transition = bool(supported_features & LIGHT_FEATURE_TRANSITION)

            if supports_native_effects and effect_list:
                tier = "strip_with_effects"
            elif supports_color:
                tier = "rgb_color"
            elif supports_color_temp:
                tier = "tunable_white"
            elif supports_brightness:
                tier = "dimmable"
            else:
                tier = "onoff"

            min_k = int(attrs.get("min_color_temp_kelvin") or 2200)
            max_k = int(attrs.get("max_color_temp_kelvin") or 6500)
            name = str(
                attrs.get("friendly_name")
                or (getattr(entry, "name", None) if entry else None)
                or (getattr(entry, "original_name", None) if entry else None)
                or eid.split(".", 1)[1].replace("_", " ").title()
            )

            raw_members = attrs.get("entity_id")
            member_eids = (
                [str(m) for m in raw_members if isinstance(m, str) and m.startswith("light.")]
                if isinstance(raw_members, (list, tuple)) and raw_members and all(isinstance(m, str) and m.startswith("light.") for m in raw_members)
                else []
            )
            is_group = bool(member_eids)
            is_indicator = _is_indicator_light(eid, name, platform)
            effect_capable = bool(
                (supports_color or (supports_native_effects and bool(effect_list)))
                and not is_indicator
                and not is_group
            )

            info = {
                "entity_id": eid,
                "name": name,
                "area_id": area_id,
                "area_name": area_name,
                "platform": platform,
                "manufacturer": manufacturer,
                "model": model,
                "state": state_val,
                "available": available,
                "brightness": attrs.get("brightness"),
                "current_effect": attrs.get("effect"),
                "supported_color_modes": supported_modes,
                "supports_color": supports_color,
                "supports_color_temp": supports_color_temp,
                "supports_brightness": supports_brightness,
                "supports_native_effects": supports_native_effects,
                "supports_transition": supports_transition,
                "min_kelvin": min_k,
                "max_kelvin": max_k,
                "effect_list": effect_list,
                "capability_tier": tier,
                "is_group": is_group,
                "member_entity_ids": member_eids,
                "is_indicator": is_indicator,
                "effect_capable": effect_capable,
            }
            lights.append(info)

            counts["total_lights"] += 1
            if available:
                counts["available_lights"] += 1
            if effect_capable:
                counts["effect_capable_lights"] += 1
            if supports_color and not is_group and not is_indicator:
                counts["rgb_lights"] += 1
            if supports_native_effects and effect_list and not is_group and not is_indicator:
                counts["native_effect_lights"] += 1
            if supports_color_temp and not is_group and not is_indicator:
                counts["tunable_white_lights"] += 1
            if supports_brightness and not is_group and not is_indicator:
                counts["dimmable_lights"] += 1

            bucket_key = area_id or "unassigned"
            bucket = areas_rollup.setdefault(
                bucket_key,
                {
                    "area_id": area_id,
                    "area_name": area_name,
                    "total_lights": 0,
                    "effect_capable_lights": 0,
                    "rgb_lights": 0,
                    "native_effect_lights": 0,
                    "entity_ids": [],
                },
            )
            bucket["total_lights"] += 1
            if effect_capable:
                bucket["effect_capable_lights"] += 1
            if supports_color and not is_group and not is_indicator:
                bucket["rgb_lights"] += 1
            if supports_native_effects and effect_list and not is_group and not is_indicator:
                bucket["native_effect_lights"] += 1
            bucket["entity_ids"].append(eid)

        lights.sort(
            key=lambda item: (
                _TIER_SORT_ORDER.get(str(item.get("capability_tier") or "onoff"), 9),
                item["area_name"].lower(),
                item["name"].lower(),
            )
        )
        self._prune_finished_runs()
        return {
            "lights": lights,
            "areas": areas_rollup,
            "summary": {
                **counts,
                "active_runs_count": len(self._active_runs),
            },
        }

    # ------------------------------------------------------------------
    # Storage CRUD
    # ------------------------------------------------------------------

    async def _async_load_effects(self) -> dict[str, dict[str, Any]]:
        if self._effects_cache is not None:
            return dict(self._effects_cache)
        loaded = await self._store.async_load()
        data = dict(loaded) if isinstance(loaded, dict) else {}
        self._effects_cache = data
        return dict(data)

    async def _async_save_effects(self, data: dict[str, dict[str, Any]]) -> None:
        self._effects_cache = dict(data)
        await self._store.async_save(self._effects_cache)

    async def async_list_effects(self) -> list[dict[str, Any]]:
        """List saved custom lighting effects."""
        stored = await self._async_load_effects()
        items = [dict(v) for v in stored.values() if isinstance(v, dict)]
        items.sort(key=lambda item: str(item.get("name") or "").lower())
        return items

    async def async_delete_effect(self, effect_id: str) -> bool:
        """Delete a custom saved lighting effect."""
        eff_id = str(effect_id or "").strip()
        if not eff_id:
            return False
        stored = await self._async_load_effects()
        if eff_id not in stored:
            return False
        del stored[eff_id]
        await self._async_save_effects(stored)
        return True

    # ------------------------------------------------------------------
    # Deterministic + Optional Local-LLM Effect Synthesis
    # ------------------------------------------------------------------

    def _match_lights_in_prompt(
        self,
        prompt_lower: str,
        capabilities: dict[str, Any],
    ) -> list[str]:
        """Match individual light or light-group names in a prompt (longest-first, no substring overlaps)."""
        candidates: list[tuple[str, str]] = []
        for light in capabilities.get("lights") or []:
            eid = str(light.get("entity_id") or "")
            if not eid.startswith("light."):
                continue
            name_low = str(light.get("name") or "").strip().lower()
            slug_words = eid.split(".", 1)[1].replace("_", " ").strip().lower()
            for phrase in {name_low, slug_words}:
                if len(phrase) >= 3 and phrase not in ("light", "lamp", "strip", "bulb", "lights"):
                    candidates.append((phrase, eid))

        candidates.sort(key=lambda pair: -len(pair[0]))
        remaining = prompt_lower
        matched: list[str] = []
        seen: set[str] = set()
        for phrase, eid in candidates:
            pat = re.compile(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])")
            if pat.search(remaining):
                if eid not in seen:
                    seen.add(eid)
                    matched.append(eid)
                # Mask matched span so shorter names like "shelf lamp" don't also match "shelf lamp left"
                remaining = pat.sub(" " * len(phrase), remaining)
        return matched

    @staticmethod
    def _extract_explicit_target_phrase(prompt: str) -> str | None:
        """Return explicit target phrase after on/in/for/to if it does not look like a color/time modifier."""
        raw = str(prompt or "").strip()
        for m in _EXPLICIT_TARGET_RE.finditer(raw):
            phrase = str(m.group(1) or "").strip()
            low = phrase.lower()
            if not phrase or len(phrase) < 3:
                continue
            if re.match(r"^\d+", low):
                continue
            tokens = [t for t in re.findall(r"[a-z]+", low) if t]
            if not tokens:
                continue
            if all(t in _NAMED_COLORS_HEX or t in _NON_TARGET_STOPWORDS for t in tokens):
                continue
            return phrase
        return None

    def _match_areas_in_prompt(
        self,
        prompt_lower: str,
        capabilities: dict[str, Any],
    ) -> list[str]:
        matched: list[str] = []
        for aid, info in (capabilities.get("areas") or {}).items():
            if not aid or aid == "unassigned":
                continue
            name_low = str(info.get("area_name") or "").strip().lower()
            aid_words = aid.lower().replace("_", " ").strip()
            if (name_low and re.search(r"(?<![a-z0-9])" + re.escape(name_low) + r"(?![a-z0-9])", prompt_lower)) or (
                aid_words and re.search(r"(?<![a-z0-9])" + re.escape(aid_words) + r"(?![a-z0-9])", prompt_lower)
            ):
                matched.append(aid)
        return matched

    def synthesize_effect_from_prompt(
        self,
        prompt: str,
        *,
        name: str | None = None,
        target_area_ids: list[str] | None = None,
        target_entity_ids: list[str] | None = None,
        motion: str | None = None,
        speed: str | None = None,
        brightness_pct: int | None = None,
        engine_mode: str = "auto",
        prefer_native: bool = False,
        capabilities: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Deterministically synthesize a lighting effect definition from natural language."""
        raw_prompt = str(prompt or "").strip()
        p_low = raw_prompt.lower()
        caps = capabilities or self.discover_lighting_capabilities()

        # 1. Start from theme keyword match or preset key
        chosen_title = ""
        chosen_motion = "wave"
        chosen_bri = DEFAULT_BRIGHTNESS_PCT
        palette: list[str] = []
        native_keywords: list[str] = []
        kelvin: int | None = None

        if p_low in LIGHTING_EFFECT_PRESETS:
            preset = LIGHTING_EFFECT_PRESETS[p_low]
            chosen_title = preset["name"]
            chosen_motion = preset["motion"]
            chosen_bri = preset["brightness_pct"]
            palette = list(preset["palette"])
            native_keywords = list(preset["native_keywords"])
            kelvin = preset.get("kelvin")
        else:
            for keywords, rule in _THEME_SYNTHESIS_RULES:
                if any(kw in p_low for kw in keywords):
                    chosen_title = str(rule["title"])
                    chosen_motion = str(rule["motion"])
                    chosen_bri = int(rule["brightness_pct"])
                    palette = list(rule["palette"])
                    native_keywords = list(rule.get("native_keywords") or [])
                    kelvin = rule.get("kelvin")
                    break

        # 2. Extract explicit hex colors or named colors (override/augment theme palette)
        hex_colors = re.findall(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b", raw_prompt)
        named_hits: list[str] = []
        for cname, chex in sorted(_NAMED_COLORS_HEX.items(), key=lambda kv: -len(kv[0])):
            if re.search(r"\b" + re.escape(cname) + r"\b", p_low):
                if chex not in named_hits:
                    named_hits.append(chex)
        if hex_colors:
            palette = [c.lower() for c in hex_colors[:6]]
        elif named_hits:
            palette = named_hits[:6]

        if not palette:
            palette = ["#38bdf8", "#a855f7", "#10b981"]

        # 3. Motion detection
        eff_motion = str(motion or "").strip().lower()
        if eff_motion not in _VALID_MOTIONS:
            if any(w in p_low for w in ("flicker", "candle", "flame", "crackl", "lightning")):
                eff_motion = "flicker"
            elif any(w in p_low for w in ("chase", "rainbow", "marquee", "party", "race", "strobe")):
                eff_motion = "chase"
            elif any(w in p_low for w in ("breath", "pulse", "fade", "gentle", "calm")):
                eff_motion = "breathe"
            elif any(w in p_low for w in ("static", "solid", "steady", "still", "fixed")):
                eff_motion = "static"
            elif any(w in p_low for w in ("wave", "ripple", "flow", "aurora", "drift", "ocean")):
                eff_motion = "wave"
            else:
                eff_motion = chosen_motion

        # 4. Speed & transition timing (always clamped >= MIN_STEP_INTERVAL_S on hold)
        eff_speed = str(speed or "").strip().lower()
        if eff_speed not in _SPEED_TIMINGS:
            if any(w in p_low for w in ("fast", "quick", "rapid", "energetic", "upbeat")):
                eff_speed = "fast"
            elif any(w in p_low for w in ("slow", "relax", "soft", "gentle", "chill", "smooth")):
                eff_speed = "slow"
            else:
                eff_speed = "medium"
        hold_s, transition_s = _SPEED_TIMINGS[eff_speed]

        sec_match = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:s|sec|second|seconds)\b", p_low)
        if sec_match:
            try:
                hold_s = max(MIN_STEP_INTERVAL_S, min(30.0, float(sec_match.group(1))))
            except ValueError:
                pass

        # 5. Brightness detection
        eff_bri = chosen_bri
        if brightness_pct is not None:
            try:
                eff_bri = max(5, min(100, int(brightness_pct)))
            except (TypeError, ValueError):
                pass
        else:
            pct_match = re.search(r"\b(\d{1,3})\s*%", p_low)
            if pct_match:
                eff_bri = max(5, min(100, int(pct_match.group(1))))
            elif any(w in p_low for w in ("dim", "subtle", "low", "dark", "moody")):
                eff_bri = min(eff_bri, 30)
            elif any(w in p_low for w in ("bright", "vivid", "full", "vibrant", "max")):
                eff_bri = max(eff_bri, 95)

        # 6. Engine mode
        eff_engine = str(engine_mode or "auto").strip().lower()
        if eff_engine not in _VALID_ENGINE_MODES:
            eff_engine = "auto"
        if eff_engine == "auto" and (prefer_native or "native" in p_low or "built-in" in p_low or "builtin" in p_low):
            eff_engine = "native"

        # 7. Resolve explicit or prompt-mentioned lights (first) or areas
        resolved_areas = [str(a).strip() for a in (target_area_ids or []) if str(a).strip()]
        resolved_entities = [str(e).strip() for e in (target_entity_ids or []) if str(e).strip().startswith("light.")]
        if not resolved_areas and not resolved_entities:
            resolved_entities = self._match_lights_in_prompt(p_low, caps)
        if not resolved_areas and not resolved_entities:
            resolved_areas = self._match_areas_in_prompt(p_low, caps)

        # 8. Build title, slug & keyframes
        if name and str(name).strip():
            title = str(name).strip()
        elif chosen_title:
            title = chosen_title
        else:
            words = [w.capitalize() for w in re.findall(r"[a-zA-Z0-9]+", raw_prompt)[:3]]
            title = " ".join(words) if words else "Custom Lighting Effect"

        slug = _slugify(title)
        effect_id = f"otis_fx_{slug}"
        loop = eff_motion != "static" and len(palette) > 1

        keyframes = _build_keyframes_from_palette(
            palette,
            motion=eff_motion,
            brightness_pct=eff_bri,
            transition_s=transition_s,
            hold_s=hold_s,
            kelvin=kelvin,
        )

        # Extra native keyword hints from prompt tokens
        for token in re.findall(r"[a-z]{4,}", p_low):
            if token not in ("light", "lights", "effect", "effects", "mode", "room", "with", "slow", "fast", "make", "create"):
                if token not in native_keywords:
                    native_keywords.append(token)
        native_keywords = native_keywords[:8]

        return {
            "effect_id": effect_id,
            "slug": slug,
            "name": title,
            "description": f"{eff_motion.title()} effect ({eff_speed}, {eff_bri}%) across {len(palette)} colors.",
            "prompt": raw_prompt,
            "motion": eff_motion,
            "speed": eff_speed,
            "engine_mode": eff_engine,
            "palette": palette,
            "brightness_pct": eff_bri,
            "transition_s": transition_s,
            "hold_s": hold_s,
            "loop": loop,
            "kelvin": kelvin,
            "native_keywords": native_keywords,
            "target_area_ids": resolved_areas,
            "target_entity_ids": resolved_entities,
            "keyframes": keyframes,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }

    async def _async_try_local_llm_enrichment(
        self,
        prompt: str,
        baseline: dict[str, Any],
    ) -> dict[str, Any]:
        """Optionally refine palette/title via strictly local LLM (silent fallback)."""
        llm = self.local_llm_manager
        if llm is None or not hasattr(llm, "async_generate"):
            return baseline
        try:
            llm_prompt = (
                "Respond ONLY with valid JSON: "
                '{"name":"Short Name","motion":"wave|breathe|flicker|chase|static",'
                '"palette":["#RRGGBB","#RRGGBB","#RRGGBB"],"brightness_pct":75}. '
                f"Design a multi-light effect for: {prompt}"
            )
            coro = llm.async_generate(llm_prompt)
            raw = await asyncio.wait_for(coro, timeout=6.0)
            text = raw.get("response", "") if isinstance(raw, dict) else str(raw or "")
            m = re.search(r"\{.*\}", text, re.DOTALL)
            if not m:
                return baseline
            parsed = json.loads(m.group(0))
            if not isinstance(parsed, dict):
                return baseline
            raw_pal = parsed.get("palette")
            valid_pal = [
                str(c).lower()
                for c in (raw_pal if isinstance(raw_pal, list) else [])
                if re.match(r"^#[0-9a-fA-F]{6}$", str(c).strip())
            ]
            if len(valid_pal) >= 2:
                baseline["palette"] = valid_pal[:6]
            raw_motion = str(parsed.get("motion") or "").strip().lower()
            if raw_motion in _VALID_MOTIONS:
                baseline["motion"] = raw_motion
            raw_name = str(parsed.get("name") or "").strip()
            if raw_name:
                baseline["name"] = raw_name[:40]
            if parsed.get("brightness_pct") is not None:
                try:
                    baseline["brightness_pct"] = max(5, min(100, int(parsed["brightness_pct"])))
                except (TypeError, ValueError):
                    pass
            baseline["keyframes"] = _build_keyframes_from_palette(
                baseline["palette"],
                motion=baseline["motion"],
                brightness_pct=baseline["brightness_pct"],
                transition_s=baseline["transition_s"],
                hold_s=baseline["hold_s"],
                kelvin=baseline.get("kelvin"),
            )
            baseline["ai_enriched"] = True
        except (TimeoutError, asyncio.TimeoutError, Exception) as err:
            _LOGGER.debug("Local LLM lighting effect enrichment skipped: %s", err)
        return baseline

    async def async_generate_and_save_effect(
        self,
        prompt: str,
        *,
        name: str | None = None,
        target_area_ids: list[str] | None = None,
        target_entity_ids: list[str] | None = None,
        motion: str | None = None,
        speed: str | None = None,
        brightness_pct: int | None = None,
        engine_mode: str = "auto",
        prefer_native: bool = False,
        use_ai: bool = False,
        apply_immediately: bool = False,
        context: Any = None,
    ) -> dict[str, Any]:
        """Synthesize, persist to .storage, attach HA YAML exports, and optionally play."""
        caps = self.discover_lighting_capabilities()
        effect = self.synthesize_effect_from_prompt(
            prompt,
            name=name,
            target_area_ids=target_area_ids,
            target_entity_ids=target_entity_ids,
            motion=motion,
            speed=speed,
            brightness_pct=brightness_pct,
            engine_mode=engine_mode,
            prefer_native=prefer_native,
            capabilities=caps,
        )
        if use_ai:
            effect = await self._async_try_local_llm_enrichment(prompt, effect)

        targets = self._resolve_targets(
            effect.get("target_area_ids"),
            effect.get("target_entity_ids"),
            caps,
        )
        effect["ha_scene_yaml"] = self.export_ha_scene_yaml(effect, targets)
        effect["ha_script_yaml"] = self.export_ha_script_yaml(effect, targets)

        stored = await self._async_load_effects()
        stored[effect["effect_id"]] = effect
        await self._async_save_effects(stored)

        apply_result = None
        if apply_immediately:
            apply_result = await self.async_apply_effect(
                effect["effect_id"],
                area_ids=effect.get("target_area_ids") or None,
                entity_ids=effect.get("target_entity_ids") or None,
                engine_mode=effect.get("engine_mode", "auto"),
                brightness_pct=effect.get("brightness_pct"),
                speed=effect.get("speed"),
                context=context,
            )

        return {
            "success": True,
            "effect": effect,
            "effect_id": effect["effect_id"],
            "applied": bool(apply_result and apply_result.get("success")),
            "apply_result": apply_result,
        }

    # ------------------------------------------------------------------
    # Target Resolution, Native Matching & Payload Construction
    # ------------------------------------------------------------------

    def _expand_entity_ids(
        self,
        entity_ids: list[str],
        capabilities: dict[str, Any],
    ) -> list[str]:
        """Recursively expand HA light groups into deduplicated leaf light entity IDs."""
        by_id = {str(light["entity_id"]): light for light in (capabilities.get("lights") or [])}
        states = getattr(self.hass, "states", None)
        expanded: list[str] = []
        seen_out: set[str] = set()
        visiting: set[str] = set()

        def _visit(eid: str) -> None:
            clean = str(eid or "").strip()
            if not clean or clean in visiting:
                return
            info = by_id.get(clean)
            members: list[str] = []
            if info and info.get("member_entity_ids"):
                members = list(info["member_entity_ids"])
            elif states is not None and hasattr(states, "get"):
                st = states.get(clean)
                raw_m = (getattr(st, "attributes", None) or {}).get("entity_id") if st else None
                if isinstance(raw_m, (list, tuple)) and all(isinstance(x, str) and x.startswith("light.") for x in raw_m):
                    members = [str(x) for x in raw_m]
            if members:
                visiting.add(clean)
                for m in members:
                    _visit(m)
                visiting.discard(clean)
            elif clean not in seen_out:
                seen_out.add(clean)
                expanded.append(clean)

        for raw_eid in entity_ids:
            _visit(raw_eid)
        return expanded

    def _resolve_targets(
        self,
        area_ids: list[str] | None,
        entity_ids: list[str] | None,
        capabilities: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Resolve available target light capability dicts, expanding light groups & skipping AP LEDs."""
        all_lights = [light for light in (capabilities.get("lights") or []) if light.get("available")]
        if not all_lights:
            return []

        by_id = {str(light["entity_id"]): light for light in all_lights}
        raw_ents = [str(e).strip() for e in (entity_ids or []) if str(e).strip()]
        area_set = {str(a).strip().lower() for a in (area_ids or []) if str(a).strip()}

        selected: list[dict[str, Any]] = []
        seen: set[str] = set()
        if raw_ents:
            for eid in self._expand_entity_ids(raw_ents, capabilities):
                light = by_id.get(eid)
                if light and eid not in seen:
                    seen.add(eid)
                    selected.append(light)
        if area_set:
            for light in all_lights:
                if light.get("is_group") or light.get("is_indicator"):
                    continue
                if light["entity_id"] in seen:
                    continue
                if (
                    str(light.get("area_id") or "").lower() in area_set
                    or str(light.get("area_name") or "").lower() in area_set
                ):
                    seen.add(light["entity_id"])
                    selected.append(light)
        if raw_ents or area_set:
            return selected

        # Default: strictly effect-capable non-group, non-indicator lights
        rich_lights = [light for light in all_lights if light.get("effect_capable")]
        return rich_lights or [
            light for light in all_lights
            if not light.get("is_group") and not light.get("is_indicator")
        ]

    @staticmethod
    def _match_native_effect(
        light_info: dict[str, Any],
        effect_spec: dict[str, Any],
        explicit_native_name: str | None = None,
    ) -> str | None:
        """Match an effect spec against a light's native effect_list (case-insensitive)."""
        effect_list = list(light_info.get("effect_list") or [])
        if not effect_list:
            return None

        by_low = {eff.lower(): eff for eff in effect_list}
        if explicit_native_name:
            target = str(explicit_native_name).strip().lower()
            if target in by_low:
                return by_low[target]
            for eff_low, orig in by_low.items():
                if target in eff_low or eff_low in target:
                    return orig

        candidates = [
            str(effect_spec.get("name") or "").strip().lower(),
            *[str(k).strip().lower() for k in (effect_spec.get("native_keywords") or []) if str(k).strip()],
        ]
        for cand in candidates:
            if not cand:
                continue
            if cand in by_low:
                return by_low[cand]
        for cand in candidates:
            if len(cand) < 3:
                continue
            for eff_low, orig in by_low.items():
                if cand in eff_low:
                    return orig
        return None

    @staticmethod
    def _build_light_payload(
        light_info: dict[str, Any],
        keyframe: dict[str, Any],
        *,
        native_effect: str | None = None,
        include_transition: bool = True,
    ) -> dict[str, Any]:
        """Build a strictly capability-aware light.turn_on service payload."""
        payload: dict[str, Any] = {"entity_id": light_info["entity_id"]}

        if native_effect:
            payload["effect"] = native_effect
            if light_info.get("supports_brightness") and keyframe.get("brightness_pct") is not None:
                payload["brightness_pct"] = max(1, min(100, int(keyframe["brightness_pct"])))
            return payload

        if light_info.get("supports_color") and keyframe.get("rgb_color"):
            rgb = keyframe["rgb_color"]
            payload["rgb_color"] = [max(0, min(255, int(c))) for c in rgb[:3]]
        elif light_info.get("supports_color_temp"):
            min_k = int(light_info.get("min_kelvin") or 2200)
            max_k = int(light_info.get("max_kelvin") or 6500)
            raw_k = keyframe.get("color_temp_kelvin")
            if raw_k is not None:
                k_val = max(min_k, min(max_k, int(raw_k)))
            elif keyframe.get("rgb_color"):
                k_val = _rgb_to_kelvin_estimate(keyframe["rgb_color"], min_k, max_k)
            else:
                k_val = max(min_k, min(max_k, 3000))
            payload["color_temp_kelvin"] = k_val

        if light_info.get("supports_brightness") and keyframe.get("brightness_pct") is not None:
            payload["brightness_pct"] = max(1, min(100, int(keyframe["brightness_pct"])))

        if include_transition and light_info.get("supports_transition"):
            tr = keyframe.get("transition_s")
            if tr is not None and float(tr) > 0:
                payload["transition"] = round(float(tr), 2)

        return payload

    def _snapshot_lights(self, targets: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        snaps: dict[str, dict[str, Any]] = {}
        states = getattr(self.hass, "states", None)
        if not states:
            return snaps
        for t in targets:
            eid = t["entity_id"]
            st = states.get(eid)
            if not st:
                continue
            attrs = dict(getattr(st, "attributes", None) or {})
            snaps[eid] = {
                "state": str(getattr(st, "state", "off") or "off"),
                "brightness": attrs.get("brightness"),
                "rgb_color": list(attrs["rgb_color"]) if isinstance(attrs.get("rgb_color"), (list, tuple)) else None,
                "color_temp_kelvin": attrs.get("color_temp_kelvin"),
                "effect": attrs.get("effect"),
                "supports_color": bool(t.get("supports_color")),
                "supports_color_temp": bool(t.get("supports_color_temp")),
                "supports_brightness": bool(t.get("supports_brightness")),
                "supports_native_effects": bool(t.get("supports_native_effects")),
            }
        return snaps

    @staticmethod
    def _cleanup_run_listener(run: _ActiveEffectRun) -> None:
        unsub = run.unsub_state_listener
        run.unsub_state_listener = None
        if callable(unsub):
            try:
                unsub()
            except Exception:
                pass

    def _prune_finished_runs(self) -> None:
        now = time.monotonic()
        stale = [
            rid
            for rid, run in self._active_runs.items()
            if (run.task is not None and run.task.done()) and run.expires_at <= now
        ]
        for rid in stale:
            run = self._active_runs.pop(rid, None)
            if run is not None:
                self._cleanup_run_listener(run)
        if stale:
            self._schedule_save_active_runs()

    def _cancel_overlapping_runs(self, entity_ids: set[str]) -> list[str]:
        cancelled: list[str] = []
        for rid, run in list(self._active_runs.items()):
            if entity_ids.intersection(run.target_entity_ids):
                if run.task is not None and not run.task.done():
                    run.task.cancel()
                self._cleanup_run_listener(run)
                self._active_runs.pop(rid, None)
                cancelled.append(rid)
        return cancelled

    async def _async_call_light_service(
        self,
        service: str,
        payload: dict[str, Any],
        *,
        context: Any = None,
    ) -> bool:
        if not hasattr(self.hass, "services") or not hasattr(self.hass.services, "async_call"):
            return False
        kwargs: dict[str, Any] = {"blocking": False}
        if context is not None and type(context).__module__ != "unittest.mock":
            kwargs["context"] = context
        try:
            await self.hass.services.async_call("light", service, payload, **kwargs)
            return True
        except Exception as err:
            _LOGGER.debug("Lighting service light.%s failed for %s: %s", service, payload.get("entity_id"), err)
            return False

    def _attach_external_off_listener(self, run: _ActiveEffectRun) -> None:
        """Auto-drop lights turned off externally (wall switch/automation) so effects never re-turn them on."""
        if not run.respect_external_off or not run.target_entity_ids:
            return
        try:
            from homeassistant.helpers.event import async_track_state_change_event
        except ImportError:
            return
        if not callable(async_track_state_change_event):
            return

        @callback
        def _on_state_change(event: Any) -> None:
            data = getattr(event, "data", None) or {}
            eid = str(data.get("entity_id") or "")
            if not eid or eid not in run.target_entity_ids:
                return
            old_st = data.get("old_state")
            new_st = data.get("new_state")
            new_val = str(getattr(new_st, "state", "") or "").lower()
            old_val = str(getattr(old_st, "state", "") or "").lower()
            if new_val == "on":
                run.seen_on_entities.add(eid)
                return
            if new_val in ("off", "unavailable") and (
                eid in run.seen_on_entities
                or old_val == "on"
                or time.monotonic() >= run.startup_grace_until
            ):
                self._drop_light_from_run(run, eid)

        try:
            unsub = async_track_state_change_event(self.hass, list(run.target_entity_ids), _on_state_change)
            if callable(unsub):
                run.unsub_state_listener = unsub
        except Exception as err:
            _LOGGER.debug("Could not attach external-off listener for %s: %s", run.run_id, err)

    def _drop_light_from_run(self, run: _ActiveEffectRun, entity_id: str) -> None:
        """Remove a single externally-turned-off light from a run; cancel run when empty."""
        if entity_id in run.sequenced_entity_ids:
            run.sequenced_entity_ids.remove(entity_id)
        if entity_id in run.target_entity_ids:
            run.target_entity_ids.remove(entity_id)
        run.native_applied.pop(entity_id, None)
        if not run.target_entity_ids:
            if run.task is not None and not run.task.done():
                run.task.cancel()
            self._cleanup_run_listener(run)
            if self._active_runs.get(run.run_id) is run:
                self._active_runs.pop(run.run_id, None)
        self._schedule_save_active_runs()

    async def _async_sequence_loop(
        self,
        run: _ActiveEffectRun,
        seq_targets: list[dict[str, Any]],
        keyframes: list[dict[str, Any]],
        *,
        context: Any = None,
    ) -> None:
        """Background phased animation loop for wave/chase/breathe/flicker effects."""
        step = 1
        n_kf = len(keyframes)
        phased = run.motion in ("wave", "chase")
        states = getattr(self.hass, "states", None)
        try:
            while time.monotonic() < run.expires_at:
                hold_s = max(MIN_STEP_INTERVAL_S, float(keyframes[(step - 1) % n_kf].get("hold_s") or 3.5))
                await asyncio.sleep(hold_s)
                if time.monotonic() >= run.expires_at:
                    break
                active_targets: list[dict[str, Any]] = []
                for idx, target in enumerate(seq_targets):
                    eid = target["entity_id"]
                    if target.get("capability_tier") == "onoff":
                        continue
                    if eid not in run.sequenced_entity_ids:
                        continue
                    if run.respect_external_off and states is not None and hasattr(states, "get"):
                        live_st = states.get(eid)
                        live_val = str(getattr(live_st, "state", "") or "").lower() if live_st is not None else ""
                        if live_val == "on":
                            run.seen_on_entities.add(eid)
                        elif live_val in ("off", "unavailable") and (
                            eid in run.seen_on_entities or time.monotonic() >= run.startup_grace_until
                        ):
                            self._drop_light_from_run(run, eid)
                            continue
                    active_targets.append(target)
                    kf_idx = (step + idx) % n_kf if phased else step % n_kf
                    kf = keyframes[kf_idx]
                    payload = self._build_light_payload(target, kf, include_transition=True)
                    await self._async_call_light_service("turn_on", payload, context=context)
                if not active_targets:
                    break
                step += 1
        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOGGER.debug("Lighting effect loop %s stopped due to error: %s", run.run_id, err)
        finally:
            self._cleanup_run_listener(run)
            if not self._shutting_down and self._active_runs.get(run.run_id) is run:
                self._active_runs.pop(run.run_id, None)
                self._schedule_save_active_runs()

    async def _async_resolve_effect_spec(
        self,
        effect_id_or_preset: str,
        *,
        date_override: str | None = None,
    ) -> dict[str, Any] | None:
        key = str(effect_id_or_preset or "").strip()
        if not key:
            return None
        low = key.lower()
        if low == "seasonal_auto":
            return resolve_seasonal_lighting_theme(date_override)
        if low in LIGHTING_EFFECT_PRESETS:
            return dict(LIGHTING_EFFECT_PRESETS[low])
        stored = await self._async_load_effects()
        if key in stored:
            return dict(stored[key])
        for sid, sdata in stored.items():
            if sid.lower() == low or str(sdata.get("name") or "").strip().lower() == low:
                return dict(sdata)
        for pdata in LIGHTING_EFFECT_PRESETS.values():
            if str(pdata.get("name") or "").strip().lower() == low:
                return dict(pdata)
        return None

    # ------------------------------------------------------------------
    # Public Apply / Stop / Lifecycle API
    # ------------------------------------------------------------------

    async def async_apply_effect(
        self,
        effect_id_or_prompt: str,
        *,
        area_ids: list[str] | None = None,
        entity_ids: list[str] | None = None,
        engine_mode: str | None = None,
        native_effect_name: str | None = None,
        brightness_pct: int | None = None,
        speed: str | None = None,
        duration_minutes: float | None = None,
        seasonal_auto: bool = False,
        date_override: str | None = None,
        use_ai: bool = False,
        respect_external_off: bool = True,
        context: Any = None,
    ) -> dict[str, Any]:
        """Apply a preset, seasonal/holiday theme, saved effect, or 1-step dynamic prompt."""
        if _is_auth_active(self.hass) and context is None:
            return {"success": False, "error": "Caller context is required when Home Assistant auth is active."}

        caps = self.discover_lighting_capabilities()
        seasonal_info: dict[str, Any] | None = None
        if seasonal_auto or str(effect_id_or_prompt or "").strip().lower() == "seasonal_auto":
            effect_spec = resolve_seasonal_lighting_theme(date_override)
            seasonal_info = {
                "is_holiday": effect_spec["is_holiday"],
                "holiday_name": effect_spec["holiday_name"],
                "month_name": effect_spec["month_name"],
                "resolved_date": effect_spec["resolved_date"],
            }
        else:
            effect_spec = await self._async_resolve_effect_spec(effect_id_or_prompt, date_override=date_override)
            if effect_spec is None:
                if not str(effect_id_or_prompt or "").strip():
                    return {"success": False, "error": "Missing effect identifier, prompt, or seasonal_auto."}
                effect_spec = self.synthesize_effect_from_prompt(
                    effect_id_or_prompt,
                    target_area_ids=area_ids,
                    target_entity_ids=entity_ids,
                    speed=speed,
                    brightness_pct=brightness_pct,
                    engine_mode=engine_mode or "auto",
                    capabilities=caps,
                )
                if use_ai:
                    effect_spec = await self._async_try_local_llm_enrichment(effect_id_or_prompt, effect_spec)

        eff_areas = area_ids if area_ids else effect_spec.get("target_area_ids")
        eff_entities = entity_ids if entity_ids else effect_spec.get("target_entity_ids")
        targets = self._resolve_targets(eff_areas, eff_entities, caps)
        if not targets:
            return {
                "success": False,
                "error": "No available lights matched the requested target scope.",
                "applied_lights": [],
            }

        eff_engine = str(engine_mode or effect_spec.get("engine_mode") or "auto").strip().lower()
        if eff_engine not in _VALID_ENGINE_MODES:
            eff_engine = "auto"

        # Allow per-call brightness / speed overrides without mutating saved effect
        keyframes = [dict(kf) for kf in (effect_spec.get("keyframes") or [])]
        eff_speed = str(speed or effect_spec.get("speed") or "").strip().lower()
        if speed and eff_speed in _SPEED_TIMINGS:
            hold_s, trans_s = _SPEED_TIMINGS[eff_speed]
            for kf in keyframes:
                kf["hold_s"] = hold_s
                kf["transition_s"] = trans_s
        if brightness_pct is not None:
            try:
                bri_override = max(5, min(100, int(brightness_pct)))
                for kf in keyframes:
                    kf["brightness_pct"] = bri_override
            except (TypeError, ValueError):
                pass
        if not keyframes:
            keyframes = _build_keyframes_from_palette(
                effect_spec.get("palette") or ["#38bdf8", "#a855f7"],
                motion=str(effect_spec.get("motion") or "wave"),
                brightness_pct=int(effect_spec.get("brightness_pct") or DEFAULT_BRIGHTNESS_PCT),
            )

        target_eids = [t["entity_id"] for t in targets]
        self._cancel_overlapping_runs(set(target_eids))
        snapshots = self._snapshot_lights(targets)

        native_applied: dict[str, str] = {}
        seq_targets: list[dict[str, Any]] = []
        applied_lights: list[str] = []

        motion = str(effect_spec.get("motion") or "wave").lower()
        phased = motion in ("wave", "chase")

        # Step 0 applied immediately so caller gets truthful applied_lights telemetry
        for idx, target in enumerate(targets):
            eid = target["entity_id"]
            native_match: str | None = None
            if eff_engine in ("native", "auto") and (eff_engine == "native" or native_effect_name):
                native_match = self._match_native_effect(target, effect_spec, native_effect_name)

            if native_match:
                payload = self._build_light_payload(target, keyframes[0], native_effect=native_match, include_transition=False)
                if await self._async_call_light_service("turn_on", payload, context=context):
                    native_applied[eid] = native_match
                    applied_lights.append(eid)
            else:
                kf = keyframes[idx % len(keyframes)] if phased else keyframes[0]
                payload = self._build_light_payload(target, kf, include_transition=True)
                if await self._async_call_light_service("turn_on", payload, context=context):
                    seq_targets.append(target)
                    applied_lights.append(eid)

        if not applied_lights:
            return {
                "success": False,
                "error": "No light services succeeded for the targeted lights.",
                "applied_lights": [],
            }

        max_min = float(duration_minutes) if duration_minutes is not None else float(DEFAULT_MAX_RUN_MINUTES)
        max_min = max(1.0, min(float(DEFAULT_MAX_RUN_MINUTES * 4), max_min))
        now = time.monotonic()
        now_wall = time.time()
        run_id = f"fx_{uuid.uuid4().hex[:8]}"
        loop_flag = bool(effect_spec.get("loop", True))
        should_animate = (
            loop_flag
            and motion != "static"
            and len(keyframes) > 1
            and any(t.get("capability_tier") != "onoff" for t in seq_targets)
        )

        run = _ActiveEffectRun(
            run_id=run_id,
            effect_id=str(effect_spec.get("effect_id") or effect_spec.get("key") or "custom"),
            name=str(effect_spec.get("name") or "Lighting Effect"),
            target_entity_ids=list(applied_lights),
            native_applied=native_applied,
            sequenced_entity_ids=[t["entity_id"] for t in seq_targets],
            snapshots=snapshots,
            started_at=now_wall,
            expires_at=now + (max_min * 60.0),
            expires_at_wall=now_wall + (max_min * 60.0),
            motion=motion,
            engine_mode=eff_engine,
            keyframes=[dict(kf) for kf in keyframes],
            loop=loop_flag,
            respect_external_off=bool(respect_external_off),
            startup_grace_until=now + 2.5,
        )
        self._active_runs[run_id] = run
        self._attach_external_off_listener(run)
        await self._async_save_active_runs()

        if should_animate:
            bg_fn = getattr(self.hass, "async_create_background_task", None)
            coro = self._async_sequence_loop(run, seq_targets, keyframes, context=context)
            if callable(bg_fn):
                run.task = bg_fn(coro, name=f"otis_lighting_effect_{run_id}")
            else:
                run.task = asyncio.create_task(coro)

        resp: dict[str, Any] = {
            "success": True,
            "run_id": run_id,
            "effect_id": run.effect_id,
            "name": run.name,
            "motion": run.motion,
            "engine_mode": run.engine_mode,
            "applied_lights": applied_lights,
            "native_applied": native_applied,
            "sequenced_lights": [t["entity_id"] for t in seq_targets],
            "animated": should_animate,
        }
        if seasonal_info is not None:
            resp["seasonal_info"] = seasonal_info
        return resp

    async def async_stop_effect(
        self,
        *,
        run_id: str | None = None,
        entity_ids: list[str] | None = None,
        area_ids: list[str] | None = None,
        restore: bool = False,
        turn_off: bool = False,
        context: Any = None,
    ) -> dict[str, Any]:
        """Stop active lighting effect run(s), optionally restoring or turning lights off."""
        self._prune_finished_runs()
        target_runs: list[_ActiveEffectRun] = []
        filter_eids: set[str] = set()

        if run_id:
            found = self._active_runs.get(str(run_id).strip())
            if found:
                target_runs.append(found)
        elif entity_ids or area_ids:
            caps = self.discover_lighting_capabilities()
            filter_eids = {t["entity_id"] for t in self._resolve_targets(area_ids, entity_ids, caps)}
            if entity_ids:
                filter_eids.update(self._expand_entity_ids([str(e).strip() for e in entity_ids if str(e).strip()], caps))
            for run in self._active_runs.values():
                if filter_eids.intersection(run.target_entity_ids):
                    target_runs.append(run)
        else:
            target_runs = list(self._active_runs.values())

        if run_id and not target_runs:
            return {
                "success": False,
                "error": f"Active lighting effect run '{run_id}' was not found.",
                "stopped_runs": [],
                "restored_lights": [],
                "turned_off_lights": [],
            }

        stopped_ids: list[str] = []
        restored_lights: list[str] = []
        turned_off_lights: list[str] = []
        snapshots_to_restore: dict[str, dict[str, Any]] = {}
        eids_to_turn_off: list[str] = []

        for run in target_runs:
            if run.task is not None and not run.task.done():
                run.task.cancel()
                try:
                    await run.task
                except (asyncio.CancelledError, Exception):
                    pass
            self._cleanup_run_listener(run)
            self._active_runs.pop(run.run_id, None)
            stopped_ids.append(run.run_id)
            if turn_off:
                for eid in run.target_entity_ids:
                    if (not filter_eids or eid in filter_eids) and eid not in eids_to_turn_off:
                        eids_to_turn_off.append(eid)
            elif restore:
                snapshots_to_restore.update(run.snapshots)

        if turn_off:
            for eid in filter_eids:
                if eid not in eids_to_turn_off:
                    eids_to_turn_off.append(eid)
            for eid in eids_to_turn_off:
                if await self._async_call_light_service("turn_off", {"entity_id": eid}, context=context):
                    turned_off_lights.append(eid)
        elif restore and snapshots_to_restore:
            for eid, snap in snapshots_to_restore.items():
                if snap.get("state") != "on":
                    if await self._async_call_light_service("turn_off", {"entity_id": eid}, context=context):
                        restored_lights.append(eid)
                    continue
                payload: dict[str, Any] = {"entity_id": eid}
                if snap.get("supports_brightness") and snap.get("brightness") is not None:
                    payload["brightness"] = int(snap["brightness"])
                if snap.get("supports_native_effects") and snap.get("effect"):
                    payload["effect"] = str(snap["effect"])
                elif snap.get("supports_color") and snap.get("rgb_color"):
                    payload["rgb_color"] = [int(c) for c in snap["rgb_color"][:3]]
                elif snap.get("supports_color_temp") and snap.get("color_temp_kelvin"):
                    payload["color_temp_kelvin"] = int(snap["color_temp_kelvin"])
                if await self._async_call_light_service("turn_on", payload, context=context):
                    restored_lights.append(eid)

        if stopped_ids:
            await self._async_save_active_runs()

        return {
            "success": True,
            "stopped_runs": stopped_ids,
            "restored_lights": restored_lights,
            "turned_off_lights": turned_off_lights,
        }

    def stop(self) -> None:
        """Synchronously cancel all active animation tasks & listeners on unload/shutdown (preserving persisted runs)."""
        self._shutting_down = True
        if callable(self._unsub_ha_started):
            try:
                self._unsub_ha_started()
            except Exception:
                pass
        self._unsub_ha_started = None
        for run in list(self._active_runs.values()):
            if run.task is not None and not run.task.done():
                run.task.cancel()
            self._cleanup_run_listener(run)
        self._active_runs.clear()

    # ------------------------------------------------------------------
    # HA Scene & Script YAML Export
    # ------------------------------------------------------------------

    def export_ha_scene_yaml(
        self,
        effect: dict[str, Any],
        targets: list[dict[str, Any]] | None = None,
    ) -> str:
        """Export a static snapshot of keyframe 0 as a Home Assistant scene YAML block."""
        resolved = targets if targets is not None else self._resolve_targets(
            effect.get("target_area_ids"),
            effect.get("target_entity_ids"),
            self.discover_lighting_capabilities(),
        )
        keyframes = effect.get("keyframes") or _build_keyframes_from_palette(
            effect.get("palette") or ["#38bdf8", "#a855f7"],
            motion=str(effect.get("motion") or "wave"),
            brightness_pct=int(effect.get("brightness_pct") or DEFAULT_BRIGHTNESS_PCT),
        )
        entities_cfg: dict[str, Any] = {}
        phased = str(effect.get("motion") or "").lower() in ("wave", "chase")
        for idx, target in enumerate(resolved):
            kf = keyframes[idx % len(keyframes)] if phased else keyframes[0]
            payload = self._build_light_payload(target, kf, include_transition=False)
            payload.pop("entity_id", None)
            entities_cfg[target["entity_id"]] = {"state": "on", **payload}
        scene_doc = {
            "scene": [
                {
                    "id": effect.get("effect_id") or "otis_lighting_effect",
                    "name": f"Otis FX: {effect.get('name') or 'Custom Effect'}",
                    "entities": entities_cfg,
                }
            ]
        }
        return _yaml_dump(scene_doc)

    def export_ha_script_yaml(
        self,
        effect: dict[str, Any],
        targets: list[dict[str, Any]] | None = None,
    ) -> str:
        """Export a native Home Assistant script YAML invoking otis_ai.apply_lighting_effect."""
        resolved = targets if targets is not None else self._resolve_targets(
            effect.get("target_area_ids"),
            effect.get("target_entity_ids"),
            self.discover_lighting_capabilities(),
        )
        eff_id = str(effect.get("effect_id") or "otis_lighting_effect")
        data_block: dict[str, Any] = {
            "effect": eff_id,
            "engine_mode": str(effect.get("engine_mode") or "auto"),
            "brightness_pct": int(effect.get("brightness_pct") or DEFAULT_BRIGHTNESS_PCT),
            "speed": str(effect.get("speed") or "medium"),
        }
        if resolved:
            data_block["entity_ids"] = [t["entity_id"] for t in resolved]
        script_doc = {
            "script": {
                _slugify(f"otis_fx_{effect.get('name') or eff_id}"): {
                    "alias": f"Otis FX: {effect.get('name') or 'Custom Effect'}",
                    "icon": "mdi:creation",
                    "sequence": [
                        {
                            "action": "otis_ai.apply_lighting_effect",
                            "data": data_block,
                        }
                    ],
                }
            }
        }
        return _yaml_dump(script_doc)

    # ------------------------------------------------------------------
    # Summary (safe for capability_map & UI)
    # ------------------------------------------------------------------

    async def async_get_summary(self) -> dict[str, Any]:
        """Return lighting capabilities, presets, custom effects, and active runs."""
        self._prune_finished_runs()
        caps = self.discover_lighting_capabilities()
        custom_effects = await self.async_list_effects()
        presets_list = [
            {
                "key": p["key"],
                "effect_id": p["effect_id"],
                "name": p["name"],
                "description": p["description"],
                "motion": p["motion"],
                "palette": list(p["palette"]),
                "brightness_pct": p["brightness_pct"],
                "loop": p["loop"],
                "native_keywords": list(p["native_keywords"]),
                "ha_scene_yaml": self.export_ha_scene_yaml(p, []),
                "ha_script_yaml": self.export_ha_script_yaml(p, []),
            }
            for p in LIGHTING_EFFECT_PRESETS.values()
        ]
        seasonal_today = resolve_seasonal_lighting_theme()
        return {
            "capabilities": caps,
            "presets": presets_list,
            "custom_effects": custom_effects,
            "active_runs": [run.to_public_dict() for run in self._active_runs.values()],
            "seasonal_today": {
                "effect_id": "seasonal_auto",
                "name": seasonal_today["name"],
                "description": seasonal_today["description"],
                "motion": seasonal_today["motion"],
                "palette": list(seasonal_today["palette"]),
                "brightness_pct": seasonal_today["brightness_pct"],
                "is_holiday": seasonal_today["is_holiday"],
                "holiday_name": seasonal_today["holiday_name"],
                "month_name": seasonal_today["month_name"],
                "resolved_date": seasonal_today["resolved_date"],
            },
        }
