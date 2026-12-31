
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