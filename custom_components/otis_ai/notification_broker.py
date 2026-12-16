"""Smart Notification Broker & Pillow Banner Renderer for Otis AI Companion.

Renders theme-styled, high-DPI PNG notification banners (severity bar, custom vector-style
icon, room badge, headline metric, and optional camera snapshot overlay) into private
``.storage/otis_ai/media/notifications/`` storage and serves them strictly via an
authenticated ``HomeAssistantView`` and ``hass.http.async_sign_path(...)`` (100% HACS
compliant — zero ``/config/www`` writes and zero blocking event-loop I/O).
"""
from __future__ import annotations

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
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import area_registry as ar

from .const import DOMAIN
from .theme_manager import PRESET_THEMES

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
DEFAULT_DASHBOARD_PATH = "command-center"
_SAFE_FILENAME_RE = re.compile(r"^[a-zA-Z0-9._-]+$")
_ALLOWED_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_CRITICAL_SEVERITIES = frozenset({"critical", "emergency", "alert"})
_QUIET_SUPPRESS_SEVERITIES = frozenset({"info", "low", "success", "resolved"})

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
}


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
    else:
        # Default notification bell
        draw.arc((cx - int(r * 0.34), cy - int(r * 0.46), cx + int(r * 0.34), cy + int(r * 0.22)), 180, 0, fill=accent_rgb, width=lw)
        draw.line((cx - int(r * 0.34), cy - int(r * 0.12), cx - int(r * 0.42), cy + int(r * 0.28)), fill=accent_rgb, width=lw)
        draw.line((cx + int(r * 0.34), cy - int(r * 0.12), cx + int(r * 0.42), cy + int(r * 0.28)), fill=accent_rgb, width=lw)
        draw.line((cx - int(r * 0.46), cy + int(r * 0.28), cx + int(r * 0.46), cy + int(r * 0.28)), fill=accent_rgb, width=lw)
        draw.ellipse((cx - 6, cy + int(r * 0.34), cx + 6, cy + int(r * 0.46)), fill=accent_rgb)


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
    content_left = bar_x2 + 28
    content_right = int(width * 0.56) if has_snapshot else (width - pad - 34)

    # Fonts
    font_pill = _load_font(22, bold=True)
    font_title = _load_font(44 if not has_snapshot else 38, bold=True)
    font_msg = _load_font(28 if not has_snapshot else 24, bold=False)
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

    ts_label = str(spec.timestamp or datetime.now().strftime("%I:%M %p")).lstrip("0")
    ts_bbox = draw.textbbox((0, 0), ts_label, font=font_pill)
    ts_w = ts_bbox[2] - ts_bbox[0]
    draw.text((content_right - ts_w, header_y + 8), ts_label, font=font_pill, fill=(*muted_rgb, 255))

    # 5. Icon badge + Title/Message block
    icon_radius = 44 if not has_snapshot else 38
    icon_cx = content_left + icon_radius
    icon_cy = header_y + 72 + icon_radius
    _draw_archetype_icon(draw, icon_cx, icon_cy, icon_radius, spec.icon, accent_rgb, soft_accent)

    text_left = icon_cx + icon_radius + 24
    text_max_w = max(200, content_right - text_left)
    title_lines = _wrap_text(draw, spec.title or "Otis AI Notification", font_title, text_max_w, max_lines=2)
    cur_y = header_y + 68
    for line in title_lines:
        draw.text((text_left, cur_y), line, font=font_title, fill=(*text_rgb, 255))
        cur_y += 50 if not has_snapshot else 44

    if spec.message:
        cur_y += 8
        msg_lines = _wrap_text(draw, spec.message, font_msg, text_max_w, max_lines=3)
        for line in msg_lines:
            draw.text((text_left, cur_y), line, font=font_msg, fill=(*muted_rgb, 255))
            cur_y += 34 if not has_snapshot else 30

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
        """Return True if this (tag, fingerprint) was already sent within dedup_seconds."""
        if not tag or dedup_seconds <= 0:
            return False
        now_ts = time.monotonic()
        # Prune stale entries so map stays tiny
        if len(self._recent_tags) > 200:
            self._recent_tags = {k: v for k, v in self._recent_tags.items() if now_ts - v[0] < 3600}
        prev = self._recent_tags.get(tag)
        if prev and (now_ts - prev[0]) < dedup_seconds and prev[1] == fingerprint:
            return True
        self._recent_tags[tag] = (now_ts, fingerprint)
        return False

    def _discover_mobile_notify_services(self, explicit_targets: list[str] | str | None = None) -> list[str]:
        """Resolve target notify.* service names (explicit list or auto-discovered mobile_app_*)."""
        if explicit_targets:
            raw_list = [explicit_targets] if isinstance(explicit_targets, str) else list(explicit_targets)
            cleaned: list[str] = []
            for item in raw_list:
                svc = str(item or "").strip()
                if not svc:
                    continue
                if svc.startswith("notify."):
                    svc = svc.split(".", 1)[1]
                if svc and svc not in cleaned:
                    cleaned.append(svc)
            return cleaned

        services_api = getattr(self.hass, "services", None)
        if services_api is None or not hasattr(services_api, "async_services"):
            return []
        try:
            all_services = services_api.async_services() or {}
            notify_svcs = all_services.get("notify") or {}
            return sorted(s for s in notify_svcs if str(s).startswith("mobile_app_"))
        except Exception:
            return []

    async def async_notify(
        self,
        *,
        title: str,
        message: str = "",
        severity: str = "info",
        icon: str = "bell",
        area: str | None = None,
        room: str | None = None,
        metric: str | None = None,
        metric_label: str | None = None,
        camera_entity_id: str | None = None,
        snapshot_bytes: bytes | None = None,
        url: str | None = None,
        dashboard_url_path: str = DEFAULT_DASHBOARD_PATH,
        tag: str | None = None,
        targets: list[str] | str | None = None,
        actions: list[dict[str, Any]] | None = None,
        persistent: bool = True,
        tts: bool = False,
        tts_media_player: str | None = None,
        theme: str | None = None,
        render_banner: bool = True,
        respect_quiet_hours: bool = True,
        dedup_seconds: int = DEFAULT_DEDUP_SECONDS,
        context: Context | None = None,
        ha_user: Any = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Render banner (optional) and route notification across Companion App, Drawer, and TTS."""
        sev = str(severity or "info").strip().lower()
        if sev not in SEVERITY_STYLES:
            sev = "info"
        is_critical = sev in _CRITICAL_SEVERITIES

        deep_link, display_room = self.resolve_area_deep_link(
            area=area,
            room=room,
            explicit_url=url,
            dashboard_url_path=dashboard_url_path,
        )

        # Tag deduplication (critical/emergency alerts always deliver)
        clean_tag = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(tag or "").strip()).strip("_")[:48] or None
        fingerprint = hashlib.sha256(f"{title}|{message}|{sev}|{display_room}|{metric}".encode()).hexdigest()[:16]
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
                title=title,
                message=message,
                severity=sev,
                icon=icon,
                room=display_room,
                metric=metric,
                metric_label=metric_label,
                theme=theme,
                tag=clean_tag,
                snapshot_bytes=snapshot_bytes,
                camera_entity_id=camera_entity_id,
            )
            banner_info = await self.async_render_banner(spec, ha_user=ha_user)
            if banner_info.get("success"):
                signed_url = banner_info.get("signed_url")

        # 2. Build contextual action buttons + automatic "Open <Room>" URI action
        norm_actions: list[dict[str, str]] = []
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
            norm_actions.append(entry)
        if display_room and len(norm_actions) < 3 and not any(a.get("uri") == deep_link for a in norm_actions):
            norm_actions.append({"action": "URI", "title": f"Open {display_room}", "uri": deep_link})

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

        # 3. Companion App payload (unified iOS + Android schema)
        mobile_data: dict[str, Any] = {
            "url": deep_link,
            "clickAction": deep_link,
            "color": sev_hex,
            "channel": f"otis_{sev}",
            "importance": "low" if silent_push else ("high" if is_critical else "default"),
            "push": {"interruption-level": interruption},
        }
        if is_critical:
            mobile_data["priority"] = "high"
            mobile_data["ttl"] = 0
        if clean_tag:
            mobile_data["tag"] = clean_tag
            mobile_data["group"] = f"otis_{sev}"
        if signed_url:
            mobile_data["image"] = signed_url
            mobile_data["attachment"] = {"url": signed_url, "content-type": "png"}
        if norm_actions:
            mobile_data["actions"] = norm_actions[:3]

        delivered: list[str] = []
        errors: list[str] = []
        mobile_services = self._discover_mobile_notify_services(targets)
        body_text = message or title
        if metric:
            body_text = f"{body_text} ({metric})" if message else f"{metric_label + ': ' if metric_label else ''}{metric}"

        for svc_name in mobile_services:
            try:
                await self.hass.services.async_call(
                    "notify",
                    svc_name,
                    {"title": title, "message": body_text, "data": mobile_data},
                    blocking=False,
                    context=context,
                )
                delivered.append(f"notify.{svc_name}")
            except Exception as err:
                _LOGGER.debug("Mobile notify.%s failed: %s", svc_name, err)
                errors.append(f"notify.{svc_name}: {err}")

        # 4. HA Persistent Notification Drawer (with embedded signed banner + room deep-link)
        if persistent:
            md_lines: list[str] = []
            if signed_url:
                md_lines.append(f"![{title}]({signed_url})")
            if message:
                md_lines.append(message)
            if metric:
                md_lines.append(f"**{metric_label or 'Metric'}:** {metric}")
            link_label = f"Open {display_room}" if display_room else "Open Command Center"
            md_lines.append(f"[{link_label}]({deep_link})")
            pn_payload: dict[str, Any] = {
                "title": title,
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

        # 5. Optional TTS Announcement (suppressed during quiet hours unless critical)
        tts_suppressed = False
        if tts and tts_media_player:
            if quiet_active:
                tts_suppressed = True
            else:
                spoken = f"{title}. {message}".strip() if message else title
                try:
                    await self.hass.services.async_call(
                        "tts",
                        "cloud_say",
                        {"entity_id": tts_media_player, "message": spoken},
                        blocking=False,
                        context=context,
                    )
                    delivered.append(f"tts.cloud_say:{tts_media_player}")
                except Exception as err:
                    _LOGGER.debug("TTS delivery failed for %s: %s", tts_media_player, err)
                    errors.append(f"tts: {err}")

        return {
            "success": True,
            "deduplicated": False,
            "severity": sev,
            "room": display_room,
            "deep_link": deep_link,
            "quiet_hours_active": quiet_active,
            "silent_push": silent_push,
            "tts_suppressed": tts_suppressed,
            "tag": clean_tag,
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
