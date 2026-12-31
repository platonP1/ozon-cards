import io
import textwrap
import requests
from flask import Flask, request, send_file
from PIL import Image, ImageDraw, ImageFont

app = Flask(__name__)

# Настройки файлов
TEMPLATE_PATH = "template.jpg"
CHECK_ICON_PATH = "check.png"
FONT_BOLD = "font_bold.ttf"
FONT_REG = "font_regular.ttf"

def load_font(path, size):
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()

@app.route("/generate", methods=["POST"])
def generate():
    data = request.json
    image_url = data.get("image_url")
    title = data.get("title", "").upper()
    subtitle = data.get("subtitle", "")
    badge = f"Комплект: {data.get('badge', '1 шт.')}"
    bullets = [
        data.get("bullet_1", ""),
        data.get("bullet_2", ""),
        data.get("bullet_3", ""),
        badge
    ]

    # 1. Открываем шаблон
    base = Image.open(TEMPLATE_PATH).convert("RGBA")
    draw = ImageDraw.Draw(base)

    # 2. Загружаем и вставляем фото товара по центру
    if image_url:
        resp = requests.get(image_url, timeout=15)
        product = Image.open(io.BytesIO(resp.content)).convert("RGBA")
        product.thumbnail((760, 760), Image.Resampling.LANCZOS)
        px = (base.width - product.width) // 2
        py = 360 + (760 - product.height) // 2
        base.paste(product, (px, py), product)

    # 3. Заголовок и подзаголовок
    f_title = load_font(FONT_BOLD, 62)
    f_sub = load_font(FONT_REG, 36)
    f_bullet = load_font(FONT_BOLD, 30)

    title_lines = textwrap.wrap(title, width=18)
    y_text = 150
    for line in title_lines[:2]:
        draw.text((80, y_text), line, font=f_title, fill=(15, 15, 15))
        y_text += 70

    draw.text((80, y_text + 10), subtitle, font=f_sub, fill=(80, 80, 80))

    # 4. Сетка 2x2 с жёлтыми галочками
    try:
        check_icon = Image.open(CHECK_ICON_PATH).convert("RGBA").resize((32, 32))
    except Exception:
        check_icon = None

    positions = [
        (80, 1180),
        (560, 1180),
        (80, 1270),
        (560, 1270),
    ]

    for (x, y), text in zip(positions, bullets):
        if not text:
            continue
        if check_icon:
            base.paste(check_icon, (x, y + 4), check_icon)
            tx = x + 44
        else:
            tx = x
        wrapped = textwrap.wrap(text, width=20)
        ty = y
        for line in wrapped[:2]:
            draw.text((tx, ty), line, font=f_bullet, fill=(20, 20, 20))
            ty += 36

    # 5. Отдаём готовую картинку PNG
    out = io.BytesIO()
    base.convert("RGB").save(out, format="PNG", quality=95)
    out.seek(0)
    return send_file(out, mimetype="image/png")

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
14:52
import io
import textwrap
import requests
from flask import Flask, request, send_file
from PIL import Image, ImageDraw, ImageFont

app = Flask(__name__)

TEMPLATE_PATH = "template.jpg"
CHECK_ICON_PATH = "check.png"
FONT_BOLD = "font_bold.ttf"
FONT_REG = "font_regular.ttf"

def load_font(path, size):
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()

def clean_bullet(text):
    if not text:
        return ""
    return text.replace("✓", "").replace("✔", "").replace("☑", "").strip()

@app.route("/generate", methods=["POST"])
def generate():
    data = request.json or {}
    image_url = data.get("image_url")
    title = data.get("title", "").upper().strip()
    subtitle = data.get("subtitle", "").strip()
    badge = f"Комплект: {data.get('badge', '1 шт.').strip()}"
    bullets = [
        clean_bullet(data.get("bullet_1", "")),
        clean_bullet(data.get("bullet_2", "")),
        clean_bullet(data.get("bullet_3", "")),
        badge
    ]

    base = Image.open(TEMPLATE_PATH).convert("RGBA")
    W, H = base.size
    draw = ImageDraw.Draw(base)

    if image_url:
        resp = requests.get(image_url, timeout=15)
        product = Image.open(io.BytesIO(resp.content)).convert("RGBA")
        max_w = int(W * 0.72)
        max_h = int(H * 0.45)
        product.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
        px = (W - product.width) // 2
        py = int(H * 0.30) + (max_h - product.height) // 2
        base.paste(product, (px, py), product)

    f_title = load_font(FONT_BOLD, int(W * 0.056))
    f_sub = load_font(FONT_REG, int(W * 0.033))
    f_bullet = load_font(FONT_BOLD, int(W * 0.028))

    margin_x = int(W * 0.075)

    title_lines = textwrap.wrap(title, width=18)
    y_text = int(H * 0.165)
    line_step = int(W * 0.065)
    for line in title_lines[:2]:
        draw.text((margin_x, y_text), line, font=f_title, fill=(15, 15, 15))
        y_text += line_step

    draw.text((margin_x, y_text + int(H * 0.008)), subtitle, font=f_sub, fill=(80, 80, 80))

    icon_size = int(W * 0.030)
    try:
        check_icon = Image.open(CHECK_ICON_PATH).convert("RGBA").resize((icon_size, icon_size))
    except Exception:
        check_icon = None

    col1_x = margin_x
    col2_x = int(W * 0.52)
    row1_y = int(H * 0.80)
    row2_y = int(H * 0.875)

    positions = [
        (col1_x, row1_y),
        (col2_x, row1_y),
        (col1_x, row2_y),
        (col2_x, row2_y),
    ]

    for (x, y), text in zip(positions, bullets):
        if not text:
            continue
        if check_icon:
            base.paste(check_icon, (x, y + int(icon_size * 0.12)), check_icon)
            tx = x + int(icon_size * 1.35)
        else:
            tx = x
        wrapped = textwrap.wrap(text, width=18)
        ty = y
        for line in wrapped[:2]:
            draw.text((tx, ty), line, font=f_bullet, fill=(20, 20, 20))
            ty += int(W * 0.034)

    out = io.BytesIO()
    base.convert("RGB").save(out, format="PNG", quality=95)
    out.seek(0)
    return send_file(out, mimetype="image/png", download_name="card.png")

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=10000)
