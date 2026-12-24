from __future__ import annotations

import io
import math
import os
from functools import lru_cache
from typing import Sequence

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

CARD_WIDTH = 1000
CARD_HEIGHT = 320
CARD_RADIUS = 28

YANDEX_YELLOW = (255, 204, 0)
YANDEX_GOLD = (255, 162, 0)
WHITE = (255, 255, 255)
TEXT_MUTED = (202, 205, 214)
TEXT_DIM = (154, 159, 172)

_BOLD_FONT_CANDIDATES: Sequence[str] = (
    os.path.join(os.path.dirname(__file__), "fonts", "Roboto-Bold.ttf"),
    os.path.join(os.path.dirname(__file__), "fonts", "Inter-Bold.ttf"),
    os.path.join(os.path.dirname(__file__), "fonts", "Montserrat-Bold.ttf"),
    os.path.join(os.path.dirname(__file__), "fonts", "DejaVuSans-Bold.ttf"),
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    "C:\\Windows\\Fonts\\segoeuib.ttf",
    "C:\\Windows\\Fonts\\arialbd.ttf",
)

_REGULAR_FONT_CANDIDATES: Sequence[str] = (
    os.path.join(os.path.dirname(__file__), "fonts", "Roboto-Regular.ttf"),
    os.path.join(os.path.dirname(__file__), "fonts", "Inter-Regular.ttf"),
    os.path.join(os.path.dirname(__file__), "fonts", "Montserrat-Regular.ttf"),
    os.path.join(os.path.dirname(__file__), "fonts", "DejaVuSans.ttf"),
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "C:\\Windows\\Fonts\\segoeui.ttf",
    "C:\\Windows\\Fonts\\arial.ttf",
)


@lru_cache(maxsize=32)
def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = _BOLD_FONT_CANDIDATES if bold else _REGULAR_FONT_CANDIDATES
    for path in candidates:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def format_time(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _truncate_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
) -> str:
    cleaned = " ".join(text.split())
    if not cleaned:
        return ""
    bbox = draw.textbbox((0, 0), cleaned, font=font)
    if bbox[2] - bbox[0] <= max_width:
        return cleaned

    ellipsis = "…"
    low, high = 0, len(cleaned)
    best = ellipsis
    while low <= high:
        mid = (low + high) // 2
        candidate = cleaned[:mid].rstrip() + ellipsis
        c_box = draw.textbbox((0, 0), candidate, font=font)
        if c_box[2] - c_box[0] <= max_width:
            best = candidate
            low = mid + 1
        else:
            high = mid - 1
    return best


def _dominant_color(image: Image.Image) -> tuple[int, int, int]:
    tiny = image.convert("RGB").resize((24, 24), Image.Resampling.BILINEAR)
    pixels = list(tiny.getdata())
    r_sum = g_sum = b_sum = 0
    count = 0
    for r, g, b in pixels:
        brightness = (r + g + b) / 3
        if 25 <= brightness <= 220:
            r_sum += r
            g_sum += g
            b_sum += b
            count += 1
    if count == 0:
        return (40, 38, 52)
    return (r_sum // count, g_sum // count, b_sum // count)


def _rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    scale = 2
    w, h = size
    mask = Image.new("L", (w * scale, h * scale), 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle(
        (0, 0, w * scale - 1, h * scale - 1),
        radius=radius * scale,
        fill=255,
    )
    return mask.resize(size, Image.Resampling.LANCZOS)


def _create_cover_placeholder(size: int) -> Image.Image:
    scale = 2
    s = size * scale
    img = Image.new("RGBA", (s, s), (26, 26, 34, 255))
    draw = ImageDraw.Draw(img)

    # Diagonal subtle glow rings (composited with alpha)
    cx, cy = s // 2, s // 2
    ring_layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    rdraw = ImageDraw.Draw(ring_layer)
    for radius, alpha in ((int(s * 0.44), 26), (int(s * 0.34), 40), (int(s * 0.24), 56)):
        rdraw.ellipse(
            (cx - radius, cy - radius, cx + radius, cy + radius),
            outline=(*YANDEX_YELLOW, alpha),
            width=4,
        )
    img = Image.alpha_composite(img, ring_layer)
    draw = ImageDraw.Draw(img, "RGBA")

    # Center music note mark
    note_color = (*YANDEX_YELLOW, 235)
    stem_x = cx + int(s * 0.05)
    draw.rectangle(
        (stem_x, cy - int(s * 0.16), stem_x + int(s * 0.045), cy + int(s * 0.11)),
        fill=note_color,
    )
    draw.ellipse(
        (cx - int(s * 0.12), cy + int(s * 0.04), cx + int(s * 0.095), cy + int(s * 0.21)),
        fill=note_color,
    )
    draw.polygon(
        [
            (stem_x, cy - int(s * 0.16)),
            (stem_x + int(s * 0.18), cy - int(s * 0.10)),
            (stem_x + int(s * 0.18), cy - int(s * 0.02)),
            (stem_x, cy - int(s * 0.08)),
        ],
        fill=note_color,
    )

    return img.resize((size, size), Image.Resampling.LANCZOS)


_YANDEX_ICON_PATH = os.path.join(os.path.dirname(__file__), "assets", "yandex_music_icon.png")


@lru_cache(maxsize=8)
def _draw_yandex_icon(size: int) -> Image.Image:
    """Loads the official Yandex Music icon asset, or falls back to a drawn badge."""
    if os.path.isfile(_YANDEX_ICON_PATH):
        try:
            src = Image.open(_YANDEX_ICON_PATH).convert("RGBA")
            w, h = src.size
            side = min(w, h)
            left = (w - side) // 2
            top = (h - side) // 2
            src = src.crop((left, top, left + side, top + side))
            src = src.resize((size, size), Image.Resampling.LANCZOS)
            mask = _rounded_mask((size, size), size // 2)
            out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            out.paste(src, (0, 0), mask)
            return out
        except Exception:
            pass

    scale = 4
    s = size * scale
    icon = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(icon)
    draw.ellipse((0, 0, s - 1, s - 1), fill=(*YANDEX_YELLOW, 255))
    return icon.resize((size, size), Image.Resampling.LANCZOS)


def _create_background(cover: Image.Image | None) -> Image.Image:
    if cover is not None:
        bg = cover.convert("RGB")
        # Crop-fill to card aspect ratio
        target_ratio = CARD_WIDTH / CARD_HEIGHT
        src_w, src_h = bg.size
        src_ratio = src_w / max(1, src_h)
        if src_ratio > target_ratio:
            new_w = int(src_h * target_ratio)
            left = (src_w - new_w) // 2
            bg = bg.crop((left, 0, left + new_w, src_h))
        else:
            new_h = int(src_w / target_ratio)
            top = (src_h - new_h) // 2
            bg = bg.crop((0, top, src_w, top + new_h))

        bg = bg.resize((CARD_WIDTH, CARD_HEIGHT), Image.Resampling.BILINEAR)
        bg = bg.filter(ImageFilter.GaussianBlur(radius=38))
        bg = ImageEnhance.Color(bg).enhance(1.15)
        bg = ImageEnhance.Brightness(bg).enhance(0.42)
        accent = _dominant_color(cover)
    else:
        bg = Image.new("RGB", (CARD_WIDTH, CARD_HEIGHT), (20, 20, 26))
        accent = (88, 72, 20)

    canvas = bg.convert("RGBA")

    # Dark horizontal gradient scrim for crisp text legibility
    overlay = Image.new("RGBA", (CARD_WIDTH, CARD_HEIGHT), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    for x in range(CARD_WIDTH):
        t = x / (CARD_WIDTH - 1)
        alpha = int(120 + 70 * t)
        odraw.line([(x, 0), (x, CARD_HEIGHT)], fill=(12, 12, 16, alpha))

    # Subtle ambient glow in top-right (Yandex yellow tint) and bottom-left (cover accent)
    glow = Image.new("RGBA", (CARD_WIDTH, CARD_HEIGHT), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.ellipse((CARD_WIDTH - 360, -190, CARD_WIDTH + 120, 250), fill=(*YANDEX_YELLOW, 52))
    gdraw.ellipse((-120, CARD_HEIGHT - 220, 320, CARD_HEIGHT + 180), fill=(*accent, 75))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=65))

    canvas = Image.alpha_composite(canvas, overlay)
    canvas = Image.alpha_composite(canvas, glow)
    return canvas


def _build_progress_bar(width: int, height: int, progress: float) -> Image.Image:
    scale = 2
    w, h = width * scale, height * scale
    bar = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(bar)

    radius = h // 2
    # Track rail
    draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=(255, 255, 255, 48))

    clamped = max(0.0, min(1.0, progress))
    fill_w = max(0, int(w * clamped))
    if fill_w >= h:
        grad = Image.new("RGBA", (fill_w, h), (0, 0, 0, 0))
        gdraw = ImageDraw.Draw(grad)
        for x in range(fill_w):
            ratio = x / max(1, fill_w - 1)
            r = int(YANDEX_GOLD[0] + (YANDEX_YELLOW[0] - YANDEX_GOLD[0]) * ratio)
            g = int(YANDEX_GOLD[1] + (YANDEX_YELLOW[1] - YANDEX_GOLD[1]) * ratio)
            b = int(YANDEX_GOLD[2] + (YANDEX_YELLOW[2] - YANDEX_GOLD[2]) * ratio)
            gdraw.line([(x, 0), (x, h)], fill=(r, g, b, 255))

        mask = Image.new("L", (fill_w, h), 0)
        mdraw = ImageDraw.Draw(mask)
        mdraw.rounded_rectangle((0, 0, fill_w - 1, h - 1), radius=radius, fill=255)
        bar.paste(grad, (0, 0), mask)
    elif fill_w > 0:
        draw.ellipse((0, 0, h - 1, h - 1), fill=(*YANDEX_YELLOW, 255))

    return bar.resize((width, height), Image.Resampling.LANCZOS)


def render_now_playing_card(
    *,
    title: str,
    artist: str,
    duration_seconds: float,
    elapsed_seconds: float,
    requester: str,
    cover_bytes: bytes | None = None,
    is_paused: bool = False,
    loop_mode: str = "off",
    queue_size: int = 0,
    volume_percent: int = 70,
    status_override: str | None = None,
) -> io.BytesIO:
    """Renders a sleek PNG Now Playing card styled for Yandex Music."""
    cover_img: Image.Image | None = None
    if cover_bytes:
        try:
            loaded = Image.open(io.BytesIO(cover_bytes))
            cover_img = loaded.convert("RGBA")
        except Exception:
            cover_img = None

    canvas = _create_background(cover_img)

    # Outer soft border will be composited at the end
    draw = ImageDraw.Draw(canvas)

    # Left: Album cover with drop shadow
    cover_size = 232
    cover_x = 42
    cover_y = (CARD_HEIGHT - cover_size) // 2

    shadow = Image.new("RGBA", (CARD_WIDTH, CARD_HEIGHT), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    sdraw.rounded_rectangle(
        (cover_x + 4, cover_y + 10, cover_x + cover_size + 4, cover_y + cover_size + 10),
        radius=26,
        fill=(0, 0, 0, 145),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=16))
    canvas = Image.alpha_composite(canvas, shadow)

    if cover_img is not None:
        # Center-crop to square
        cw, ch = cover_img.size
        side = min(cw, ch)
        left = (cw - side) // 2
        top = (ch - side) // 2
        sq = cover_img.crop((left, top, left + side, top + side))
        sq = sq.resize((cover_size, cover_size), Image.Resampling.LANCZOS)
    else:
        sq = _create_cover_placeholder(cover_size)

    cover_mask = _rounded_mask((cover_size, cover_size), 24)
    canvas.paste(sq, (cover_x, cover_y), cover_mask)

    ui_layer = Image.new("RGBA", (CARD_WIDTH, CARD_HEIGHT), (0, 0, 0, 0))
    udraw = ImageDraw.Draw(ui_layer)

    # Subtle highlight border on cover
    udraw.rounded_rectangle(
        (cover_x, cover_y, cover_x + cover_size - 1, cover_y + cover_size - 1),
        radius=24,
        outline=(255, 255, 255, 50),
        width=1,
    )

    content_x = cover_x + cover_size + 36
    content_right = CARD_WIDTH - 42
    content_width = content_right - content_x

    # Fonts
    font_badge = _load_font(15, bold=True)
    font_status = _load_font(14, bold=True)
    font_title = _load_font(34, bold=True)
    font_artist = _load_font(22, bold=False)
    font_meta = _load_font(16, bold=False)
    font_time = _load_font(15, bold=True)

    # Top-left status pill
    if status_override == "finished":
        status_label = "ТРЕК ЗАКОНЧИЛСЯ"
        status_dot = (165, 170, 185)
    elif status_override == "skipped":
        status_label = "ТРЕК ПРОПУЩЕН"
        status_dot = (120, 180, 255)
    elif status_override == "stopped":
        status_label = "ОСТАНОВЛЕНО"
        status_dot = (255, 105, 105)
    elif is_paused:
        status_label = "ПАУЗА"
        status_dot = (255, 190, 60)
    elif loop_mode == "track":
        status_label = "ПОВТОР ТРЕКА"
        status_dot = YANDEX_YELLOW
    elif loop_mode == "queue":
        status_label = "ПОВТОР ОЧЕРЕДИ"
        status_dot = (110, 225, 155)
    else:
        status_label = "ИГРАЕТ СЕЙЧАС"
        status_dot = (90, 232, 130)

    s_bbox = udraw.textbbox((0, 0), status_label, font=font_status)
    s_text_w = s_bbox[2] - s_bbox[0]
    pill_h = 32
    pill_w = s_text_w + 42
    pill_x = content_x
    pill_y = 44

    udraw.rounded_rectangle(
        (pill_x, pill_y, pill_x + pill_w, pill_y + pill_h),
        radius=pill_h // 2,
        fill=(255, 255, 255, 26),
        outline=(255, 255, 255, 48),
        width=1,
    )
    dot_r = 5
    dot_cx = pill_x + 16
    dot_cy = pill_y + pill_h // 2
    udraw.ellipse((dot_cx - dot_r, dot_cy - dot_r, dot_cx + dot_r, dot_cy + dot_r), fill=(*status_dot, 255))

    # Top-right Yandex Music badge with custom drawn icon
    brand_text = "Яндекс Музыка"
    b_bbox = udraw.textbbox((0, 0), brand_text, font=font_badge)
    b_text_w = b_bbox[2] - b_bbox[0]
    icon_size = 24
    brand_h = 34
    brand_w = icon_size + b_text_w + 28
    brand_x = content_right - brand_w
    brand_y = 43

    udraw.rounded_rectangle(
        (brand_x, brand_y, brand_x + brand_w, brand_y + brand_h),
        radius=brand_h // 2,
        fill=(18, 18, 22, 185),
        outline=(*YANDEX_YELLOW, 125),
        width=1,
    )

    # Subtle outer card border
    udraw.rounded_rectangle(
        (0, 0, CARD_WIDTH - 1, CARD_HEIGHT - 1),
        radius=CARD_RADIUS,
        outline=(255, 255, 255, 38),
        width=2,
    )

    canvas = Image.alpha_composite(canvas, ui_layer)
    ym_icon = _draw_yandex_icon(icon_size)
    canvas.paste(ym_icon, (brand_x + 6, brand_y + (brand_h - icon_size) // 2), ym_icon)
    draw = ImageDraw.Draw(canvas, "RGBA")
    draw.text((pill_x + 28, pill_y + 7), status_label, font=font_status, fill=WHITE)
    draw.text(
        (brand_x + 6 + icon_size + 8, brand_y + 8),
        brand_text,
        font=font_badge,
        fill=(255, 240, 180),
    )

    # Track title & artist
    title_str = _truncate_text(draw, title or "Без названия", font_title, content_width)
    artist_str = _truncate_text(draw, artist or "Неизвестный исполнитель", font_artist, content_width)

    title_y = 104
    draw.text((content_x, title_y), title_str, font=font_title, fill=WHITE)

    artist_y = 152
    draw.text((content_x, artist_y), artist_str, font=font_artist, fill=TEXT_MUTED)

    # Meta info row
    meta_parts = [f"Заказал: {requester}"]
    if queue_size > 0:
        meta_parts.append(f"В очереди: {queue_size}")
    meta_str = _truncate_text(draw, "  •  ".join(meta_parts), font_meta, content_width)
    draw.text((content_x, 194), meta_str, font=font_meta, fill=TEXT_DIM)

    # Progress bar
    bar_x = content_x
    bar_y = 242
    bar_w = content_width
    bar_h = 10
    if status_override == "finished" and duration_seconds > 0:
        elapsed_seconds = duration_seconds
    progress = (elapsed_seconds / duration_seconds) if duration_seconds > 0 else 0.0
    progress = max(0.0, min(1.0, progress))

    bar_img = _build_progress_bar(bar_w, bar_h, progress)
    canvas.paste(bar_img, (bar_x, bar_y), bar_img)

    # Glowing knob at current position
    knob_cx = bar_x + int(bar_w * progress)
    knob_cy = bar_y + bar_h // 2
    knob_glow = Image.new("RGBA", (CARD_WIDTH, CARD_HEIGHT), (0, 0, 0, 0))
    kg_draw = ImageDraw.Draw(knob_glow)
    kg_draw.ellipse(
        (knob_cx - 12, knob_cy - 12, knob_cx + 12, knob_cy + 12),
        fill=(*YANDEX_YELLOW, 120),
    )
    knob_glow = knob_glow.filter(ImageFilter.GaussianBlur(radius=5))
    canvas = Image.alpha_composite(canvas, knob_glow)
    draw = ImageDraw.Draw(canvas, "RGBA")
    draw.ellipse((knob_cx - 8, knob_cy - 8, knob_cx + 8, knob_cy + 8), fill=WHITE)
    draw.ellipse((knob_cx - 4, knob_cy - 4, knob_cx + 4, knob_cy + 4), fill=YANDEX_YELLOW)

    # Time labels
    elapsed_str = format_time(min(elapsed_seconds, duration_seconds) if duration_seconds > 0 else elapsed_seconds)
    total_str = format_time(duration_seconds)
    draw.text((bar_x, bar_y + 18), elapsed_str, font=font_time, fill=TEXT_MUTED)
    t_bbox = draw.textbbox((0, 0), total_str, font=font_time)
    t_w = t_bbox[2] - t_bbox[0]
    draw.text((bar_x + bar_w - t_w, bar_y + 18), total_str, font=font_time, fill=TEXT_DIM)

    # Apply rounded card mask
    mask = _rounded_mask((CARD_WIDTH, CARD_HEIGHT), CARD_RADIUS)
    final = Image.new("RGBA", (CARD_WIDTH, CARD_HEIGHT), (0, 0, 0, 0))
    final.paste(canvas, (0, 0), mask)

    output = io.BytesIO()
    final.save(output, format="PNG", optimize=True)
    output.seek(0)
    return output
