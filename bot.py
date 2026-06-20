import asyncio
import time
import logging
from datetime import datetime, timezone
from aiogram import Bot, Dispatcher, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.filters import Command, StateFilter
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from aiogram.exceptions import TelegramBadRequest
from aiogram.client.default import DefaultBotProperties
from openai import AsyncOpenAI

from config import BOT_TOKEN, ADMIN_IDS, BANK_CARD_FALLBACK, OPENAI_BASE_URL
from database import (
    init_db,
    get_openai_key,
    set_openai_key,
    delete_openai_key,
    get_user_subscription_end,
    set_subscription,
    get_subscription_stats,
    add_pending_payment,
    get_pending_payment,
    update_pending_payment_status,
    add_support_message,
    get_unreplied_messages,
    mark_message_replied,
    get_setting,
    set_setting,
    initialize_defaults,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode='HTML'))
dp = Dispatcher(storage=MemoryStorage())
router = Router()

# ---------- FSM ----------
class AdminStates(StatesGroup):
    waiting_for_api_key = State()
    waiting_for_tariff_price = State()
    waiting_for_bank_name = State()
    waiting_for_bank_card = State()

class ChatWithAdminStates(StatesGroup):
    waiting_for_message = State()

class AdminAnswerStates(StatesGroup):
    waiting_for_answer = State()

# ---------- Глобальные данные тарифов ----------
tariff_info = {
    "1_day":  {"days": 1,  "price": 100,  "name": ""},
    "7_days": {"days": 7,  "price": 500,  "name": ""},
    "30_days":{"days": 30, "price": 1500, "name": ""},
}

async def reload_tariff_info():
    """Обновить цены и названия тарифов из базы."""
    for tid in tariff_info:
        price_str = await get_setting(f"tariff_{tid}_price")
        price = int(price_str) if price_str else tariff_info[tid]["price"]
        tariff_info[tid]["price"] = price
        days = tariff_info[tid]["days"]
        if days == 1:
            tariff_info[tid]["name"] = f"1 день – {price}₽"
        else:
            tariff_info[tid]["name"] = f"{days} дней – {price}₽"

# ---------- Клавиатуры ----------
cancel_keyboard = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="❌ Отмена", callback_data="cancel_action")]
])

def back_to_main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")]
    ])

WELCOME_TEXT = (
    "👋 Добро пожаловать! Я текстовый ассистент на базе GPT-5.4 Mini.\n"
    "Могу помочь с генерацией текстов, редактированием, переводами и многим другим.\n\n"
    "Выберите действие в меню:"
)

def main_menu_keyboard(user_id: int) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(text="💬 Чат с GPT", callback_data="gpt_chat")],
        [InlineKeyboardButton(text="💳 Подписка", callback_data="subscribe")],
        [InlineKeyboardButton(text="👤 Профиль", callback_data="profile")],
        [InlineKeyboardButton(text="Поддержка", callback_data="contact_admin")],
        [InlineKeyboardButton(text="ℹ️ Помощь", callback_data="help")],
    ]
    if user_id in ADMIN_IDS:
        buttons.append([InlineKeyboardButton(text="🛠 Админ-панель", callback_data="admin_panel")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

async def safe_edit_or_send(event, text, reply_markup=None):
    if isinstance(event, CallbackQuery):
        try:
            await event.message.edit_text(text, reply_markup=reply_markup)
        except TelegramBadRequest:
            await event.message.answer(text, reply_markup=reply_markup)
    else:
        await event.answer(text, reply_markup=reply_markup)

def get_ai_client(api_key: str) -> AsyncOpenAI:
    return AsyncOpenAI(api_key=api_key, base_url=OPENAI_BASE_URL, timeout=120)

# ---------- Базовые команды ----------
@router.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer(WELCOME_TEXT, reply_markup=main_menu_keyboard(message.from_user.id))

@router.callback_query(F.data == "help")
async def cmd_help(callback: CallbackQuery):
    await safe_edit_or_send(
        callback,
        "ℹ️ <b>Что я умею:</b>\n"
        "• <b>Чат с GPT</b> – просто напишите мне сообщение, и я отвечу как умный текстовый помощник.\n"
        "• <b>Подписка</b> – открывает безлимитный доступ ко всем функциям.\n"
        "• <b>Профиль</b> – ваш ID, статус подписки и её срок.\n"
        "• <b>Поддержка</b> – отправьте сообщение, и администратор свяжется с вами.\n"
        f"Оплата – переводом на карту {await get_setting('bank_name')}.",
        reply_markup=back_to_main_keyboard()
    )
    await callback.answer()

@router.callback_query(F.data == "back_to_main")
async def back_to_main(callback: CallbackQuery):
    await safe_edit_or_send(callback, WELCOME_TEXT, reply_markup=main_menu_keyboard(callback.from_user.id))
    await callback.answer()

@router.callback_query(F.data == "cancel_action")
async def cancel_action(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await safe_edit_or_send(callback, WELCOME_TEXT, reply_markup=main_menu_keyboard(callback.from_user.id))
    await callback.answer()

# ---------- Проверки ----------
async def require_api_key(update: Message | CallbackQuery) -> str | None:
    api_key = await get_openai_key()
    if not api_key:
        text = "🔧 Функция временно недоступна (не задан API-ключ)."
        if isinstance(update, CallbackQuery):
            await update.message.answer(text, reply_markup=main_menu_keyboard(update.from_user.id))
            await update.answer()
        else:
            await update.answer(text)
        return None
    return api_key

async def require_subscription(update: Message | CallbackQuery) -> bool:
    user_id = update.from_user.id
    if not await is_subscribed(user_id):
        text = "🔒 Нет активной подписки. Оформите: /subscribe"
        if isinstance(update, CallbackQuery):
            await update.message.answer(text, reply_markup=main_menu_keyboard(user_id))
            await update.answer()
        else:
            await update.answer(text)
        return False
    return True

async def is_subscribed(user_id: int) -> bool:
    end_ts = await get_user_subscription_end(user_id)
    return end_ts > time.time()

# ---------- Профиль ----------
@router.callback_query(F.data == "profile")
async def show_profile(callback: CallbackQuery):
    user = callback.from_user
    user_id = user.id
    username = f"@{user.username}" if user.username else "не указан"
    first_name = user.first_name or "Без имени"

    end_ts = await get_user_subscription_end(user_id)
    now = time.time()

    if end_ts > now:
        end_date = datetime.fromtimestamp(end_ts, tz=timezone.utc).strftime('%d.%m.%Y %H:%M')
        remaining = int(end_ts - now)
        days = remaining // 86400
        hours = (remaining % 86400) // 3600
        remaining_str = f"{days} д. {hours} ч."
        status_text = f"✅ Активна до {end_date} (осталось {remaining_str})"
    else:
        status_text = "❌ Не активна"

    text = (
        f"👤 <b>Ваш профиль</b>\n"
        f"ID: <code>{user_id}</code>\n"
        f"Имя: {first_name}\n"
        f"Username: {username}\n\n"
        f"📅 Подписка: {status_text}"
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💳 Оформить подписку", callback_data="subscribe")],
        [InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")],
    ])
    await safe_edit_or_send(callback, text, reply_markup=markup)
    await callback.answer()

# ---------- Чат с GPT ----------
@router.callback_query(F.data == "gpt_chat")
async def gpt_chat_start(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.answer(
        "💬 <b>Режим чата с GPT активирован.</b>\n"
        "Просто напишите мне любое текстовое задание, и я выполню его с помощью искусственного интеллекта.\n\n"
        "Для возврата в меню нажмите кнопку «Назад» после любого ответа.",
        reply_markup=back_to_main_keyboard()
    )
    await callback.answer()

@router.message(StateFilter(None))  # Свободный режим
async def handle_free_text(message: Message):
    user_id = message.from_user.id
    if not await require_subscription(message):
        return
    api_key = await require_api_key(message)
    if not api_key:
        return

    user_text = message.text.strip()
    wait_msg = await message.answer("⏳ Думаю...")
    try:
        client = get_ai_client(api_key)
        response = await client.chat.completions.create(
            model="gpt-5.4-mini",
            messages=[
                {"role": "system", "content": "Ты — полезный текстовый ассистент. "
                                               "Помогай пользователю с любыми текстовыми задачами: "
                                               "написание, редактирование, перевод, рерайт, объяснения, "
                                               "генерация идей. Отвечай вежливо и по делу."},
                {"role": "user", "content": user_text}
            ],
            temperature=0.7,
            max_tokens=2000
        )
        reply = response.choices[0].message.content.strip()
        for i in range(0, len(reply), 4000):
            await message.answer(reply[i:i+4000], reply_markup=back_to_main_keyboard())
    except Exception as e:
        logger.error(f"GPT error: {e}")
        await message.answer("❌ Произошла ошибка при обращении к нейросети. Попробуйте позже.",
                             reply_markup=back_to_main_keyboard())
    finally:
        await wait_msg.delete()

# ---------- Поддержка ----------
@router.callback_query(F.data == "contact_admin")
async def contact_admin_start(callback: CallbackQuery, state: FSMContext):
    await state.set_state(ChatWithAdminStates.waiting_for_message)
    await callback.message.answer(
        "📩 Напишите ваше сообщение для администратора.\n"
        "Я передам его, и администратор свяжется с вами при необходимости.",
        reply_markup=cancel_keyboard
    )
    await callback.answer()

@router.message(StateFilter(ChatWithAdminStates.waiting_for_message))
async def forward_to_admin(message: Message, state: FSMContext):
    user = message.from_user
    user_text = message.text.strip()
    msg_id = await add_support_message(user.id, user_text)
    for admin_id in ADMIN_IDS:
        try:
            admin_msg = (
                f"📩 <b>Новое обращение</b>\n"
                f"От: {user.full_name} (ID: <code>{user.id}</code>)\n"
                f"Username: @{user.username or 'нет'}\n\n"
                f"Текст:\n{user_text}"
            )
            admin_markup = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="✏️ Ответить", callback_data=f"admin_answer:{msg_id}")]
            ])
            await bot.send_message(admin_id, admin_msg, reply_markup=admin_markup)
        except Exception as e:
            logger.error(f"Не удалось уведомить админа {admin_id}: {e}")
    await message.answer("✅ Ваше сообщение отправлено. Ожидайте ответа.",
                         reply_markup=main_menu_keyboard(user.id))
    await state.clear()

# ---------- Админ: ответ на обращение ----------
@router.callback_query(F.data.startswith("admin_answer:"))
async def admin_answer_start(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён.", show_alert=True)
        return
    msg_id = int(callback.data.split(":")[1])
    await state.update_data(answer_msg_id=msg_id)
    await state.set_state(AdminAnswerStates.waiting_for_answer)
    await callback.message.answer("✏️ Введите текст ответа пользователю:", reply_markup=cancel_keyboard)
    await callback.answer()

@router.message(StateFilter(AdminAnswerStates.waiting_for_answer))
async def admin_send_answer(message: Message, state: FSMContext):
    admin_id = message.from_user.id
    data = await state.get_data()
    msg_id = data.get("answer_msg_id")
    import aiosqlite
    from database import DB_PATH
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT user_id FROM support_messages WHERE id=?", (msg_id,))
        row = await cursor.fetchone()
        if not row:
            await message.answer("❌ Обращение не найдено.")
            await state.clear()
            return
        user_id = row[0]

    answer_text = message.text.strip()
    try:
        await bot.send_message(user_id, f"📩 <b>Ответ от поддержки:</b>\n{answer_text}")
        await mark_message_replied(msg_id, admin_id)
        await message.answer("✅ Ответ отправлен пользователю.", reply_markup=admin_keyboard())
    except Exception as e:
        logger.error(f"Ошибка при ответе пользователю {user_id}: {e}")
        await message.answer("❌ Не удалось отправить ответ.")
    finally:
        await state.clear()

# ---------- Админ: обращения (список) ----------
@router.callback_query(F.data == "admin_requests")
async def admin_requests_list(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён.")
        return
    messages = await get_unreplied_messages(limit=10)
    if not messages:
        await safe_edit_or_send(callback, "📭 Нет неотвеченных обращений.", reply_markup=admin_keyboard())
        await callback.answer()
        return
    text = "📩 <b>Последние обращения (неотвеченные):</b>\n"
    for m in messages:
        date_str = datetime.fromtimestamp(m['timestamp'], tz=timezone.utc).strftime('%d.%m.%Y %H:%M')
        text += f"• ID <code>{m['user_id']}</code> ({date_str}): {m['text'][:50]}...\n"
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Обновить", callback_data="admin_requests")],
        [InlineKeyboardButton(text="🔙 Назад", callback_data="admin_panel")],
    ])
    await safe_edit_or_send(callback, text, reply_markup=markup)
    await callback.answer()

# ---------- Админ: тарифы ----------
@router.callback_query(F.data == "admin_tariffs")
async def admin_tariffs_show(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён.")
        return
    text = "💰 <b>Текущие тарифы:</b>\n"
    for tid, t in tariff_info.items():
        text += f"• {t['name']}\n"
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Изменить 1 день", callback_data="change_tariff:1_day")],
        [InlineKeyboardButton(text="Изменить 7 дней", callback_data="change_tariff:7_days")],
        [InlineKeyboardButton(text="Изменить 30 дней", callback_data="change_tariff:30_days")],
        [InlineKeyboardButton(text="🔙 Назад", callback_data="admin_panel")],
    ])
    await safe_edit_or_send(callback, text, reply_markup=markup)
    await callback.answer()

@router.callback_query(F.data.startswith("change_tariff:"))
async def admin_tariffs_change_start(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён.")
        return
    tariff_id = callback.data.split(":")[1]
    if tariff_id not in tariff_info:
        await callback.answer("Неверный тариф.")
        return
    await state.update_data(tariff_id=tariff_id)
    await state.set_state(AdminStates.waiting_for_tariff_price)
    await callback.message.answer(f"Введите новую цену для «{tariff_info[tariff_id]['name']}» (только число):",
                                  reply_markup=cancel_keyboard)
    await callback.answer()

@router.message(StateFilter(AdminStates.waiting_for_tariff_price))
async def admin_tariffs_change_finish(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("Доступ запрещён.")
        await state.clear()
        return
    try:
        new_price = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Введите целое число.")
        return
    data = await state.get_data()
    tariff_id = data["tariff_id"]
    await set_setting(f"tariff_{tariff_id}_price", str(new_price))
    await reload_tariff_info()
    await state.clear()
    await message.answer("✅ Цена обновлена.", reply_markup=admin_keyboard())

# ---------- Админ: реквизиты ----------
@router.callback_query(F.data == "admin_bank")
async def admin_bank_show(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён.")
        return
    name = await get_setting("bank_name")
    card = await get_setting("bank_card")
    text = f"🏦 <b>Текущие реквизиты:</b>\nБанк: {name}\nКарта: <code>{card}</code>"
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Изменить название банка", callback_data="change_bank_name")],
        [InlineKeyboardButton(text="Изменить номер карты", callback_data="change_bank_card")],
        [InlineKeyboardButton(text="🔙 Назад", callback_data="admin_panel")],
    ])
    await safe_edit_or_send(callback, text, reply_markup=markup)
    await callback.answer()

@router.callback_query(F.data == "change_bank_name")
async def change_bank_name_start(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён.")
        return
    await state.set_state(AdminStates.waiting_for_bank_name)
    await callback.message.answer("Введите новое название банка (например, Сбербанк):", reply_markup=cancel_keyboard)
    await callback.answer()

@router.message(StateFilter(AdminStates.waiting_for_bank_name))
async def change_bank_name_finish(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("Доступ запрещён.")
        await state.clear()
        return
    name = message.text.strip()
    await set_setting("bank_name", name)
    await state.clear()
    await message.answer("✅ Название банка обновлено.", reply_markup=admin_keyboard())

@router.callback_query(F.data == "change_bank_card")
async def change_bank_card_start(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён.")
        return
    await state.set_state(AdminStates.waiting_for_bank_card)
    await callback.message.answer("Введите новый номер карты (только цифры, можно с пробелами):", reply_markup=cancel_keyboard)
    await callback.answer()

@router.message(StateFilter(AdminStates.waiting_for_bank_card))
async def change_bank_card_finish(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("Доступ запрещён.")
        await state.clear()
        return
    card = message.text.strip()
    await set_setting("bank_card", card)
    await state.clear()
    await message.answer("✅ Номер карты обновлён.", reply_markup=admin_keyboard())

# ---------- Подписка ----------
@router.callback_query(F.data == "subscribe")
async def subscribe_start(callback: CallbackQuery):
    buttons = []
    for tid, t in tariff_info.items():
        buttons.append([InlineKeyboardButton(text=t["name"], callback_data=f"tariff:{tid}")])
    buttons.append([InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")])
    await safe_edit_or_send(callback, "Выберите тариф:", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()

@router.callback_query(F.data.startswith("tariff:"))
async def tariff_selected(callback: CallbackQuery):
    tariff_id = callback.data.split(":")[1]
    tariff = tariff_info.get(tariff_id)
    if not tariff:
        await callback.answer("Неверный тариф.")
        return
    bank_name = await get_setting("bank_name")
    bank_card = await get_setting("bank_card")
    text = (
        f"💳 <b>{tariff['name']}</b>\n"
        f"Сумма: <b>{tariff['price']}₽</b>\n\n"
        f"Переведите на карту {bank_name}:\n<code>{bank_card}</code>\n"
        "Затем нажмите «Я оплатил»."
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Я оплатил", callback_data=f"confirm_payment:{tariff_id}")],
        [InlineKeyboardButton(text="🔄 Назад к тарифам", callback_data="subscribe")],
        [InlineKeyboardButton(text="🏠 Главное меню", callback_data="back_to_main")],
    ])
    await safe_edit_or_send(callback, text, reply_markup=markup)
    await callback.answer()

@router.callback_query(F.data.startswith("confirm_payment:"))
async def confirm_payment(callback: CallbackQuery):
    user_id = callback.from_user.id
    tariff_id = callback.data.split(":")[1]
    tariff = tariff_info.get(tariff_id)
    if not tariff:
        await callback.answer("Тариф не найден.")
        return
    payment_id = await add_pending_payment(user_id, tariff_id, tariff["price"])
    bank_name = await get_setting("bank_name")
    bank_card = await get_setting("bank_card")
    for admin_id in ADMIN_IDS:
        try:
            admin_msg = (
                f"🔔 <b>Новая заявка на оплату</b>\n"
                f"От: {callback.from_user.full_name} (ID: <code>{user_id}</code>)\n"
                f"Тариф: {tariff['name']}\n"
                f"Сумма: <b>{tariff['price']}₽</b>\n"
                f"Банк: {bank_name}\n"
                f"Карта: <code>{bank_card}</code>"
            )
            admin_markup = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"approve_payment:{payment_id}"),
                 InlineKeyboardButton(text="❌ Отклонить", callback_data=f"reject_payment:{payment_id}")]
            ])
            await bot.send_message(admin_id, admin_msg, reply_markup=admin_markup)
        except Exception as e:
            logger.error(f"Не удалось уведомить админа {admin_id}: {e}")
    await safe_edit_or_send(callback, "✅ Заявка отправлена на проверку. Ждите подтверждения.",
                            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                                [InlineKeyboardButton(text="🔄 Назад к оплате", callback_data="subscribe")],
                                [InlineKeyboardButton(text="🏠 Главное меню", callback_data="back_to_main")],
                            ]))
    await callback.answer()

# ---------- Админ подтверждение / отклонение ----------
@router.callback_query(F.data.startswith("approve_payment:"))
async def approve_payment(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён.", show_alert=True)
        return
    pid = int(callback.data.split(":")[1])
    payment = await get_pending_payment(pid)
    if not payment or payment["status"] != "pending":
        await callback.answer("Заявка уже обработана.")
        return
    tariff = tariff_info.get(payment["tariff_id"])
    if not tariff:
        await callback.answer("Тариф не найден.")
        return
    user_id = payment["user_id"]
    current_end = await get_user_subscription_end(user_id)
    now = time.time()
    base = current_end if current_end > now else now
    new_end = int(base) + tariff["days"] * 86400
    await set_subscription(user_id, new_end)
    await update_pending_payment_status(pid, "confirmed")
    try:
        await bot.send_message(user_id, f"✅ Платёж подтверждён! Подписка до {time.strftime('%d.%m.%Y %H:%M', time.localtime(new_end))}")
    except:
        pass
    await callback.message.edit_text(callback.message.text + "\n\n✅ <b>Подтверждено</b>")
    await callback.answer("Подписка активирована.")

@router.callback_query(F.data.startswith("reject_payment:"))
async def reject_payment(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён.")
        return
    pid = int(callback.data.split(":")[1])
    payment = await get_pending_payment(pid)
    if not payment:
        await callback.answer("Заявка не найдена.")
        return
    await update_pending_payment_status(pid, "rejected")
    try:
        await bot.send_message(payment["user_id"], "❌ Ваша заявка отклонена администратором.")
    except:
        pass
    await callback.message.edit_text(callback.message.text + "\n\n❌ <b>Отклонено</b>")
    await callback.answer("Платёж отклонён.")

# ---------- Админ-панель ----------
def admin_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Задать API-ключ", callback_data="admin_set_key")],
        [InlineKeyboardButton(text="📊 Статистика", callback_data="admin_stats")],
        [InlineKeyboardButton(text="📩 Обращения", callback_data="admin_requests")],
        [InlineKeyboardButton(text="💰 Тарифы", callback_data="admin_tariffs")],
        [InlineKeyboardButton(text="🏦 Реквизиты", callback_data="admin_bank")],
        [InlineKeyboardButton(text="🗑 Удалить API-ключ", callback_data="admin_del_key")],
        [InlineKeyboardButton(text="🔙 Назад", callback_data="back_to_main")],
    ])

@router.message(Command("admin"))
@router.callback_query(F.data == "admin_panel")
async def admin_panel(event, state: FSMContext):
    user_id = event.from_user.id
    if user_id not in ADMIN_IDS:
        if isinstance(event, CallbackQuery):
            await event.answer("Доступ запрещён.", show_alert=True)
        else:
            await event.answer("Доступ запрещён.")
        return
    await state.clear()
    await safe_edit_or_send(event, "🛠 Админ-панель:", reply_markup=admin_keyboard())
    if isinstance(event, CallbackQuery):
        await event.answer()

@router.callback_query(F.data == "admin_set_key")
async def admin_set_key(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS:
        return
    await state.set_state(AdminStates.waiting_for_api_key)
    await callback.message.answer("Отправьте новый API-ключ:", reply_markup=cancel_keyboard)
    await callback.answer()

@router.message(StateFilter(AdminStates.waiting_for_api_key))
async def admin_receive_key(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        return
    await set_openai_key(message.text.strip())
    await state.clear()
    await message.answer("✅ Ключ сохранён.", reply_markup=admin_keyboard())

@router.callback_query(F.data == "admin_del_key")
async def admin_del_key(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        return
    await delete_openai_key()
    await safe_edit_or_send(callback, "🗑 Ключ удалён.", reply_markup=admin_keyboard())
    await callback.answer()

@router.callback_query(F.data == "admin_stats")
async def admin_stats(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        return
    total, active = await get_subscription_stats()
    await safe_edit_or_send(callback, f"📊 Всего пользователей: {total}\nАктивных подписок: {active}", reply_markup=admin_keyboard())
    await callback.answer()

# ---------- Запуск ----------
async def main():
    await init_db()
    await initialize_defaults(bank_card_fallback=BANK_CARD_FALLBACK)
    await reload_tariff_info()
    dp.include_router(router)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())