import io
import os
import json
import time
import base64
import uuid
import threading
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
import requests
from flask import Flask, request, send_file
from PIL import Image, ImageDraw, ImageFont, ImageChops, ImageFilter

app = Flask(__name__)

# Настройки из переменных окружения на Render
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
TG_API = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"

# Защита по Telegram ID (бот слушается только тебя)
ALLOWED_CHAT_ID = 1990682027

# Настройки вечной статистики (Google Таблица)
STATS_WEBHOOK_URL = "https://script.google.com/macros/s/AKfycbwsBj-q7sQz-AgMieoEQE_0z8JUF-h_4CCCv8zSi3vqKNZQAxLTQYKY6lP-4axPSmiH/exec"
PRICE_PER_CARD_RUB = 2.50

TEMPLATE_PATH = "template.jpg"
TEMPLATE_2_PATH = "template_2.jpg"
CHECK_ICON_PATH = "check.png"
FONT_BOLD = "font_bold.ttf"
FONT_REG = "font_regular.ttf"

# Промпт для обработки товара нейросетью (убирает всё лишнее + эффект 3D-печати)
IMAGE_EDIT_PROMPT = (
    "Extract ONLY the main physical product from this image and remove everything else "
    "(remove phone screenshot UI, black bars, text, buttons, thumbnails, and original background). "
    "Place the isolated product centered on a pure solid white studio background (#FFFFFF) with a very soft natural contact shadow underneath. "
    "Give the product surfaces a smooth, mostly clean matte plastic finish with only extremely faint, barely visible micro horizontal 3D-print layer lines (like ultra-precision 0.12mm layer height). Keep the texture very soft and subtle, NOT rough, NOT deep ridges, NOT overly sharp. "
    "Keep the exact shape, proportions, colors, and viewing angle of the product. High clarity, studio product photography."
)

# Память для альбомов
MEDIA_GROUPS = {}
MEDIA_GROUPS_LOCK = threading.Lock()
MEDIA_GROUP_TTL = 300  # 5 минут

# Кэш последних карточек (уменьшен до 5, чтобы не забивать 512 МБ RAM на Render)
CARD_CACHE = {}
CARD_CACHE_LOCK = threading.Lock()
CARD_CACHE_MAX = 5
CARD_CACHE_TTL = 1800  # 30 минут

# Состояние ожидания нового текста (когда нажал «Поменять текст»)
PENDING_EDIT = {}
# Состояние защиты от фото без подписи
PENDING_NO_CAPTION = {}  # {token: {"files": [...], "ts": ...}}
PENDING_T1_TEXT = {}     # {chat_id: {"files": [...]}}


def cleanup_media_groups():
    now = time.time()
    with MEDIA_GROUPS_LOCK:
        expired = [k for k, v in MEDIA_GROUPS.items() if now - v["ts"] > MEDIA_GROUP_TTL]
        for k in expired:
            del MEDIA_GROUPS[k]


def save_card_cache(chat_id, raw_bytes, processed_bytes, raw_text):
    """Сохраняет исходник и вырезанную картинку для кнопок под карточкой."""
    token = uuid.uuid4().hex[:10]
    now = time.time()
    with CARD_CACHE_LOCK:
        expired = [k for k, v in CARD_CACHE.items() if now - v["ts"] > CARD_CACHE_TTL]
        for k in expired:
            del CARD_CACHE[k]
        while len(CARD_CACHE) >= CARD_CACHE_MAX:
            oldest_key = min(CARD_CACHE, key=lambda k: CARD_CACHE[k]["ts"])
            del CARD_CACHE[oldest_key]
        CARD_CACHE[token] = {
            "chat_id": chat_id,
            "raw_bytes": raw_bytes,
            "processed_bytes": processed_bytes,
            "raw_text": raw_text,
            "ts": now,
        }
    return token


def get_card_cache(token):
    with CARD_CACHE_LOCK:
        return CARD_CACHE.get(token)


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


# ---------- Статистика (Google Таблица) ----------

def record_stat(count=1):
    """Записывает количество сгенерированных карточек в Google Таблицу."""
    today = datetime.now().strftime("%Y-%m-%d")
    try:
        requests.post(
            STATS_WEBHOOK_URL,
            json={"date": today, "count": count},
            timeout=10,
        )
    except Exception:
        pass


def get_stats_text():
    """Читает статистику из Google Таблицы и формирует текст для /stats."""
    today = datetime.now().strftime("%Y-%m-%d")
    month = datetime.now().strftime("%Y-%m")
    data = {}
    try:
        resp = requests.get(STATS_WEBHOOK_URL, timeout=15)
        if resp.ok:
            data = resp.json()
    except Exception:
        return "⚠️ Не удалось получить статистику из таблицы, попробуй чуть позже."

    today_count = data.get(today, 0)
    month_count = sum(v for k, v in data.items() if k.startswith(month))
    total_count = sum(data.values())

    return (
        "📊 <b>Статистика генераций</b>\n\n"
        f"• Сегодня: <b>{today_count}</b> шт. (~{today_count * PRICE_PER_CARD_RUB:.2f} ₽)\n"
        f"• За месяц: <b>{month_count}</b> шт. (~{month_count * PRICE_PER_CARD_RUB:.2f} ₽)\n"
        f"• Всего: <b>{total_count}</b> шт. (~{total_count * PRICE_PER_CARD_RUB:.2f} ₽)"
    )


# ---------- OpenAI & Рендер ----------

def process_image_with_openai(image_bytes):
    """Отправляет фото в OpenAI Images Edit API с сжатием и автоповтором."""
    if not OPENAI_API_KEY:
        return image_bytes

    img = Image.open(io.BytesIO(image_bytes)).convert("RGBA")
    img.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
    png_buf = io.BytesIO()
    img.save(png_buf, format="PNG", optimize=True)
    png_bytes = png_buf.getvalue()

    headers = {
        "Authorization": f"Bearer {OPENAI_API_KEY}"
    }
    data = {
        "model": "gpt-image-2.5-flare",
        "prompt": IMAGE_EDIT_PROMPT,
        "size": "1024x1024",
        "quality": "medium",
    }

    last_error = ""
    for attempt in range(4):
        try:
            files = {
                "image": ("product.png", io.BytesIO(png_bytes), "image/png")
            }
            resp = requests.post(
                "https://api.openai.com/v1/images/edits",
                headers=headers,
                files=files,
                data=data,
                timeout=(30, 120),
            )
            if resp.ok:
                res_json = resp.json()
                item = res_json["data"][0]
                if "b64_json" in item:
                    return base64.b64decode(item["b64_json"])
                elif "url" in item:
                    return requests.get(item["url"], timeout=30).content
                return image_bytes

            last_error = f"OpenAI {resp.status_code}: {resp.text}"
            if resp.status_code == 429 and attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            break
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            last_error = f"Сетевой сбой: {e}"
            if attempt < 3:
                time.sleep(3)
                continue

    raise RuntimeError(last_error)


def render_card(image_bytes, raw_text="", template_id_override=None, data_override=None):
    data = data_override or {}
    if raw_text:
        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
        template_id = str(template_id_override) if template_id_override else (lines[0] if len(lines) > 0 else "1")
        title       = lines[1].upper() if len(lines) > 1 else ""
        subtitle    = lines[2] if len(lines) > 2 else ""
        b1          = lines[3] if len(lines) > 3 else ""
        b2          = lines[4] if len(lines) > 4 else ""
        b3          = lines[5] if len(lines) > 5 else ""
        badge_raw   = lines[6] if len(lines) > 6 else "1 шт."
        badge       = badge_raw if badge_raw.lower().startswith("комплект") else f"Комплект: {badge_raw}"
    else:
        template_id = str(template_id_override or data.get("template_id", "1")).strip()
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

    if image_bytes:
        product = Image.open(io.BytesIO(image_bytes)).convert("RGBA")
        product = trim_white(product, tol=15, pad=45)

        if template_id == "2":
            max_w = int(W * 0.80)
            max_h = int(H * 0.80)
        else:
            max_w = int(W * 0.82)
            max_h = int(H * 0.41)

        ratio = min(max_w / product.width, max_h / product.height)
        new_size = (int(product.width * ratio), int(product.height * ratio))
        product = product.resize(new_size, Image.Resampling.LANCZOS)
        product = product.filter(ImageFilter.UnsharpMask(radius=1.5, percent=60, threshold=2))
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
        out = io.BytesIO()
        base.convert("RGB").save(out, format="PNG", quality=95)
        out.seek(0)
        return out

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
    return out


# ---------- Вспомогательные функции Telegram ----------

def build_card_keyboard(token, is_template_2=False):
    """Создаёт inline-кнопки под готовой карточкой (каждая на всю ширину)."""
    rows = []
    if not is_template_2:
        rows.append([{"text": "2️⃣ Сделать доп. фото (0 ₽)", "callback_data": f"t2:{token}"}])
        rows.append([{"text": "✏️ Поменять текст (0 ₽)", "callback_data": f"edit:{token}"}])
    rows.append([{"text": "🔄 Перегенерировать (2.50 ₽)", "callback_data": f"regen:{token}"}])
    return {"inline_keyboard": rows}


def tg_send_message(chat_id, text, parse_mode=None):
    payload = {"chat_id": chat_id, "text": text}
    if parse_mode:
        payload["parse_mode"] = parse_mode
    try:
        resp = requests.post(f"{TG_API}/sendMessage", json=payload, timeout=15)
        if resp.ok:
            return resp.json().get("result", {}).get("message_id")
    except Exception:
        pass
    return None


def tg_delete_message(chat_id, message_id):
    if not message_id:
        return
    try:
        requests.post(
            f"{TG_API}/deleteMessage",
            json={"chat_id": chat_id, "message_id": message_id},
            timeout=15,
        )
    except Exception:
        pass


def tg_answer_callback(callback_query_id, text=None):
    payload = {"callback_query_id": callback_query_id}
    if text:
        payload["text"] = text
    try:
        requests.post(f"{TG_API}/answerCallbackQuery", json=payload, timeout=10)
    except Exception:
        pass


def tg_send_photo(chat_id, image_buf, reply_markup=None):
    image_buf.seek(0)
    data = {"chat_id": chat_id}
    if reply_markup:
        data["reply_markup"] = json.dumps(reply_markup)
    requests.post(
        f"{TG_API}/sendPhoto",
        data=data,
        files={"photo": ("card.png", image_buf, "image/png")},
        timeout=90,
    )


def tg_send_media_group(chat_id, image_bufs):
    """Отправляет список BytesIO-картинок одним альбомом."""
    media = []
    files = {}
    for i, buf in enumerate(image_bufs):
        buf.seek(0)
        name = f"photo_{i}"
        files[name] = (f"card_{i}.png", buf, "image/png")
        media.append({"type": "photo", "media": f"attach://{name}"})
    requests.post(
        f"{TG_API}/sendMediaGroup",
        data={"chat_id": chat_id, "media": json.dumps(media)},
        files=files,
        timeout=180,
    )


def tg_download_file(file_id):
    info = requests.get(f"{TG_API}/getFile", params={"file_id": file_id}, timeout=15).json()
    file_path = info["result"]["file_path"]
    return requests.get(f"https://api.telegram.org/file/bot{TELEGRAM_TOKEN}/{file_path}", timeout=30).content


# ---------- Обработка одиночных фото и альбомов ----------

def process_single_photo(chat_id, file_id, caption):
    status_msg_id = None
    try:
        status_msg_id = tg_send_message(chat_id, "Принял в работу! Генерирую карточку... ⏳")
        final_text = caption.strip()

        raw_image_bytes = tg_download_file(file_id)
        processed_bytes = process_image_with_openai(raw_image_bytes)
        card_buf = render_card(processed_bytes, raw_text=final_text)

        token = save_card_cache(chat_id, raw_image_bytes, processed_bytes, final_text)
        lines = [line.strip() for line in final_text.splitlines() if line.strip()]
        is_t2 = bool(lines and lines[0] == "2")
        tg_send_photo(chat_id, card_buf, reply_markup=build_card_keyboard(token, is_template_2=is_t2))
        record_stat(1)
    except Exception as e:
        tg_send_message(chat_id, f"Ошибка при генерации: {e}")
    finally:
        tg_delete_message(chat_id, status_msg_id)


def _process_one_album_item(file_id, raw_text):
    raw_image_bytes = tg_download_file(file_id)
    processed_bytes = process_image_with_openai(raw_image_bytes)
    return render_card(processed_bytes, raw_text=raw_text)


def process_album_worker(chat_id, media_group_id):
    status_msg_id = None
    try:
        # Ждём, пока Telegram дошлёт все фото альбома
        while True:
            time.sleep(1.5)
            with MEDIA_GROUPS_LOCK:
                info = MEDIA_GROUPS.get(media_group_id)
                if not info:
                    return
                if time.time() - info["last_ts"] >= 1.5:
                    files = list(info["files"])
                    final_text = info.get("raw_text", "").strip()
                    break

        status_text = (
            "Принял в работу! Генерирую карточки... ⏳"
            if len(files) > 1
            else "Принял в работу! Генерирую карточку... ⏳"
        )
        status_msg_id = tg_send_message(chat_id, status_text)

        # Параллельная генерация альбома (в 3-4 раза быстрее!)
        with ThreadPoolExecutor(max_workers=min(4, len(files))) as executor:
            futures = [executor.submit(_process_one_album_item, fid, final_text) for fid in files]
            results = [f.result() for f in futures]

        if len(results) == 1:
            tg_send_photo(chat_id, results[0])
        elif len(results) > 1:
            tg_send_media_group(chat_id, results)

        if results:
            record_stat(len(results))
    except Exception as e:
        tg_send_message(chat_id, f"Ошибка при генерации: {e}")
    finally:
        tg_delete_message(chat_id, status_msg_id)
        with MEDIA_GROUPS_LOCK:
            MEDIA_GROUPS.pop(media_group_id, None)


def handle_regenerate(chat_id, token):
    cached = get_card_cache(token)
    if not cached:
        tg_send_message(chat_id, "⚠️ Карточка уже устарела в памяти — просто скинь фото заново.")
        return
    status_msg_id = None
    try:
        status_msg_id = tg_send_message(chat_id, "Перегенерирую карточку... ⏳")
        processed_bytes = process_image_with_openai(cached["raw_bytes"])
        raw_text = cached["raw_text"]
        card_buf = render_card(processed_bytes, raw_text=raw_text)

        new_token = save_card_cache(chat_id, cached["raw_bytes"], processed_bytes, raw_text)
        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
        is_t2 = bool(lines and lines[0] == "2")
        tg_send_photo(chat_id, card_buf, reply_markup=build_card_keyboard(new_token, is_template_2=is_t2))
        record_stat(1)
    except Exception as e:
        tg_send_message(chat_id, f"Ошибка при перегенерации: {e}")
    finally:
        tg_delete_message(chat_id, status_msg_id)


# ---------- Пинг для Render (чтобы не засыпал) ----------

@app.route("/", methods=["GET"])
def health():
    return "ok", 200


# ---------- Вебхук напрямую от Telegram ----------

@app.route("/telegram", methods=["POST"])
def telegram_webhook():
    if not TELEGRAM_TOKEN:
        return "TELEGRAM_TOKEN is not set", 500

    update = request.json or {}

    # 1. Обработка нажатий на inline-кнопки
    callback = update.get("callback_query")
    if callback:
        cb_id = callback.get("id")
        chat_id = (callback.get("message") or {}).get("chat", {}).get("id")
        data = callback.get("data") or ""

        if chat_id != ALLOWED_CHAT_ID:
            tg_answer_callback(cb_id, "Нет доступа")
            return "ok", 200

        if ":" in data:
            action, token = data.split(":", 1)
            cached = get_card_cache(token)

            if action == "t2":
                if not cached:
                    tg_answer_callback(cb_id, "Карточка устарела, скинь фото заново")
                    return "ok", 200
                tg_answer_callback(cb_id, "Делаю доп. фото (0 ₽)!")
                card_buf = render_card(cached["processed_bytes"], raw_text="2", template_id_override="2")
                tg_send_photo(chat_id, card_buf)
                return "ok", 200

            if action == "edit":
                if not cached:
                    tg_answer_callback(cb_id, "Карточка устарела, скинь фото заново")
                    return "ok", 200
                PENDING_EDIT[chat_id] = token
                tg_answer_callback(cb_id)
                tg_send_message(
                    chat_id,
                    "✏️ Пришли свой текст в нужном формате (6–7 строк) — пересоберу карточку бесплатно за секунду:",
                )
                return "ok", 200

            if action in ("pick1", "pick2"):
                # Удаляем сообщение «Выбери эскиз» с кнопками, чтобы не мешалось в чате
                tg_delete_message(chat_id, (callback.get("message") or {}).get("message_id"))
                pending = PENDING_NO_CAPTION.pop(token, None)
                if not pending:
                    tg_answer_callback(cb_id, "Фото устарело, скинь заново")
                    return "ok", 200
                files = pending["files"]
                if action == "pick2":
                    tg_answer_callback(cb_id, "Запускаю шаблон 2...")
                    if len(files) == 1:
                        threading.Thread(
                            target=process_single_photo,
                            args=(chat_id, files[0], "2"),
                            daemon=True,
                        ).start()
                    else:
                        mg_id = uuid.uuid4().hex[:10]
                        with MEDIA_GROUPS_LOCK:
                            MEDIA_GROUPS[mg_id] = {
                                "files": files,
                                "raw_text": "2",
                                "ts": time.time(),
                                "last_ts": time.time() - 5,
                            }
                        threading.Thread(
                            target=process_album_worker,
                            args=(chat_id, mg_id),
                            daemon=True,
                        ).start()
                    return "ok", 200
                else:
                    PENDING_T1_TEXT[chat_id] = {"files": files}
                    tg_answer_callback(cb_id)
                    tg_send_message(
                        chat_id,
                        "Пришли текст для эскиза 1 (строки: 1, заголовок, подзаголовок, буллиты, комплект):",
                    )
                    return "ok", 200

            if action == "regen":
                tg_answer_callback(cb_id, "Запускаю перегенерацию...")
                threading.Thread(
                    target=handle_regenerate,
                    args=(chat_id, token),
                    daemon=True,
                ).start()
                return "ok", 200

        tg_answer_callback(cb_id)
        return "ok", 200

    # 2. Обработка обычных сообщений
    msg = update.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    if not chat_id or chat_id != ALLOWED_CHAT_ID:
        return "ok", 200

    text_cmd = (msg.get("text") or "").strip()

    # Команда статистики /stats
    if text_cmd == "/stats":
        tg_send_message(chat_id, get_stats_text(), parse_mode="HTML")
        return "ok", 200

    # Команда подсказки /help или /start
    if text_cmd in ("/help", "/start"):
        tg_send_message(
            chat_id,
            "<b>Как пользоваться ботом:</b>\n\n"
            "• <b>Обложка (шаблон 1):</b>\n"
            "<code>1\nЗаголовок\nПодзаголовок\nБуллит 1\nБуллит 2\nБуллит 3\n1 шт.</code>\n"
            "• <b>Доп. фото (шаблон 2):</b> кинь фото с цифрой <code>2</code> (или нажми кнопку под обложкой — бесплатно!).\n\n"
            "• <b>/stats</b> — статистика и расходы в рублях.",
            parse_mode="HTML",
        )
        return "ok", 200

    # Если ждём новый текст после нажатия кнопки «Поменять текст»
    if text_cmd and chat_id in PENDING_EDIT and not msg.get("photo"):
        token = PENDING_EDIT.pop(chat_id)
        cached = get_card_cache(token)
        if not cached:
            tg_send_message(chat_id, "⚠️ Карточка уже устарела в памяти — скинь фото заново.")
            return "ok", 200
        new_raw_text = text_cmd.strip()
        card_buf = render_card(cached["processed_bytes"], raw_text=new_raw_text)
        new_token = save_card_cache(chat_id, cached["raw_bytes"], cached["processed_bytes"], new_raw_text)
        lines = [line.strip() for line in new_raw_text.splitlines() if line.strip()]
        is_t2 = bool(lines and lines[0] == "2")
        tg_send_photo(chat_id, card_buf, reply_markup=build_card_keyboard(new_token, is_template_2=is_t2))
        return "ok", 200

    # Если выбрали эскиз 1 для фото без подписи — ждём текст
    if text_cmd and chat_id in PENDING_T1_TEXT and not msg.get("photo"):
        files = PENDING_T1_TEXT.pop(chat_id)["files"]
        if not text_cmd.splitlines()[0].strip().startswith("1"):
            text_cmd = "1\n" + text_cmd
        if len(files) == 1:
            threading.Thread(
                target=process_single_photo,
                args=(chat_id, files[0], text_cmd),
                daemon=True,
            ).start()
        else:
            mg_id = uuid.uuid4().hex[:10]
            with MEDIA_GROUPS_LOCK:
                MEDIA_GROUPS[mg_id] = {
                    "files": files,
                    "raw_text": text_cmd,
                    "ts": time.time(),
                    "last_ts": time.time() - 5,
                }
            threading.Thread(
                target=process_album_worker,
                args=(chat_id, mg_id),
                daemon=True,
            ).start()
        return "ok", 200

    # Фото (одиночное или альбом)
    photos = msg.get("photo")
    if photos:
        file_id = photos[-1]["file_id"]
        caption = msg.get("caption") or ""
        media_group_id = str(msg.get("media_group_id") or "").strip()

        if media_group_id:
            cleanup_media_groups()
            start_worker = False
            with MEDIA_GROUPS_LOCK:
                if media_group_id not in MEDIA_GROUPS:
                    MEDIA_GROUPS[media_group_id] = {
                        "files": [file_id],
                        "raw_text": caption.strip(),
                        "ts": time.time(),
                        "last_ts": time.time(),
                    }
                    start_worker = True
                else:
                    MEDIA_GROUPS[media_group_id]["files"].append(file_id)
                    if caption.strip():
                        MEDIA_GROUPS[media_group_id]["raw_text"] = caption.strip()
                    MEDIA_GROUPS[media_group_id]["last_ts"] = time.time()

            if start_worker:
                threading.Thread(
                    target=process_album_worker,
                    args=(chat_id, media_group_id),
                    daemon=True,
                ).start()
        else:
            if not caption.strip():
                token = uuid.uuid4().hex[:10]
                PENDING_NO_CAPTION[token] = {"files": [file_id], "ts": time.time()}
                requests.post(
                    f"{TG_API}/sendMessage",
                    json={
                        "chat_id": chat_id,
                        "text": "Выбери эскиз",
                        "reply_markup": {
                            "inline_keyboard": [[
                                {"text": "1", "callback_data": f"pick1:{token}"},
                                {"text": "2", "callback_data": f"pick2:{token}"},
                            ]]
                        },
                    },
                    timeout=15,
                )
                return "ok", 200
            threading.Thread(
                target=process_single_photo,
                args=(chat_id, file_id, caption),
                daemon=True,
            ).start()

    return "ok", 200


# ---------- Старый эндпоинт /generate оставлен на всякий случай ----------

@app.route("/generate", methods=["POST"])
def generate():
    cleanup_media_groups()
    data = request.json or {}
    image_url = data.get("image_url")
    raw_text = data.get("raw_text", "").strip()
    media_group_id = str(data.get("media_group_id", "")).strip()

    if raw_text and media_group_id:
        with MEDIA_GROUPS_LOCK:
            MEDIA_GROUPS[media_group_id] = {"raw_text": raw_text, "files": [], "ts": time.time(), "last_ts": time.time()}
    elif not raw_text and media_group_id:
        with MEDIA_GROUPS_LOCK:
            info = MEDIA_GROUPS.get(media_group_id)
            if info and info.get("raw_text"):
                raw_text = info["raw_text"]

    image_bytes = requests.get(image_url, timeout=15).content if image_url else None
    card_buf = render_card(image_bytes, raw_text=raw_text, data_override=data)
    return send_file(card_buf, mimetype="image/png", download_name="card.png")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=10000)
