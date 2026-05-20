import asyncio
import hashlib
import hmac
import html
import json
import os
import random
import time
from datetime import datetime, timedelta
from pathlib import Path

import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup
from dotenv import load_dotenv

load_dotenv()

KONKURS_TOKEN = os.getenv("KONKURS_TOKEN") or "8992708408:AAFizPU0hKWsdIK0GxN5wVd_zEanQsskdOQ"
ADMIN_IDS = {
    int(x.strip())
    for x in os.getenv("KONKURS_ADMIN_IDS", "7903688837").split(",")
    if x.strip()
}

DATA_DIR = Path("data/konkurs")
DATA_DIR.mkdir(parents=True, exist_ok=True)
SETTINGS_F = DATA_DIR / "settings.json"
USERS_F = DATA_DIR / "users.json"
PAYMENTS_F = DATA_DIR / "payments.json"
LOCK_F = DATA_DIR / "konkurs.lock"
TSPAY_API_URL = "https://api.tspay.uz/api/transactions"


def load_json(path, default=None):
    if default is None:
        default = {}
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8") or "{}")
    except Exception:
        return default


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def settings():
    data = load_json(SETTINGS_F)
    defaults = {
        "channel": "",
        "channel_url": "",
        "prize_title": "",
        "prize_text": "Sovg'a hali sozlanmagan.",
        "prize_photo": "",
        "end_time": "",
        "winner_id": "",
        "winner_time": "",
        "broadcast_count": 0,
        "status": "active",
        "winner_history": [],
        "reminders_sent": [],
        "daily_top_date": "",
        "merchant_id": os.getenv("TSPAY_MERCHANT_ID", ""),
        "webhook_secret": os.getenv("TSPAY_WEBHOOK_SECRET", ""),
        "payment_amount": int(os.getenv("KONKURS_PAYMENT_AMOUNT", "5000")),
        "redirect_url": os.getenv("KONKURS_REDIRECT_URL", ""),
        "webhook_host": os.getenv("KONKURS_WEBHOOK_HOST", "0.0.0.0"),
        "webhook_port": int(os.getenv("KONKURS_WEBHOOK_PORT", "8080")),
        "total_balance": 0,
    }
    changed = False
    for key, value in defaults.items():
        if key not in data:
            data[key] = value
            changed = True
    if changed:
        save_json(SETTINGS_F, data)
    return data


def users():
    return load_json(USERS_F)


def save_users(data):
    save_json(USERS_F, data)


def payments():
    return load_json(PAYMENTS_F)


def save_payments(data):
    save_json(PAYMENTS_F, data)


def is_admin(user_id):
    return user_id in ADMIN_IDS


def pid_is_running(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def user_title(item):
    name = item.get("full_name") or "User"
    username = item.get("username")
    return f"@{username}" if username else name


def channel_target():
    channel = settings().get("channel", "")
    return channel if channel else None


async def announce_to_channel(bot, text, photo=None):
    target = channel_target()
    if not target:
        return False
    try:
        if photo:
            await bot.send_photo(target, photo, caption=text)
        else:
            await bot.send_message(target, text)
        return True
    except Exception as exc:
        print(f"Kanalga e'lon xatosi: {exc}")
        return False


def contest_post_text():
    s = settings()
    end = s.get("end_time") or "Belgilanmagan"
    prize_title = s.get("prize_title") or "Sovg'a"
    prize_desc = s.get("prize_text") or ""
    return (
        "🎁 Konkurs!\n\n"
        f"Sovg'a: {prize_title}\n"
        f"{prize_desc}\n\n"
        f"Tugash vaqti: {end}\n\n"
        "Qatnashish uchun botga kiring, kanalga obuna bo'ling va do'stlaringizni taklif qiling."
    )


def parse_end_time(text):
    text = text.strip()
    formats = [
        "%Y-%m-%d %H:%M",
        "%d.%m.%Y %H:%M",
        "%d-%m-%Y %H:%M",
        "%d/%m/%Y %H:%M",
    ]
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    raise ValueError("Format: 2026-05-28 20:00")


def join_url():
    s = settings()
    if s.get("channel_url"):
        return s["channel_url"]
    channel = s.get("channel", "")
    if channel.startswith("@"):
        return f"https://t.me/{channel[1:]}"
    return "https://t.me/"


def menu_kb(admin=False):
    keyboard = [
        [KeyboardButton(text="💳 Konkursga qatnashish"), KeyboardButton(text="✅ To'lovni tekshirish")],
        [KeyboardButton(text="🔗 Mening havolam"), KeyboardButton(text="👥 Referallarim")],
        [KeyboardButton(text="🎁 Sovg'a"), KeyboardButton(text="🏆 Reyting")],
        [KeyboardButton(text="ℹ️ Qoidalar")],
    ]
    if admin:
        keyboard.append([KeyboardButton(text="🛠 Admin")])
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        input_field_placeholder="Konkurs menyusi",
    )


def menu_inline_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💳 Konkursga qatnashish", callback_data="buy_vote")],
        [
            InlineKeyboardButton(text="🔗 Mening havolam", callback_data="my_link"),
            InlineKeyboardButton(text="👥 Referallarim", callback_data="my_refs"),
        ],
        [
            InlineKeyboardButton(text="🎁 Sovg'a", callback_data="prize"),
            InlineKeyboardButton(text="🏆 Reyting", callback_data="rating"),
        ],
        [InlineKeyboardButton(text="ℹ️ Qoidalar", callback_data="rules")],
    ])


def sub_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔔 Kanalga obuna bo'lish", url=join_url())],
        [InlineKeyboardButton(text="✅ Tekshirish", callback_data="check_sub")],
    ])


def admin_kb():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="💳 To'lov narxi"), KeyboardButton(text="💰 Balans")],
            [KeyboardButton(text="➕ Qo'lda ovoz qo'shish")],
            [KeyboardButton(text="📢 Majburiy kanal"), KeyboardButton(text="🎁 Sovg'a joylash")],
            [KeyboardButton(text="⏸ Status/Pauza"), KeyboardButton(text="✍️ Qo'lda g'olib")],
            [KeyboardButton(text="🔎 User qidirish"), KeyboardButton(text="📝 Post generator")],
            [KeyboardButton(text="📊 Statistika"), KeyboardButton(text="📤 Reklama")],
            [KeyboardButton(text="🚫 User bloklash"), KeyboardButton(text="🛠 Admin")],
        ],
        resize_keyboard=True,
        input_field_placeholder="Admin panel",
    )


def status_kb():
    is_active = settings().get("status") == "active"
    text = "⏸ Pause" if is_active else "▶️ Active"
    action = "status_pause" if is_active else "status_active"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=text, callback_data=action)],
    ])


def status_text():
    is_active = settings().get("status") == "active"
    label = "🟢 Online" if is_active else "🔴 Offline"
    hint = "Hozir konkurs ishlayapti." if is_active else "Hozir konkurs pauzada."
    return f"⏸ Status/Pauza\n\nHolati: <b>{label}</b>\n{hint}"


class AdminSt(StatesGroup):
    channel = State()
    prize_title = State()
    prize_desc = State()
    photo = State()
    time = State()
    broadcast = State()
    block = State()
    manual_winner = State()
    find_user = State()
    ref_adjust = State()
    payment_amount = State()
    add_votes_user = State()
    add_votes_count = State()


async def is_subscribed(bot, user_id):
    channel = settings().get("channel")
    if not channel:
        return True
    try:
        member = await bot.get_chat_member(channel, user_id)
        return member.status in {"member", "administrator", "creator"}
    except Exception:
        return False


async def register_user(message, inviter_id=None):
    data = users()
    uid = str(message.from_user.id)
    is_new = uid not in data
    data.setdefault(uid, {
        "user_id": message.from_user.id,
        "username": message.from_user.username or "",
        "full_name": message.from_user.full_name or "",
        "joined": datetime.now().isoformat(),
        "subscribed": False,
        "blocked": False,
        "inviter_id": "",
        "referrals": [],
    })
    data[uid]["username"] = message.from_user.username or ""
    data[uid]["full_name"] = message.from_user.full_name or ""
    if is_new and inviter_id and str(inviter_id) != uid:
        data[uid]["inviter_id"] = str(inviter_id)
    data[uid].setdefault("manual_refs", 0)
    data[uid].setdefault("paid_votes", 0)
    data[uid].setdefault("paid", False)
    data[uid].setdefault("paid_at", "")
    save_users(data)


def ensure_user_record(user):
    data = users()
    uid = str(user.id)
    data.setdefault(uid, {
        "user_id": user.id,
        "username": user.username or "",
        "full_name": user.full_name or "",
        "joined": datetime.now().isoformat(),
        "subscribed": False,
        "blocked": False,
        "inviter_id": "",
        "referrals": [],
        "manual_refs": 0,
        "paid_votes": 0,
        "paid": False,
        "paid_at": "",
    })
    data[uid]["username"] = user.username or ""
    data[uid]["full_name"] = user.full_name or ""
    data[uid].setdefault("manual_refs", 0)
    data[uid].setdefault("paid_votes", 0)
    data[uid].setdefault("paid", False)
    data[uid].setdefault("paid_at", "")
    save_users(data)


def has_paid(item):
    return bool(item.get("paid") or int(item.get("paid_votes", 0) or 0) > 0)


async def confirm_subscription(bot, user):
    data = users()
    uid = str(user.id)
    item = data.get(uid)
    if not item:
        return False, ""
    if item.get("blocked"):
        return False, "Siz konkursdan bloklangansiz."
    ok = await is_subscribed(bot, user.id)
    if not ok:
        return False, "Siz hali kanalga obuna bo'lmagansiz."

    item["subscribed"] = True
    save_users(data)
    inviter_id = item.get("inviter_id")
    inviter = data.get(inviter_id, {}) if inviter_id else {}
    return True, user_title(inviter) if inviter else ""


def top_users(limit=10):
    items = [u for u in users().values() if u.get("subscribed") and not u.get("blocked") and has_paid(u)]
    items.sort(key=ref_count, reverse=True)
    return items[:limit]


def ref_count(item):
    return (
        len(item.get("referrals", []))
        + int(item.get("manual_refs", 0) or 0)
    )


def payment_amount():
    try:
        return max(1000, int(settings().get("payment_amount", 5000) or 5000))
    except Exception:
        return 5000


def make_order_id(user_id):
    return int(f"{user_id}{random.randint(1000, 9999)}")


def user_id_from_order_id(order_id):
    try:
        return str(int(order_id) // 10000)
    except Exception:
        return ""


def user_pending_payments(user_id):
    uid = str(user_id)
    return [
        item for item in payments().values()
        if str(item.get("user_id")) == uid and item.get("status") == "pending"
    ]


def find_payment_by_order(order_id):
    order_id = int(order_id)
    for key, payment in payments().items():
        try:
            if int(payment.get("order_id")) == order_id:
                return key, payment
        except Exception:
            continue
    return None, None


def find_payment(cheque_id=None, order_id=None):
    all_payments = payments()
    if cheque_id and cheque_id in all_payments:
        return cheque_id, all_payments[cheque_id]
    if order_id is not None:
        return find_payment_by_order(order_id)
    return None, None


def restore_payment_from_order(order_id, amount, cheque_id=""):
    uid = user_id_from_order_id(order_id)
    if not uid:
        return None
    item = users().get(uid)
    if not item:
        return None
    payment = {
        "user_id": uid,
        "amount": int(amount),
        "votes": 1,
        "order_id": int(order_id),
        "cheque_id": cheque_id or "",
        "transaction_id": "",
        "payment_url": "",
        "click_pay_url": "",
        "status": "pending",
        "created_at": datetime.now().isoformat(),
        "paid_at": "",
        "applied": False,
        "restored_from_webhook": True,
    }
    all_payments = payments()
    all_payments[cheque_id or f"order:{order_id}"] = payment
    save_payments(all_payments)
    return payment


def payment_kb(payment):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💳 To'lov sahifasiga o'tish", url=payment["payment_url"])],
        [InlineKeyboardButton(text="✅ To'lovni tekshirish", callback_data=f"check_pay:{payment['cheque_id']}")],
    ])


async def tspay_create_transaction(user_id):
    s = settings()
    merchant_id = (s.get("merchant_id") or os.getenv("TSPAY_MERCHANT_ID", "")).strip()
    if not merchant_id:
        return None, (
            "⚠️ TSPay merchant ID sozlanmagan.\n\n"
            "Admin Render Environment bo'limiga quyidagini qo'shishi kerak:\n"
            "TSPAY_MERCHANT_ID=mer_xxxxxx"
        )
    amount = payment_amount()
    order_id = make_order_id(user_id)
    payload = {
        "merchant_id": merchant_id,
        "amount": amount,
        "order_id": order_id,
    }
    if s.get("redirect_url"):
        payload["redirect_url"] = s["redirect_url"]

    all_payments = payments()
    order_key = f"order:{order_id}"
    all_payments[order_key] = {
        "user_id": str(user_id),
        "amount": amount,
        "votes": 1,
        "order_id": order_id,
        "cheque_id": "",
        "transaction_id": "",
        "payment_url": "",
        "click_pay_url": "",
        "status": "creating",
        "created_at": datetime.now().isoformat(),
        "paid_at": "",
        "applied": False,
    }
    save_payments(all_payments)

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(TSPAY_API_URL + "/", json=payload, timeout=20) as resp:
                data = await resp.json(content_type=None)
                if resp.status != 200:
                    return None, f"⚠️ TSPay javobi: {data.get('detail', f'HTTP {resp.status}')}"
    except Exception as exc:
        return None, f"⚠️ TSPay bilan ulanishda xato: {exc}"

    all_payments = payments()
    payment = all_payments.pop(order_key, None) or find_payment_by_order(order_id)[1] or {}
    payment.update({
        "user_id": str(user_id),
        "amount": amount,
        "votes": int(payment.get("votes", 1) or 1),
        "order_id": order_id,
        "cheque_id": data["cheque_id"],
        "transaction_id": data.get("id"),
        "payment_url": data["payment_url"],
        "click_pay_url": data.get("click_pay_url", ""),
        "status": "pending",
        "created_at": payment.get("created_at") or datetime.now().isoformat(),
        "paid_at": payment.get("paid_at", ""),
        "applied": bool(payment.get("applied", False)),
    })
    all_payments[payment["cheque_id"]] = payment
    save_payments(all_payments)
    return payment, ""


async def tspay_get_status(cheque_id):
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{TSPAY_API_URL}/cheque/{cheque_id}", timeout=20) as resp:
                data = await resp.json(content_type=None)
                if resp.status != 200:
                    return None, f"⚠️ TSPay javobi: {data.get('detail', f'HTTP {resp.status}')}"
                return data, ""
    except Exception as exc:
        return None, f"⚠️ TSPay bilan ulanishda xato: {exc}"


def apply_paid_payment(payment, status_data=None):
    if payment.get("applied"):
        return False
    data = users()
    uid = str(payment.get("user_id"))
    item = data.get(uid)
    if not item:
        return False
    already_paid = has_paid(item)
    item["paid"] = True
    item["paid_at"] = datetime.now().isoformat()
    if not already_paid:
        inviter_id = item.get("inviter_id")
        if inviter_id and inviter_id in data and inviter_id != uid:
            inviter = data[inviter_id]
            refs = inviter.setdefault("referrals", [])
            if uid not in refs:
                refs.append(uid)
                data[inviter_id] = inviter
    data[uid] = item
    save_users(data)

    payment["status"] = "success"
    payment["applied"] = True
    payment["paid_at"] = datetime.now().isoformat()
    if status_data:
        payment["status_response"] = status_data
    all_payments = payments()
    all_payments[payment["cheque_id"]] = payment
    save_payments(all_payments)

    s = settings()
    s["total_balance"] = int(s.get("total_balance", 0) or 0) + int(payment.get("amount", 0) or 0)
    save_json(SETTINGS_F, s)
    return True


async def check_and_apply_payment(cheque_id):
    all_payments = payments()
    payment = all_payments.get(cheque_id)
    if not payment:
        return None, "❌ To'lov topilmadi."
    status_data, error = await tspay_get_status(cheque_id)
    if error:
        return payment, error
    status = status_data.get("status")
    if status in {"success", "completed"}:
        apply_paid_payment(payment, status_data)
        return payments().get(cheque_id, payment), "✅ To'lov tasdiqlandi!\n\nSiz konkurs ishtirokchisiga aylandingiz. Endi maxsus havolangizni ulashishingiz mumkin."
    if status in {"failed", "canceled"}:
        payment["status"] = status
        payment["status_response"] = status_data
        all_payments[cheque_id] = payment
        save_payments(all_payments)
        labels = {"failed": "muvaffaqiyatsiz", "canceled": "bekor qilingan"}
        return payment, f"❌ To'lov {labels.get(status, status)}."
    return payment, "⏳ To'lov hali kutilmoqda.\n\nAgar to'lov qilgan bo'lsangiz, birozdan keyin yana tekshiring."


async def refresh_pending_payments(bot):
    pending = [p for p in payments().values() if p.get("status") == "pending"]
    for payment in pending[:20]:
        updated, text = await check_and_apply_payment(payment["cheque_id"])
        if updated and updated.get("applied"):
            try:
                await bot.send_message(int(updated["user_id"]), text)
            except Exception:
                pass
        await asyncio.sleep(0.2)


def verify_tspay_signature(raw_body, timestamp, signature):
    secret = (settings().get("webhook_secret") or os.getenv("TSPAY_WEBHOOK_SECRET", "")).strip()
    if not secret:
        return True
    if not timestamp or not signature:
        return False
    received = signature.replace("sha256=", "", 1)
    bodies = [
        timestamp.encode() + b"." + raw_body,
        timestamp.encode() + raw_body,
        raw_body,
    ]
    for body in bodies:
        digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        if hmac.compare_digest(received, digest):
            return True
    return False


async def handle_tspay_webhook(request):
    raw_body = await request.read()
    if not verify_tspay_signature(
        raw_body,
        request.headers.get("X-Timestamp", ""),
        request.headers.get("X-Signature", ""),
    ):
        return web.json_response({"success": False, "reason": "Invalid signature"}, status=403)
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception:
        return web.json_response({"success": False, "reason": "Invalid JSON"}, status=400)

    method = payload.get("method")
    params = payload.get("params") or {}
    order_id = params.get("order_id")
    amount = int(float(params.get("amount") or 0))
    cheque_id = params.get("cheque_id") or ""
    key, payment = find_payment(cheque_id=cheque_id, order_id=order_id)

    if method == "checkPerform":
        if not payment:
            payment = restore_payment_from_order(order_id, amount, cheque_id)
        if not payment:
            return web.json_response({"allow": False, "reason": "Buyurtma topilmadi"})
        if int(payment.get("amount", 0) or 0) != amount:
            return web.json_response({"allow": False, "reason": "Summa mos kelmadi"})
        return web.json_response({"allow": True, "additional": {"user_id": payment.get("user_id"), "votes": payment.get("votes", 1)}})

    if method == "createTransaction":
        if not payment:
            payment = restore_payment_from_order(order_id, amount, cheque_id)
            key = cheque_id or f"order:{order_id}"
        if not payment:
            return web.json_response({"success": False, "reason": "Buyurtma topilmadi"})
        if int(payment.get("amount", 0) or 0) != amount:
            return web.json_response({"success": False, "reason": "Summa mos kelmadi"})
        all_payments = payments()
        if key and key in all_payments:
            all_payments.pop(key, None)
        payment["cheque_id"] = cheque_id
        payment["status"] = "pending"
        payment["webhook_created_at"] = datetime.now().isoformat()
        all_payments[cheque_id] = payment
        save_payments(all_payments)
        return web.json_response({"success": True, "transaction_id": str(payment.get("order_id"))})

    if method == "performTransaction":
        if not payment:
            payment = restore_payment_from_order(order_id, amount, cheque_id)
        if not payment:
            return web.json_response({"success": False, "reason": "Transaction topilmadi"})
        if cheque_id:
            payment["cheque_id"] = cheque_id
        if int(payment.get("amount", 0) or 0) != amount:
            return web.json_response({"success": False, "reason": "Summa mos kelmadi"})
        apply_paid_payment(payment, payload)
        return web.json_response({"success": True})

    return web.json_response({"success": False, "reason": "Unknown method"}, status=400)


async def start_webhook_server():
    app = web.Application()
    app.router.add_post("/tspay/webhook", handle_tspay_webhook)
    runner = web.AppRunner(app)
    await runner.setup()
    s = settings()
    site = web.TCPSite(runner, s.get("webhook_host", "0.0.0.0"), int(s.get("webhook_port", 8080) or 8080))
    await site.start()
    print(f"TSPay webhook server: http://{s.get('webhook_host', '0.0.0.0')}:{int(s.get('webhook_port', 8080) or 8080)}/tspay/webhook")
    return runner


async def draw_winner(bot, manual=False):
    s = settings()
    if s.get("status") != "active" and not manual:
        return None
    if s.get("winner_id") and not manual:
        return None
    data = users()
    pool = []
    for uid, item in data.items():
        if item.get("blocked") or not item.get("subscribed"):
            continue
        if not has_paid(item):
            continue
        if not await is_subscribed(bot, int(uid)):
            item["subscribed"] = False
            continue
        chance = ref_count(item) + 1
        pool.extend([uid] * chance)
    save_users(data)
    if not pool:
        return None
    winner_id = random.choice(pool)
    s["winner_id"] = winner_id
    s["winner_time"] = datetime.now().isoformat()
    save_json(SETTINGS_F, s)
    winner = data[winner_id]
    text = (
        "G'olib aniqlandi!\n\n"
        f"G'olib: {html.escape(user_title(winner))}\n"
        f"Referallar: {ref_count(winner)} ta"
    )
    history = s.setdefault("winner_history", [])
    history.append({
        "user_id": winner_id,
        "username": winner.get("username", ""),
        "full_name": winner.get("full_name", ""),
        "refs": ref_count(winner),
        "time": s["winner_time"],
    })
    save_json(SETTINGS_F, s)
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id, text)
        except Exception:
            pass
    await announce_to_channel(bot, text, s.get("prize_photo"))
    return winner


def find_user_by_query(query):
    query = query.strip()
    if query.startswith("@"):
        query = query[1:]
    data = users()
    if query in data:
        return query, data[query]
    for uid, item in data.items():
        if str(item.get("user_id")) == query:
            return uid, item
        if (item.get("username") or "").lower() == query.lower():
            return uid, item
        phone = str(item.get("phone") or "")
        if phone and phone.replace("+", "") == query.replace("+", ""):
            return uid, item
    return None, None


async def set_manual_winner(bot, query):
    uid, item = find_user_by_query(query)
    if not item:
        return None
    s = settings()
    s["winner_id"] = uid
    s["winner_time"] = datetime.now().isoformat()
    save_json(SETTINGS_F, s)
    text = (
        "G'olib qo'lda belgilandi.\n\n"
        f"G'olib: {html.escape(user_title(item))}\n"
        f"User ID: <code>{uid}</code>\n"
        f"Referallar: {ref_count(item)} ta"
    )
    history = s.setdefault("winner_history", [])
    history.append({
        "user_id": uid,
        "username": item.get("username", ""),
        "full_name": item.get("full_name", ""),
        "refs": ref_count(item),
        "time": s["winner_time"],
        "manual": True,
    })
    save_json(SETTINGS_F, s)
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id, text, parse_mode="HTML")
        except Exception:
            pass
    await announce_to_channel(bot, text, s.get("prize_photo"))
    return item


async def refresh_subscriptions(bot):
    data = users()
    removed = 0
    for uid, item in data.items():
        if item.get("subscribed") and not await is_subscribed(bot, int(uid)):
            item["subscribed"] = False
            removed += 1
        await asyncio.sleep(0.03)
    save_users(data)
    return removed


def user_info_text(uid, item):
    inviter_id = item.get("inviter_id") or "-"
    inviter = users().get(str(inviter_id), {})
    return (
        "User ma'lumoti\n\n"
        f"Ism: {html.escape(item.get('full_name', '-'))}\n"
        f"Username: @{item.get('username') or '-'}\n"
        f"ID: <code>{uid}</code>\n"
        f"Obuna: {'ha' if item.get('subscribed') else 'yoq'}\n"
        f"To'lov: {'ha' if has_paid(item) else 'yoq'}\n"
        f"Blok: {'ha' if item.get('blocked') else 'yoq'}\n"
        f"Referallar: {len(item.get('referrals', []))}\n"
        f"Qo'lda qo'shilgan: {int(item.get('manual_refs', 0) or 0)}\n"
        f"Inviter: {html.escape(user_title(inviter)) if inviter else inviter_id}"
    )


def adjust_refs(query):
    parts = query.split()
    if len(parts) < 2:
        return None, "Format: user_id +5 yoki @username -2"
    uid, item = find_user_by_query(parts[0])
    if not item:
        return None, "User topilmadi."
    try:
        delta = int(parts[1])
    except ValueError:
        return None, "Referal soni noto'g'ri. Masalan: +5 yoki -2"
    current = int(item.get("manual_refs", 0) or 0)
    item["manual_refs"] = max(0, current + delta)
    data = users()
    data[uid] = item
    save_users(data)
    return item, f"Referal yangilandi: {ref_count(item)} ta"


async def scheduler(bot):
    while True:
        await asyncio.sleep(60)
        s = settings()
        await refresh_pending_payments(bot)
        if s.get("status") != "active":
            continue
        today = datetime.now().date().isoformat()
        if s.get("daily_top_date") != today:
            items = top_users(5)
            if items:
                text = "Bugungi TOP referallar\n\n"
                for index, item in enumerate(items, 1):
                    text += f"{index}. {user_title(item)} - {ref_count(item)}\n"
                await announce_to_channel(bot, text)
            s["daily_top_date"] = today
            save_json(SETTINGS_F, s)
        if s.get("winner_id") or not s.get("end_time"):
            continue
        try:
            end = datetime.fromisoformat(s["end_time"])
        except Exception:
            continue
        remaining = end - datetime.now()
        reminders = s.setdefault("reminders_sent", [])
        for label, delta in (("24h", timedelta(hours=24)), ("3h", timedelta(hours=3)), ("1h", timedelta(hours=1))):
            if label not in reminders and timedelta(0) < remaining <= delta:
                await announce_to_channel(bot, f"Konkurs tugashiga {label} qoldi.\n\n{contest_post_text()}", s.get("prize_photo"))
                reminders.append(label)
                save_json(SETTINGS_F, s)
        if datetime.now() >= end:
            await draw_winner(bot)


async def start_konkurs_bot():
    if not KONKURS_TOKEN:
        print("Konkurs bot token yo'q: KONKURS_TOKEN .env ga qo'yilmagan.")
        return None
    if LOCK_F.exists():
        try:
            old_pid = int(LOCK_F.read_text(encoding="utf-8").strip() or "0")
        except Exception:
            old_pid = 0
        if old_pid and old_pid != os.getpid() and pid_is_running(old_pid):
            print("Konkurs bot allaqachon ishga tushgan bo'lishi mumkin. LOCK topildi.")
            return None
    LOCK_F.write_text(str(os.getpid()), encoding="utf-8")

    bot = Bot(KONKURS_TOKEN)
    dp = Dispatcher(storage=MemoryStorage())
    await bot.delete_webhook(drop_pending_updates=True)

    @dp.message(Command("start"))
    async def start(message: types.Message):
        if settings().get("status") == "paused":
            await message.answer("Konkurs vaqtincha pauzada.")
            return
        arg = ""
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) > 1:
            arg = parts[1].strip()
        await register_user(message, inviter_id=arg if arg.isdigit() else None)
        if await is_subscribed(bot, message.from_user.id):
            ok, info = await confirm_subscription(bot, message.from_user)
            if not ok:
                await message.answer(info, reply_markup=sub_kb())
                return
            item = users().get(str(message.from_user.id), {})
            if not has_paid(item):
                await message.answer(
                    "✅ Obuna tasdiqlandi.\n\n"
                    f"💳 Konkursda qatnashish uchun {payment_amount():,} so'm to'lov qiling.\n"
                    "To'lovdan keyin sizga maxsus havola ochiladi.",
                    reply_markup=menu_kb(is_admin(message.from_user.id)),
                )
                return
            joined_text = (
                f"✅ Siz konkursga {html.escape(info)} havolasi orqali qo'shildingiz."
                if info else
                "✅ Siz allaqachon obuna bo'lgansiz. Konkurs menyusi tayyor."
            )
            await message.answer(
                f"{joined_text}\n\n🎯 Do'stlaringizni taklif qiling va imkoniyatingizni oshiring.",
                reply_markup=menu_kb(is_admin(message.from_user.id)),
            )
            return
        await message.answer(
            "🎁 Xush kelibsiz!\n\nKonkursda qatnashish uchun avval kanalga obuna bo'ling.",
            reply_markup=sub_kb(),
        )

    @dp.message(Command("admin"))
    async def admin(message: types.Message, state: FSMContext):
        if not is_admin(message.from_user.id):
            return
        await state.clear()
        await message.answer("🛠 Admin panel\n\nKerakli bo'limni tanlang.", reply_markup=admin_kb())

    async def show_my_link(message_or_call):
        user_id = message_or_call.from_user.id
        item = users().get(str(user_id), {})
        if not has_paid(item):
            text = (
                "💳 Maxsus havola to'lovdan keyin ochiladi.\n\n"
                f"Konkursga qatnashish narxi: {payment_amount():,} so'm."
            )
            if isinstance(message_or_call, types.CallbackQuery):
                await message_or_call.message.answer(text)
            else:
                await message_or_call.answer(text)
            return
        me = await bot.get_me()
        link = f"https://t.me/{me.username}?start={user_id}"
        share = f"https://t.me/share/url?url={link}&text=Konkursda qatnashing 🎁"
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📨 Do'stlarga yuborish", url=share)],
        ])
        text = f"🔗 Sizning maxsus havolangiz:\n\n{link}\n\n📈 Har bir qo'shilgan odam sizga +1 imkoniyat beradi."
        if isinstance(message_or_call, types.CallbackQuery):
            await message_or_call.message.answer(text, reply_markup=kb)
        else:
            await message_or_call.answer(text, reply_markup=kb)

    async def show_refs(message_or_call):
        item = users().get(str(message_or_call.from_user.id), {})
        count = ref_count(item)
        text = (
            f"👥 To'lov qilgan referallaringiz: {count} ta"
            if count else
            "👥 Hali to'lov qilgan referalingiz yo'q.\n\nHavolangiz orqali kirgan odam to'lov qilgandan keyin hisoblanadi."
        )
        if isinstance(message_or_call, types.CallbackQuery):
            await message_or_call.message.answer(text)
        else:
            await message_or_call.answer(text)

    async def show_rating(message_or_call):
        items = top_users()
        text = "🏆 TOP 10\n\n"
        if not items:
            text += "Hali reyting yo'q."
        for index, item in enumerate(items, 1):
            text += f"{index}. {html.escape(user_title(item))} - {ref_count(item)}\n"
        if isinstance(message_or_call, types.CallbackQuery):
            await message_or_call.message.answer(text)
        else:
            await message_or_call.answer(text)

    async def show_prize(message_or_call):
        s = settings()
        end = s.get("end_time") or "Belgilanmagan"
        title = s.get("prize_title") or "Sovg'a"
        desc = s.get("prize_text") or ""
        text = f"🎁 Joriy sovg'a:\n<b>{html.escape(title)}</b>\n\n{html.escape(desc)}\n\n📅 Konkurs tugash vaqti:\n{end}"
        target = message_or_call.message if isinstance(message_or_call, types.CallbackQuery) else message_or_call
        if s.get("prize_photo"):
            await target.answer_photo(s["prize_photo"], caption=text, parse_mode="HTML")
        else:
            await target.answer(text, parse_mode="HTML")

    async def show_rules(message_or_call):
        text = (
            "ℹ️ Qoidalar:\n\n"
            "1. Kanalga obuna bo'ling.\n"
            f"2. Konkursga qatnashish uchun {payment_amount():,} so'm to'lov qiling.\n"
            "3. To'lovdan keyin maxsus havolangiz ochiladi.\n"
            "4. Havola orqali kirgan odam to'lov qilgandan keyingina referal hisoblanadi.\n"
            "5. Konkurs oxirida kanalda bo'lmaganlar chiqariladi."
        )
        if isinstance(message_or_call, types.CallbackQuery):
            await message_or_call.message.answer(text)
        else:
            await message_or_call.answer(text)

    async def start_payment(message_or_call):
        user = message_or_call.from_user
        target = message_or_call.message if isinstance(message_or_call, types.CallbackQuery) else message_or_call
        if settings().get("status") == "paused":
            await target.answer("⏸ Konkurs vaqtincha pauzada.")
            return
        if not await is_subscribed(bot, user.id):
            await target.answer("🔔 Avval kanalga obuna bo'ling, keyin konkursga qatnashish to'lovini qiling.", reply_markup=sub_kb())
            return
        ensure_user_record(user)
        ok, info = await confirm_subscription(bot, user)
        if not ok:
            await target.answer(info, reply_markup=sub_kb())
            return
        item = users().get(str(user.id), {})
        if has_paid(item):
            await target.answer(
                "✅ Siz allaqachon konkurs ishtirokchisisiz.\n\n"
                "Maxsus havolangizni olib do'stlaringizga yuborishingiz mumkin.",
                reply_markup=menu_kb(is_admin(user.id)),
            )
            return
        payment, error = await tspay_create_transaction(user.id)
        if error:
            await target.answer(f"❌ To'lov yaratilmadi\n\n{error}")
            return
        await target.answer(
            "💳 Konkursga qatnashish\n\n"
            f"💵 Summa: {payment['amount']:,} so'm\n"
            "🎯 Natija: konkurs ishtirokchisi bo'lasiz\n\n"
            "To'lovni yakunlagach pastdagi tekshirish tugmasini bosing.",
            reply_markup=payment_kb(payment),
        )

    async def check_last_payment(message_or_call):
        pending = user_pending_payments(message_or_call.from_user.id)
        target = message_or_call.message if isinstance(message_or_call, types.CallbackQuery) else message_or_call
        if not pending:
            item = users().get(str(message_or_call.from_user.id), {})
            if has_paid(item):
                await target.answer("✅ Siz konkurs ishtirokchisisiz.\n\nMaxsus havolangizdan foydalanishingiz mumkin.")
                return
            await target.answer("ℹ️ Sizda kutilayotgan to'lov yo'q.\n\nAvval 💳 Konkursga qatnashish tugmasini bosing.")
            return
        pending.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        payment, text = await check_and_apply_payment(pending[0]["cheque_id"])
        await target.answer(
            text,
            reply_markup=menu_kb(is_admin(message_or_call.from_user.id)) if payment and payment.get("applied") else None,
        )

    @dp.callback_query(F.data == "check_sub")
    async def check_sub(call: types.CallbackQuery):
        if settings().get("status") == "paused":
            await call.answer("Konkurs vaqtincha pauzada.", show_alert=True)
            return
        ok, info = await confirm_subscription(bot, call.from_user)
        if not ok:
            await call.answer(info, show_alert=True)
            return
        item = users().get(str(call.from_user.id), {})
        if not has_paid(item):
            await call.message.answer(
                "✅ Obuna tasdiqlandi.\n\n"
                f"💳 Konkursda qatnashish uchun {payment_amount():,} so'm to'lov qiling.\n"
                "To'lovdan keyin maxsus havolangiz ochiladi.",
                reply_markup=menu_kb(is_admin(call.from_user.id)),
            )
            await call.answer()
            return
        if info:
            await call.message.answer(
                f"✅ Siz konkursga {html.escape(info)} havolasi orqali qo'shildingiz.\n\n"
                "🎯 Endi imkoniyatingizni oshirish uchun do'stlaringizni taklif qiling.",
                reply_markup=menu_kb(is_admin(call.from_user.id)),
            )
        else:
            await call.message.answer(
                "✅ Siz konkursga muvaffaqiyatli qo'shildingiz.\n\n"
                "🎯 Endi imkoniyatingizni oshirish uchun do'stlaringizni taklif qiling.",
                reply_markup=menu_kb(is_admin(call.from_user.id)),
            )
        await call.answer()

    @dp.callback_query(F.data == "my_link")
    async def my_link(call: types.CallbackQuery):
        await show_my_link(call)
        await call.answer()

    @dp.callback_query(F.data == "my_refs")
    async def my_refs(call: types.CallbackQuery):
        await show_refs(call)
        await call.answer()

    @dp.callback_query(F.data == "rating")
    async def rating(call: types.CallbackQuery):
        await show_rating(call)
        await call.answer()

    @dp.callback_query(F.data == "prize")
    async def prize(call: types.CallbackQuery):
        await show_prize(call)
        await call.answer()

    @dp.callback_query(F.data == "rules")
    async def rules(call: types.CallbackQuery):
        await show_rules(call)
        await call.answer()

    @dp.callback_query(F.data == "buy_vote")
    async def buy_vote(call: types.CallbackQuery):
        await start_payment(call)
        await call.answer()

    @dp.callback_query(F.data.startswith("check_pay:"))
    async def check_payment_callback(call: types.CallbackQuery):
        cheque_id = call.data.split(":", 1)[1]
        payment, text = await check_and_apply_payment(cheque_id)
        await call.message.answer(
            text,
            reply_markup=menu_kb(is_admin(call.from_user.id)) if payment and payment.get("applied") else None,
        )
        await call.answer()

    @dp.callback_query(F.data == "back_menu")
    async def back_menu(call: types.CallbackQuery):
        await call.message.answer("🎉 Menu", reply_markup=menu_kb(is_admin(call.from_user.id)))
        await call.answer()

    @dp.message(F.text.in_({"🔗 Mening havolam", "Mening havolam"}))
    async def menu_link(message: types.Message):
        await show_my_link(message)

    @dp.message(F.text.in_({"👥 Referallarim", "Referallarim"}))
    async def menu_refs(message: types.Message):
        await show_refs(message)

    @dp.message(F.text.in_({"🎁 Sovg'a", "Sovg'a"}))
    async def menu_prize(message: types.Message):
        await show_prize(message)

    @dp.message(F.text.in_({"🏆 Reyting", "Reyting"}))
    async def menu_rating(message: types.Message):
        await show_rating(message)

    @dp.message(F.text.in_({"ℹ️ Qoidalar", "Qoidalar"}))
    async def menu_rules(message: types.Message):
        await show_rules(message)

    @dp.message(F.text.in_({"💳 Konkursga qatnashish", "💳 Ovoz sotib olish", "To'lov qilish", "Tolov qilish"}))
    async def menu_payment(message: types.Message):
        await start_payment(message)

    @dp.message(F.text.in_({"✅ To'lovni tekshirish", "To'lovni tekshirish", "Tolovni tekshirish"}))
    async def menu_payment_check(message: types.Message):
        await check_last_payment(message)

    async def open_admin_action(message: types.Message, state: FSMContext, action: str):
        if not is_admin(message.from_user.id):
            return
        if action == "channel":
            await state.set_state(AdminSt.channel)
            await message.answer("📢 Kanal username/id yuboring.\nMasalan: @kanal yoki -100... | invite_link")
        elif action == "prize":
            await state.set_state(AdminSt.prize_title)
            await message.answer(
                "🎁 Sovg'a joylash boshlandi.\n\n"
                "1/4. Sovg'a nomini yuboring.\nMasalan: iPhone 15 Pro"
            )
        elif action == "photo":
            await state.set_state(AdminSt.photo)
            await message.answer("🖼 Sovg'a rasmini yuboring.")
        elif action == "time":
            await state.set_state(AdminSt.time)
            await message.answer("📅 Tugash vaqtini yuboring.\nFormat: 2026-05-28 20:00")
        elif action == "status":
            await message.answer(status_text(), parse_mode="HTML", reply_markup=status_kb())
        elif action == "winner":
            winner = await draw_winner(bot, manual=True)
            await message.answer("🏆 G'olib tanlandi." if winner else "Qatnashchi yo'q.", reply_markup=admin_kb())
        elif action == "manual_winner":
            await state.set_state(AdminSt.manual_winner)
            await message.answer("✍️ G'olib qilish uchun user ID yoki @username yuboring.")
        elif action == "find_user":
            await state.set_state(AdminSt.find_user)
            await message.answer("🔎 User ID yoki @username yuboring.")
        elif action == "ref_adjust":
            await state.set_state(AdminSt.ref_adjust)
            await message.answer("➕ Format: user_id +5 yoki @username -2")
        elif action == "payment_amount":
            await state.set_state(AdminSt.payment_amount)
            await message.answer(
                "💳 To'lov narxi\n\n"
                f"Joriy narx: {payment_amount():,} so'm\n"
                "Yangi narxni raqam bilan yuboring.\n\n"
                "Masalan: 5000"
            )
        elif action == "balance":
            s = settings()
            paid_count = sum(1 for p in payments().values() if p.get("status") in {"success", "completed"} or p.get("applied"))
            pending_count = sum(1 for p in payments().values() if p.get("status") == "pending")
            await message.answer(
                "💰 Balans\n\n"
                f"💵 Umumiy tushum: {int(s.get('total_balance', 0) or 0):,} so'm\n"
                f"✅ To'langanlar: {paid_count}\n"
                f"⏳ Kutilayotganlar: {pending_count}\n"
                f"🎯 Qatnashish narxi: {payment_amount():,} so'm",
                reply_markup=admin_kb(),
            )
        elif action == "add_votes":
            await state.set_state(AdminSt.add_votes_user)
            await message.answer("➕ Qo'lda ovoz qo'shish\n\nUser ID yoki @username yuboring.")
        elif action == "post":
            await message.answer(f"📝 Tayyor post:\n\n{contest_post_text()}", reply_markup=admin_kb())
        elif action == "daily_top":
            items = top_users(10)
            text = "🔥 TOP referallar\n\n"
            if not items:
                text += "Hali ma'lumot yo'q."
            for index, item in enumerate(items, 1):
                text += f"{index}. {html.escape(user_title(item))} - {ref_count(item)}\n"
            await message.answer(text, reply_markup=admin_kb())
        elif action == "antifake":
            removed = await refresh_subscriptions(bot)
            await message.answer(f"🛡 Tekshirildi. Obunadan chiqqanlar: {removed}", reply_markup=admin_kb())
        elif action == "stats":
            data = users()
            total = len(data)
            subscribed = sum(1 for u in data.values() if u.get("subscribed"))
            paid = sum(1 for u in data.values() if has_paid(u))
            refs = sum(ref_count(u) for u in data.values())
            await message.answer(
                f"📊 Statistika\n\nJami users: {total}\nObuna bo'lganlar: {subscribed}\nIshtirokchilar: {paid}\nReferallar: {refs}\nStatus: {settings().get('status')}",
                reply_markup=admin_kb(),
            )
        elif action == "broadcast":
            await state.set_state(AdminSt.broadcast)
            await message.answer("📤 Reklama matnini yuboring.")
        elif action == "block":
            await state.set_state(AdminSt.block)
            await message.answer("🚫 Bloklash uchun user ID yuboring.")
        elif action == "reset":
            save_users({})
            s = settings()
            s["winner_id"] = ""
            s["winner_time"] = ""
            save_json(SETTINGS_F, s)
            await message.answer("🔄 Konkurs reset qilindi.", reply_markup=admin_kb())

    ADMIN_TEXT_ACTIONS = {
        "📢 Majburiy kanal": "channel",
        "🎁 Sovg'a joylash": "prize",
        "🎁 Sovg'a": "prize",
        "🖼 Sovg'a rasmi": "photo",
        "📅 Konkurs vaqti": "time",
        "⏸ Status/Pauza": "status",
        "✍️ Qo'lda g'olib": "manual_winner",
        "🔎 User qidirish": "find_user",
        "📝 Post generator": "post",
        "📊 Statistika": "stats",
        "📤 Reklama": "broadcast",
        "🚫 User bloklash": "block",
        "🛠 Admin": "admin",
    }

    @dp.message(F.text.in_({"💳 To'lov narxi", "💰 Balans", "➕ Qo'lda ovoz qo'shish", "To'lov narxi", "Balans", "Qo'lda ovoz qo'shish"}))
    async def payment_admin_buttons(message: types.Message, state: FSMContext):
        actions = {
            "💳 To'lov narxi": "payment_amount",
            "💰 Balans": "balance",
            "➕ Qo'lda ovoz qo'shish": "add_votes",
            "To'lov narxi": "payment_amount",
            "Balans": "balance",
            "Qo'lda ovoz qo'shish": "add_votes",
        }
        await open_admin_action(message, state, actions[message.text])

    @dp.message(F.text.in_(set(ADMIN_TEXT_ACTIONS.keys())))
    async def admin_reply_buttons(message: types.Message, state: FSMContext):
        action = ADMIN_TEXT_ACTIONS[message.text]
        if action == "admin":
            await message.answer("🛠 Admin panel\n\nKerakli bo'limni tanlang.", reply_markup=admin_kb())
            return
        await open_admin_action(message, state, action)

    @dp.callback_query(F.data.in_({"status_pause", "status_active"}))
    async def status_toggle(call: types.CallbackQuery):
        if not is_admin(call.from_user.id):
            await call.answer()
            return
        s = settings()
        s["status"] = "paused" if call.data == "status_pause" else "active"
        save_json(SETTINGS_F, s)
        await call.message.edit_text(status_text(), parse_mode="HTML", reply_markup=status_kb())
        await call.answer("Status yangilandi.")

    @dp.callback_query(F.data.startswith("a_"))
    async def admin_callbacks(call: types.CallbackQuery, state: FSMContext):
        if not is_admin(call.from_user.id):
            return
        action = call.data
        if action == "a_channel":
            await state.set_state(AdminSt.channel)
            await call.message.edit_text("Kanal username/id yuboring. Masalan: @kanal yoki -100...")
        elif action == "a_prize":
            await state.set_state(AdminSt.prize_title)
            await call.message.answer(
                "🎁 Sovg'a joylash boshlandi.\n\n"
                "1/4. Sovg'a nomini yuboring.\nMasalan: iPhone 15 Pro",
                reply_markup=admin_kb(),
            )
        elif action == "a_photo":
            await state.set_state(AdminSt.photo)
            await call.message.edit_text("Sovg'a rasmini yuboring.")
        elif action == "a_time":
            await state.set_state(AdminSt.time)
            await call.message.edit_text("Tugash vaqtini yuboring.\nFormat: 2026-05-28 20:00")
        elif action == "a_status":
            await call.message.answer(status_text(), parse_mode="HTML", reply_markup=status_kb())
        elif action == "a_winner":
            winner = await draw_winner(bot, manual=True)
            await call.message.answer("G'olib tanlandi." if winner else "G'olib tanlash uchun qatnashchi yo'q.", reply_markup=admin_kb())
        elif action == "a_manual_winner":
            await state.set_state(AdminSt.manual_winner)
            await call.message.edit_text("G'olib qilish uchun user ID yoki @username yuboring.")
        elif action == "a_find_user":
            await state.set_state(AdminSt.find_user)
            await call.message.edit_text("User ID yoki @username yuboring.")
        elif action == "a_ref_adjust":
            await state.set_state(AdminSt.ref_adjust)
            await call.message.edit_text("Format: user_id +5 yoki @username -2")
        elif action == "a_post":
            await call.message.answer(contest_post_text(), reply_markup=admin_kb())
        elif action == "a_daily_top":
            items = top_users(10)
            text = "TOP referallar\n\n"
            if not items:
                text += "Hali ma'lumot yo'q."
            for index, item in enumerate(items, 1):
                text += f"{index}. {html.escape(user_title(item))} - {ref_count(item)}\n"
            await call.message.answer(text, reply_markup=admin_kb())
        elif action == "a_antifake":
            removed = await refresh_subscriptions(bot)
            await call.message.answer(f"Tekshirildi. Obunadan chiqqanlar: {removed}", reply_markup=admin_kb())
        elif action == "a_stats":
            data = users()
            total = len(data)
            subscribed = sum(1 for u in data.values() if u.get("subscribed"))
            paid = sum(1 for u in data.values() if has_paid(u))
            refs = sum(ref_count(u) for u in data.values())
            await call.message.answer(
                f"Statistika\n\nJami users: {total}\nObuna bo'lganlar: {subscribed}\nIshtirokchilar: {paid}\nReferallar: {refs}\nStatus: {settings().get('status')}",
                reply_markup=admin_kb(),
            )
        elif action == "a_broadcast":
            await state.set_state(AdminSt.broadcast)
            await call.message.edit_text("Reklama matnini yuboring.")
        elif action == "a_block":
            await state.set_state(AdminSt.block)
            await call.message.edit_text("Bloklash uchun user ID yuboring.")
        elif action == "a_reset":
            save_users({})
            s = settings()
            s["winner_id"] = ""
            s["winner_time"] = ""
            save_json(SETTINGS_F, s)
            await call.message.answer("Konkurs reset qilindi.", reply_markup=admin_kb())
        await call.answer()

    @dp.message(AdminSt.channel)
    async def set_channel(message: types.Message, state: FSMContext):
        if not is_admin(message.from_user.id):
            return
        s = settings()
        raw = message.text.strip()
        if "|" in raw:
            channel, url = raw.split("|", 1)
            s["channel"] = channel.strip()
            s["channel_url"] = url.strip()
        else:
            s["channel"] = raw
            s["channel_url"] = f"https://t.me/{raw[1:]}" if raw.startswith("@") else ""
        save_json(SETTINGS_F, s)
        await state.clear()
        await message.answer("Kanal saqlandi.", reply_markup=admin_kb())

    @dp.message(AdminSt.prize_title)
    async def set_prize_title(message: types.Message, state: FSMContext):
        s = settings()
        s["prize_title"] = message.text.strip()
        save_json(SETTINGS_F, s)
        await state.set_state(AdminSt.prize_desc)
        await message.answer("📝 2/4. Endi sovg'a description yozing.\nMasalan: Yangi, 256GB, natural titanium.")

    @dp.message(AdminSt.prize_desc)
    async def set_prize_desc(message: types.Message, state: FSMContext):
        s = settings()
        s["prize_text"] = message.text.strip()
        save_json(SETTINGS_F, s)
        await state.set_state(AdminSt.photo)
        await message.answer("🖼 3/4. Endi sovg'a rasmini yuboring.")

    @dp.message(AdminSt.photo, F.photo)
    async def set_photo(message: types.Message, state: FSMContext):
        s = settings()
        s["prize_photo"] = message.photo[-1].file_id
        save_json(SETTINGS_F, s)
        await state.set_state(AdminSt.time)
        await message.answer("📅 4/4. Konkurs tugash vaqtini yuboring.\nFormat: 2026-05-28 20:00")

    @dp.message(AdminSt.photo)
    async def photo_required(message: types.Message):
        await message.answer("🖼 Iltimos, sovg'a rasmini oddiy foto qilib yuboring.")

    @dp.message(AdminSt.time)
    async def set_time(message: types.Message, state: FSMContext):
        try:
            end = parse_end_time(message.text)
        except Exception as exc:
            await message.answer(str(exc))
            return
        s = settings()
        s["end_time"] = end.isoformat()
        s["winner_id"] = ""
        s["winner_time"] = ""
        save_json(SETTINGS_F, s)
        await state.clear()
        await message.answer("✅ Sovg'a to'liq saqlandi va konkurs vaqti belgilandi.", reply_markup=admin_kb())

    @dp.message(AdminSt.payment_amount)
    async def set_payment_amount(message: types.Message, state: FSMContext):
        if not is_admin(message.from_user.id):
            return
        if message.text in {"💰 Balans", "Balans", "➕ Qo'lda ovoz qo'shish", "Qo'lda ovoz qo'shish"}:
            await state.clear()
            actions = {
                "💰 Balans": "balance",
                "Balans": "balance",
                "➕ Qo'lda ovoz qo'shish": "add_votes",
                "Qo'lda ovoz qo'shish": "add_votes",
            }
            await open_admin_action(message, state, actions[message.text])
            return
        raw = (message.text or "").replace(" ", "").replace(",", "")
        try:
            amount = int(raw)
        except ValueError:
            await message.answer("⚠️ Narx noto'g'ri.\n\nMasalan: 5000")
            return
        if amount < 1000 or amount > 200000000:
            await message.answer("⚠️ Narx 1,000 dan 200,000,000 so'mgacha bo'lishi kerak.")
            return
        s = settings()
        s["payment_amount"] = amount
        save_json(SETTINGS_F, s)
        await state.clear()
        await message.answer(f"✅ To'lov narxi saqlandi\n\n💳 Yangi narx: {amount:,} so'm", reply_markup=admin_kb())

    @dp.message(AdminSt.add_votes_user)
    async def add_votes_user(message: types.Message, state: FSMContext):
        if not is_admin(message.from_user.id):
            return
        uid, item = find_user_by_query(message.text)
        if not item:
            await message.answer("❌ User topilmadi.\n\nID yoki @username tekshiring.")
            return
        await state.update_data(add_votes_uid=uid)
        await state.set_state(AdminSt.add_votes_count)
        await message.answer(
            f"👤 User: {html.escape(user_title(item))}\n"
            f"🎯 Hozirgi ovoz: {ref_count(item)}\n\n"
            "Nechta ovoz qo'shilsin?\nMasalan: 10"
        )

    @dp.message(AdminSt.add_votes_count)
    async def add_votes_count(message: types.Message, state: FSMContext):
        if not is_admin(message.from_user.id):
            return
        try:
            count = int((message.text or "").strip())
        except ValueError:
            await message.answer("⚠️ Ovoz soni noto'g'ri.\n\nMasalan: 10")
            return
        if count <= 0:
            await message.answer("⚠️ Ovoz soni 0 dan katta bo'lishi kerak.")
            return
        state_data = await state.get_data()
        uid = state_data.get("add_votes_uid")
        data = users()
        item = data.get(str(uid))
        if not item:
            await state.clear()
            await message.answer("❌ User topilmadi.", reply_markup=admin_kb())
            return
        item["manual_refs"] = int(item.get("manual_refs", 0) or 0) + count
        data[str(uid)] = item
        save_users(data)
        await state.clear()
        await message.answer(
            f"✅ Ovoz qo'shildi\n\n"
            f"👤 User: {html.escape(user_title(item))}\n"
            f"➕ Qo'shildi: {count}\n"
            f"🎯 Jami ovoz: {ref_count(item)}",
            reply_markup=admin_kb(),
        )

    @dp.message(AdminSt.broadcast)
    async def broadcast(message: types.Message, state: FSMContext):
        data = users()
        ok = fail = 0
        for item in data.values():
            if item.get("blocked"):
                continue
            try:
                await bot.send_message(item["user_id"], message.text)
                ok += 1
            except Exception:
                fail += 1
            await asyncio.sleep(0.05)
        await state.clear()
        await message.answer(f"Yuborildi: {ok}\nXato: {fail}", reply_markup=admin_kb())

    @dp.message(AdminSt.block)
    async def block_user(message: types.Message, state: FSMContext):
        data = users()
        uid = message.text.strip()
        if uid in data:
            data[uid]["blocked"] = True
            save_users(data)
            await message.answer("User bloklandi.", reply_markup=admin_kb())
        else:
            await message.answer("User topilmadi.", reply_markup=admin_kb())
        await state.clear()

    @dp.message(AdminSt.manual_winner)
    async def manual_winner(message: types.Message, state: FSMContext):
        winner = await set_manual_winner(bot, message.text)
        await state.clear()
        if winner:
            await message.answer(
                f"G'olib belgilandi: {html.escape(user_title(winner))}",
                reply_markup=admin_kb(),
            )
        else:
            await message.answer("User topilmadi. ID yoki @username tekshiring.", reply_markup=admin_kb())

    @dp.message(AdminSt.find_user)
    async def find_user_admin(message: types.Message, state: FSMContext):
        uid, item = find_user_by_query(message.text)
        await state.clear()
        if not item:
            await message.answer("User topilmadi.", reply_markup=admin_kb())
            return
        await message.answer(user_info_text(uid, item), parse_mode="HTML", reply_markup=admin_kb())

    @dp.message(AdminSt.ref_adjust)
    async def ref_adjust_admin(message: types.Message, state: FSMContext):
        item, result = adjust_refs(message.text)
        await state.clear()
        await message.answer(result, reply_markup=admin_kb())

    webhook_runner = await start_webhook_server()
    asyncio.create_task(scheduler(bot))
    print("Konkurs bot ishga tushdi.")
    try:
        await dp.start_polling(bot, allowed_updates=["message", "callback_query"])
    finally:
        await webhook_runner.cleanup()
        try:
            LOCK_F.unlink(missing_ok=True)
        except Exception:
            pass


if __name__ == "__main__":
    asyncio.run(start_konkurs_bot())
