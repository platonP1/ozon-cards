import io
import time
import requests
from flask import Flask, request, send_file
from PIL import Image, ImageDraw, ImageFont, ImageChops, ImageFilter

app = Flask(__name__)

TEMPLATE_PATH = "template.jpg"
TEMPLATE_2_PATH = "template_2.jpg"
CHECK_ICON_PATH = "check.png"
FONT_BOLD = "font_bold.ttf"
FONT_REG = "font_regular.ttf"

# Бесплатное хранение альбомов прямо в памяти: {media_group_id: (template_id, timestamp)}
MEDIA_GROUPS = {}
MEDIA_GROUP_TTL = 300  # 5 минут


def cleanup_media_groups():
    now = time.time()
    expired = [k for k, (_, ts) in MEDIA_GROUPS.items() if now - ts > MEDIA_GROUP_TTL]
    for k in expired:
        del MEDIA_GROUPS[k]


def load_font(path, size):
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()


def clean_bullet(text):
    if not text:
        return ""
    return text.replace("✓", "").replace("✔", "").replace("☑", "").strip()


def trim_white(img, tol=15, pad=45):
    bg = Image.new(img.mode, img.size, (255, 255, 255, 255))
    diff = ImageChops.difference(img.convert("RGB"), bg.convert("RGB"))
    diff = ImageChops.add(diff, diff, 2.0, -tol)
    bbox = diff.getbbox()
    if bbox:
        left = max(0, bbox[0] - pad)
        top = max(0, bbox[1] - pad)
        right = min(img.width, bbox[2] + pad)
        bottom = min(img.height, bbox[3] + pad)
        return img.crop((left, top, right, bottom))
    return img


def feather_edges(img, margin=28):
    img = img.convert("RGBA")
    w, h = img.size
    margin = min(margin, w // 6, h // 6)
    if margin <= 0:
        return img

    mask = Image.new("L", (w, h), 255)
    for x in range(margin):
        alpha = int(255 * (x / margin))
        ImageDraw.Draw(mask).line([(x, 0), (x, h)], fill=alpha)
        ImageDraw.Draw(mask).line([(w - 1 - x, 0), (w - 1 - x, h)], fill=alpha)

    mask_y = Image.new("L", (w, h), 255)
    for y in range(margin):
        alpha = int(255 * (y / margin))
        ImageDraw.Draw(mask_y).line([(0, y), (w, y)], fill=alpha)
        ImageDraw.Draw(mask_y).line([(0, h - 1 - y), (w, h - 1 - y)], fill=alpha)

    final_mask = ImageChops.multiply(mask, mask_y)
    img.putalpha(final_mask)
    return img


def wrap_text_px(draw, text, font, max_width):
    words = text.split()
    lines = []
    current = ""
    for word in words:
        test = f"{current} {word}".strip()
        if draw.textlength(test, font=font) <= max_width:
            current = test
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def fit_bullet_font_and_lines(draw, text, font_path, base_size, max_width):
    size = base_size
    min_size = int(base_size * 0.72)
    while size >= min_size:
        font = load_font(font_path, size)
        lines = wrap_text_px(draw, text, font, max_width)
        if len(lines) <= 2 and all(draw.textlength(line, font=font) <= max_width for line in lines):
            return font, lines, size
        size -= 2
    font = load_font(font_path, min_size)
    return font, wrap_text_px(draw, text, font, max_width)[:2], min_size


@app.route("/generate", methods=["POST"])
def generate():
    cleanup_media_groups()
    data = request.json or {}
    image_url = data.get("image_url")
    raw_text = data.get("raw_text", "").strip()
    media_group_id = str(data.get("media_group_id", "")).strip()

    if raw_text:
        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
        template_id = lines[0] if len(lines) > 0 else "1"
        title       = lines[1].upper() if len(lines) > 1 else ""
        subtitle    = lines[2] if len(lines) > 2 else ""
        b1          = lines[3] if len(lines) > 3 else ""
        b2          = lines[4] if len(lines) > 4 else ""
        b3          = lines[5] if len(lines) > 5 else ""
        badge_raw   = lines[6] if len(lines) > 6 else "1 шт."
        badge       = badge_raw if badge_raw.lower().startswith("комплект") else f"Комплект: {badge_raw}"
        # Запоминаем шаблон для всего альбома
        if media_group_id:
            MEDIA_GROUPS[media_group_id] = (template_id, time.time())
    else:
        # Если это 2-я, 3-я... фотка альбома без текста — берём шаблон из памяти
        if media_group_id and media_group_id in MEDIA_GROUPS:
            template_id = MEDIA_GROUPS[media_group_id][0]
        else:
            template_id = str(data.get("template_id", "1")).strip()
        title       = data.get("title", "").upper().strip()
        subtitle    = data.get("subtitle", "").strip()
        b1          = data.get("bullet_1", "")
        b2          = data.get("bullet_2", "")
        b3          = data.get("bullet_3", "")
        badge       = f"Комплект: {data.get('badge', '1 шт.').strip()}"

    bullets = [
        clean_bullet(b1),
        clean_bullet(b2),
        clean_bullet(b3),
        badge,
    ]

    if template_id == "2":
        base = Image.open(TEMPLATE_2_PATH).convert("RGBA")
    else:
        base = Image.open(TEMPLATE_PATH).convert("RGBA")

    W, H = base.size
    draw = ImageDraw.Draw(base)

    if image_url:
        resp = requests.get(image_url, timeout=15)
        product = Image.open(io.BytesIO(resp.content)).convert("RGBA")
        product = trim_white(product, tol=15, pad=45)

        if template_id == "2":
            # Шаблон 2: крупно по центру, но без лишнего растягивания в мыло
            max_w = int(W * 0.80)
            max_h = int(H * 0.80)
        else:
            # Шаблон 1: как было раньше
            max_w = int(W * 0.82)
            max_h = int(H * 0.41)

        ratio = min(max_w / product.width, max_h / product.height)
        new_size = (int(product.width * ratio), int(product.height * ratio))
        product = product.resize(new_size, Image.Resampling.LANCZOS)
        # Добавляем резкости, чтобы слои 3D-печати и грани были чёткими
        product = product.filter(ImageFilter.UnsharpMask(radius=1.5, percent=160, threshold=2))
        product = feather_edges(product, margin=28)
        px = (W - product.width) // 2

        if template_id == "2":
            py = (H - product.height) // 2
        else:
            py = int(H * 0.35) + (max_h - product.height) // 2

        base.paste(product, (px, py), product)

    if template_id == "2":
        crop_px = 4
        base = base.crop((crop_px, crop_px, W - crop_px, H - crop_px))
        base = base.resize((1200, 1600), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        base.convert("RGB").save(buf, format="PNG", quality=95)
        buf.seek(0)
        return send_file(buf, mimetype="image/png", download_name="card.png")

    f_title = load_font(FONT_BOLD, int(W * 0.068))
    f_sub = load_font(FONT_REG, int(W * 0.044))
    margin_x = int(W * 0.075)

    title_lines = wrap_text_px(draw, title, f_title, int(W * 0.85))
    y_text = int(H * 0.185)
    line_step = int(W * 0.074)
    for line in title_lines[:2]:
        draw.text((margin_x, y_text), line, font=f_title, fill=(20, 20, 20), anchor="la")
        y_text += line_step

    draw.text((margin_x + 3, y_text + int(H * 0.008)), subtitle, font=f_sub, fill=(40, 40, 40), anchor="la")

    icon_size = int(W * 0.046)
    try:
        check_icon = Image.open(CHECK_ICON_PATH).convert("RGBA").resize((icon_size, icon_size))
    except Exception:
        check_icon = None

    col1_x = int(W * 0.075)
    col2_x = int(W * 0.515)
    row1_y = int(H * 0.765)
    row2_y = int(H * 0.855)

    positions = [
        (col1_x, row1_y),
        (col2_x, row1_y),
        (col1_x, row2_y),
        (col2_x, row2_y),
    ]

    base_bullet_size = int(W * 0.039)
    max_text_w = int(W * 0.345)

    for (x, y), text in zip(positions, bullets):
        if not text:
            continue
        if check_icon:
            base.paste(check_icon, (x, y + int(icon_size * 0.06)), check_icon)
            tx = x + int(icon_size * 1.28)
        else:
            tx = x
        f_bullet, wrapped, used_size = fit_bullet_font_and_lines(draw, text, FONT_BOLD, base_bullet_size, max_text_w)
        ty = y
        step = int(used_size * 1.18)
        for line in wrapped:
            draw.text((tx, ty), line, font=f_bullet, fill=(20, 20, 20))
            ty += step

    crop_px = 4
    base = base.crop((crop_px, crop_px, W - crop_px, H - crop_px))
    base = base.resize((1200, 1600), Image.Resampling.LANCZOS)

    out = io.BytesIO()
    base.convert("RGB").save(out, format="PNG", quality=95)
    out.seek(0)
    return send_file(out, mimetype="image/png", download_name="card.png")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=10000)
