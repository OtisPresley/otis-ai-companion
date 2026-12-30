"""Smart Notification Broker & Pillow Banner Renderer for Otis AI Companion.

Renders theme-styled, high-DPI PNG notification banners (severity bar, custom vector-style
icon, room badge, headline metric, and optional camera snapshot overlay) into private
``.storage/otis_ai/media/notifications/`` storage and serves them strictly via an
authenticated ``HomeAssistantView`` and ``hass.http.async_sign_path(...)`` (100% HACS
compliant — zero ``/config/www`` writes and zero blocking event-loop I/O).
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import io
import logging
import os
import re
import time
from typing import Any

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
try:
    from homeassistant.components.http.auth import async_sign_path as _ha_async_sign_path
except ImportError:  # pragma: no cover - lightweight test stubs
    _ha_async_sign_path = None
from homeassistant.core import Context, HomeAssistant, callback
try:
    from homeassistant.const import EVENT_HOMEASSISTANT_STARTED as _HA_STARTED
    from homeassistant.const import EVENT_STATE_CHANGED as _HA_STATE_CHANGED
except ImportError:  # pragma: no cover - lightweight test stubs
    _HA_STARTED = "homeassistant_started"
    _HA_STATE_CHANGED = "state_changed"
from homeassistant.helpers import area_registry as ar
try:
    from homeassistant.helpers.event import async_call_later as _ha_async_call_later
except ImportError:  # pragma: no cover - lightweight test stubs
    _ha_async_call_later = None
try:
    from homeassistant.helpers import device_registry as dr, entity_registry as er
except ImportError:  # pragma: no cover - lightweight test stubs
    dr = None  # type: ignore[assignment]
    er = None  # type: ignore[assignment]

from .const import DOMAIN
from .theme_manager import PRESET_THEMES

EVENT_HOMEASSISTANT_STARTED = _HA_STARTED if isinstance(_HA_STARTED, str) else "homeassistant_started"
EVENT_STATE_CHANGED = _HA_STATE_CHANGED if isinstance(_HA_STATE_CHANGED, str) else "state_changed"

try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    HAS_PILLOW = True
except ImportError:  # pragma: no cover - HA Core bundles Pillow
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]
    ImageOps = None  # type: ignore[assignment]
    HAS_PILLOW = False

_LOGGER = logging.getLogger(__name__)

BANNER_WIDTH = 1200
BANNER_HEIGHT = 600
DEFAULT_MAX_BANNERS = 50
DEFAULT_RETENTION_HOURS = 48
DEFAULT_SIGNED_TTL_SECONDS = 86400
DEFAULT_DEDUP_SECONDS = 120
DEFAULT_SNOOZE_MINUTES = 30
DEFAULT_DASHBOARD_PATH = "command-center"
ACTION_PREFIX_DONE = "OTIS_DONE_"
ACTION_PREFIX_SNOOZE = "OTIS_SNOOZE_"
EVENT_MOBILE_APP_NOTIFICATION_ACTION = "mobile_app_notification_action"
_SAFE_FILENAME_RE = re.compile(r"^[a-zA-Z0-9._-]+$")
_ALLOWED_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_CRITICAL_SEVERITIES = frozenset({"critical", "emergency", "alert"})
_PERSIST_AUTO_SEVERITIES = frozenset({"warning", "high", "alert", "critical", "emergency"})
_QUIET_SUPPRESS_SEVERITIES = frozenset({"info", "low", "success", "resolved"})
_ADMIN_ONLY_ICONS = frozenset({"system", "backup", "update", "integration", "database", "automation", "wifi"})
_ACTIONABLE_ICONS = frozenset({"trash", "wrench", "pill", "bill", "pet"})
_NON_ACTIONABLE_ICONS = frozenset(
    {"system", "backup", "update", "integration", "database", "automation", "wifi", "weather", "camera"}
)
_REMINDER_TAG_RE = re.compile(r"(?:^|\n)\s*reminder\s*:\s*", re.I)
_APPLIANCE_DONE_RE = re.compile(
    r"\b(?:dryer|washer|washing\s+machine|dishwasher|laundry)\b.*\b(?:finished|done|complete|completed|ready)\b"
    r"|\b(?:finished|done|complete|completed|ready)\b.*\b(?:dryer|washer|washing\s+machine|dishwasher|laundry)\b",
    re.I,
)
_APPLIANCE_RUNNING_RE = re.compile(
    r"\b(?:dryer|washer|washing\s+machine|dishwasher|laundry)\b.*\b(?:running|started|starting|in\s+progress)\b",
    re.I,
)
_PASSIVE_EVENT_RE = re.compile(
    r"\b(?:holiday|birthday|anniversary|vacuum|is\s+now\s+running|started\s+running|stopped\s+running)\b",
    re.I,
)
_ACTION_VERB_RE = re.compile(
    r"\b(?:take\s+out|put\s+out|bring\s+in|feed|walk|pay|change\s+(?:the\s+)?|replace\s+(?:the\s+)?|"
    r"clean\s+(?:the\s+)?|water\s+(?:the\s+)?|unload|empty\s+(?:the\s+)?|pick\s+up|drop\s+off|"
    r"remember\s+to|don['’]t\s+forget|needs?\s+to\s+be|"
    r"time\s+to\s+(?:take|give|feed|change|replace|pay|clean|water|empty|unload))\b",
    re.I,
)
_SYSTEM_STUDIO_LINKS: dict[str, str] = {
    "system_logs": "/config/logs",
    "system_backups": "/config/backups",
    "system_updates": "/config/updates",
    "system_integrations": "/config/integrations",
    "system_automations": "/config/automation/dashboard",
}

# Severity visual styles: (accent_hex, badge_label)
SEVERITY_STYLES: dict[str, tuple[str, str]] = {
    "critical": ("#f43f5e", "CRITICAL"),
    "emergency": ("#f43f5e", "EMERGENCY"),
    "alert": ("#f43f5e", "ALERT"),
    "warning": ("#f59e0b", "WARNING"),
    "high": ("#f59e0b", "HIGH PRIORITY"),
    "success": ("#10b981", "RESOLVED"),
    "resolved": ("#10b981", "RESOLVED"),
    "info": ("#38bdf8", "INFO"),
    "low": ("#94a3b8", "NOTICE"),
}

# Default dark palette matching Otis Frost / Modern Dark
DEFAULT_PALETTE: dict[str, Any] = {
    "bg_top": "#090f1d",
    "bg_bottom": "#111b2e",
    "surface": "#162238",
    "border": "#283955",
    "primary": "#38bdf8",
    "accent": "#818cf8",
    "text": "#f8fafc",
    "muted": "#94a3b8",
    "dark_mode": True,
}

_FONT_BOLD_CANDIDATES: tuple[str, ...] = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
)
_FONT_REG_CANDIDATES: tuple[str, ...] = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
)

_ICON_ALIASES: dict[str, str] = {
    "smoke": "detector",
    "smoke_co": "detector",
    "co": "detector",
    "fire": "flame",
    "gas": "flame",
    "gas_detector": "flame",
    "leak": "drop",
    "leak_sensor": "drop",
    "water": "drop",
    "moisture": "drop",
    "lock": "lock",
    "security": "lock",
    "alarm": "lock",
    "door": "lock",
    "garage": "garage",
    "cover": "garage",
    "camera": "camera",
    "person": "camera",
    "motion": "camera",
    "perimeter": "camera",
    "climate": "dial",
    "thermostat": "dial",
    "temp": "dial",
    "temperature": "dial",
    "fan": "fan",
    "air": "fan",
    "purifier": "fan",
    "power": "bolt",
    "energy": "bolt",
    "ev": "bolt",
    "ev_charger": "bolt",
    "ups": "bolt",
    "battery": "bolt",
    "washer": "drum",
    "dryer": "drum",
    "dishwasher": "drum",
    "laundry": "drum",
    "appliance": "drum",
    "network": "wifi",
    "wifi": "wifi",
    "switch": "wifi",
    "ap": "wifi",
    "media": "speaker",
    "audio": "speaker",
    "music": "speaker",
    "calendar": "calendar",
    "event": "calendar",
    "reminder": "calendar",
    "schedule": "calendar",
    "appointment": "calendar",
    "trash": "trash",
    "garbage": "trash",
    "recycling": "trash",
    "bin": "trash",
    "maintenance": "wrench",
    "chore": "wrench",
    "filter": "wrench",
    "wrench": "wrench",
    "package": "package",
    "delivery": "package",
    "mail": "package",
    "pet": "pet",
    "dog": "pet",
    "cat": "pet",
    "pill": "pill",
    "medicine": "pill",
    "medication": "pill",
    "health": "pill",
    "bill": "bill",
    "payment": "bill",
    "finance": "bill",
    "weather": "weather",
    "storm": "weather",
    "rain": "weather",
    "pool": "pool",
    "spa": "pool",
    "system": "system",
    "logs": "system",
    "startup": "system",
    "backup": "backup",
    "snapshot": "backup",
    "update": "update",
    "upgrade": "update",
    "firmware": "update",
    "integration": "integration",
    "component": "integration",
    "database": "database",
    "recorder": "database",
    "automation": "automation",
    "script": "automation",
}

_MDI_ICON_MAP: dict[str, str] = {
    "calendar": "mdi:calendar",
    "trash": "mdi:trash-can",
    "wrench": "mdi:wrench",
    "package": "mdi:package-variant-closed",
    "pet": "mdi:paw",
    "pill": "mdi:pill",
    "bill": "mdi:receipt-text",
    "weather": "mdi:weather-partly-cloudy",
    "pool": "mdi:pool",
    "detector": "mdi:smoke-detector",
    "flame": "mdi:fire",
    "drop": "mdi:water-alert",
    "garage": "mdi:garage",
    "lock": "mdi:lock",
    "camera": "mdi:cctv",
    "drum": "mdi:washing-machine",
    "dial": "mdi:thermostat",
    "fan": "mdi:fan",
    "bolt": "mdi:lightning-bolt",
    "wifi": "mdi:wifi",
    "speaker": "mdi:speaker",
    "bell": "mdi:bell-ring",
    "system": "mdi:home-assistant",
    "backup": "mdi:backup-restore",
    "update": "mdi:package-up",
    "integration": "mdi:puzzle-outline",
    "database": "mdi:database-alert",
    "automation": "mdi:robot-outline",
}

_MONTH_NAME_MAP: dict[str, int] = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}
_CALENDAR_DATE_TEXT_RE = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+(\d{1,2})\b",
    re.I,
)

# Ordered smart inference rules: (regex_pattern, icon, category_label, studio_key)
_SMART_TOPIC_RULES: tuple[tuple[re.Pattern[str], str, str, str], ...] = (
    (re.compile(r"\b(?:smoke|carbon\s+monoxide|co\s+alarm|co\s+detected)\b", re.I), "detector", "LIFE SAFETY", "security"),
    (re.compile(r"\b(?:fire|flame|gas\s+leak|natural\s+gas|propane)\b", re.I), "flame", "LIFE SAFETY", "security"),
    (re.compile(r"\b(?:water\s+leak|leak\s+detected|flood|flooding|sump|moisture)\b", re.I), "drop", "WATER ALERT", "security"),
    (re.compile(r"\b(?:trash|garbage|recycl(?:ing|e)|compost|curb|bin\s+day|waste\s+pickup)\b", re.I), "trash", "TRASH & RECYCLING", "calendar"),
    (re.compile(r"\b(?:package|deliver(?:y|ed)|amazon|ups|fedex|usps|courier|mail\s+arrived|parcel)\b", re.I), "package", "DELIVERY", "security"),
    (re.compile(r"\b(?:vet|grooming|heartworm|flea|litter\s+box|walk\s+the\s+dog|feed\s+the|pet|dog|cat|puppy|kitten)\b", re.I), "pet", "PET CARE", "calendar"),
    (re.compile(r"\b(?:medication|medicine|prescription|pharmacy|pill|vitamin|refill|dose|dosage|insulin|inhaler)\b", re.I), "pill", "HEALTH & CARE", "calendar"),
    (re.compile(r"\b(?:bill|invoice|payment|mortgage|rent\s+due|property\s+tax|tax\s+due|subscription|renewal|auto-?pay)\b", re.I), "bill", "BILLING", "calendar"),
    (re.compile(r"\b(?:hvac\s+filter|air\s+filter|water\s+filter|filter\s+change|salt\s+level|softener|maintenance|mow|lawn|fertilize|oil\s+change|service\s+due|clean\s+the|chore|descale|replace\s+filter)\b", re.I), "wrench", "MAINTENANCE", "calendar"),
    (re.compile(r"\b(?:appointment|meeting|calendar|birthday|anniversary|flight|travel|school|soccer|practice|recital|reservation|reminder|holiday|event|doctor|dentist|orthodontist|checkup|clinic)\b", re.I), "calendar", "CALENDAR", "calendar"),
    (re.compile(r"\b(?:pool|hot\s+tub|spa|chlorine|skimmer|pool\s+pump|pool\s+heater)\b", re.I), "pool", "POOL & SPA", "climate"),
    (re.compile(r"\b(?:tornado|hurricane|severe\s+storm|thunderstorm|hail|freeze\s+warning|frost|blizzard|snow|rain|wind\s+advisory|heat\s+advisory|weather|forecast)\b", re.I), "weather", "WEATHER", "climate"),
    (re.compile(r"\b(?:garage\s+door|garage|gate|blinds|shades|curtains|cover)\b", re.I), "garage", "ACCESS", "security"),
    (re.compile(r"\b(?:lock|locked|unlocked|deadbolt|front\s+door|back\s+door|side\s+door|patio\s+door|alarm|armed|disarmed|intruder|burglar|security)\b", re.I), "lock", "SECURITY", "security"),
    (re.compile(r"\b(?:camera|doorbell|motion|person\s+detected|vehicle|driveway|porch|yard|perimeter|visitor)\b", re.I), "camera", "PERIMETER", "security"),
    (re.compile(r"\b(?:washer|washing\s+machine|dryer|dishwasher|laundry|oven|stove|fridge|refrigerator|freezer|espresso|coffee\s+maker)\b", re.I), "drum", "APPLIANCE", "home"),
    (re.compile(r"\b(?:thermostat|hvac|furnace|air\s+condition|temperature|heating|cooling|heat\s+pump)\b", re.I), "dial", "CLIMATE", "climate"),
    (re.compile(r"\b(?:air\s+purifier|air\s+quality|aqi|co2|humidity|humidifier|dehumidifier|fan)\b", re.I), "fan", "AIR QUALITY", "climate"),
    (re.compile(r"\b(?:ev\s+charg|charger|electric\s+vehicle|solar|battery|power\s+outage|outage|ups|grid|tariff|kwh|energy|watt|peak\s+rate)\b", re.I), "bolt", "ENERGY", "energy"),
    (re.compile(r"\b(?:wi-?fi|network|internet|router|switch|access\s+point|wan|isp|offline|dns|nas|server)\b", re.I), "wifi", "NETWORK", "home"),
    (re.compile(r"\b(?:backup|snapshot)\b", re.I), "backup", "BACKUP", "system_backups"),
    (re.compile(r"\b(?:update\s+available|pending\s+update|firmware\s+update|core\s+update|supervisor\s+update|os\s+update|hacs\s+update|new\s+release)\b", re.I), "update", "UPDATES", "system_updates"),
    (re.compile(r"\b(?:recorder|sqlite|database)\b.*\b(?:error|corrupt|locked|purge|warning|slow|full|failed)\b|\b(?:error|corrupt|locked|failed)\b.*\b(?:recorder|sqlite|database)\b", re.I), "database", "RECORDER", "system_logs"),
    (re.compile(r"\b(?:automation|script)\b.*\b(?:error|fail(?:ed|ure)?|exception|traceback|stopped)\b|\b(?:error|fail(?:ed|ure)?)\b.*\b(?:automation|script)\b", re.I), "automation", "AUTOMATION", "system_automations"),
    (re.compile(r"\b(?:integration|config\s+entry|platform\s+error|failed\s+to\s+(?:setup|load|set\s+up)|setup\s+failed)\b", re.I), "integration", "INTEGRATION", "system_integrations"),
    (re.compile(r"\b(?:home\s+assistant\s+started|system\s+log|traceback|unhandled\s+exception|core\s+restarted|ha\s+started)\b", re.I), "system", "SYSTEM", "system_logs"),
    (re.compile(r"\b(?:music|audio|speaker|sonos|spotify|media\s+player|soundbar|tv|apple\s+tv|home\s+theater|cinema)\b", re.I), "speaker", "MEDIA", "media"),
)

_CRITICAL_TEXT_RE = re.compile(
    r"\b(?:smoke\s+detect|carbon\s+monoxide|fire\s+detect|gas\s+leak|water\s+leak|flood|intruder|burglar|alarm\s+triggered|emergency|tornado\s+warning)\b",
    re.I,
)
_WARNING_TEXT_RE = re.compile(
    r"\b(?:left\s+open|still\s+open|unlocked|offline|disconnected|low\s+battery|overdue|failed|error|freeze|frost|storm\s+warning|severe|high\s+temp|high\s+humidity|unresponsive)\b",
    re.I,
)
_SUCCESS_TEXT_RE = re.compile(
    r"\b(?:finished|complete|completed|done|restored|back\s+online|fully\s+charged|resolved|cleared|all\s+clear)\b",
    re.I,
)
_CAMERA_TRIGGER_RE = re.compile(
    r"\b(?:camera|doorbell|motion|person|vehicle|package|deliver(?:y|ed)|driveway|porch|yard|front\s+door|back\s+door|garage|perimeter|visitor|intruder|arrived)\b",
    re.I,
)
_METRIC_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(\$[0-9]{1,6}(?:,[0-9]{3})*(?:\.[0-9]{2})?)"), "AMOUNT"),
    (re.compile(r"\b(\d{1,2}:\d{2}\s*(?:AM|PM|am|pm))\b"), "TIME"),
    (re.compile(r"\b(-?\d{1,3}(?:\.\d)?\s*°\s*[FCfc])\b"), "TEMPERATURE"),
    (re.compile(r"\b(\d{1,3}(?:\.\d)?\s*%)"), "LEVEL"),
    (re.compile(r"\b(\d{1,4}(?:\.\d)?\s*(?:kW|kWh|W|ppm|dB))\b"), "READING"),
    (re.compile(r"\b(\d{1,3}\s*(?:min|mins|minutes|hr|hrs|hours))\b", re.I), "DURATION"),
)


@dataclass(slots=True)
class NotificationBannerSpec:
    """Parameters describing a single rendered notification banner."""

    title: str
    message: str = ""
    severity: str = "info"
    icon: str = "bell"
    room: str | None = None
    metric: str | None = None
    metric_label: str | None = None
    theme: str | None = None
    tag: str | None = None
    timestamp: str | None = None
    category: str | None = None
    calendar_date: tuple[str, str, str] | None = None
    snapshot_bytes: bytes | None = None
    camera_entity_id: str | None = None


def _hex_to_rgb(color: str, fallback: tuple[int, int, int] = (56, 189, 248)) -> tuple[int, int, int]:
    """Parse a #RGB or #RRGGBB hex string into an (R, G, B) tuple."""
    raw = str(color or "").strip().lstrip("#")
    if len(raw) == 3 and all(c in "0123456789abcdefABCDEF" for c in raw):
        raw = "".join(c * 2 for c in raw)
    if len(raw) == 6 and all(c in "0123456789abcdefABCDEF" for c in raw):
        return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))
    return fallback


def _blend(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    """Linearly interpolate between two RGB colors."""
    t = max(0.0, min(1.0, float(t)))
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * t)),
        int(round(c1[1] + (c2[1] - c1[1]) * t)),
        int(round(c1[2] + (c2[2] - c1[2]) * t)),
    )


def resolve_theme_palette(theme_name: str | None = None, theme_manager: Any = None) -> dict[str, Any]:
    """Resolve banner colors from an Otis theme preset (or default dark palette)."""
    palette = dict(DEFAULT_PALETTE)
    if not theme_name:
        return palette

    key = str(theme_name).strip().lower()
    preset = PRESET_THEMES.get(key)
    if not preset:
        # Match by slugified prefix/name (e.g. "otis_generate_sunset_amber" -> "sunset_amber")
        for pkey, pdata in PRESET_THEMES.items():
            pname = str(pdata.get("name") or "").lower().replace(" ", "_")
            if key == pkey or key.endswith(f"_{pkey}") or pkey in key or (pname and pname in key):
                preset = pdata
                break
    if not preset and theme_manager is not None:
        custom_themes = getattr(theme_manager, "_custom_themes", None) or {}
        if isinstance(custom_themes, dict):
            preset = custom_themes.get(theme_name) or custom_themes.get(key)

    if isinstance(preset, dict):
        preview = preset.get("preview") if isinstance(preset.get("preview"), dict) else {}
        tvars = preset.get("vars") if isinstance(preset.get("vars"), dict) else {}
        dark_mode = bool(preset.get("dark_mode", True))
        bg = preview.get("background") or tvars.get("primary-background-color") or palette["bg_top"]
        card = preview.get("card_bg") or tvars.get("card-background-color") or palette["surface"]
        primary = preview.get("primary") or tvars.get("primary-color") or palette["primary"]
        accent = preview.get("accent") or tvars.get("accent-color") or palette["accent"]
        text = preview.get("text") or tvars.get("primary-text-color") or ("#f8fafc" if dark_mode else "#0f172a")
        muted = tvars.get("secondary-text-color") or ("#94a3b8" if dark_mode else "#475569")
        bg_rgb = _hex_to_rgb(bg, (9, 15, 29))
        card_rgb = _hex_to_rgb(card, (22, 34, 56))
        border_rgb = _blend(card_rgb, (255, 255, 255) if dark_mode else (0, 0, 0), 0.16)
        palette.update({
            "bg_top": f"#{bg_rgb[0]:02x}{bg_rgb[1]:02x}{bg_rgb[2]:02x}",
            "bg_bottom": f"#{card_rgb[0]:02x}{card_rgb[1]:02x}{card_rgb[2]:02x}",
            "surface": f"#{card_rgb[0]:02x}{card_rgb[1]:02x}{card_rgb[2]:02x}",
            "border": f"#{border_rgb[0]:02x}{border_rgb[1]:02x}{border_rgb[2]:02x}",
            "primary": primary,
            "accent": accent,
            "text": text,
            "muted": muted,
            "dark_mode": dark_mode,
        })
    return palette


def _load_font(size: int, *, bold: bool = False) -> Any:
    """Load a crisp TrueType font if available, falling back to Pillow's default font."""
    candidates = _FONT_BOLD_CANDIDATES if bold else _FONT_REG_CANDIDATES
    for path in candidates:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # pragma: no cover - Pillow < 10
        return ImageFont.load_default()


def _wrap_text(draw: Any, text: str, font: Any, max_width: int, max_lines: int) -> list[str]:
    """Word-wrap text to fit within ``max_width`` pixels and at most ``max_lines`` lines."""
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return []
    words = cleaned.split(" ")
    lines: list[str] = []
    current = ""

    def _text_w(s: str) -> float:
        bbox = draw.textbbox((0, 0), s, font=font)
        return float(bbox[2] - bbox[0])

    for word in words:
        candidate = f"{current} {word}".strip()
        if not current or _text_w(candidate) <= max_width:
            current = candidate
        else:
            lines.append(current)
            if len(lines) >= max_lines:
                break
            current = word
    if current and len(lines) < max_lines:
        lines.append(current)

    # Truncate final line with ellipsis if original text overflowed
    joined = " ".join(lines)
    if len(joined) < len(cleaned) and lines:
        last = lines[-1]
        while len(last) > 3 and _text_w(f"{last}...") > max_width:
            last = last[:-1].rstrip()
        lines[-1] = f"{last}..."
    return lines


def _draw_archetype_icon(
    draw: Any,
    cx: int,
    cy: int,
    radius: int,
    icon_name: str,
    accent_rgb: tuple[int, int, int],
    soft_rgb: tuple[int, int, int],
) -> None:
    """Draw a crisp geometric archetype icon inside the notification badge."""
    key = _ICON_ALIASES.get(str(icon_name or "").strip().lower(), str(icon_name or "bell").strip().lower())
    r = radius
    lw = max(3, r // 9)

    # Outer circular badge background + ring
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=soft_rgb, outline=accent_rgb, width=3)

    if key == "detector":
        draw.ellipse((cx - int(r * 0.52), cy - int(r * 0.52), cx + int(r * 0.52), cy + int(r * 0.52)), outline=accent_rgb, width=lw)
        draw.ellipse((cx - int(r * 0.2), cy - int(r * 0.2), cx + int(r * 0.2), cy + int(r * 0.2)), fill=accent_rgb)
    elif key == "drop":
        pts = [(cx, cy - int(r * 0.58)), (cx + int(r * 0.42), cy + int(r * 0.12)), (cx, cy + int(r * 0.56)), (cx - int(r * 0.42), cy + int(r * 0.12))]
        draw.polygon(pts, fill=accent_rgb)
    elif key == "flame":
        pts = [
            (cx, cy - int(r * 0.58)),
            (cx + int(r * 0.42), cy + int(r * 0.05)),
            (cx + int(r * 0.26), cy + int(r * 0.54)),
            (cx - int(r * 0.26), cy + int(r * 0.54)),
            (cx - int(r * 0.42), cy + int(r * 0.05)),
        ]
        draw.polygon(pts, outline=accent_rgb, fill=soft_rgb)
        draw.polygon(pts, outline=accent_rgb)
        draw.ellipse((cx - int(r * 0.16), cy + int(r * 0.06), cx + int(r * 0.16), cy + int(r * 0.42)), fill=accent_rgb)
    elif key == "lock":
        draw.arc((cx - int(r * 0.28), cy - int(r * 0.54), cx + int(r * 0.28), cy + int(r * 0.06)), 180, 0, fill=accent_rgb, width=lw)
        draw.rounded_rectangle(
            (cx - int(r * 0.42), cy - int(r * 0.12), cx + int(r * 0.42), cy + int(r * 0.48)),
            radius=6,
            outline=accent_rgb,
            width=lw,
        )
        draw.ellipse((cx - 5, cy + int(r * 0.12), cx + 5, cy + int(r * 0.26)), fill=accent_rgb)
    elif key == "garage":
        roof = [(cx - int(r * 0.5), cy - int(r * 0.06)), (cx, cy - int(r * 0.52)), (cx + int(r * 0.5), cy - int(r * 0.06))]
        draw.line(roof, fill=accent_rgb, width=lw)
        draw.rectangle((cx - int(r * 0.4), cy - int(r * 0.04), cx + int(r * 0.4), cy + int(r * 0.46)), outline=accent_rgb, width=lw)
        draw.line((cx - int(r * 0.34), cy + int(r * 0.14), cx + int(r * 0.34), cy + int(r * 0.14)), fill=accent_rgb, width=max(2, lw - 1))
        draw.line((cx - int(r * 0.34), cy + int(r * 0.3), cx + int(r * 0.34), cy + int(r * 0.3)), fill=accent_rgb, width=max(2, lw - 1))
    elif key == "camera":
        draw.rounded_rectangle(
            (cx - int(r * 0.48), cy - int(r * 0.3), cx + int(r * 0.48), cy + int(r * 0.36)),
            radius=8,
            outline=accent_rgb,
            width=lw,
        )
        draw.ellipse((cx - int(r * 0.2), cy - int(r * 0.16), cx + int(r * 0.2), cy + int(r * 0.24)), outline=accent_rgb, width=lw)
        draw.ellipse((cx - 5, cy - 1, cx + 5, cy + 9), fill=accent_rgb)
    elif key == "dial":
        draw.ellipse((cx - int(r * 0.5), cy - int(r * 0.5), cx + int(r * 0.5), cy + int(r * 0.5)), outline=accent_rgb, width=lw)
        draw.line((cx, cy, cx + int(r * 0.28), cy - int(r * 0.28)), fill=accent_rgb, width=lw)
        draw.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), fill=accent_rgb)
    elif key == "bolt":
        pts = [
            (cx + int(r * 0.08), cy - int(r * 0.56)),
            (cx - int(r * 0.34), cy + int(r * 0.06)),
            (cx - int(r * 0.02), cy + int(r * 0.06)),
            (cx - int(r * 0.12), cy + int(r * 0.56)),
            (cx + int(r * 0.36), cy - int(r * 0.08)),
            (cx + int(r * 0.04), cy - int(r * 0.08)),
        ]
        draw.polygon(pts, fill=accent_rgb)
    elif key == "drum":
        draw.rounded_rectangle(
            (cx - int(r * 0.42), cy - int(r * 0.48), cx + int(r * 0.42), cy + int(r * 0.48)),
            radius=8,
            outline=accent_rgb,
            width=lw,
        )
        draw.ellipse((cx - int(r * 0.24), cy - int(r * 0.12), cx + int(r * 0.24), cy + int(r * 0.36)), outline=accent_rgb, width=lw)
    elif key == "wifi":
        for scale in (0.56, 0.38, 0.22):
            rr = int(r * scale)
            draw.arc((cx - rr, cy - rr + int(r * 0.18), cx + rr, cy + rr + int(r * 0.18)), 215, 325, fill=accent_rgb, width=lw)
        draw.ellipse((cx - 5, cy + int(r * 0.26), cx + 5, cy + int(r * 0.36)), fill=accent_rgb)
    elif key == "speaker":
        pts = [
            (cx - int(r * 0.42), cy - int(r * 0.14)),
            (cx - int(r * 0.18), cy - int(r * 0.14)),
            (cx + int(r * 0.08), cy - int(r * 0.38)),
            (cx + int(r * 0.08), cy + int(r * 0.38)),
            (cx - int(r * 0.18), cy + int(r * 0.14)),
            (cx - int(r * 0.42), cy + int(r * 0.14)),
        ]
        draw.polygon(pts, fill=accent_rgb)
        draw.arc((cx + int(r * 0.02), cy - int(r * 0.28), cx + int(r * 0.44), cy + int(r * 0.28)), 305, 55, fill=accent_rgb, width=lw)
    elif key == "calendar":
        draw.rounded_rectangle(
            (cx - int(r * 0.44), cy - int(r * 0.34), cx + int(r * 0.44), cy + int(r * 0.46)),
            radius=6,
            outline=accent_rgb,
            width=lw,
        )
        draw.line((cx - int(r * 0.42), cy - int(r * 0.1), cx + int(r * 0.42), cy - int(r * 0.1)), fill=accent_rgb, width=lw)
        draw.line((cx - int(r * 0.22), cy - int(r * 0.48), cx - int(r * 0.22), cy - int(r * 0.24)), fill=accent_rgb, width=lw)
        draw.line((cx + int(r * 0.22), cy - int(r * 0.48), cx + int(r * 0.22), cy - int(r * 0.24)), fill=accent_rgb, width=lw)
        for dx in (-0.22, 0.0, 0.22):
            for dy in (0.08, 0.28):
                draw.ellipse((cx + int(r * dx) - 4, cy + int(r * dy) - 4, cx + int(r * dx) + 4, cy + int(r * dy) + 4), fill=accent_rgb)
    elif key == "trash":
        draw.line((cx - int(r * 0.42), cy - int(r * 0.3), cx + int(r * 0.42), cy - int(r * 0.3)), fill=accent_rgb, width=lw)
        draw.line((cx - int(r * 0.16), cy - int(r * 0.44), cx + int(r * 0.16), cy - int(r * 0.44)), fill=accent_rgb, width=lw)
        bin_pts = [
            (cx - int(r * 0.34), cy - int(r * 0.26)),
            (cx + int(r * 0.34), cy - int(r * 0.26)),
            (cx + int(r * 0.26), cy + int(r * 0.46)),
            (cx - int(r * 0.26), cy + int(r * 0.46)),
        ]
        draw.polygon(bin_pts, outline=accent_rgb)
        for dx in (-0.12, 0.0, 0.12):
            draw.line((cx + int(r * dx), cy - int(r * 0.1), cx + int(r * dx), cy + int(r * 0.34)), fill=accent_rgb, width=max(2, lw - 1))
    elif key == "wrench":
        draw.line((cx - int(r * 0.36), cy + int(r * 0.36), cx + int(r * 0.18), cy - int(r * 0.18)), fill=accent_rgb, width=lw + 2)
        draw.arc((cx - int(r * 0.02), cy - int(r * 0.52), cx + int(r * 0.52), cy + int(r * 0.02)), 30, 300, fill=accent_rgb, width=lw)
        draw.ellipse((cx - int(r * 0.44), cy + int(r * 0.24), cx - int(r * 0.24), cy + int(r * 0.44)), fill=accent_rgb)
    elif key == "package":
        draw.rounded_rectangle(
            (cx - int(r * 0.44), cy - int(r * 0.34), cx + int(r * 0.44), cy + int(r * 0.44)),
            radius=6,
            outline=accent_rgb,
            width=lw,
        )
        draw.line((cx - int(r * 0.42), cy - int(r * 0.06), cx + int(r * 0.42), cy - int(r * 0.06)), fill=accent_rgb, width=lw)
        draw.line((cx, cy - int(r * 0.34), cx, cy + int(r * 0.08)), fill=accent_rgb, width=lw)
    elif key == "pet":
        draw.ellipse((cx - int(r * 0.26), cy + int(r * 0.02), cx + int(r * 0.26), cy + int(r * 0.42)), fill=accent_rgb)
        for dx, dy in ((-0.32, -0.06), (-0.12, -0.26), (0.12, -0.26), (0.32, -0.06)):
            draw.ellipse((cx + int(r * dx) - 7, cy + int(r * dy) - 8, cx + int(r * dx) + 7, cy + int(r * dy) + 8), fill=accent_rgb)
    elif key == "pill":
        draw.rounded_rectangle((cx - int(r * 0.14), cy - int(r * 0.42), cx + int(r * 0.14), cy + int(r * 0.42)), radius=4, fill=accent_rgb)
        draw.rounded_rectangle((cx - int(r * 0.42), cy - int(r * 0.14), cx + int(r * 0.42), cy + int(r * 0.14)), radius=4, fill=accent_rgb)
    elif key == "bill":
        draw.rounded_rectangle(
            (cx - int(r * 0.36), cy - int(r * 0.46), cx + int(r * 0.36), cy + int(r * 0.46)),
            radius=6,
            outline=accent_rgb,
            width=lw,
        )
        for dy in (-0.2, 0.0, 0.2):
            draw.line((cx - int(r * 0.2), cy + int(r * dy), cx + int(r * 0.2), cy + int(r * dy)), fill=accent_rgb, width=max(2, lw - 1))
    elif key == "weather":
        draw.ellipse((cx - int(r * 0.42), cy - int(r * 0.42), cx - int(r * 0.02), cy - int(r * 0.02)), outline=accent_rgb, width=lw)
        draw.rounded_rectangle(
            (cx - int(r * 0.26), cy - int(r * 0.04), cx + int(r * 0.46), cy + int(r * 0.36)),
            radius=14,
            fill=accent_rgb,
        )
    elif key == "pool":
        for dy in (-0.2, 0.06, 0.3):
            draw.arc((cx - int(r * 0.46), cy + int(r * dy) - 10, cx, cy + int(r * dy) + 10), 180, 360, fill=accent_rgb, width=lw)
            draw.arc((cx, cy + int(r * dy) - 10, cx + int(r * 0.46), cy + int(r * dy) + 10), 0, 180, fill=accent_rgb, width=lw)
    elif key == "system":
        draw.rounded_rectangle((cx - int(r * 0.44), cy - int(r * 0.38), cx + int(r * 0.44), cy + int(r * 0.24)), radius=8, outline=accent_rgb, width=lw)
        draw.line((cx - int(r * 0.2), cy + int(r * 0.42), cx + int(r * 0.2), cy + int(r * 0.42)), fill=accent_rgb, width=lw)
        draw.line((cx, cy + int(r * 0.24), cx, cy + int(r * 0.42)), fill=accent_rgb, width=lw)
        draw.line((cx - int(r * 0.24), cy - int(r * 0.08), cx - int(r * 0.06), cy + int(r * 0.04)), fill=accent_rgb, width=lw)
        draw.line((cx - int(r * 0.06), cy + int(r * 0.04), cx + int(r * 0.22), cy - int(r * 0.16)), fill=accent_rgb, width=lw)
    elif key == "backup":
        draw.arc((cx - int(r * 0.42), cy - int(r * 0.42), cx + int(r * 0.42), cy + int(r * 0.42)), 40, 320, fill=accent_rgb, width=lw)
        draw.line((cx, cy - int(r * 0.22), cx, cy + int(r * 0.04)), fill=accent_rgb, width=lw)
        draw.line((cx, cy + int(r * 0.04), cx + int(r * 0.18), cy + int(r * 0.14)), fill=accent_rgb, width=lw)
    elif key == "update":
        draw.line((cx, cy - int(r * 0.42), cx, cy + int(r * 0.22)), fill=accent_rgb, width=lw)
        draw.line((cx - int(r * 0.24), cy - int(r * 0.18), cx, cy - int(r * 0.42)), fill=accent_rgb, width=lw)
        draw.line((cx + int(r * 0.24), cy - int(r * 0.18), cx, cy - int(r * 0.42)), fill=accent_rgb, width=lw)
        draw.line((cx - int(r * 0.36), cy + int(r * 0.38), cx + int(r * 0.36), cy + int(r * 0.38)), fill=accent_rgb, width=lw)
    elif key == "database":
        draw.ellipse((cx - int(r * 0.38), cy - int(r * 0.44), cx + int(r * 0.38), cy - int(r * 0.16)), outline=accent_rgb, width=lw)
        draw.line((cx - int(r * 0.38), cy - int(r * 0.30), cx - int(r * 0.38), cy + int(r * 0.30)), fill=accent_rgb, width=lw)
        draw.line((cx + int(r * 0.38), cy - int(r * 0.30), cx + int(r * 0.38), cy + int(r * 0.30)), fill=accent_rgb, width=lw)
        draw.arc((cx - int(r * 0.38), cy + int(r * 0.16), cx + int(r * 0.38), cy + int(r * 0.44)), 0, 180, fill=accent_rgb, width=lw)
    elif key == "integration":
        draw.rounded_rectangle((cx - int(r * 0.38), cy - int(r * 0.38), cx + int(r * 0.38), cy + int(r * 0.38)), radius=10, outline=accent_rgb, width=lw)
        draw.ellipse((cx - 8, cy - 8, cx + 8, cy + 8), fill=accent_rgb)
    elif key == "automation":
        draw.rounded_rectangle((cx - int(r * 0.36), cy - int(r * 0.26), cx + int(r * 0.36), cy + int(r * 0.36)), radius=10, outline=accent_rgb, width=lw)
        draw.line((cx, cy - int(r * 0.44), cx, cy - int(r * 0.26)), fill=accent_rgb, width=lw)
        draw.ellipse((cx - int(r * 0.18), cy - int(r * 0.06), cx - int(r * 0.06), cy + int(r * 0.06)), fill=accent_rgb)
        draw.ellipse((cx + int(r * 0.06), cy - int(r * 0.06), cx + int(r * 0.18), cy + int(r * 0.06)), fill=accent_rgb)
    else:
        # Default notification bell
        draw.arc((cx - int(r * 0.34), cy - int(r * 0.46), cx + int(r * 0.34), cy + int(r * 0.22)), 180, 0, fill=accent_rgb, width=lw)
        draw.line((cx - int(r * 0.34), cy - int(r * 0.12), cx - int(r * 0.42), cy + int(r * 0.28)), fill=accent_rgb, width=lw)
        draw.line((cx + int(r * 0.34), cy - int(r * 0.12), cx + int(r * 0.42), cy + int(r * 0.28)), fill=accent_rgb, width=lw)
        draw.line((cx - int(r * 0.46), cy + int(r * 0.28), cx + int(r * 0.46), cy + int(r * 0.28)), fill=accent_rgb, width=lw)
        draw.ellipse((cx - 6, cy + int(r * 0.34), cx + 6, cy + int(r * 0.46)), fill=accent_rgb)


def _derive_banner_headline(spec: NotificationBannerSpec) -> str:
    """Derive a concise, creative 2-5 word visual kicker without echoing the full notification message."""
    sev = str(spec.severity or "info").lower()
    raw_icon = str(spec.icon or "bell").strip().lower()
    icon = _ICON_ALIASES.get(raw_icon, raw_icon)
    title_raw = str(spec.title or "").strip()
    title_low = title_raw.lower()

    if "alarm pending" in title_low:
        return "ENTRY DELAY · DISARM"
    if "alarm triggered" in title_low or ((raw_icon == "alarm" or "alarm" in title_low) and sev in ("critical", "emergency")):
        return "SECURITY BREACH"
    if icon in ("detector", "flame") or "smoke" in title_low or "carbon monoxide" in title_low:
        return "LIFE SAFETY ALERT"
    if icon == "drop" or "water leak" in title_low or "flood" in title_low:
        return "MOISTURE DETECTED"
    if icon == "package" or "delivery" in title_low or "package" in title_low:
        return "DELIVERY ARRIVED"
    if icon == "camera" or "doorbell" in title_low:
        return "PERIMETER ACTIVITY"
    if icon == "lock" and ("disarmed" in title_low or "unlocked" in title_low):
        return "ACCESS UPDATE"
    if icon == "lock":
        return "DOOR SECURITY"
    if icon == "drum" and ("done" in title_low or "complete" in title_low or "finished" in title_low):
        return "CYCLE COMPLETE"
    if raw_icon == "battery" or "battery" in title_low:
        return "POWER ATTENTION"
    if icon == "update" or "update available" in title_low:
        return "SYSTEM UPDATE"
    if icon == "backup":
        return "BACKUP STATUS"
    if icon == "calendar":
        return "UPCOMING EVENT"

    cat = str(spec.category or "").strip()
    if cat:
        return cat.upper()[:28]
    if title_raw:
        short = title_raw.split(":", 1)[0].strip()
        return short[:34] if short else "OTIS ALERT"
    return "OTIS ALERT"


def render_banner_png_bytes(
    spec: NotificationBannerSpec,
    palette: dict[str, Any] | None = None,
    *,
    width: int = BANNER_WIDTH,
    height: int = BANNER_HEIGHT,
) -> bytes:
    """Synchronously render a theme-styled high-DPI PNG notification banner (run in executor)."""
    if not HAS_PILLOW:
        raise RuntimeError("Pillow is required to render notification banners")

    pal = palette or DEFAULT_PALETTE
    sev_key = str(spec.severity or "info").strip().lower()
    sev_hex, sev_label = SEVERITY_STYLES.get(sev_key, SEVERITY_STYLES["info"])
    if sev_key == "info":
        sev_hex = str(pal.get("primary") or sev_hex)

    bg_top = _hex_to_rgb(pal.get("bg_top", "#090f1d"), (9, 15, 29))
    bg_bottom = _hex_to_rgb(pal.get("bg_bottom", "#111b2e"), (17, 27, 46))
    surface = _hex_to_rgb(pal.get("surface", "#162238"), (22, 34, 56))
    border = _hex_to_rgb(pal.get("border", "#283955"), (40, 57, 85))
    text_rgb = _hex_to_rgb(pal.get("text", "#f8fafc"), (248, 250, 252))
    muted_rgb = _hex_to_rgb(pal.get("muted", "#94a3b8"), (148, 163, 184))
    accent_rgb = _hex_to_rgb(sev_hex, (56, 189, 248))
    soft_accent = _blend(surface, accent_rgb, 0.22)

    img = Image.new("RGBA", (width, height), (*bg_top, 255))
    draw = ImageDraw.Draw(img, "RGBA")

    # 1. Vertical gradient background
    for y in range(height):
        c = _blend(bg_top, bg_bottom, y / max(1, height - 1))
        draw.line((0, y, width, y), fill=(*c, 255))

    # 2. Inner rounded card frame
    pad = 24
    draw.rounded_rectangle(
        (pad, pad, width - pad, height - pad),
        radius=28,
        fill=(*surface, 236),
        outline=(*border, 255),
        width=2,
    )

    # 3. Left severity bar
    bar_x1 = pad + 18
    bar_x2 = bar_x1 + 16
    draw.rounded_rectangle(
        (bar_x1, pad + 26, bar_x2, height - pad - 26),
        radius=8,
        fill=(*accent_rgb, 255),
    )

    # Check if valid snapshot bytes were provided
    snap_img = None
    if spec.snapshot_bytes:
        try:
            with Image.open(io.BytesIO(spec.snapshot_bytes)) as opened:
                snap_img = opened.convert("RGB")
        except Exception as err:  # pragma: no cover - corrupt camera frame
            _LOGGER.debug("Ignoring unreadable camera snapshot bytes: %s", err)
            snap_img = None

    has_snapshot = snap_img is not None
    has_visual_panel = (not has_snapshot) and bool(spec.calendar_date or spec.category or (spec.icon and spec.icon != "bell"))
    content_left = bar_x2 + 28
    content_right = (
        int(width * 0.44)
        if has_snapshot
        else (int(width * 0.66) if has_visual_panel else (width - pad - 34))
    )

    # Fonts
    font_pill = _load_font(22, bold=True)
    font_title = _load_font(42 if not has_snapshot else 36, bold=True)
    font_msg = _load_font(24 if not has_snapshot else 22, bold=True)
    font_metric = _load_font(40, bold=True)
    font_metric_lbl = _load_font(20, bold=True)
    font_footer = _load_font(20, bold=False)

    # 4. Header pills: Severity + Room Badge + Timestamp
    cursor_x = content_left
    header_y = pad + 32

    def _draw_pill(x: int, y: int, label: str, fill_rgba: tuple[int, int, int, int], outline_rgba: tuple[int, int, int, int], fg_rgb: tuple[int, int, int]) -> int:
        bbox = draw.textbbox((0, 0), label, font=font_pill)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        pw = tw + 30
        ph = max(38, th + 16)
        draw.rounded_rectangle((x, y, x + pw, y + ph), radius=ph // 2, fill=fill_rgba, outline=outline_rgba, width=2)
        draw.text((x + 15, y + (ph - th) // 2 - 2), label, font=font_pill, fill=(*fg_rgb, 255))
        return x + pw + 12

    cursor_x = _draw_pill(
        cursor_x,
        header_y,
        sev_label,
        (*soft_accent, 255),
        (*accent_rgb, 220),
        accent_rgb,
    )
    if spec.room:
        room_txt = str(spec.room).strip().upper()[:28]
        cursor_x = _draw_pill(
            cursor_x,
            header_y,
            room_txt,
            (*_blend(surface, text_rgb, 0.08), 255),
            (*border, 255),
            text_rgb,
        )
    elif spec.category:
        cat_txt = str(spec.category).strip().upper()[:24]
        cursor_x = _draw_pill(
            cursor_x,
            header_y,
            cat_txt,
            (*_blend(surface, text_rgb, 0.08), 255),
            (*border, 255),
            text_rgb,
        )

    ts_label = str(spec.timestamp or datetime.now().strftime("%I:%M %p")).lstrip("0")
    ts_bbox = draw.textbbox((0, 0), ts_label, font=font_pill)
    ts_w = ts_bbox[2] - ts_bbox[0]
    draw.text((content_right - ts_w, header_y + 8), ts_label, font=font_pill, fill=(*muted_rgb, 255))

    # 5. Decorative rings + Icon badge + concise visual kicker (never re-print body prose verbatim)
    icon_radius = 44 if not has_snapshot else 36
    icon_cx = content_left + icon_radius
    icon_cy = header_y + 72 + icon_radius
    for ring_pad, ring_alpha in ((14, 70), (26, 36)):
        r_out = icon_radius + ring_pad
        draw.ellipse(
            (icon_cx - r_out, icon_cy - r_out, icon_cx + r_out, icon_cy + r_out),
            outline=(*accent_rgb, ring_alpha),
            width=2,
        )
    _draw_archetype_icon(draw, icon_cx, icon_cy, icon_radius, spec.icon, accent_rgb, soft_accent)

    text_left = icon_cx + icon_radius + 26
    text_max_w = max(180, content_right - text_left)
    kicker_txt = _derive_banner_headline(spec)
    kicker_lines = _wrap_text(draw, kicker_txt, font_title, text_max_w, max_lines=2)
    cur_y = header_y + 74
    for line in kicker_lines:
        draw.text((text_left, cur_y), line, font=font_title, fill=(*text_rgb, 255))
        cur_y += 48 if not has_snapshot else 42

    # Crisp severity-accent sub-label (room/category context, not duplicated body prose)
    sub_label_parts: list[str] = []
    if spec.room:
        sub_label_parts.append(str(spec.room).strip())
    if spec.category and str(spec.category).strip().lower() not in kicker_txt.lower():
        sub_label_parts.append(str(spec.category).strip().title())
    if not sub_label_parts and spec.severity in _CRITICAL_SEVERITIES:
        sub_label_parts.append("Immediate Attention")
    if sub_label_parts:
        cur_y += 6
        sub_txt = "  •  ".join(sub_label_parts)[:40]
        draw.text((text_left, cur_y), sub_txt, font=font_msg, fill=(*accent_rgb, 235))
        cur_y += 32

    # 6. Headline Metric callout box (when provided)
    footer_y = height - pad - 44
    if spec.metric:
        metric_val = str(spec.metric).strip()[:32]
        metric_lbl = str(spec.metric_label or "").strip().upper()[:28]
        box_h = 84
        box_y1 = max(cur_y + 18, footer_y - box_h - 18)
        box_y1 = min(box_y1, footer_y - box_h - 12)
        box_x1 = content_left
        box_x2 = content_right
        draw.rounded_rectangle(
            (box_x1, box_y1, box_x2, box_y1 + box_h),
            radius=16,
            fill=(*soft_accent, 235),
            outline=(*accent_rgb, 180),
            width=2,
        )
        if metric_lbl:
            draw.text((box_x1 + 22, box_y1 + 10), metric_lbl, font=font_metric_lbl, fill=(*muted_rgb, 255))
            draw.text((box_x1 + 22, box_y1 + 34), metric_val, font=font_metric, fill=(*text_rgb, 255))
        else:
            draw.text((box_x1 + 22, box_y1 + 20), metric_val, font=font_metric, fill=(*text_rgb, 255))

    # 7. Optional Camera Snapshot Overlay (right panel)
    if snap_img is not None:
        snap_x1 = content_right + 24
        snap_y1 = pad + 28
        snap_x2 = width - pad - 26
        snap_y2 = height - pad - 28
        snap_w = max(120, snap_x2 - snap_x1)
        snap_h = max(120, snap_y2 - snap_y1)
        fitted = ImageOps.fit(snap_img, (snap_w, snap_h), method=Image.Resampling.LANCZOS)

        # Apply rounded-corner alpha mask to snapshot
        mask = Image.new("L", (snap_w, snap_h), 0)
        mask_draw = ImageDraw.Draw(mask)
        mask_draw.rounded_rectangle((0, 0, snap_w, snap_h), radius=20, fill=255)
        img.paste(fitted, (snap_x1, snap_y1), mask)
        draw.rounded_rectangle((snap_x1, snap_y1, snap_x2, snap_y2), radius=20, outline=(*accent_rgb, 210), width=3)

        # Live Snapshot pill overlay in top-left of camera frame
        cam_pill_w = 178
        cam_pill_h = 34
        draw.rounded_rectangle(
            (snap_x1 + 14, snap_y1 + 14, snap_x1 + 14 + cam_pill_w, snap_y1 + 14 + cam_pill_h),
            radius=17,
            fill=(10, 15, 28, 215),
            outline=(*accent_rgb, 200),
            width=2,
        )
        draw.ellipse((snap_x1 + 26, snap_y1 + 25, snap_x1 + 38, snap_y1 + 37), fill=(*accent_rgb, 255))
        draw.text((snap_x1 + 46, snap_y1 + 20), "LIVE SNAPSHOT", font=font_metric_lbl, fill=(248, 250, 252, 255))
    elif has_visual_panel:
        # Thematic right-side visual card (Calendar date tile or enlarged vector emblem)
        vis_x1 = content_right + 24
        vis_y1 = pad + 28
        vis_x2 = width - pad - 26
        vis_y2 = height - pad - 28
        vis_cx = (vis_x1 + vis_x2) // 2
        vis_cy = (vis_y1 + vis_y2) // 2
        draw.rounded_rectangle(
            (vis_x1, vis_y1, vis_x2, vis_y2),
            radius=20,
            fill=(*_blend(surface, accent_rgb, 0.12), 245),
            outline=(*accent_rgb, 150),
            width=2,
        )
        # Decorative radial backdrop rings inside visual card
        for ring_r, ring_alpha in ((96, 65), (132, 35)):
            draw.ellipse(
                (vis_cx - ring_r, vis_cy - 22 - ring_r, vis_cx + ring_r, vis_cy - 22 + ring_r),
                outline=(*accent_rgb, ring_alpha),
                width=2,
            )
        if spec.calendar_date and len(spec.calendar_date) == 3:
            mon_txt, day_txt, dow_txt = spec.calendar_date
            hdr_h = 64
            draw.rounded_rectangle(
                (vis_x1 + 2, vis_y1 + 2, vis_x2 - 2, vis_y1 + hdr_h),
                radius=18,
                fill=(*accent_rgb, 235),
            )
            font_mon = _load_font(28, bold=True)
            font_day = _load_font(96, bold=True)
            font_dow = _load_font(24, bold=True)
            mb = draw.textbbox((0, 0), mon_txt, font=font_mon)
            draw.text((vis_cx - (mb[2] - mb[0]) // 2, vis_y1 + 16), mon_txt, font=font_mon, fill=(255, 255, 255, 255))
            db = draw.textbbox((0, 0), day_txt, font=font_day)
            draw.text((vis_cx - (db[2] - db[0]) // 2, vis_cy - (db[3] - db[1]) // 2 - 6), day_txt, font=font_day, fill=(*text_rgb, 255))
            wb = draw.textbbox((0, 0), dow_txt, font=font_dow)
            draw.text((vis_cx - (wb[2] - wb[0]) // 2, vis_y2 - 54), dow_txt, font=font_dow, fill=(*muted_rgb, 255))
        else:
            _draw_archetype_icon(draw, vis_cx, vis_cy - 22, 66, spec.icon, accent_rgb, soft_accent)
            cat_txt = str(spec.category or spec.icon or "OTIS").strip().upper()[:18]
            cb = draw.textbbox((0, 0), cat_txt, font=font_metric_lbl)
            draw.text((vis_cx - (cb[2] - cb[0]) // 2, vis_y2 - 58), cat_txt, font=font_metric_lbl, fill=(*accent_rgb, 240))

    # 8. Footer strip
    footer_left = "Otis AI Companion"
    if spec.tag:
        footer_left = f"{footer_left}  •  {str(spec.tag).strip()[:30]}"
    draw.text((content_left, footer_y), footer_left, font=font_footer, fill=(*muted_rgb, 220))

    out = io.BytesIO()
    img.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


def sign_ha_http_path(hass: HomeAssistant, rel_url: str, expiration: timedelta) -> str:
    """Sign a relative HA HTTP path using canonical ``http.auth.async_sign_path`` (with safe fallback)."""
    if callable(_ha_async_sign_path):
        try:
            signed = _ha_async_sign_path(hass, rel_url, expiration)
            if isinstance(signed, str) and signed:
                return signed
        except Exception as err:
            _LOGGER.debug("http.auth.async_sign_path fallback for %s: %s", rel_url, err)

    http_api = getattr(hass, "http", None)
    sign_fn = getattr(http_api, "async_sign_path", None) if http_api is not None else None
    if callable(sign_fn):
        try:
            signed = sign_fn(rel_url, expiration)
            if isinstance(signed, str) and signed:
                return signed
        except Exception as err:
            _LOGGER.debug("hass.http.async_sign_path fallback for %s: %s", rel_url, err)
    return rel_url


class OtisNotificationMediaView(HomeAssistantView):
    """Authenticated HTTP view serving private Pillow-rendered notification banners."""

    url = "/api/otis_ai/media/notifications/{filename}"
    name = "api:otis_ai:media:notifications"
    requires_auth = True

    def __init__(self, hass: HomeAssistant, notifications_dir: str) -> None:
        """Initialize the authenticated notification media view."""
        self.hass = hass
        self.notifications_dir = notifications_dir

    async def get(self, request: web.Request, filename: str) -> web.Response:
        """Serve a notification banner PNG with strict path-traversal guards."""
        safe_name = os.path.basename(str(filename or ""))
        ext = os.path.splitext(safe_name)[1].lower()
        if (
            not safe_name
            or safe_name != filename
            or ".." in filename
            or "/" in filename
            or "\\" in filename
            or not _SAFE_FILENAME_RE.match(safe_name)
            or ext not in _ALLOWED_EXTS
        ):
            return web.Response(status=400, text="Invalid notification media filename")

        file_path = os.path.join(self.notifications_dir, safe_name)
        exists = await self.hass.async_add_executor_job(os.path.isfile, file_path)
        if not exists:
            return web.Response(status=404, text="Notification media not found")

        def _read_bytes() -> bytes:
            with open(file_path, "rb") as fh:
                return fh.read()

        payload = await self.hass.async_add_executor_job(_read_bytes)
        content_type = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
        }.get(ext, "application/octet-stream")
        return web.Response(
            body=payload,
            content_type=content_type,
            headers={"Cache-Control": "private, max-age=300"},
        )


def strip_reminder_prefix(title: str, message: str) -> tuple[str, str, bool]:
    """Detect and cleanly strip leading 'REMINDER:' prefix from title or message."""
    raw_title = str(title or "")
    raw_msg = str(message or "")
    has_tag = bool(_REMINDER_TAG_RE.search(raw_title) or _REMINDER_TAG_RE.search(raw_msg))
    if not has_tag:
        return raw_title, raw_msg, False
    clean_title = _REMINDER_TAG_RE.sub("", raw_title, count=1).strip() or raw_title.strip()
    clean_msg = _REMINDER_TAG_RE.sub("", raw_msg, count=1).strip()
    return clean_title, clean_msg, True


def classify_actionable(
    title: str,
    message: str,
    *,
    canonical_icon: str,
    severity: str,
    explicit_actionable: bool | str | None = "auto",
    has_reminder_tag: bool = False,
    custom_actions: list[dict[str, Any]] | None = None,
) -> tuple[bool, str]:
    """Intelligently classify whether a notification requires user action (Done / Snooze)."""
    if isinstance(explicit_actionable, bool):
        return (explicit_actionable, "explicit actionable" if explicit_actionable else "explicit non-actionable")
    if explicit_actionable is not None:
        mode = str(explicit_actionable).strip().lower()
        if mode in ("always", "true", "1", "yes", "on"):
            return True, "explicit actionable"
        if mode in ("never", "false", "0", "no", "off"):
            return False, "explicit non-actionable"

    # Auto mode: never auto-attach chore buttons to emergencies, resolved notices, or custom-actioned cards
    sev_low = str(severity or "info").strip().lower()
    if sev_low in ("critical", "emergency", "success", "resolved"):
        return False, f"severity {sev_low} excluded"
    if custom_actions:
        return False, "custom actions supplied"

    if has_reminder_tag:
        return True, "REMINDER keyword"

    if canonical_icon in _NON_ACTIONABLE_ICONS:
        return False, f"non-actionable category ({canonical_icon})"

    combined = f"{title or ''} {message or ''}".strip()
    if _APPLIANCE_DONE_RE.search(combined):
        return True, "appliance cycle finished"

    if _APPLIANCE_RUNNING_RE.search(combined) or _PASSIVE_EVENT_RE.search(combined):
        return False, "passive or in-progress event"

    if canonical_icon in _ACTIONABLE_ICONS:
        return True, f"actionable category ({canonical_icon})"

    if _ACTION_VERB_RE.search(combined):
        return True, "actionable task phrasing"

    return False, "informational"


DEFAULT_ANNOUNCEMENT_AUTO_CATEGORIES: tuple[str, ...] = (
    "critical",
    "security",
    "doorbell",
    "reminder",
    "appliance_done",
)
_SECURITY_AUDIO_ICONS = frozenset({"detector", "flame", "drop", "lock", "garage", "camera"})


def classify_audio_announcement(
    *,
    tts: bool | str | None = "auto",
    severity: str,
    canonical_icon: str,
    is_actionable: bool,
    has_reminder_tag: bool,
    has_media_url: bool,
    combined_text: str,
    auto_categories: list[str] | tuple[str, ...] | None = None,
) -> tuple[bool, str]:
    """Intelligently classify whether a notification should be spoken aloud."""
    if isinstance(tts, bool):
        return (tts, "explicit tts" if tts else "explicit silent")
    if tts is not None:
        mode = str(tts).strip().lower()
        if mode in ("always", "true", "1", "yes", "on"):
            return True, "explicit tts"
        if mode in ("never", "false", "0", "no", "off"):
            return False, "explicit silent"

    cats = {
        str(c).strip().lower()
        for c in (auto_categories if auto_categories is not None else DEFAULT_ANNOUNCEMENT_AUTO_CATEGORIES)
        if str(c).strip()
    }
    if has_media_url:
        return True, "media_url chime"

    sev_low = str(severity or "info").strip().lower()
    if sev_low in ("success", "resolved"):
        return False, f"severity {sev_low} silent"
    if canonical_icon in _ADMIN_ONLY_ICONS:
        return False, f"admin/system category ({canonical_icon}) silent"

    if sev_low in ("critical", "emergency") and "critical" in cats:
        return True, f"critical alert ({sev_low})"

    text_low = str(combined_text or "").lower()
    if "doorbell" in text_low and "doorbell" in cats:
        return True, "doorbell alert"

    if (
        canonical_icon in _SECURITY_AUDIO_ICONS
        and sev_low in ("alert", "warning", "high", "critical", "emergency")
        and "security" in cats
    ):
        return True, f"security/safety alert ({canonical_icon})"

    if _APPLIANCE_DONE_RE.search(combined_text or "") and "appliance_done" in cats:
        return True, "appliance cycle finished"

    if (
        has_reminder_tag
        or (is_actionable and canonical_icon in (_ACTIONABLE_ICONS | {"calendar"}))
    ) and "reminder" in cats:
        return True, "actionable reminder"

    return False, "silent by default"


class NotificationBroker:
    """Renders, stores, signs, and prunes rich Otis AI notification banners."""

    def __init__(
        self,
        hass: HomeAssistant,
        theme_manager: Any = None,
        rules_manager: Any = None,
    ) -> None:
        """Initialize the notification broker."""
        self.hass = hass
        self.theme_manager = theme_manager
        self.rules_manager = rules_manager
        self._recent_tags: dict[str, tuple[float, str]] = {}
        self._recent_device_tags: dict[tuple[str, str], tuple[float, str]] = {}
        self._pending_actions: dict[str, dict[str, Any]] = {}
        self._snooze_cancels: dict[str, Any] = {}
        self._action_unsub: Any = None
        self._prune_task: Any = None

    def start(self) -> None:
        """Register the mobile_app_notification_action listener and prune stale banners."""
        if self._action_unsub is None:
            bus = getattr(self.hass, "bus", None)
            if bus is not None and hasattr(bus, "async_listen"):
                try:
                    self._action_unsub = bus.async_listen(
                        EVENT_MOBILE_APP_NOTIFICATION_ACTION,
                        self._on_mobile_action,
                    )
                except Exception as err:
                    _LOGGER.debug("Could not register mobile action listener: %s", err)
        if self._prune_task is None and hasattr(self.hass, "async_create_background_task"):
            try:
                self._prune_task = self.hass.async_create_background_task(
                    self.async_prune_old_banners(),
                    "otis_ai_prune_notification_banners",
                )
            except Exception as err:
                _LOGGER.debug("Could not schedule startup banner prune: %s", err)

    def stop(self) -> None:
        """Unsubscribe action listener and cancel pending snooze/prune tasks."""
        if callable(self._action_unsub):
            try:
                self._action_unsub()
            except Exception:
                pass
        self._action_unsub = None
        if self._prune_task is not None and hasattr(self._prune_task, "cancel"):
            try:
                if not self._prune_task.done():
                    self._prune_task.cancel()
            except Exception:
                pass
        self._prune_task = None
        for cancel_cb in list(self._snooze_cancels.values()):
            if callable(cancel_cb):
                try:
                    cancel_cb()
                except Exception:
                    pass
        self._snooze_cancels.clear()

    @callback
    def _on_mobile_action(self, event: Any) -> None:
        """Handle HA Companion App actionable notification taps on the event loop."""
        data = getattr(event, "data", None) or {}
        if not isinstance(data, dict):
            return
        action = str(data.get("action") or "").strip()
        if not (action.startswith(ACTION_PREFIX_DONE) or action.startswith(ACTION_PREFIX_SNOOZE)):
            return
        create_bg = getattr(self.hass, "async_create_background_task", None)
        if callable(create_bg):
            create_bg(
                self._async_handle_mobile_action(event),
                name=f"otis_notify_action_{action[:24]}",
            )
        elif hasattr(self.hass, "async_create_task"):
            self.hass.async_create_task(self._async_handle_mobile_action(event))

    async def _async_resolve_actor_name(self, event: Any) -> str:
        """Resolve the human display name of the user/device that tapped a notification action."""
        ctx = getattr(event, "context", None)
        user_id = str(getattr(ctx, "user_id", "") or "").strip() if ctx is not None else ""

        if user_id:
            # Prefer matching person.* friendly_name for natural household names
            states_api = getattr(self.hass, "states", None)
            if states_api is not None and hasattr(states_api, "async_all"):
                try:
                    for st in list(states_api.async_all("person") or []):
                        attrs = getattr(st, "attributes", None) or {}
                        if str(attrs.get("user_id") or "").strip() == user_id:
                            fname = str(attrs.get("friendly_name") or "").strip()
                            if fname:
                                return fname
                except Exception:
                    pass
            auth_api = getattr(self.hass, "auth", None)
            if auth_api is not None and hasattr(auth_api, "async_get_user"):
                try:
                    user_obj = await auth_api.async_get_user(user_id)
                    uname = str(getattr(user_obj, "name", "") or "").strip() if user_obj else ""
                    if uname:
                        return uname
                except Exception:
                    pass

        # Fallback: inspect device_id in event.data via Device Registry
        data = getattr(event, "data", None) or {}
        dev_id = str(data.get("device_id") or "").strip() if isinstance(data, dict) else ""
        if dev_id and dr is not None and hasattr(dr, "async_get"):
            try:
                dev = dr.async_get(self.hass).async_get(dev_id)
                if dev is not None:
                    dname = str(getattr(dev, "name_by_user", None) or getattr(dev, "name", None) or "").strip()
                    if dname:
                        return dname
            except Exception:
                pass
        return "Someone"

    def _schedule_snooze_timer(self, action_id: str, delay_seconds: float) -> None:
        """Schedule a non-blocking one-shot snooze replay timer tracked for clean unload."""
        prev_cancel = self._snooze_cancels.pop(action_id, None)
        if callable(prev_cancel):
            try:
                prev_cancel()
            except Exception:
                pass

        @callback
        def _on_snooze_due(_now: Any = None) -> None:
            self._snooze_cancels.pop(action_id, None)
            create_bg = getattr(self.hass, "async_create_background_task", None)
            if callable(create_bg):
                create_bg(
                    self._async_replay_snoozed_action(action_id),
                    name=f"otis_notify_snooze_{action_id}",
                )
            elif hasattr(self.hass, "async_create_task"):
                self.hass.async_create_task(self._async_replay_snoozed_action(action_id))

        if callable(_ha_async_call_later):
            self._snooze_cancels[action_id] = _ha_async_call_later(
                self.hass,
                max(1.0, float(delay_seconds)),
                _on_snooze_due,
            )
        else:
            loop = asyncio.get_running_loop()
            handle = loop.call_later(max(1.0, float(delay_seconds)), _on_snooze_due)
            self._snooze_cancels[action_id] = handle.cancel

    async def _async_replay_snoozed_action(self, action_id: str) -> dict[str, Any] | None:
        """Re-deliver a snoozed actionable notification to all originally notified devices."""
        record = self._pending_actions.get(action_id)
        if not record or record.get("completed"):
            return None
        targets = list(record.get("mobile_services") or [])
        if not targets:
            return None
        base_title = str(record.get("title") or "Reminder")
        replay_title = base_title if "(Snoozed)" in base_title else f"{base_title} (Snoozed)"
        return await self.async_notify(
            title=replay_title,
            message=str(record.get("message") or ""),
            severity=record.get("severity"),
            icon=record.get("icon"),
            area=record.get("area"),
            room=record.get("room"),
            url=record.get("deep_link"),
            tag=record.get("tag"),
            targets=targets,
            persistent=bool(record.get("persisted_in_ha", False)),
            actionable=True,
            snooze_minutes=int(record.get("snooze_minutes") or DEFAULT_SNOOZE_MINUTES),
            dedup_seconds=0,
            _action_id_override=action_id,
        )

    async def _async_handle_mobile_action(self, event: Any) -> dict[str, Any]:
        """Process a Done or Snooze tap from a Companion App notification."""
        data = getattr(event, "data", None) or {}
        action = str(data.get("action") or "").strip() if isinstance(data, dict) else ""

        if action.startswith(ACTION_PREFIX_DONE):
            action_id = action.removeprefix(ACTION_PREFIX_DONE).strip()
            record = self._pending_actions.get(action_id)
            if record and record.get("completed"):
                return {"handled": False, "reason": "already_completed", "action_id": action_id}

            actor = await self._async_resolve_actor_name(event)
            if record:
                record["completed"] = True
                record["completed_by"] = actor
                record["completed_at"] = time.time()
                prev_cancel = self._snooze_cancels.pop(action_id, None)
                if callable(prev_cancel):
                    try:
                        prev_cancel()
                    except Exception:
                        pass
                raw_tag = str(record.get("clean_tag") or "").strip()
                if record.get("persisted_in_ha") and raw_tag:
                    try:
                        await self.hass.services.async_call(
                            "persistent_notification",
                            "dismiss",
                            {"notification_id": f"otis_{raw_tag}"},
                            blocking=False,
                        )
                    except Exception:
                        pass
                task_title = str(record.get("title") or "this task")
                targets = list(record.get("mobile_services") or [])
                icon_val = record.get("icon")
                area_val = record.get("area")
                room_val = record.get("room")
                deep_link_val = record.get("deep_link")
                tag_val = record.get("tag")
            else:
                # Graceful fallback after HA restart (when in-memory _pending_actions was cleared):
                # reconstruct task title/tag directly from Companion App event.data and broadcast to household!
                raw_title = str(data.get("title") or "Task").strip()
                task_title = re.sub(r"\s*\(Snoozed\)\s*$", "", raw_title, flags=re.I).strip() or "this task"
                tag_val = str(data.get("tag") or "").strip() or None
                targets = None
                icon_val = None
                area_val = None
                room_val = None
                deep_link_val = None
                if tag_val:
                    clean_dismiss_tag = tag_val.removeprefix("otis_").strip()
                    if clean_dismiss_tag:
                        try:
                            await self.hass.services.async_call(
                                "persistent_notification",
                                "dismiss",
                                {"notification_id": f"otis_{clean_dismiss_tag}"},
                                blocking=False,
                            )
                        except Exception:
                            pass

            broadcast_res = await self.async_notify(
                title=f"Completed: {task_title}",
                message=f"{actor} completed {task_title}.",
                severity="success",
                icon=icon_val,
                area=area_val,
                room=room_val,
                url=deep_link_val,
                tag=tag_val,
                targets=targets,
                persistent=False,
                tts=False,
                actionable=False,
                dedup_seconds=0,
                _is_completion_broadcast=True,
            )
            _LOGGER.info(
                "Actionable notification Done tapped by %s for '%s' (action_id=%s, delivered=%s)",
                actor,
                task_title,
                action_id,
                broadcast_res.get("delivered_targets"),
            )
            return {
                "handled": True,
                "action": "done",
                "action_id": action_id,
                "actor": actor,
                "broadcast": broadcast_res,
            }

        if action.startswith(ACTION_PREFIX_SNOOZE):
            action_id = action.removeprefix(ACTION_PREFIX_SNOOZE).strip()
            record = self._pending_actions.get(action_id)
            if not record or record.get("completed"):
                return {"handled": False, "reason": "unknown_or_already_completed", "action_id": action_id}
            snooze_min = max(1, int(record.get("snooze_minutes") or DEFAULT_SNOOZE_MINUTES))
            record["snooze_count"] = int(record.get("snooze_count") or 0) + 1
            self._schedule_snooze_timer(action_id, snooze_min * 60)
            return {
                "handled": True,
                "action": "snooze",
                "action_id": action_id,
                "snooze_minutes": snooze_min,
                "snooze_count": record["snooze_count"],
            }

        return {"handled": False, "reason": "unrecognized_action"}

    @property
    def media_dir(self) -> str:
        """Return absolute path to private .storage notification media directory."""
        return self.hass.config.path(f".storage/{DOMAIN}/media/notifications")

    def resolve_area_deep_link(
        self,
        *,
        area: str | None = None,
        room: str | None = None,
        explicit_url: str | None = None,
        dashboard_url_path: str = DEFAULT_DASHBOARD_PATH,
    ) -> tuple[str, str | None]:
        """Resolve (deep_link_url, display_room_name) opening the room subview in Companion App."""
        display_room = str(room or "").strip() or None
        raw_area = str(area or room or "").strip()

        # Look up canonical area_id and display name in HA's Area Registry if available
        matched_slug = ""
        if raw_area:
            try:
                area_reg = ar.async_get(self.hass)
                low = raw_area.lower()
                for entry in area_reg.async_list_areas():
                    aid = str(getattr(entry, "id", "") or "")
                    aname = str(getattr(entry, "name", "") or "")
                    if low in (aid.lower(), aname.lower()):
                        matched_slug = re.sub(r"[^a-z0-9]+", "_", aid.lower()).strip("_")
                        if not display_room and aname:
                            display_room = aname
                        break
            except Exception:
                pass
            if not matched_slug:
                matched_slug = re.sub(r"[^a-z0-9]+", "_", raw_area.lower()).strip("_")
            if not display_room:
                display_room = raw_area.replace("_", " ").strip().title()

        # Respect an explicit safe relative HA path (must start with '/')
        if explicit_url and str(explicit_url).strip().startswith("/"):
            clean_url = str(explicit_url).strip()
            if not clean_url.startswith("//"):
                return clean_url, display_room

        dash = str(dashboard_url_path or DEFAULT_DASHBOARD_PATH).strip("/") or DEFAULT_DASHBOARD_PATH
        if matched_slug:
            return f"/{dash}/area_{matched_slug}", display_room
        return f"/{dash}", display_room

    def _is_quiet_hours(self, *, now: datetime | None = None) -> bool:
        """Return True if current local time falls inside configured quiet hours."""
        rules: dict[str, Any] = {}
        if self.rules_manager is not None and hasattr(self.rules_manager, "get_rules"):
            try:
                loaded = self.rules_manager.get_rules()
                if isinstance(loaded, dict):
                    rules = loaded
            except Exception:
                rules = {}

        if rules.get("quiet_hours_enabled") is False:
            return False
        quiet_sensor = str(rules.get("announcement_quiet_sensor") or "").strip()
        if quiet_sensor:
            states_api = getattr(self.hass, "states", None)
            if states_api is not None and hasattr(states_api, "get"):
                try:
                    st = states_api.get(quiet_sensor)
                    if st is not None and str(getattr(st, "state", "") or "").strip().lower() == "on":
                        return True
                except Exception:
                    pass
        start_str = str(rules.get("quiet_hours_start") or "22:00").strip()
        end_str = str(rules.get("quiet_hours_end") or "07:00").strip()
        try:
            sh, sm = (int(p) for p in start_str.split(":", 1))
            eh, em = (int(p) for p in end_str.split(":", 1))
        except (ValueError, TypeError):
            sh, sm, eh, em = 22, 0, 7, 0

        cur = now or datetime.now()
        cur_min = cur.hour * 60 + cur.minute
        start_min = sh * 60 + sm
        end_min = eh * 60 + em
        if start_min <= end_min:
            return start_min <= cur_min < end_min
        return cur_min >= start_min or cur_min < end_min

    def _check_and_record_dedup(self, tag: str | None, fingerprint: str, dedup_seconds: int) -> bool:
        """Return True if this (tag or content fingerprint) was already sent within dedup_seconds."""
        if dedup_seconds <= 0:
            return False
        dedup_key = tag or f"auto_{fingerprint}"
        now_ts = time.monotonic()
        # Prune stale entries so map stays tiny
        if len(self._recent_tags) > 200:
            self._recent_tags = {k: v for k, v in self._recent_tags.items() if now_ts - v[0] < 3600}
        prev = self._recent_tags.get(dedup_key)
        if prev and (now_ts - prev[0]) < dedup_seconds and prev[1] == fingerprint:
            return True
        self._recent_tags[dedup_key] = (now_ts, fingerprint)
        return False

    def _is_device_deduped(self, svc_name: str, dedup_key: str, fingerprint: str, dedup_seconds: int) -> bool:
        """Return True if svc_name already received this notification within dedup_seconds."""
        if dedup_seconds <= 0:
            return False
        now_ts = time.monotonic()
        if len(self._recent_device_tags) > 400:
            self._recent_device_tags = {k: v for k, v in self._recent_device_tags.items() if now_ts - v[0] < 3600}
        key = (svc_name, dedup_key)
        prev = self._recent_device_tags.get(key)
        if prev and (now_ts - prev[0]) < dedup_seconds and prev[1] == fingerprint:
            return True
        self._recent_device_tags[key] = (now_ts, fingerprint)
        return False

    @staticmethod
    def _extract_semantic_update_key(title: str, message: str, canonical_icon: str) -> str | None:
        """Build a cross-source dedup key for HA/add-on update notifications with differing wording."""
        combined = f"{title} {message}".lower()
        looks_like_update = canonical_icon == "update" or (
            "update" in combined and any(w in combined for w in ("available", "new version", "ready to install", "pending", "installed:"))
        )
        if not looks_like_update:
            return None
        if any(k in combined for k in ("home assistant core", "ha core", "core update")):
            target = "ha_core"
        elif any(k in combined for k in ("home assistant supervisor", "supervisor update")):
            target = "ha_supervisor"
        elif any(k in combined for k in ("home assistant operating system", "home assistant os", "haos")):
            target = "ha_os"
        elif "hacs" in combined:
            target = "hacs"
        else:
            cleaned = re.sub(r"[^a-z0-9]+", "_", re.sub(r"^update\s+available[:\s-]*", "", title.lower())).strip("_")
            target = cleaned[:40] or "generic_update"
        ver_match = re.search(r"\b(\d{4}\.\d+\.\d+(?:\.\d+)?|\d+\.\d+\.\d+)\b", combined)
        ver = ver_match.group(1) if ver_match else "latest"
        return f"semantic_update:{target}:{ver}"

    def _discover_mobile_notify_services(self, explicit_targets: list[str] | str | None = None) -> list[str]:
        """Resolve target notify.* service names (explicit list or auto-discovered mobile_app_*)."""
        available_notify: dict[str, Any] = {}
        services_api = getattr(self.hass, "services", None)
        if services_api is not None and hasattr(services_api, "async_services"):
            try:
                all_services = services_api.async_services() or {}
                raw_notify = all_services.get("notify")
                if isinstance(raw_notify, dict):
                    available_notify = raw_notify
            except Exception:
                available_notify = {}

        if explicit_targets:
            raw_list = [explicit_targets] if isinstance(explicit_targets, str) else list(explicit_targets)
            cleaned: list[str] = []
            for item in raw_list:
                svc = str(item or "").strip()
                if not svc:
                    continue
                if svc.startswith("notify."):
                    svc = svc.split(".", 1)[1]
                if not svc or svc in cleaned:
                    continue
                if available_notify and svc not in available_notify:
                    _LOGGER.debug("Skipping unavailable explicit notify target: notify.%s", svc)
                    continue
                cleaned.append(svc)
            return cleaned

        return sorted(s for s in available_notify if str(s).startswith("mobile_app_"))

    def _infer_area_from_text(self, text: str) -> tuple[str | None, str | None]:
        """Match the longest HA Area Registry name mentioned in text (word-boundary safe)."""
        if not text:
            return None, None
        try:
            area_reg = ar.async_get(self.hass)
            areas = list(area_reg.async_list_areas())
        except Exception:
            return None, None

        candidates: list[tuple[str, str]] = []
        for entry in areas:
            aid = str(getattr(entry, "id", "") or "").strip()
            aname = str(getattr(entry, "name", "") or "").strip()
            if aid and aname and len(aname) >= 3:
                candidates.append((aid, aname))

        candidates.sort(key=lambda item: len(item[1]), reverse=True)
        for aid, aname in candidates:
            if re.search(rf"(?:^|[^a-z0-9]){re.escape(aname.lower())}(?:$|[^a-z0-9])", text.lower()):
                return aid, aname
        return None, None

    def _infer_camera_from_text(
        self,
        text: str,
        *,
        matched_area_id: str | None = None,
        matched_area_name: str | None = None,
        ha_user: Any = None,
    ) -> str | None:
        """Select the best matching live camera.* entity for a perimeter/camera notification."""
        states_api = getattr(self.hass, "states", None)
        if states_api is None or not hasattr(states_api, "async_all"):
            return None
        try:
            cams = list(states_api.async_all("camera"))
        except TypeError:
            cams = [s for s in states_api.async_all() if str(getattr(s, "entity_id", "")).startswith("camera.")]
        except Exception:
            return None

        if not cams:
            return None

        is_admin = ha_user is None or bool(getattr(ha_user, "is_admin", False) or getattr(ha_user, "is_owner", False))
        perms = getattr(ha_user, "permissions", None) if ha_user is not None else None
        text_low = text.lower()
        text_tokens = {tok for tok in re.findall(r"[a-z0-9]{3,}", text_low) if tok not in {"the", "and", "for", "with", "from", "camera", "alert", "detected", "motion", "person"}}
        area_tokens = {tok for tok in re.findall(r"[a-z0-9]{3,}", f"{matched_area_id or ''} {matched_area_name or ''}".lower())}

        best_eid: str | None = None
        best_score = 0
        for st in cams:
            eid = str(getattr(st, "entity_id", "") or "")
            if not eid.startswith("camera."):
                continue
            if str(getattr(st, "state", "")).lower() in ("unavailable", "unknown"):
                continue
            if not is_admin:
                if perms is None or not hasattr(perms, "check_entity"):
                    continue
                try:
                    if not perms.check_entity(eid, "read"):
                        continue
                except Exception:
                    continue
            attrs = getattr(st, "attributes", None) or {}
            fname = str(attrs.get("friendly_name") or "").lower()
            cam_hay = f"{eid.lower()} {fname}"
            if any(skip in cam_hay for skip in ("map", "vacuum", "floorplan")):
                continue

            score = 0
            if fname and fname in text_low:
                score += 10
            cam_tokens = {tok for tok in re.findall(r"[a-z0-9]{3,}", cam_hay) if tok not in {"camera", "cam", "fluent", "clear", "sub", "main", "hd"}}
            score += 3 * len(cam_tokens & text_tokens)
            if area_tokens:
                score += 4 * len(cam_tokens & area_tokens)
            if "doorbell" in text_low and "doorbell" in cam_hay:
                score += 6
            if "front door" in text_low and ("front" in cam_hay or "doorbell" in cam_hay or "porch" in cam_hay):
                score += 5
            if "driveway" in text_low and "driveway" in cam_hay:
                score += 6
            if "garage" in text_low and "garage" in cam_hay:
                score += 5
            if score > best_score:
                best_score = score
                best_eid = eid

        return best_eid if best_score >= 3 else None

    def _has_calendar_entities(self) -> bool:
        """Return True if Home Assistant has at least one calendar.* entity."""
        states_api = getattr(self.hass, "states", None)
        if states_api is None or not hasattr(states_api, "async_all"):
            return False
        try:
            cals = list(states_api.async_all("calendar"))
        except TypeError:
            cals = [s for s in states_api.async_all() if str(getattr(s, "entity_id", "")).startswith("calendar.")]
        except Exception:
            return False
        return len(cals) > 0

    def infer_context(
        self,
        *,
        title: str,
        message: str = "",
        severity: str | None = None,
        icon: str | None = None,
        area: str | None = None,
        room: str | None = None,
        metric: str | None = None,
        metric_label: str | None = None,
        camera_entity_id: str | None = None,
        snapshot_bytes: bytes | None = None,
        explicit_url: str | None = None,
        dashboard_url_path: str = DEFAULT_DASHBOARD_PATH,
        ha_user: Any = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Intelligently infer icon, severity, category, area, metric, camera, and deep link from title & message."""
        combined = f"{title or ''} {message or ''}".strip()

        # 1. Infer topic -> icon, category, studio_key
        inferred_icon = "bell"
        inferred_category: str | None = None
        studio_key = "home"
        for rx, ic, cat, st_key in _SMART_TOPIC_RULES:
            if rx.search(combined):
                inferred_icon = ic
                inferred_category = cat
                studio_key = st_key
                break

        raw_icon = str(icon or "").strip().lower()
        final_icon = inferred_icon if raw_icon in ("", "auto") else raw_icon
        if final_icon != "bell" and not inferred_category:
            norm_ic = _ICON_ALIASES.get(final_icon, final_icon)
            inferred_category = norm_ic.replace("_", " ").upper()

        # 2. Infer severity only when omitted or "auto"
        raw_sev = str(severity or "").strip().lower()
        if raw_sev in ("", "auto"):
            if _CRITICAL_TEXT_RE.search(combined):
                final_sev = "critical"
            elif _WARNING_TEXT_RE.search(combined):
                final_sev = "warning"
            elif _SUCCESS_TEXT_RE.search(combined):
                final_sev = "success"
            else:
                final_sev = "info"
        else:
            final_sev = raw_sev if raw_sev in SEVERITY_STYLES else "info"

        # 3. Infer HA Area from text when area & room are omitted
        final_area = area
        final_room = room
        inferred_area_id: str | None = None
        if not str(area or "").strip() and not str(room or "").strip():
            inferred_area_id, inferred_area_name = self._infer_area_from_text(combined)
            if inferred_area_id:
                final_area = inferred_area_id
                final_room = inferred_area_name

        # 4. Auto-extract headline metric when omitted
        final_metric = metric
        final_metric_label = metric_label
        if not final_metric:
            for pat, lbl in _METRIC_PATTERNS:
                m = pat.search(combined)
                if m:
                    final_metric = m.group(1).strip()
                    if not final_metric_label:
                        final_metric_label = lbl
                    break

        # 5. Auto-resolve camera snapshot for perimeter/doorbell/delivery/camera alerts
        final_camera = camera_entity_id
        if not final_camera and not snapshot_bytes and (
            final_icon in ("camera", "package", "garage", "lock") or _CAMERA_TRIGGER_RE.search(combined)
        ):
            final_camera = self._infer_camera_from_text(
                combined,
                matched_area_id=inferred_area_id or (str(final_area) if final_area else None),
                matched_area_name=final_room,
                ha_user=ha_user,
            )

        # 6. Resolve deep link: explicit URL -> matched Area -> Studio / Calendar -> Home
        deep_link, display_room = self.resolve_area_deep_link(
            area=final_area,
            room=final_room,
            explicit_url=explicit_url,
            dashboard_url_path=dashboard_url_path,
        )
        dash = str(dashboard_url_path or DEFAULT_DASHBOARD_PATH).strip("/") or DEFAULT_DASHBOARD_PATH
        has_explicit_url = bool(explicit_url and str(explicit_url).strip().startswith("/") and not str(explicit_url).strip().startswith("//"))
        if not has_explicit_url and not display_room:
            if studio_key in _SYSTEM_STUDIO_LINKS:
                deep_link = _SYSTEM_STUDIO_LINKS[studio_key]
            elif studio_key == "calendar" and self._has_calendar_entities():
                deep_link = "/calendar"
            elif studio_key in ("security", "energy", "climate", "media"):
                deep_link = f"/{dash}/{studio_key}"
            else:
                deep_link = f"/{dash}"

        # 7. Calendar date tile for calendar-icon banners
        calendar_date: tuple[str, str, str] | None = None
        if _ICON_ALIASES.get(final_icon, final_icon) == "calendar":
            dt = now or datetime.now()
            date_match = _CALENDAR_DATE_TEXT_RE.search(combined)
            if date_match:
                mon_num = _MONTH_NAME_MAP.get(date_match.group(1).lower())
                day_num = int(date_match.group(2))
                if mon_num and 1 <= day_num <= 31:
                    try:
                        dt = dt.replace(month=mon_num, day=day_num)
                    except ValueError:
                        pass
            elif re.search(r"\btomorrow\b", combined, re.I):
                dt = dt + timedelta(days=1)
            calendar_date = (
                dt.strftime("%b").upper(),
                str(dt.day),
                dt.strftime("%a").upper(),
            )

        return {
            "icon": final_icon,
            "severity": final_sev,
            "category": inferred_category,
            "studio": studio_key,
            "room": display_room,
            "deep_link": deep_link,
            "metric": final_metric,
            "metric_label": final_metric_label,
            "camera_entity_id": final_camera,
            "calendar_date": calendar_date,
        }

    async def _async_build_user_device_map(self, all_mobile_services: list[str]) -> list[dict[str, Any]]:
        """Build dynamic HA User + Person -> notify.mobile_app_* profiles (zero hardcoding)."""
        profiles: list[dict[str, Any]] = []
        users_by_id: dict[str, Any] = {}
        auth_api = getattr(self.hass, "auth", None)
        if auth_api is not None and hasattr(auth_api, "async_get_users"):
            try:
                raw_users = await auth_api.async_get_users()
                for user in raw_users or []:
                    if getattr(user, "system_generated", False) or not getattr(user, "is_active", True):
                        continue
                    uid = str(getattr(user, "id", "") or "").strip()
                    if uid:
                        users_by_id[uid] = user
            except Exception:
                pass

        ent_reg = None
        dev_reg = None
        if er is not None and hasattr(er, "async_get"):
            try:
                ent_reg = er.async_get(self.hass)
            except Exception:
                ent_reg = None
        if dr is not None and hasattr(dr, "async_get"):
            try:
                dev_reg = dr.async_get(self.hass)
            except Exception:
                dev_reg = None

        def _slug(val: str) -> str:
            return re.sub(r"[^a-z0-9]+", "_", str(val or "").strip().lower()).strip("_")

        def _match_trackers_to_services(trackers: list[str]) -> list[str]:
            found: list[str] = []
            for tid in trackers:
                t_str = str(tid or "").strip()
                if not t_str:
                    continue
                candidates: list[str] = []
                if ent_reg is not None and dev_reg is not None:
                    try:
                        ent = ent_reg.async_get(t_str)
                        dev_id = getattr(ent, "device_id", None) if ent is not None else None
                        dev = dev_reg.async_get(dev_id) if dev_id else None
                        if dev is not None:
                            for dname in (getattr(dev, "name_by_user", None), getattr(dev, "name", None)):
                                s = _slug(dname or "")
                                if s:
                                    candidates.append(f"mobile_app_{s}")
                    except Exception:
                        pass
                if "." in t_str:
                    tslug = _slug(t_str.split(".", 1)[1])
                    if tslug:
                        candidates.append(f"mobile_app_{tslug}")
                for cand in candidates:
                    if cand in all_mobile_services and cand not in found:
                        found.append(cand)
            return found

        def _match_name_to_services(name: str) -> list[str]:
            parts = [p for p in re.split(r"[^a-z0-9]+", str(name or "").strip().lower()) if len(p) >= 3]
            if not parts:
                return []
            first = parts[0]
            matched: list[str] = []
            pat = re.compile(rf"(?:^|_){re.escape(first)}s?(?:_|$)")
            for svc in all_mobile_services:
                body = svc.removeprefix("mobile_app_")
                if pat.search(body) and svc not in matched:
                    matched.append(svc)
            return matched

        seen_user_ids: set[str] = set()
        area_names_low: set[str] = set()
        try:
            area_reg = ar.async_get(self.hass)
            for a_entry in area_reg.async_list_areas():
                aname = str(getattr(a_entry, "name", "") or "").strip().lower()
                if aname:
                    area_names_low.add(aname)
        except Exception:
            area_names_low = set()

        kiosk_tokens = ("tablet", "kiosk", "wallpanel", "chromebook", "panel", "browser")
        phone_tokens = ("phone", "iphone", "pixel", "galaxy", "android")

        def _is_kiosk_only(svcs: list[str]) -> bool:
            if not svcs:
                return False
            has_phone = any(any(p in s.lower() for p in phone_tokens) for s in svcs)
            if has_phone:
                return False
            return all(any(k in s.lower() for k in kiosk_tokens) for s in svcs)

        states_api = getattr(self.hass, "states", None)
        person_states = []
        if states_api is not None and hasattr(states_api, "async_all"):
            try:
                person_states = list(states_api.async_all("person") or [])
            except Exception:
                person_states = []

        for st in person_states:
            attrs = getattr(st, "attributes", None) or {}
            uid = str(attrs.get("user_id") or "").strip()
            user_obj = users_by_id.get(uid) if uid else None
            if uid:
                seen_user_ids.add(uid)
            eid = str(getattr(st, "entity_id", "") or "").strip()
            name = str(attrs.get("friendly_name") or (getattr(user_obj, "name", "") if user_obj else "") or eid.split(".")[-1]).strip()
            trackers = attrs.get("device_trackers") or []
            if isinstance(trackers, str):
                trackers = [trackers]
            svcs = _match_trackers_to_services(list(trackers))
            if not svcs and name:
                svcs = _match_name_to_services(name)
            profiles.append({
                "name": name,
                "entity_id": eid,
                "user_id": uid or None,
                "is_admin": bool(getattr(user_obj, "is_admin", False)) if user_obj else False,
                "is_home": str(getattr(st, "state", "") or "").strip().lower() == "home",
                "is_area_or_kiosk": name.lower() in area_names_low or _is_kiosk_only(svcs),
                "is_pet_or_unlinked": not uid and not svcs,
                "services": svcs,
            })

        for uid, user_obj in users_by_id.items():
            if uid in seen_user_ids:
                continue
            name = str(getattr(user_obj, "name", "") or "").strip()
            svcs = _match_name_to_services(name) if name else []
            profiles.append({
                "name": name,
                "entity_id": None,
                "user_id": uid,
                "is_admin": bool(getattr(user_obj, "is_admin", False)),
                "is_home": False,
                "is_area_or_kiosk": name.lower() in area_names_low or _is_kiosk_only(svcs),
                "is_pet_or_unlinked": False,
                "services": svcs,
            })

        return profiles

    async def _async_resolve_audience(
        self,
        *,
        audience: str | list[str] | None,
        explicit_targets: list[str] | str | None,
        combined_text: str,
        canonical_icon: str,
        studio_key: str,
        is_critical: bool,
    ) -> tuple[list[str], str, str]:
        """Resolve (mobile_services, resolved_audience, reason) dynamically."""
        if explicit_targets:
            svcs = self._discover_mobile_notify_services(explicit_targets)
            return svcs, "explicit", "explicit targets provided"

        all_mobile = self._discover_mobile_notify_services(None)
        if not all_mobile:
            return [], "everyone", "no mobile_app notify services discovered"

        profiles = await self._async_build_user_device_map(all_mobile)

        # Exclude Guest user / guest mobile_app devices from default household broadcasts
        # unless explicitly targeted (e.g. audience="guest" or explicit targets).
        def _is_guest_profile(prof: dict[str, Any]) -> bool:
            if prof.get("is_admin"):
                return False
            pname = str(prof.get("name") or "").strip().lower()
            peid = str(prof.get("entity_id") or "").strip().lower()
            return bool(re.search(r"(?:^|[^a-z])guest(?:$|[^a-z])", pname)) or bool(
                re.search(r"(?:^|[^a-z])guest(?:$|[^a-z])", peid)
            )

        guest_services: set[str] = {
            s for s in all_mobile if re.search(r"(?:^|_)guest(?:$|_)", s.lower())
        }
        for prof in profiles:
            if _is_guest_profile(prof):
                for s in prof.get("services") or []:
                    guest_services.add(s)

        household_mobile = [s for s in all_mobile if s not in guest_services] or all_mobile

        raw_aud = audience
        if isinstance(raw_aud, list):
            aud_tokens = [str(x or "").strip() for x in raw_aud if str(x or "").strip()]
        else:
            aud_str = str(raw_aud or "").strip()
            aud_tokens = [aud_str] if aud_str else []

        aud_mode = aud_tokens[0].lower() if len(aud_tokens) == 1 else ("list" if aud_tokens else "auto")

        # Auto-infer audience when omitted or 'auto'
        if aud_mode == "auto":
            if studio_key.startswith("system_") or canonical_icon in _ADMIN_ONLY_ICONS:
                aud_mode = "admins"
                auto_reason = f"admin/system topic ({canonical_icon})"
            else:
                # Check if any non-guest HA person/user is explicitly named in title/message
                mentioned_profiles: list[dict[str, Any]] = []
                sorted_profiles = sorted(
                    (
                        p
                        for p in profiles
                        if len(str(p.get("name") or "").strip()) >= 3
                        and not _is_guest_profile(p)
                        and not p.get("is_area_or_kiosk")
                        and not p.get("is_pet_or_unlinked")
                    ),
                    key=lambda p: len(str(p["name"])),
                    reverse=True,
                )
                for prof in sorted_profiles:
                    pname = str(prof["name"]).strip()
                    first = pname.split()[0]
                    for cand_name in (pname, first):
                        if len(cand_name) < 3:
                            continue
                        if re.search(rf"\b{re.escape(cand_name)}(?:'s)?\b", combined_text, re.I):
                            if prof not in mentioned_profiles:
                                mentioned_profiles.append(prof)
                            break
                if mentioned_profiles:
                    matched_svcs: list[str] = []
                    for prof in mentioned_profiles:
                        for s in prof.get("services") or []:
                            if s not in matched_svcs:
                                matched_svcs.append(s)
                    names_lbl = ", ".join(str(p["name"]) for p in mentioned_profiles)
                    if matched_svcs:
                        return matched_svcs, f"user:{names_lbl}", f"mentioned user(s) ({names_lbl})"
                    return household_mobile, "everyone", f"mentioned user(s) ({names_lbl}) had no mapped device; fallback to household"
                return household_mobile, "everyone", "household-wide topic (excluding guest devices)"
        else:
            auto_reason = f"explicit audience={aud_mode}"

        if aud_mode == "all_including_guests":
            return all_mobile, "all_including_guests", auto_reason

        if aud_mode in ("everyone", "all", "household"):
            return household_mobile, "everyone", auto_reason

        if aud_mode in ("admins", "admin"):
            admin_svcs: list[str] = []
            for prof in profiles:
                if prof.get("is_admin"):
                    for s in prof.get("services") or []:
                        if s not in admin_svcs:
                            admin_svcs.append(s)
            if admin_svcs:
                return admin_svcs, "admins", auto_reason
            return household_mobile, "admins", f"{auto_reason} (no admin device mapped; fallback to household devices)"

        if aud_mode in ("home", "present"):
            person_profiles = [p for p in profiles if p.get("entity_id") and not _is_guest_profile(p)]
            if not person_profiles:
                return household_mobile, "home", "no non-guest person entities found; fallback to household"
            home_svcs: list[str] = []
            for prof in person_profiles:
                if prof.get("is_home"):
                    for s in prof.get("services") or []:
                        if s not in home_svcs and s not in guest_services:
                            home_svcs.append(s)
            if home_svcs:
                return home_svcs, "home", "household users currently home"
            if is_critical:
                return household_mobile, "everyone", "critical override (nobody home)"
            return [], "home", "nobody currently home"

        # Specific user(s) / person entity / device name(s) (including explicit "guest")
        resolved: list[str] = []
        for tok in aud_tokens:
            low = tok.lower()
            clean_svc = low.removeprefix("notify.")
            if clean_svc in all_mobile and clean_svc not in resolved:
                resolved.append(clean_svc)
                continue
            if f"mobile_app_{clean_svc}" in all_mobile and f"mobile_app_{clean_svc}" not in resolved:
                resolved.append(f"mobile_app_{clean_svc}")
                continue
            for prof in profiles:
                pname = str(prof.get("name") or "").strip().lower()
                peid = str(prof.get("entity_id") or "").strip().lower()
                pfirst = pname.split()[0] if pname else ""
                if low in (pname, peid, pfirst) and low:
                    for s in prof.get("services") or []:
                        if s not in resolved:
                            resolved.append(s)
        if resolved:
            return resolved, ",".join(aud_tokens), "matched requested user/device"
        if is_critical:
            return household_mobile, "everyone", f"critical fallback (unresolved audience: {','.join(aud_tokens)})"
        return [], ",".join(aud_tokens), f"no matching device for audience: {','.join(aud_tokens)}"

    def _get_rules(self) -> dict[str, Any]:
        """Safely retrieve current Otis rules dict."""
        if self.rules_manager is not None and hasattr(self.rules_manager, "get_rules"):
            try:
                loaded = self.rules_manager.get_rules()
                if isinstance(loaded, dict):
                    return loaded
            except Exception:
                pass
        return {}

    def _are_humans_home(self, rules: dict[str, Any]) -> bool:
        """Return True if at least one human person.* is home (or if no human person entities exist)."""
        states_api = getattr(self.hass, "states", None)
        if states_api is None or not hasattr(states_api, "async_all"):
            return True
        try:
            persons = list(states_api.async_all("person") or [])
        except Exception:
            return True
        if not persons:
            return True
        excluded: set[str] = set()
        for key in ("announcement_pet_entities", "ignored_persons"):
            raw = rules.get(key) or []
            if isinstance(raw, str):
                raw = [x.strip() for x in raw.split(",") if x.strip()]
            for item in raw:
                val = str(item or "").strip().lower()
                if val:
                    excluded.add(val)
        human_persons = [
            st for st in persons
            if str(getattr(st, "entity_id", "") or "").strip().lower() not in excluded
        ]
        if not human_persons:
            return True
        return any(str(getattr(st, "state", "") or "").strip().lower() == "home" for st in human_persons)

    @staticmethod
    def _normalize_entity_list(raw: Any) -> list[str]:
        if isinstance(raw, str):
            items = [x.strip() for x in raw.split(",") if x.strip()]
        elif isinstance(raw, (list, tuple, set)):
            items = [str(x or "").strip() for x in raw if str(x or "").strip()]
        else:
            items = []
        out: list[str] = []
        for item in items:
            if item not in out:
                out.append(item)
        return out

    @staticmethod
    def _find_linked_source_for_player(state_obj: Any, player_entity_id: str) -> str | None:
        """Return the matrix amp source name linked to `player_entity_id` via `linked_inputs`, if present."""
        if state_obj is None or not player_entity_id:
            return None
        attrs = getattr(state_obj, "attributes", None) or {}
        linked_inputs = attrs.get("linked_inputs")
        if not isinstance(linked_inputs, dict):
            return None
        target = player_entity_id.strip().lower()
        for src_name, ent_id in linked_inputs.items():
            if str(ent_id or "").strip().lower() == target:
                s_clean = str(src_name or "").strip()
                if s_clean:
                    return s_clean
        return None

    def _get_entity_area_map(self, mp_states: list[Any]) -> dict[str, str]:
        """Resolve media_player entity_id -> lowercase area_id via HA registries."""
        ent_area_map: dict[str, str] = {}
        try:
            ent_reg = er.async_get(self.hass)
            dev_reg = dr.async_get(self.hass)
            for st in mp_states:
                eid = str(getattr(st, "entity_id", "") or "")
                entry = ent_reg.async_get(eid) if ent_reg else None
                aid = getattr(entry, "area_id", None) if entry else None
                if not aid and entry and getattr(entry, "device_id", None) and dev_reg:
                    dev = dev_reg.async_get(entry.device_id)
                    aid = getattr(dev, "area_id", None) if dev else None
                if aid:
                    ent_area_map[eid] = str(aid).lower()
        except Exception:
            pass
        return ent_area_map

    def _get_occupied_areas(self) -> set[str]:
        """Return currently occupied indoor area_ids from presence_manager or positive human occupancy sensors."""
        occupied_areas: set[str] = set()
        try:
            domain_data = (getattr(self.hass, "data", None) or {}).get(DOMAIN) or {}
            pm = domain_data.get("presence_manager")
            if pm is not None and hasattr(pm, "get_occupied_areas"):
                for oa in pm.get_occupied_areas() or []:
                    if oa:
                        occupied_areas.add(str(oa).lower())
        except Exception:
            pass
        if not occupied_areas:
            states_api = getattr(self.hass, "states", None)
            if states_api is not None and hasattr(states_api, "async_all"):
                try:
                    for bst in states_api.async_all("binary_sensor") or []:
                        beid = str(getattr(bst, "entity_id", "") or "").lower()
                        if str(getattr(bst, "state", "") or "").lower() != "on":
                            continue
                        # Enforce positive human presence allowlist (never vehicle/car/package/all camera occupancy!)
                        if any(bad in beid for bad in ("vehicle", "car_", "package", "usps", "ups", "fedex", "all_occupancy", "dog", "pet", "cat")):
                            continue
                        if "person_occupancy" in beid or beid.endswith("_occupancy"):
                            battrs = getattr(bst, "attributes", None) or {}
                            dc = str(battrs.get("device_class") or "").lower()
                            if "person_occupancy" in beid or dc == "occupancy":
                                try:
                                    b_ent = er.async_get(self.hass).async_get(beid)
                                    if b_ent and b_ent.area_id:
                                        occupied_areas.add(str(b_ent.area_id).lower())
                                except Exception:
                                    pass
                except Exception:
                    pass
        return occupied_areas

    def _discover_linked_matrix_zones(
        self,
        player_entity_id: str,
        *,
        excluded_zones: list[str] | None = None,
        target_area: str | None = None,
        is_critical: bool = False,
    ) -> tuple[list[str], dict[str, str]]:
        """Auto-discover matrix amp zones that link `player_entity_id` in their `linked_inputs` attribute."""
        states_api = getattr(self.hass, "states", None)
        if states_api is None or not hasattr(states_api, "async_all"):
            return [], {}
        try:
            mp_states = list(states_api.async_all("media_player") or [])
        except Exception:
            return [], {}

        excl = {e.strip().lower() for e in (excluded_zones or []) if e}
        player_low = player_entity_id.strip().lower()
        matched_states: list[Any] = []
        per_zone_source: dict[str, str] = {}

        for st in mp_states:
            eid = str(getattr(st, "entity_id", "") or "")
            if not eid or eid.lower() == player_low or eid.lower() in excl:
                continue
            st_val = str(getattr(st, "state", "") or "").lower()
            if st_val in ("unavailable", "unknown"):
                continue
            src = self._find_linked_source_for_player(st, player_entity_id)
            if src:
                matched_states.append(st)
                per_zone_source[eid] = src

        if not matched_states:
            return [], {}

        all_zone_ids = [str(getattr(st, "entity_id", "")) for st in matched_states]
        if is_critical:
            return all_zone_ids, per_zone_source

        ent_area_map = self._get_entity_area_map(matched_states)
        occupied_areas = self._get_occupied_areas()
        if occupied_areas:
            occ_zones = [
                eid for eid in all_zone_ids
                if ent_area_map.get(eid, "") in occupied_areas
            ]
            if occ_zones:
                return occ_zones, {eid: per_zone_source[eid] for eid in occ_zones}

        norm_target_area = str(target_area or "").strip().lower().replace(" ", "_")
        if norm_target_area:
            area_zones = [
                eid for eid in all_zone_ids
                if ent_area_map.get(eid, "") == norm_target_area or norm_target_area in eid.lower()
            ]
            if area_zones:
                return area_zones, {eid: per_zone_source[eid] for eid in area_zones}

        # Non-critical fallback when no specific room is occupied: keep announcements indoor-only
        outdoor_kw = (
            "patio", "deck", "porch", "backyard", "frontyard", "pool",
            "outdoor", "outside", "yard", "lanai", "balcony", "garage",
        )
        indoor_zones = [
            eid for eid in all_zone_ids
            if not any(ok in eid.lower() or ok in ent_area_map.get(eid, "") for ok in outdoor_kw)
        ]
        chosen_zones = indoor_zones or all_zone_ids
        return chosen_zones, {eid: per_zone_source[eid] for eid in chosen_zones}

    def _resolve_intelligent_announcement_players(
        self,
        *,
        explicit_player: str | None = None,
        rules: dict[str, Any],
        target_area: str | None = None,
        is_critical: bool = False,
    ) -> list[str]:
        """Intelligently resolve announcement speaker(s) from explicit config, occupied rooms, or smart speaker registry."""
        configured = (
            str(explicit_player or "").strip()
            or str(rules.get("announcement_tts_player") or "").strip()
            or str(rules.get("preferred_speaker") or "").strip()
        )
        if configured:
            return [configured]

        states_api = getattr(self.hass, "states", None)
        if states_api is None or not hasattr(states_api, "async_all"):
            return []

        try:
            mp_states = list(states_api.async_all("media_player") or [])
        except Exception:
            return []
        if not mp_states:
            return []

        # 1. Zero-config priority: if a multi-zone matrix amplifier has a dedicated HA/TTS input
        # linked via `linked_inputs` (e.g., VLC Telnet -> "Home Assistant"), prefer it over standalone
        # smart speakers so whole-home matrix audio works out of the box.
        tts_input_kw = ("vlc", "home_assistant", "home assistant", "tts", "announce", "piper", "mpd")
        avr_skip_kw = ("yamaha", "denon", "onkyo", "marantz", "receiver", "avr", "_tv", "bravia", "shield", "roku", "apple_tv")
        available_eids = {
            str(getattr(st, "entity_id", "") or "").lower(): str(getattr(st, "entity_id", "") or "")
            for st in mp_states
            if str(getattr(st, "state", "") or "").lower() not in ("unavailable", "unknown")
        }
        linked_candidates: list[tuple[int, str]] = []
        seen_linked: set[str] = set()
        for st in mp_states:
            attrs = getattr(st, "attributes", None) or {}
            raw_links = attrs.get("linked_inputs")
            if not isinstance(raw_links, dict):
                continue
            for src_name, target_eid in raw_links.items():
                t_low = str(target_eid or "").strip().lower()
                if not t_low or t_low in seen_linked or t_low not in available_eids:
                    continue
                if any(bad in t_low for bad in avr_skip_kw):
                    continue
                seen_linked.add(t_low)
                s_low = str(src_name or "").lower()
                is_dedicated_tts = any(k in t_low or k in s_low for k in tts_input_kw)
                linked_candidates.append((20 if is_dedicated_tts else 5, available_eids[t_low]))
        dedicated_matrix_tts = [eid for sc, eid in sorted(linked_candidates, key=lambda x: (-x[0], x[1])) if sc >= 20]
        if dedicated_matrix_tts:
            return [dedicated_matrix_tts[0]]

        ent_area_map = self._get_entity_area_map(mp_states)
        occupied_areas = self._get_occupied_areas()

        # Filter & rank available smart speakers (excluding TVs, AVRs, matrix amp zones, mobile phones, appliances)
        exclude_kw = (
            "_tv", "bravia", "shield", "roku", "apple_tv", "fire_tv", "google_tv", "googletv",
            "yamaha", "denon", "onkyo", "marantz", "matrix_amp", "amp_", "mobile", "fridge",
            "incontrol", "travel", "bridge", "everywhere", "this_device",
        )
        speaker_kw = (
            "alexa", "echo", "sonos", "homepod", "nest", "google_home", "speaker",
            "voice", "assist", "snapcast", "squeezebox", "mass_", "music_assistant", "tablet",
        )
        living_kw = ("great_room", "living", "family", "kitchen", "hallway", "foyer")
        norm_target_area = str(target_area or "").strip().lower().replace(" ", "_")

        candidates: list[tuple[int, str, str]] = []
        for st in mp_states:
            eid = str(getattr(st, "entity_id", "") or "")
            st_val = str(getattr(st, "state", "") or "").lower()
            if not eid or st_val in ("unavailable", "unknown"):
                continue
            low = eid.lower()
            if any(bad in low for bad in exclude_kw):
                continue
            is_speaker = any(good in low for good in speaker_kw)
            if not is_speaker:
                continue
            area_id = ent_area_map.get(eid, "")
            # Score: occupied room match > target area match > living hub > other smart speaker
            score = 10
            if "tablet" in low:
                score -= 4  # prefer dedicated smart speakers over wall tablets
            if area_id and area_id in occupied_areas:
                score += 40
            if norm_target_area and (area_id == norm_target_area or norm_target_area in low):
                score += 25
            if any(lk in area_id or lk in low for lk in living_kw):
                score += 12
            candidates.append((score, eid, area_id))

        if not candidates:
            if linked_candidates:
                linked_candidates.sort(key=lambda x: (-x[0], x[1]))
                return [linked_candidates[0][1]]
            return []

        candidates.sort(key=lambda x: (-x[0], x[1]))

        # If humans are detected in specific rooms with speakers, announce in those occupied rooms!
        occ_speakers = [eid for sc, eid, aid in candidates if aid and aid in occupied_areas]
        if occ_speakers:
            if is_critical:
                return occ_speakers[:4]
            return occ_speakers[:2]

        # If target_area has a dedicated speaker, prefer it
        if norm_target_area:
            area_speakers = [eid for _sc, eid, aid in candidates if aid == norm_target_area or norm_target_area in eid.lower()]
            if area_speakers:
                return [area_speakers[0]]

        # Otherwise return primary living-area smart speaker(s)
        return [candidates[0][1]]

    async def _async_announce_audio(
        self,
        *,
        spoken_text: str,
        media_url: str | None = None,
        explicit_player: str | None = None,
        target_area: str | None = None,
        quiet_active: bool = False,
        is_critical: bool = False,
        explicit_tts_forced: bool = False,
        context: Context | None = None,
    ) -> dict[str, Any]:
        """Orchestrate smart TTS / chime announcement with intelligent auto-speaker routing and amp pre/post-flight."""
        rules = self._get_rules()
        announcements_allowed = bool(rules.get("announcements_enabled", True)) and bool(
            rules.get("voice_announcements_enabled", True)
        )
        if not announcements_allowed and not (explicit_tts_forced and explicit_player):
            return {"announced": False, "suppressed": True, "reason": "announcements disabled in rules", "target": None}

        players = self._resolve_intelligent_announcement_players(
            explicit_player=explicit_player,
            rules=rules,
            target_area=target_area,
            is_critical=is_critical,
        )
        if not players:
            _LOGGER.warning(
                "Smart Notification spoken announcement skipped: no announcement_tts_player configured and no available smart speaker discovered"
            )
            return {"announced": False, "suppressed": False, "reason": "no announcement speaker configured or discovered", "target": None}

        player = players[0]

        if quiet_active and not is_critical:
            return {"announced": False, "suppressed": True, "reason": "quiet hours active", "target": player}

        if rules.get("announcement_suppress_when_no_humans_home", True) and not is_critical:
            if not self._are_humans_home(rules):
                return {"announced": False, "suppressed": True, "reason": "no humans currently home", "target": player}

        zones = self._normalize_entity_list(rules.get("announcement_zones"))
        excluded_zones = self._normalize_entity_list(rules.get("announcement_excluded_zones"))
        pause_targets = self._normalize_entity_list(rules.get("announcement_pause_targets"))
        zone_source = str(rules.get("announcement_zone_source_name") or "").strip()
        effective_zone_sources: dict[str, str] = {}
        if not zones:
            auto_zones, auto_sources = self._discover_linked_matrix_zones(
                player,
                excluded_zones=excluded_zones,
                target_area=target_area,
                is_critical=is_critical,
            )
            if auto_zones:
                zones = auto_zones
                effective_zone_sources.update(auto_sources)
        restore_state = bool(rules.get("announcement_restore_state", True))
        raw_vol = rules.get("announcement_tts_volume")
        target_vol: float | None = None
        if raw_vol is not None and raw_vol != "":
            try:
                v = float(raw_vol)
                if 0.0 <= v <= 1.0:
                    target_vol = v
                elif 1.0 < v <= 100.0:
                    target_vol = round(v / 100.0, 2)
            except (TypeError, ValueError):
                target_vol = None

        states_api = getattr(self.hass, "states", None)
        has_state_get = states_api is not None and hasattr(states_api, "get")

        def _get_state(eid: str) -> Any:
            if not has_state_get:
                return None
            try:
                return states_api.get(eid)
            except Exception:
                return None

        # 1. Pre-flight snapshot for restore
        snapshots: dict[str, dict[str, Any]] = {}
        active_zones = [z for z in zones if z not in excluded_zones]
        needs_orchestration = bool(active_zones or excluded_zones or pause_targets)
        if restore_state and needs_orchestration:
            for eid in list(dict.fromkeys([player, *active_zones, *excluded_zones])):
                st = _get_state(eid)
                if st is not None:
                    attrs = getattr(st, "attributes", None) or {}
                    snapshots[eid] = {
                        "state": str(getattr(st, "state", "") or "").lower(),
                        "volume_level": attrs.get("volume_level"),
                        "source": attrs.get("source"),
                    }

        # 2. Pause currently playing media targets
        paused_entities: list[str] = []
        for eid in pause_targets:
            st = _get_state(eid)
            if st is not None and str(getattr(st, "state", "") or "").lower() == "playing":
                try:
                    await self.hass.services.async_call(
                        "media_player", "media_pause", {"entity_id": eid}, blocking=False, context=context
                    )
                    paused_entities.append(eid)
                except Exception as err:
                    _LOGGER.debug("Announcement pause failed for %s: %s", eid, err)

        # 3. Power on / route active multi-zone amp zones & mute excluded zones
        for eid in active_zones:
            st = _get_state(eid)
            st_val = str(getattr(st, "state", "") or "").lower() if st is not None else ""
            if st_val in ("off", "standby"):
                try:
                    await self.hass.services.async_call(
                        "media_player", "turn_on", {"entity_id": eid}, blocking=False, context=context
                    )
                except Exception as err:
                    _LOGGER.debug("Announcement turn_on failed for %s: %s", eid, err)
            resolved_source = zone_source or effective_zone_sources.get(eid) or (
                self._find_linked_source_for_player(st, player) or ""
            )
            if resolved_source:
                effective_zone_sources[eid] = resolved_source
                cur_src = str((getattr(st, "attributes", None) or {}).get("source") or "") if st is not None else ""
                if cur_src != resolved_source:
                    try:
                        await self.hass.services.async_call(
                            "media_player",
                            "select_source",
                            {"entity_id": eid, "source": resolved_source},
                            blocking=False,
                            context=context,
                        )
                    except Exception as err:
                        _LOGGER.debug("Announcement select_source failed for %s: %s", eid, err)

        for eid in excluded_zones:
            st = _get_state(eid)
            st_val = str(getattr(st, "state", "") or "").lower() if st is not None else ""
            if st_val not in ("off", "standby", "unavailable", "unknown"):
                try:
                    await self.hass.services.async_call(
                        "media_player",
                        "volume_set",
                        {"entity_id": eid, "volume_level": 0.0},
                        blocking=False,
                        context=context,
                    )
                except Exception as err:
                    _LOGGER.debug("Announcement mute failed for %s: %s", eid, err)

        # 4. Set TTS player volume if configured and different
        if target_vol is not None and needs_orchestration:
            pst = _get_state(player)
            cur_v = (getattr(pst, "attributes", None) or {}).get("volume_level") if pst is not None else None
            if cur_v is None or abs(float(cur_v) - target_vol) > 0.01:
                try:
                    await self.hass.services.async_call(
                        "media_player",
                        "volume_set",
                        {"entity_id": player, "volume_level": target_vol},
                        blocking=False,
                        context=context,
                    )
                except Exception as err:
                    _LOGGER.debug("Announcement volume_set failed for %s: %s", player, err)

        # 4b. Brief settle delay when multi-zone amp zones were powered on / switched so audio is never clipped
        if active_zones:
            await asyncio.sleep(0.8)

        # 5. Play media_url chime OR smart-protocol TTS speech (Alexa announce vs tts.speak vs tts.*_say)
        clean_media_url = str(media_url or "").strip()
        delivered_label = ""
        services_api = getattr(self.hass, "services", None)
        has_alexa_svc = bool(
            services_api is not None
            and hasattr(services_api, "has_service")
            and services_api.has_service("notify", "alexa_media")
        )
        alexa_targets = [p for p in players if "alexa" in p.lower() or "echo" in p.lower()]
        try:
            if clean_media_url:
                await self.hass.services.async_call(
                    "media_player",
                    "play_media",
                    {
                        "entity_id": player,
                        "media_content_id": clean_media_url,
                        "media_content_type": "music",
                    },
                    blocking=False,
                    context=context,
                )
                delivered_label = f"media_player.play_media:{player}"
            elif alexa_targets and has_alexa_svc:
                # Alexa Media Player requires notify.alexa_media with type='announce' (it rejects tts.cloud_say)
                await self.hass.services.async_call(
                    "notify",
                    "alexa_media",
                    {
                        "target": alexa_targets,
                        "message": spoken_text,
                        "data": {"type": "announce"},
                    },
                    blocking=False,
                    context=context,
                )
                delivered_label = f"notify.alexa_media:{','.join(alexa_targets)}"
            else:
                tts_svc_raw = str(rules.get("announcement_tts_service") or "tts.cloud_say").strip()
                if "." in tts_svc_raw:
                    tts_domain, tts_service = tts_svc_raw.split(".", 1)
                else:
                    tts_domain, tts_service = "tts", tts_svc_raw or "cloud_say"
                if tts_domain not in ("tts", "notify"):
                    tts_domain, tts_service = "tts", "cloud_say"
                if tts_domain == "tts" and tts_service == "speak":
                    # HA's tts.speak requires entity_id='tts.<engine>' alongside media_player_entity_id
                    tts_engine_eid = ""
                    if states_api is not None and hasattr(states_api, "async_all"):
                        try:
                            tts_eids = [
                                str(getattr(ts, "entity_id", ""))
                                for ts in (states_api.async_all("tts") or [])
                                if str(getattr(ts, "state", "")).lower() not in ("unavailable",)
                            ]
                            tts_engine_eid = next(
                                (e for e in tts_eids if "cloud" in e or "piper" in e),
                                tts_eids[0] if tts_eids else "",
                            )
                        except Exception:
                            tts_engine_eid = ""
                    payload: dict[str, Any] = {
                        "media_player_entity_id": player,
                        "message": spoken_text,
                        **({"entity_id": tts_engine_eid} if tts_engine_eid else {}),
                    }
                else:
                    payload = {"entity_id": player, "message": spoken_text}
                await self.hass.services.async_call(
                    tts_domain,
                    tts_service,
                    payload,
                    blocking=False,
                    context=context,
                )
                delivered_label = f"{tts_domain}.{tts_service}:{player}"
        except Exception as err:
            _LOGGER.warning("Announcement playback failed for %s: %s", player, err)
            return {"announced": False, "suppressed": False, "reason": f"playback error: {err}", "target": player, "error": str(err)}

        # 6. Post-flight: wait for playback to START first (avoiding immediate restore before TTS begins!),
        # then wait for playback to finish before resuming paused targets & restoring amp zones.
        if needs_orchestration:
            started_playing = False
            for _ in range(6):
                pst = _get_state(player)
                if pst is not None and str(getattr(pst, "state", "") or "").lower() == "playing":
                    started_playing = True
                    break
                await asyncio.sleep(0.5)
            if started_playing:
                for _ in range(24):
                    pst = _get_state(player)
                    if pst is None or str(getattr(pst, "state", "") or "").lower() != "playing":
                        break
                    await asyncio.sleep(0.5)
            else:
                await asyncio.sleep(max(2.0, min(8.0, len(spoken_text) / 14.0)))

            for eid in paused_entities:
                try:
                    await self.hass.services.async_call(
                        "media_player", "media_play", {"entity_id": eid}, blocking=False, context=context
                    )
                except Exception as err:
                    _LOGGER.debug("Announcement resume failed for %s: %s", eid, err)

            if restore_state and snapshots:
                for eid, snap in snapshots.items():
                    try:
                        if snap.get("state") in ("off", "standby") and eid in active_zones:
                            await self.hass.services.async_call(
                                "media_player", "turn_off", {"entity_id": eid}, blocking=False, context=context
                            )
                            continue
                        routed_src = effective_zone_sources.get(eid) or zone_source
                        if snap.get("source") and eid in active_zones and routed_src and snap["source"] != routed_src:
                            await self.hass.services.async_call(
                                "media_player",
                                "select_source",
                                {"entity_id": eid, "source": snap["source"]},
                                blocking=False,
                                context=context,
                            )
                        if snap.get("volume_level") is not None and (eid in excluded_zones or eid == player):
                            await self.hass.services.async_call(
                                "media_player",
                                "volume_set",
                                {"entity_id": eid, "volume_level": float(snap["volume_level"])},
                                blocking=False,
                                context=context,
                            )
                    except Exception as err:
                        _LOGGER.debug("Announcement restore failed for %s: %s", eid, err)

        if active_zones:
            _LOGGER.info(
                "Smart Notification spoken announcement delivered via %s (zones=%s, sources=%s)",
                delivered_label,
                active_zones,
                effective_zone_sources,
            )
        else:
            _LOGGER.info("Smart Notification spoken announcement delivered via %s", delivered_label)
        return {"announced": True, "suppressed": False, "reason": "announced", "target": delivered_label, "zones": active_zones}

    async def _async_dispatch_tablet_popups(
        self,
        *,
        title: str,
        message: str,
        severity: str,
        camera_entity_id: str | None,
        signed_url: str | None,
        context: Context | None = None,
    ) -> list[str]:
        """Open fullscreen Browser Mod alert popups on dynamically discovered tablet/kiosk browsers."""
        services_api = getattr(self.hass, "services", None)
        if services_api is None or not hasattr(services_api, "has_service"):
            return []
        try:
            if not services_api.has_service("browser_mod", "popup"):
                return []
        except Exception:
            return []

        states_api = getattr(self.hass, "states", None)
        if states_api is None or not hasattr(states_api, "async_all"):
            return []
        try:
            all_sensors = list(states_api.async_all("sensor") or [])
        except Exception:
            return []

        preferred_ids: list[str] = []
        fallback_ids: list[str] = []
        for st in all_sensors:
            eid = str(getattr(st, "entity_id", "") or "").lower()
            if not eid.endswith("_browser_id"):
                continue
            val = str(getattr(st, "state", "") or "").strip()
            if not val or val.lower() in ("unknown", "unavailable", "none"):
                continue
            attrs = getattr(st, "attributes", None) or {}
            fname = str(attrs.get("friendly_name") or "").lower()
            hay = f"{eid} {fname}"
            if any(k in hay for k in ("tablet", "kiosk", "wallpanel")):
                if val not in preferred_ids:
                    preferred_ids.append(val)
            elif val not in fallback_ids:
                fallback_ids.append(val)

        target_ids = preferred_ids or fallback_ids
        if not target_ids:
            return []

        cards: list[dict[str, Any]] = [
            {
                "type": "markdown",
                "content": f"**{title}**\n\n{message}" if message else f"**{title}**",
            }
        ]
        if camera_entity_id:
            cards.append({
                "type": "picture-glance",
                "title": "Live View",
                "camera_image": camera_entity_id,
                "entities": [],
                "tap_action": {"action": "more-info"},
            })
        if signed_url:
            cards.append({
                "type": "picture",
                "image": signed_url,
            })

        if severity in ("critical", "emergency"):
            try:
                alarm_eids = [
                    str(getattr(s, "entity_id", ""))
                    for s in (states_api.async_all("alarm_control_panel") or [])
                    if str(getattr(s, "entity_id", "")).startswith("alarm_control_panel.")
                ]
            except Exception:
                alarm_eids = []
            if alarm_eids:
                cards.append({
                    "type": "entities",
                    "title": "Quick Actions",
                    "show_header_toggle": False,
                    "entities": [{"entity": eid} for eid in alarm_eids[:2]],
                })

        cards.append({
            "type": "button",
            "name": "Dismiss Alert",
            "icon": "mdi:close-circle-outline",
            "show_state": False,
            "tap_action": {
                "action": "fire-dom-event",
                "browser_mod": {"service": "browser_mod.close_popup"},
            },
        })

        popped: list[str] = []
        for browser_id in target_ids:
            try:
                await self.hass.services.async_call(
                    "browser_mod",
                    "popup",
                    {
                        "deviceID": browser_id,
                        "title": title,
                        "dismissable": True,
                        "autoclose": False,
                        "size": "wide",
                        "content": {"type": "vertical-stack", "cards": cards},
                    },
                    blocking=False,
                    context=context,
                )
                popped.append(f"browser_mod:{browser_id}")
            except Exception as err:
                _LOGGER.debug("browser_mod.popup failed for %s: %s", browser_id, err)
        return popped

    async def async_notify(
        self,
        *,
        title: str,
        message: str = "",
        severity: str | None = None,
        icon: str | None = None,
        area: str | None = None,
        room: str | None = None,
        metric: str | None = None,
        metric_label: str | None = None,
        camera_entity_id: str | None = None,
        snapshot_bytes: bytes | None = None,
        url: str | None = None,
        dashboard_url_path: str = DEFAULT_DASHBOARD_PATH,
        tag: str | None = None,
        audience: str | list[str] | None = "auto",
        targets: list[str] | str | None = None,
        actions: list[dict[str, Any]] | None = None,
        actionable: bool | str | None = "auto",
        snooze_minutes: int = DEFAULT_SNOOZE_MINUTES,
        persistent: bool | str | None = "auto",
        tts: bool | str | None = "auto",
        tts_media_player: str | None = None,
        media_url: str | None = None,
        popup_tablets: bool | str = "auto",
        theme: str | None = None,
        render_banner: bool = True,
        respect_quiet_hours: bool = True,
        dedup_seconds: int = DEFAULT_DEDUP_SECONDS,
        context: Context | None = None,
        ha_user: Any = None,
        now: datetime | None = None,
        _is_completion_broadcast: bool = False,
        _action_id_override: str | None = None,
    ) -> dict[str, Any]:
        """Render banner (optional) and route notification across Companion App, Drawer, and TTS."""
        clean_title, clean_message, has_reminder_tag = strip_reminder_prefix(title, message)
        inferred = self.infer_context(
            title=clean_title,
            message=clean_message,
            severity=severity,
            icon=icon,
            area=area,
            room=room,
            metric=metric,
            metric_label=metric_label,
            camera_entity_id=camera_entity_id,
            snapshot_bytes=snapshot_bytes,
            explicit_url=url,
            dashboard_url_path=dashboard_url_path,
            ha_user=ha_user,
            now=now,
        )
        sev = inferred["severity"]
        eff_icon = inferred["icon"]
        deep_link = inferred["deep_link"]
        display_room = inferred["room"]
        eff_metric = inferred["metric"]
        eff_metric_label = inferred["metric_label"]
        eff_camera = inferred["camera_entity_id"]
        is_critical = sev in _CRITICAL_SEVERITIES

        # Tag deduplication (critical/emergency alerts always deliver)
        clean_tag = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(tag or "").strip()).strip("_")[:48] or None
        fingerprint = hashlib.sha256(f"{clean_title}|{clean_message}|{sev}|{display_room}|{eff_metric}".encode()).hexdigest()[:16]
        if not is_critical and self._check_and_record_dedup(clean_tag, fingerprint, int(dedup_seconds)):
            return {
                "success": True,
                "deduplicated": True,
                "tag": clean_tag,
                "deep_link": deep_link,
                "delivered_targets": [],
            }

        quiet_active = bool(respect_quiet_hours) and not is_critical and self._is_quiet_hours(now=now)
        silent_push = quiet_active and sev in _QUIET_SUPPRESS_SEVERITIES

        # 1. Render high-DPI PNG banner into private .storage + sign URL
        banner_info: dict[str, Any] = {}
        signed_url: str | None = None
        if render_banner and HAS_PILLOW:
            spec = NotificationBannerSpec(
                title=clean_title,
                message=clean_message,
                severity=sev,
                icon=eff_icon,
                room=display_room,
                metric=eff_metric,
                metric_label=eff_metric_label,
                theme=theme,
                tag=clean_tag,
                category=inferred["category"],
                calendar_date=inferred["calendar_date"],
                snapshot_bytes=snapshot_bytes,
                camera_entity_id=eff_camera,
            )
            banner_info = await self.async_render_banner(spec, ha_user=ha_user)
            if banner_info.get("success"):
                signed_url = banner_info.get("signed_url")

        # 2. Build contextual action buttons + intelligent Done/Snooze + automatic "Open <Room>" URI action
        canonical_icon = _ICON_ALIASES.get(str(eff_icon or "bell").strip().lower(), str(eff_icon or "bell").strip().lower())
        mobile_tag = clean_tag or f"otis_{fingerprint}"
        raw_custom_actions: list[dict[str, str]] = []
        for act in actions or []:
            if not isinstance(act, dict):
                continue
            act_title = str(act.get("title") or "").strip()
            act_id = str(act.get("action") or "").strip()
            if not act_title or not act_id:
                continue
            entry: dict[str, str] = {"action": act_id, "title": act_title}
            act_uri = str(act.get("uri") or "").strip()
            if act_uri.startswith("/") and not act_uri.startswith("//"):
                entry["uri"] = act_uri
            raw_custom_actions.append(entry)

        if _is_completion_broadcast:
            is_actionable, actionable_reason = False, "completion broadcast"
        else:
            is_actionable, actionable_reason = classify_actionable(
                clean_title,
                clean_message,
                canonical_icon=canonical_icon,
                severity=sev,
                explicit_actionable=actionable,
                has_reminder_tag=has_reminder_tag,
                custom_actions=raw_custom_actions,
            )

        eff_snooze_min = max(1, int(snooze_minutes or DEFAULT_SNOOZE_MINUTES))
        action_id: str | None = None
        norm_actions: list[dict[str, str]] = []
        if is_actionable:
            action_id = (
                str(_action_id_override).strip()
                if _action_id_override
                else hashlib.sha256(f"{mobile_tag}|{time.time_ns()}".encode()).hexdigest()[:10]
            )
            norm_actions.append({"action": f"{ACTION_PREFIX_DONE}{action_id}", "title": "Done"})
            norm_actions.append({"action": f"{ACTION_PREFIX_SNOOZE}{action_id}", "title": f"Snooze {eff_snooze_min}m"})
            for custom_act in raw_custom_actions:
                if len(norm_actions) < 3:
                    norm_actions.append(custom_act)
        else:
            norm_actions.extend(raw_custom_actions)

        if deep_link and len(norm_actions) < 3 and not any(a.get("uri") == deep_link for a in norm_actions):
            norm_actions.append({"action": "URI", "title": f"Open {display_room}" if display_room else "Open", "uri": deep_link})

        sev_hex, _sev_lbl = SEVERITY_STYLES.get(sev, SEVERITY_STYLES["info"])
        interruption = (
            "critical"
            if sev in ("critical", "emergency")
            else "time-sensitive"
            if sev in ("alert", "warning", "high")
            else "passive"
            if silent_push
            else "active"
        )

        # 3. Companion App payload (unified iOS + Android schema with DND/Bedtime bypass on critical alerts)
        is_alarm_alert = bool(
            str(eff_icon or "").strip().lower() == "alarm"
            or "alarm" in str(clean_tag or "").lower()
            or "alarm pending" in clean_title.lower()
            or "alarm triggered" in clean_title.lower()
        )
        push_payload: dict[str, Any] = {"interruption-level": interruption}
        if is_critical:
            push_payload["sound"] = {
                "name": "default",
                "critical": 1,
                "volume": 1.0,
            }
        mobile_data: dict[str, Any] = {
            "url": deep_link,
            "clickAction": deep_link,
            "notification_icon": _MDI_ICON_MAP.get(canonical_icon, "mdi:bell-ring"),
            "color": sev_hex,
            "channel": (
                "alarm_stream_max"
                if (is_critical and is_alarm_alert)
                else ("alarm_stream" if is_critical else f"otis_{sev}")
            ),
            "importance": "low" if silent_push else ("high" if is_critical else "default"),
            "push": push_payload,
        }
        if is_critical:
            mobile_data["priority"] = "high"
            mobile_data["ttl"] = 0
            mobile_data["vibrationPattern"] = "100, 1000, 100, 1000, 100"
            mobile_data["ledColor"] = sev_hex
            mobile_data["alert_once"] = False
            mobile_data["sticky"] = True
            if is_alarm_alert:
                mobile_data["persistent"] = True
        mobile_data["tag"] = mobile_tag
        mobile_data["group"] = f"otis_{sev}"
        if signed_url:
            mobile_data["image"] = signed_url
            mobile_data["icon_url"] = signed_url
            mobile_data["attachment"] = {"url": signed_url, "content-type": "png"}
        if norm_actions:
            mobile_data["actions"] = norm_actions[:3]

        delivered: list[str] = []
        errors: list[str] = []
        mobile_services, resolved_audience, audience_reason = await self._async_resolve_audience(
            audience=audience,
            explicit_targets=targets,
            combined_text=f"{clean_title or ''} {clean_message or ''}",
            canonical_icon=canonical_icon,
            studio_key=str(inferred.get("studio") or "home"),
            is_critical=is_critical,
        )
        body_text = clean_message or clean_title
        if metric:
            body_text = f"{body_text} ({metric})" if clean_message else f"{metric_label + ': ' if metric_label else ''}{metric}"

        seen_svcs: set[str] = set()
        notified_mobile_svcs: list[str] = []
        dedup_key = clean_tag or f"auto_{fingerprint}"
        semantic_update_key = self._extract_semantic_update_key(clean_title, body_text, canonical_icon)
        semantic_update_window = max(int(dedup_seconds), 600) if semantic_update_key else 0

        async def _send_batch(batch_svcs: list[str]) -> None:
            eligible: list[str] = []
            for svc_name in batch_svcs:
                if svc_name in seen_svcs:
                    continue
                seen_svcs.add(svc_name)
                if not is_critical and self._is_device_deduped(svc_name, dedup_key, fingerprint, int(dedup_seconds)):
                    continue
                if (
                    not is_critical
                    and semantic_update_key
                    and self._is_device_deduped(svc_name, semantic_update_key, semantic_update_key, semantic_update_window)
                ):
                    _LOGGER.debug(
                        "Skipping duplicate cross-source update push to notify.%s (%s)",
                        svc_name,
                        semantic_update_key,
                    )
                    continue
                eligible.append(svc_name)

            if not eligible:
                return

            async def _push_one(svc_name: str) -> tuple[str, Exception | None]:
                try:
                    await asyncio.wait_for(
                        self.hass.services.async_call(
                            "notify",
                            svc_name,
                            {"title": clean_title, "message": body_text, "data": mobile_data},
                            blocking=True,
                            context=context,
                        ),
                        timeout=8.0,
                    )
                    return svc_name, None
                except (TimeoutError, asyncio.TimeoutError) as err:
                    return svc_name, err
                except Exception as err:
                    return svc_name, err

            outcomes = await asyncio.gather(*(_push_one(s) for s in eligible), return_exceptions=False)
            for svc_name, err in outcomes:
                if err is None:
                    delivered.append(f"notify.{svc_name}")
                    notified_mobile_svcs.append(svc_name)
                else:
                    _LOGGER.debug("Mobile notify.%s failed: %s", svc_name, err)
                    errors.append(f"notify.{svc_name}: {err}")

        await _send_batch(mobile_services)

        # Fallback: if audience='auto' resolved to a narrowed set and every push failed,
        # retry any remaining household mobile services so phones never silently miss alerts.
        aud_is_auto = audience is None or (isinstance(audience, str) and audience.strip().lower() in ("", "auto"))
        if not notified_mobile_svcs and not targets and aud_is_auto:
            all_fallback, _, _ = await self._async_resolve_audience(
                audience="everyone",
                explicit_targets=None,
                combined_text=f"{clean_title or ''} {clean_message or ''}",
                canonical_icon=canonical_icon,
                studio_key=str(inferred.get("studio") or "home"),
                is_critical=is_critical,
            )
            untried = [s for s in all_fallback if s not in seen_svcs]
            if untried:
                _LOGGER.debug("Auto-audience push failed on primary targets; retrying fallback household devices: %s", untried)
                await _send_batch(untried)

        # 4. HA Persistent Notification Drawer (auto = warning/high/alert/critical/emergency only)
        if persistent is None or (isinstance(persistent, str) and persistent.strip().lower() == "auto"):
            should_persist = sev in _PERSIST_AUTO_SEVERITIES
        elif isinstance(persistent, bool):
            should_persist = persistent
        else:
            should_persist = str(persistent).strip().lower() in ("true", "1", "yes", "on", "always")

        if should_persist:
            md_lines: list[str] = []
            if signed_url:
                md_lines.append(f"![{clean_title}]({signed_url})")
            if clean_message:
                md_lines.append(clean_message)
            if metric:
                md_lines.append(f"**{metric_label or 'Metric'}:** {metric}")
            link_label = f"Open {display_room}" if display_room else "Open"
            md_lines.append(f"[{link_label}]({deep_link})")
            pn_payload: dict[str, Any] = {
                "title": clean_title,
                "message": "\n\n".join(md_lines),
            }
            if clean_tag:
                pn_payload["notification_id"] = f"otis_{clean_tag}"
            try:
                await self.hass.services.async_call(
                    "persistent_notification",
                    "create",
                    pn_payload,
                    blocking=False,
                    context=context,
                )
                delivered.append("persistent_notification.create")
            except Exception as err:
                _LOGGER.debug("persistent_notification.create failed: %s", err)
                errors.append(f"persistent_notification.create: {err}")

        # Record pending actionable task so Done / Snooze taps can broadcast to exact same devices
        if is_actionable and action_id:
            if len(self._pending_actions) > 100:
                oldest = sorted(
                    self._pending_actions.items(),
                    key=lambda kv: (not kv[1].get("completed", False), kv[1].get("created_at", 0.0)),
                )
                for old_key, _old_val in oldest[:25]:
                    self._pending_actions.pop(old_key, None)
            existing_rec = self._pending_actions.get(action_id)
            base_task_title = (
                str(existing_rec["title"])
                if existing_rec and _action_id_override
                else re.sub(r"\s*\(Snoozed\)\s*$", "", clean_title, flags=re.I).strip() or clean_title
            )
            self._pending_actions[action_id] = {
                "action_id": action_id,
                "title": base_task_title,
                "message": clean_message,
                "severity": sev,
                "icon": eff_icon,
                "area": area,
                "room": display_room,
                "deep_link": deep_link,
                "tag": mobile_tag,
                "clean_tag": clean_tag,
                "mobile_services": notified_mobile_svcs or list(mobile_services),
                "snooze_minutes": eff_snooze_min,
                "persisted_in_ha": should_persist,
                "completed": False,
                "snooze_count": int(existing_rec.get("snooze_count", 0)) if existing_rec else 0,
                "created_at": existing_rec.get("created_at", time.time()) if existing_rec else time.time(),
            }

        # 5. Smart Spoken / Chime Announcement (auto | always | never + multi-zone amp orchestration)
        rules = self._get_rules()
        should_speak, tts_reason = classify_audio_announcement(
            tts=False if _is_completion_broadcast else tts,
            severity=sev,
            canonical_icon=canonical_icon,
            is_actionable=is_actionable,
            has_reminder_tag=has_reminder_tag,
            has_media_url=bool(str(media_url or "").strip()),
            combined_text=f"{clean_title or ''} {clean_message or ''}",
            auto_categories=rules.get("announcement_auto_categories"),
        )
        tts_suppressed = False
        tts_announced = False
        explicit_tts_forced = (
            (isinstance(tts, bool) and tts is True)
            or (isinstance(tts, str) and tts.strip().lower() in ("always", "true", "1", "yes", "on"))
        )
        if should_speak:
            spoken = f"{clean_title}. {clean_message}".strip() if clean_message else clean_title
            ann_res = await self._async_announce_audio(
                spoken_text=spoken,
                media_url=media_url,
                explicit_player=tts_media_player,
                target_area=area or room or display_room,
                quiet_active=quiet_active,
                is_critical=is_critical,
                explicit_tts_forced=explicit_tts_forced,
                context=context,
            )
            tts_announced = bool(ann_res.get("announced"))
            tts_suppressed = bool(ann_res.get("suppressed"))
            if ann_res.get("reason") and not tts_announced:
                tts_reason = str(ann_res["reason"])
            if tts_announced and ann_res.get("target"):
                delivered.append(str(ann_res["target"]))
            if ann_res.get("error"):
                errors.append(f"tts: {ann_res['error']}")

        # 6. Fullscreen Tablet Popups (Browser Mod) on critical/emergency alerts or explicit popup_tablets=True
        if isinstance(popup_tablets, bool):
            should_popup = popup_tablets
        else:
            pop_mode = str(popup_tablets or "auto").strip().lower()
            should_popup = pop_mode in ("always", "true", "1", "yes", "on") or (
                pop_mode == "auto" and sev in ("critical", "emergency")
            )
        tablet_popups: list[str] = []
        if should_popup and not _is_completion_broadcast:
            tablet_popups = await self._async_dispatch_tablet_popups(
                title=clean_title,
                message=body_text,
                severity=sev,
                camera_entity_id=eff_camera,
                signed_url=signed_url,
                context=context,
            )
            delivered.extend(tablet_popups)

        _LOGGER.info(
            "Otis Notify '%s' [sev=%s, audience=%s]: delivered=%s, tts=%s, popups=%d, errors=%d",
            clean_title,
            sev,
            resolved_audience,
            delivered,
            tts_announced,
            len(tablet_popups),
            len(errors),
        )

        return {
            "success": True,
            "deduplicated": False,
            "severity": sev,
            "icon": eff_icon,
            "category": inferred["category"],
            "room": display_room,
            "metric": eff_metric,
            "camera_entity_id": eff_camera,
            "deep_link": deep_link,
            "quiet_hours_active": quiet_active,
            "silent_push": silent_push,
            "tts_announced": tts_announced,
            "tts_suppressed": tts_suppressed,
            "tts_reason": tts_reason,
            "tablet_popups": tablet_popups,
            "tag": clean_tag,
            "audience": resolved_audience,
            "audience_reason": audience_reason,
            "actionable": is_actionable,
            "actionable_reason": actionable_reason,
            "action_id": action_id,
            "persisted_in_ha": should_persist,
            "banner": banner_info if banner_info else None,
            "signed_url": signed_url,
            "delivered_targets": delivered,
            "errors": errors,
        }

    def sign_media_path(self, filename: str, expiry_seconds: int = DEFAULT_SIGNED_TTL_SECONDS) -> str:
        """Return a signed HA HTTP URL for a rendered notification banner."""
        safe_name = os.path.basename(str(filename or ""))
        rel_url = f"/api/otis_ai/media/notifications/{safe_name}"
        return sign_ha_http_path(self.hass, rel_url, timedelta(seconds=max(60, int(expiry_seconds))))

    def _resolve_active_theme(self, explicit_theme: str | None) -> str | None:
        if explicit_theme:
            return explicit_theme
        if self.rules_manager is not None and hasattr(self.rules_manager, "get_rules"):
            try:
                rules = self.rules_manager.get_rules() or {}
                if isinstance(rules, dict) and rules.get("theme"):
                    return str(rules["theme"])
            except Exception:
                pass
        return None

    async def _async_fetch_camera_snapshot(
        self,
        camera_entity_id: str,
        *,
        ha_user: Any = None,
    ) -> bytes | None:
        """Fetch live camera snapshot bytes respecting non-admin entity read permissions."""
        eid = str(camera_entity_id or "").strip()
        if not eid.startswith("camera."):
            return None
        if ha_user is not None and not getattr(ha_user, "is_admin", False):
            perms = getattr(ha_user, "permissions", None)
            check_entity = getattr(perms, "check_entity", None) if perms is not None else None
            if not callable(check_entity) or not check_entity(eid, "read"):
                _LOGGER.warning("Blocked non-admin camera snapshot read for %s", eid)
                return None
        try:
            from homeassistant.components.camera import async_get_image

            image = await async_get_image(self.hass, eid, timeout=5)
            content = getattr(image, "content", None)
            return bytes(content) if content else None
        except Exception as err:
            _LOGGER.debug("Camera snapshot unavailable for %s: %s", eid, err)
            return None

    async def async_render_banner(
        self,
        spec: NotificationBannerSpec,
        *,
        expiry_seconds: int = DEFAULT_SIGNED_TTL_SECONDS,
        max_banners: int = DEFAULT_MAX_BANNERS,
        retention_hours: int = DEFAULT_RETENTION_HOURS,
        ha_user: Any = None,
    ) -> dict[str, Any]:
        """Render a high-DPI PNG banner into private .storage and return signed URL metadata."""
        if not HAS_PILLOW:
            return {"success": False, "error": "Pillow is not installed"}

        snapshot_bytes = spec.snapshot_bytes
        if not snapshot_bytes and spec.camera_entity_id:
            snapshot_bytes = await self._async_fetch_camera_snapshot(
                spec.camera_entity_id, ha_user=ha_user
            )

        effective_spec = NotificationBannerSpec(
            title=spec.title,
            message=spec.message,
            severity=spec.severity,
            icon=spec.icon,
            room=spec.room,
            metric=spec.metric,
            metric_label=spec.metric_label,
            theme=self._resolve_active_theme(spec.theme),
            tag=spec.tag,
            category=spec.category,
            calendar_date=spec.calendar_date,
            timestamp=spec.timestamp,
            snapshot_bytes=snapshot_bytes,
            camera_entity_id=spec.camera_entity_id,
        )
        palette = resolve_theme_palette(effective_spec.theme, self.theme_manager)

        slug = re.sub(r"[^a-z0-9]+", "_", str(spec.tag or spec.severity or "alert").lower()).strip("_")[:24] or "alert"
        digest = hashlib.sha256(
            f"{spec.title}|{spec.message}|{spec.room}|{spec.metric}|{time.time_ns()}".encode()
        ).hexdigest()[:10]
        filename = f"otis_{slug}_{int(time.time())}_{digest}.png"
        target_dir = self.media_dir
        target_path = os.path.join(target_dir, filename)

        def _render_and_store() -> int:
            png_bytes = render_banner_png_bytes(effective_spec, palette)
            os.makedirs(target_dir, exist_ok=True)
            with open(target_path, "wb") as fh:
                fh.write(png_bytes)
            _prune_dir_sync(target_dir, max_files=max_banners, max_age_hours=retention_hours)
            return len(png_bytes)

        byte_size = await self.hass.async_add_executor_job(_render_and_store)
        rel_url = f"/api/otis_ai/media/notifications/{filename}"
        signed_url = self.sign_media_path(filename, expiry_seconds=expiry_seconds)
        return {
            "success": True,
            "filename": filename,
            "path": target_path,
            "url": rel_url,
            "signed_url": signed_url,
            "bytes": byte_size,
            "width": BANNER_WIDTH,
            "height": BANNER_HEIGHT,
            "has_snapshot": bool(snapshot_bytes),
        }

    async def async_prune_old_banners(
        self,
        *,
        max_files: int = DEFAULT_MAX_BANNERS,
        max_age_hours: int = DEFAULT_RETENTION_HOURS,
    ) -> int:
        """Prune expired or excess banner files from private notification storage."""
        return await self.hass.async_add_executor_job(
            _prune_dir_sync, self.media_dir, max_files, max_age_hours
        )


def _prune_dir_sync(target_dir: str, max_files: int = DEFAULT_MAX_BANNERS, max_age_hours: int = DEFAULT_RETENTION_HOURS) -> int:
    """Synchronously prune old/excess banner PNGs (always called inside executor)."""
    if not os.path.isdir(target_dir):
        return 0
    now = time.time()
    cutoff = now - max(1, int(max_age_hours)) * 3600
    entries: list[tuple[float, str]] = []
    removed = 0
    for name in os.listdir(target_dir):
        if not name.startswith("otis_") or os.path.splitext(name)[1].lower() not in _ALLOWED_EXTS:
            continue
        full = os.path.join(target_dir, name)
        if not os.path.isfile(full):
            continue
        try:
            mtime = os.path.getmtime(full)
        except OSError:
            continue
        if mtime < cutoff:
            try:
                os.remove(full)
                removed += 1
            except OSError:
                pass
        else:
            entries.append((mtime, full))

    entries.sort(key=lambda item: item[0], reverse=True)
    for _mtime, full in entries[max(1, int(max_files)):]:
        try:
            os.remove(full)
            removed += 1
        except OSError:
            pass
    return removed


_TRANSIENT_LOG_NOISE_RE = re.compile(
    r"(?:TimeoutError|asyncio\.TimeoutError|timed\s+out|ConnectionResetError|"
    r"Cannot\s+connect\s+to\s+host|ServerDisconnectedError|ClientConnectorError|"
    r"ConfigEntryNotReady|CancelledError|broken\s+pipe|temporary\s+failure\s+in\s+name\s+resolution)",
    re.I,
)
_IGNORED_LOG_SOURCES = (
    "homeassistant.components.ipp",
    "homeassistant.components.mobile_app.notify",
    "homeassistant.components.notify",
    "custom_components.otis_ai.notification_broker",
)
_DATA_URI_RE = re.compile(r"data:image/[^;]+;base64,[^\s)]+", re.I)


class NotificationIntakeWatcher:
    """Native system log & HA event intake watcher replacing manual intake router automations.

    Listens to ``system_log_event``, ``homeassistant_started``, ``update.*`` state transitions,
    and non-Otis ``persistent_notification.create`` service calls via ``@callback`` handlers,
    filters transient noise, enforces per-category cooldowns, and routes alerts to ``admins``.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        broker: NotificationBroker,
        *,
        rules_manager: Any = None,
    ) -> None:
        self.hass = hass
        self.broker = broker
        self.rules_manager = rules_manager
        self._unsubs: list[Any] = []
        self._unsub_ha_started: Any = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._started = False

    def _get_rules(self) -> dict[str, Any]:
        if self.rules_manager is not None and hasattr(self.rules_manager, "get_rules"):
            try:
                loaded = self.rules_manager.get_rules()
                if isinstance(loaded, dict):
                    return loaded
            except Exception:
                pass
        return {}

    def _is_enabled(self, category_key: str | None = None) -> bool:
        rules = self._get_rules()
        if rules.get("notification_intake_enabled", True) is False:
            return False
        if category_key and rules.get(f"notification_intake_{category_key}", True) is False:
            return False
        return True

    def _cooldown_seconds(self) -> int:
        rules = self._get_rules()
        try:
            return max(0, int(rules.get("notification_intake_cooldown_seconds", 300)))
        except (ValueError, TypeError):
            return 300

    def _spawn(self, coro: Any, name: str) -> None:
        if hasattr(self.hass, "async_create_background_task"):
            task = self.hass.async_create_background_task(coro, name=name)
        else:
            task = asyncio.create_task(coro)
        if isinstance(task, asyncio.Task):
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def start(self) -> None:
        """Attach @callback listeners to Home Assistant's event bus."""
        if self._started:
            return
        bus = getattr(self.hass, "bus", None)
        if bus is None or not hasattr(bus, "async_listen"):
            return
        self._unsubs.append(bus.async_listen("system_log_event", self._on_system_log_event))
        self._unsubs.append(bus.async_listen("call_service", self._on_call_service))
        self._unsubs.append(bus.async_listen(EVENT_STATE_CHANGED, self._on_state_changed))
        if getattr(self.hass, "is_running", False) is not True and hasattr(bus, "async_listen_once"):
            self._unsub_ha_started = bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, self._on_ha_started)
        self._started = True
        _LOGGER.debug("NotificationIntakeWatcher started (%d listeners)", len(self._unsubs))

    def stop(self) -> None:
        """Unsubscribe all bus listeners and cancel pending intake tasks."""
        for unsub in self._unsubs:
            if callable(unsub):
                try:
                    unsub()
                except Exception:
                    pass
        self._unsubs.clear()
        if callable(self._unsub_ha_started):
            try:
                self._unsub_ha_started()
            except Exception:
                pass
        self._unsub_ha_started = None
        for task in list(self._tasks):
            if not task.done():
                task.cancel()
        self._tasks.clear()
        self._started = False

    def _dispatch_intake(
        self,
        *,
        category: str,
        title: str,
        message: str,
        severity: str,
        icon: str,
        url: str,
        tag_seed: str,
        metric: str | None = None,
        metric_label: str | None = None,
        persistent: bool | str = "auto",
    ) -> None:
        clean_seed = hashlib.sha256(tag_seed.encode("utf-8", errors="ignore")).hexdigest()[:10]
        tag = f"intake_{category}_{clean_seed}"
        cooldown = self._cooldown_seconds()
        self._spawn(
            self.broker.async_notify(
                title=title[:120],
                message=message[:400],
                severity=severity,
                icon=icon,
                url=url,
                metric=metric,
                metric_label=metric_label,
                tag=tag,
                audience="admins",
                persistent=persistent,
                dedup_seconds=cooldown,
            ),
            name=f"otis_ai_intake_{category}",
        )

    @callback
    def _on_ha_started(self, _event: Any) -> None:
        self._unsub_ha_started = None
        if not self._is_enabled("startup"):
            return
        self._dispatch_intake(
            category="startup",
            title="Home Assistant Started",
            message="Core startup completed and Otis AI Companion is online.",
            severity="info",
            icon="system",
            url="/config/logs",
            tag_seed="ha_started",
            persistent=False,
        )

    @callback
    def _on_system_log_event(self, event: Any) -> None:
        if not self._is_enabled():
            return
        data = getattr(event, "data", None) or {}
        if not isinstance(data, dict):
            return
        level = str(data.get("level") or "").strip().upper()
        logger_name = str(data.get("name") or "").strip()
        raw_msg = data.get("message")
        if isinstance(raw_msg, list):
            msg_text = " ".join(str(x) for x in raw_msg if x)
        else:
            msg_text = str(raw_msg or "")
        exc_text = str(data.get("exception") or "")
        combined = f"{logger_name} {msg_text} {exc_text}".strip()
        if not combined:
            return

        # Skip ignored noisy/self loggers and transient network/timeout errors
        low_logger = logger_name.lower()
        if any(low_logger.startswith(src) for src in _IGNORED_LOG_SOURCES):
            return
        if _TRANSIENT_LOG_NOISE_RE.search(combined):
            return

        low_all = combined.lower()
        is_recorder = "recorder" in low_logger or ("recorder" in low_all or "sqlite" in low_all or "database" in low_all)
        is_backup = "backup" in low_logger or "backup" in low_all or "snapshot" in low_all
        is_auto_fail = low_logger.startswith("homeassistant.components.automation") or low_logger.startswith("homeassistant.components.script")
        is_integration = (
            "error setting up entry" in low_all
            or "failed to set up" in low_all
            or "platform error" in low_all
            or "setup failed" in low_all
        )

        # Only process ERROR / CRITICAL (or WARNING specifically for recorder/backup)
        if level not in ("ERROR", "CRITICAL") and not (level == "WARNING" and (is_recorder or is_backup)):
            return

        sev = "critical" if level == "CRITICAL" else "warning"
        short_source = logger_name.split(".")[-1] if logger_name else "core"
        summary_msg = (msg_text or exc_text or "System log error recorded").strip().splitlines()[0][:280]

        if is_recorder:
            if not self._is_enabled("recorder"):
                return
            self._dispatch_intake(
                category="recorder",
                title=f"Recorder {level.title()}",
                message=summary_msg,
                severity=sev,
                icon="database",
                url="/config/logs",
                tag_seed=f"recorder:{logger_name}:{summary_msg[:80]}",
                metric=level,
                metric_label="Log Level",
            )
        elif is_auto_fail:
            if not self._is_enabled("automation_failures"):
                return
            self._dispatch_intake(
                category="automation_failures",
                title=f"Automation Failure ({short_source})",
                message=summary_msg,
                severity=sev,
                icon="automation",
                url="/config/automation/dashboard",
                tag_seed=f"auto:{logger_name}:{summary_msg[:80]}",
                metric=level,
                metric_label="Log Level",
            )
        elif is_backup:
            if not self._is_enabled("backups"):
                return
            self._dispatch_intake(
                category="backups",
                title=f"Backup {level.title()}",
                message=summary_msg,
                severity=sev,
                icon="backup",
                url="/config/backups",
                tag_seed=f"backup:{logger_name}:{summary_msg[:80]}",
                metric=level,
                metric_label="Log Level",
            )
        elif is_integration:
            if not self._is_enabled("integrations"):
                return
            self._dispatch_intake(
                category="integrations",
                title=f"Integration Error ({short_source})",
                message=summary_msg,
                severity=sev,
                icon="integration",
                url="/config/integrations",
                tag_seed=f"integration:{logger_name}:{summary_msg[:80]}",
                metric=short_source,
                metric_label="Component",
            )
        else:
            if not self._is_enabled("system_log"):
                return
            self._dispatch_intake(
                category="system_log",
                title=f"System Log {level.title()} ({short_source})",
                message=summary_msg,
                severity=sev,
                icon="system",
                url="/config/logs",
                tag_seed=f"syslog:{logger_name}:{summary_msg[:80]}",
                metric=level,
                metric_label="Log Level",
            )

    @callback
    def _on_state_changed(self, event: Any) -> None:
        data = getattr(event, "data", None) or {}
        if not isinstance(data, dict):
            return
        eid = str(data.get("entity_id") or "")
        old_st = data.get("old_state")
        new_st = data.get("new_state")
        if new_st is None:
            return
        old_val = str(getattr(old_st, "state", "") or "").lower()
        new_val = str(getattr(new_st, "state", "") or "").lower()

        if eid.startswith("alarm_control_panel."):
            if new_val not in ("pending", "triggered") or old_val == new_val:
                return
            if not self._is_enabled("alarm_triggered"):
                return
            attrs = getattr(new_st, "attributes", None) or {}
            open_sensors = attrs.get("open_sensors")
            reason_parts: list[str] = []
            matched_sensor_eid: str | None = None
            if isinstance(open_sensors, dict):
                for s_eid, s_state in open_sensors.items():
                    s_eid_str = str(s_eid)
                    if matched_sensor_eid is None:
                        matched_sensor_eid = s_eid_str
                    s_st = self.hass.states.get(s_eid_str) if hasattr(self.hass, "states") else None
                    s_name = str((getattr(s_st, "attributes", None) or {}).get("friendly_name") or s_eid_str)
                    reason_parts.append(f"{s_name} ({s_state})")
            elif isinstance(open_sensors, (list, tuple)):
                for s_eid in open_sensors:
                    s_eid_str = str(s_eid)
                    if matched_sensor_eid is None:
                        matched_sensor_eid = s_eid_str
                    s_st = self.hass.states.get(s_eid_str) if hasattr(self.hass, "states") else None
                    s_name = str((getattr(s_st, "attributes", None) or {}).get("friendly_name") or s_eid_str)
                    reason_parts.append(s_name)

            # Resolve room/area from first tripped sensor so NotificationBroker attaches the closest camera snapshot
            matched_area: str | None = None
            if matched_sensor_eid and er is not None and hasattr(er, "async_get"):
                try:
                    ent_reg = er.async_get(self.hass)
                    ent_entry = ent_reg.async_get(matched_sensor_eid)
                    if ent_entry is not None:
                        matched_area = getattr(ent_entry, "area_id", None)
                        if not matched_area and getattr(ent_entry, "device_id", None) and dr is not None:
                            dev = dr.async_get(self.hass).async_get(ent_entry.device_id)
                            if dev is not None:
                                matched_area = getattr(dev, "area_id", None)
                except Exception:
                    matched_area = None

            arm_mode = str(attrs.get("arm_mode") or "").strip()
            delay_val = attrs.get("delay")
            if new_val == "pending":
                delay_txt = f" ({delay_val}s)" if delay_val not in (None, "", 0) else ""
                base_reason = ", ".join(reason_parts) if reason_parts else "Entry sensor tripped"
                reason_txt = f"Entry delay active{delay_txt}: {base_reason}"
                if arm_mode:
                    reason_txt = f"{reason_txt} (Mode: {arm_mode})"
                alert_title = "ALARM PENDING — Disarm Now"
                alert_tag = f"alarm_pending_{eid.replace('.', '_')}"
                dedup_s = 15
                task_name = "otis_ai_intake_alarm_pending"
            else:
                reason_txt = ", ".join(reason_parts) if reason_parts else "Alarm triggered"
                if arm_mode:
                    reason_txt = f"{reason_txt} (Mode: {arm_mode})"
                alert_title = "ALARM TRIGGERED"
                alert_tag = f"alarm_triggered_{eid.replace('.', '_')}"
                dedup_s = 30
                task_name = "otis_ai_intake_alarm_triggered"

            self._spawn(
                self.broker.async_notify(
                    title=alert_title,
                    message=reason_txt[:400],
                    severity="critical",
                    icon="alarm",
                    area=matched_area,
                    url="/command-center/security",
                    audience="everyone",
                    popup_tablets=True,
                    tts="always",
                    tag=alert_tag,
                    actions=[{"action": "URI", "title": "Open Security Panel", "uri": "/command-center/security"}],
                    dedup_seconds=dedup_s,
                ),
                name=task_name,
            )
            return

        if not self._is_enabled("updates"):
            return
        if not eid.startswith("update."):
            return
        if new_val != "on" or old_val == "on":
            return
        attrs = getattr(new_st, "attributes", None) or {}
        fname = str(attrs.get("friendly_name") or eid.split(".", 1)[1].replace("_", " ").title()).strip()
        latest = str(attrs.get("latest_version") or "").strip()
        installed = str(attrs.get("installed_version") or "").strip()
        msg = (
            f"Version {latest} available (installed: {installed})"
            if latest and installed
            else (f"Version {latest} is ready to install" if latest else "A new update is ready to install")
        )
        self._dispatch_intake(
            category="updates",
            title=f"Update Available: {fname}",
            message=msg,
            severity="info",
            icon="update",
            url="/config/updates",
            tag_seed=f"update:{eid}:{latest}",
            metric=latest or None,
            metric_label="Version" if latest else None,
            persistent=False,
        )

    @callback
    def _on_call_service(self, event: Any) -> None:
        if not self._is_enabled():
            return
        data = getattr(event, "data", None) or {}
        if not isinstance(data, dict):
            return
        if data.get("domain") != "persistent_notification" or data.get("service") != "create":
            return
        svc_data = data.get("service_data") or {}
        if not isinstance(svc_data, dict):
            return
        pn_id = str(svc_data.get("notification_id") or "").strip()
        if pn_id.lower().startswith("otis_"):
            return
        title = str(svc_data.get("title") or "Home Assistant").strip()
        raw_msg = str(svc_data.get("message") or "").strip()
        clean_msg = _DATA_URI_RE.sub("[image]", raw_msg)
        low = f"{title} {clean_msg}".lower()

        if ("backup" in low or "snapshot" in low) and self._is_enabled("backups"):
            sev = "warning" if any(k in low for k in ("fail", "error", "corrupt")) else "info"
            self._dispatch_intake(
                category="backups",
                title=title,
                message=clean_msg,
                severity=sev,
                icon="backup",
                url="/config/backups",
                tag_seed=f"pn_backup:{pn_id or title}",
                persistent=False,
            )
        elif ("update" in low and ("available" in low or "pending" in low)) and self._is_enabled("updates"):
            self._dispatch_intake(
                category="updates",
                title=title,
                message=clean_msg,
                severity="info",
                icon="update",
                url="/config/updates",
                tag_seed=f"pn_update:{pn_id or title}",
                persistent=False,
            )
        elif ("recorder" in low or "database" in low) and self._is_enabled("recorder"):
            self._dispatch_intake(
                category="recorder",
                title=title,
                message=clean_msg,
                severity="warning",
                icon="database",
                url="/config/logs",
                tag_seed=f"pn_recorder:{pn_id or title}",
                persistent=False,
            )
        elif any(k in low for k in ("unavailable", "failed to", "invalid config", "setup failed")) and self._is_enabled("integrations"):
            self._dispatch_intake(
                category="integrations",
                title=title,
                message=clean_msg,
                severity="warning",
                icon="integration",
                url="/config/integrations",
                tag_seed=f"pn_integration:{pn_id or title}",
                persistent=False,
            )
