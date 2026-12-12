import asyncio
import csv
import io
import logging
import re
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

from config import settings
from db import db
from exec_registry import ADAPTERS
from seetg_client import SeeTGClient
from strategy import evaluate_event
from tma_auth import tma_auth
from wallet import wallet_manager

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("dev-bot")

router = Router()

pending_tg_logins = {}


class DevStates(StatesGroup):
    waiting_seed = State()
    waiting_reveal_password = State()
    waiting_phone = State()
    waiting_code = State()
    waiting_2fa = State()
    waiting_limit_value = State()
    waiting_dry_run_link = State()


def is_whitelisted(user_id: int) -> bool:
    return user_id in settings.whitelist_ids


async def main_menu_kb() -> InlineKeyboardMarkup:
    limits = await db.get_limits()
    g_on = limits.get("global_enabled") == "true"
    b_on = limits.get("buy_enabled") == "true"
    s_on = limits.get("sell_enabled") == "true"

    gg_on = limits.get("market_getgems_enabled") == "true"
    po_on = limits.get("market_portals_enabled") == "true"
    mr_on = limits.get("market_mrkt_enabled") == "true"

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"{'🟢' if g_on else '🔴'} Торговля: {'ВКЛ' if g_on else 'ВЫКЛ'}",
                    callback_data="toggle:global_enabled",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"{'🟢' if b_on else '🔴'} Покупки",
                    callback_data="toggle:buy_enabled",
                ),
                InlineKeyboardButton(
                    text=f"{'🟢' if s_on else '🔴'} Продажи",
                    callback_data="toggle:sell_enabled",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"{'✅' if gg_on else '⬜'} GetGems",
                    callback_data="toggle:market_getgems_enabled",
                ),
                InlineKeyboardButton(
                    text=f"{'✅' if po_on else '⬜'} Portals",
                    callback_data="toggle:market_portals_enabled",
                ),
                InlineKeyboardButton(
                    text=f"{'✅' if mr_on else '⬜'} MRKT",
                    callback_data="toggle:market_mrkt_enabled",
                ),
            ],
            [
                InlineKeyboardButton(text="💰 Балансы и статусы", callback_data="menu:balances"),
                InlineKeyboardButton(text="⚙️ Лимиты", callback_data="menu:limits"),
            ],
            [
                InlineKeyboardButton(text="🔍 Проверить подарок (Dry-Run)", callback_data="menu:dry_run"),
                InlineKeyboardButton(text="📜 Последние сделки", callback_data="menu:trades"),
            ],
            [
                InlineKeyboardButton(text="🆕 Создать кошелёк", callback_data="wallet:create"),
                InlineKeyboardButton(text="🔐 Импорт сид-фразы", callback_data="setup:wallet"),
            ],
            [
                InlineKeyboardButton(text="🔑 Сид-фраза (по паролю)", callback_data="wallet:reveal"),
                InlineKeyboardButton(text="📱 Подключить аккаунт TMA", callback_data="setup:tma"),
            ],
            [
                InlineKeyboardButton(text="📥 Экспорт CSV", callback_data="menu:export_csv"),
            ],
        ]
    )


@router.message(Command("start", "dev"))
async def cmd_dev(message: Message, state: FSMContext):
    if not is_whitelisted(message.from_user.id):
        return
    await state.clear()
    await message.answer(
        "🛠 <b>Панель управления TON Gift Auto-Trader</b>\n"
        "Выберите действие:",
        reply_markup=await main_menu_kb(),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("toggle:"))
async def cb_toggle(callback: CallbackQuery):
    if not is_whitelisted(callback.from_user.id):
        return
    key = callback.data.split(":", 1)[1]
    limits = await db.get_limits()
    new_val = "false" if limits.get(key) == "true" else "true"
    await db.set_limit(key, new_val, actor=f"tg:{callback.from_user.id}")
    await callback.message.edit_reply_markup(reply_markup=await main_menu_kb())
    await callback.answer(f"{key} -> {new_val}")


@router.callback_query(F.data == "menu:balances")
async def cb_balances(callback: CallbackQuery):
    if not is_whitelisted(callback.from_user.id):
        return
    await callback.answer("Запрашиваю балансы и статусы...")
    ton_bal = await wallet_manager.get_balance_ton()
    spent_today = await db.get_daily_spent_ton()

    po_status = await ADAPTERS["portals"].get_status()
    mr_status = await ADAPTERS["mrkt"].get_status()

    text = (
        f"💳 <b>TON Кошелёк:</b> <code>{wallet_manager.address}</code>\n"
        f"💎 <b>Баланс кошелька:</b> {ton_bal} TON\n"
        f"📊 <b>Потрачено за сутки (UTC):</b> {spent_today:.2f} TON\n\n"
        f"<b>Статус площадок:</b>\n"
        f"• GetGems: {'🟢 Готов' if wallet_manager.is_ready else '🔴 Нет кошелька'}\n"
        f"• Portals: {'🟢 Подключен (баланс: ' + str(po_status.get('balance')) + ')' if po_status.get('connected') else '🔴 ' + str(po_status.get('error', 'Не подключен'))}\n"
        f"• MRKT: {'🟢 Подключен (баланс: ' + str(mr_status.get('balance')) + ')' if mr_status.get('connected') else '🔴 ' + str(mr_status.get('error', 'Не подключен'))}"
    )
    await callback.message.answer(text, parse_mode="HTML")


@router.callback_query(F.data == "wallet:create")
async def cb_create_wallet(callback: CallbackQuery):
    if not is_whitelisted(callback.from_user.id):
        return
    await callback.answer("Генерирую и проверяю новый кошелёк в сети TON...")
    try:
        res = await wallet_manager.create_new_wallet(actor=f"tg:{callback.from_user.id}")
        chain_badge = "🟢 Подтверждён в сети TON" if res["chain_verified"] else "🟡 Валиден (ожидает первого пополнения)"
        await callback.message.answer(
            f"🆕 <b>Создан новый реальный TON-кошелёк!</b>\n\n"
            f"💳 <b>Адрес:</b> <code>{res['address']}</code>\n"
            f"⚙️ <b>Стандарт:</b> {res['version']}\n"
            f"🌐 <b>Проверка блокчейна:</b> {chain_badge}\n"
            f"💎 <b>Баланс:</b> {res['balance']} TON\n\n"
            f"🔑 <b>Сид-фраза ({res['words_count']} слов):</b>\n"
            f"<tg-spoiler><code>{res['mnemonic']}</code></tg-spoiler>\n\n"
            f"<i>Фраза зашифрована через AES-256 и сохранена в базе. Вы всегда можете повторно получить её по кнопке «🔑 Сид-фраза (по паролю)».</i>",
            reply_markup=await main_menu_kb(),
            parse_mode="HTML",
        )
    except Exception as e:
        await callback.message.answer(f"❌ Ошибка создания кошелька: {e}")


@router.callback_query(F.data == "wallet:reveal")
async def cb_reveal_wallet(callback: CallbackQuery, state: FSMContext):
    if not is_whitelisted(callback.from_user.id):
        return
    await state.set_state(DevStates.waiting_reveal_password)
    await callback.message.answer(
        "🔑 Введите <b>секретный пароль</b> из Railway Variables (<code>SEED_REVEAL_PASSWORD</code> или <code>WALLET_MASTER_PASSWORD</code>):\n"
        "<i>Ваше сообщение с паролем будет автоматически удалено.</i>",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(DevStates.waiting_reveal_password)
async def msg_receive_reveal_password(message: Message, state: FSMContext):
    if not is_whitelisted(message.from_user.id):
        return
    pwd = message.text or ""
    try:
        await message.delete()
    except Exception:
        pass

    try:
        res = await wallet_manager.reveal_seed_with_password(pwd)
        await state.clear()
        chain_badge = "🟢 Подтверждён в блокчейне TON" if res["chain_verified"] else "🟡 Валиден (ожидает пополнения)"
        await message.answer(
            f"🔓 <b>Доступ разрешён. Данные кошелька проверены:</b>\n\n"
            f"💳 <b>Адрес:</b> <code>{res['address']}</code>\n"
            f"⚙️ <b>Стандарт:</b> {res['version']}\n"
            f"🌐 <b>Проверка сети:</b> {chain_badge} (баланс: {res['balance']} TON)\n\n"
            f"🔑 <b>Сид-фраза:</b>\n"
            f"<tg-spoiler><code>{res['mnemonic']}</code></tg-spoiler>",
            reply_markup=await main_menu_kb(),
            parse_mode="HTML",
        )
    except PermissionError as e:
        await message.answer(f"⛔ {e}\nПопробуйте ввести пароль ещё раз или нажмите /dev для отмены.")
    except Exception as e:
        await state.clear()
        await message.answer(f"❌ Ошибка: {e}", reply_markup=await main_menu_kb())


@router.callback_query(F.data == "setup:wallet")
async def cb_setup_wallet(callback: CallbackQuery, state: FSMContext):
    if not is_whitelisted(callback.from_user.id):
        return
    await state.set_state(DevStates.waiting_seed)
    await callback.message.answer(
        "🔐 Отправьте <b>12 или 24 слова сид-фразы</b> через пробел.\n"
        "Бот проверит реальность фразы и адрес в сети TON, удалит сообщение и зашифрует ключ через AES-256.",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(DevStates.waiting_seed)
async def msg_receive_seed(message: Message, state: FSMContext):
    if not is_whitelisted(message.from_user.id):
        return
    seed_text = message.text or ""
    try:
        await message.delete()
    except Exception:
        pass

    try:
        addr = await wallet_manager.save_seed(seed_text, actor=f"tg:{message.from_user.id}")
        await state.clear()
        await message.answer(
            f"✅ Кошелёк проверен, зашифрован и сохранён!\nАдрес: <code>{addr}</code>",
            reply_markup=await main_menu_kb(),
            parse_mode="HTML",
        )
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nПопробуйте ещё раз или нажмите /dev для отмены.")


@router.callback_query(F.data == "setup:tma")
async def cb_setup_tma(callback: CallbackQuery, state: FSMContext):
    if not is_whitelisted(callback.from_user.id):
        return
    if not settings.TG_API_ID or not settings.TG_API_HASH:
        await callback.message.answer("❌ Сначала добавьте TG_API_ID и TG_API_HASH в Variables на Railway.")
        await callback.answer()
        return
    await state.set_state(DevStates.waiting_phone)
    await callback.message.answer(
        "📱 Введите <b>номер телефона</b> технического аккаунта Telegram в международном формате (например, <code>+998901234567</code>):",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(DevStates.waiting_phone)
async def msg_receive_phone(message: Message, state: FSMContext):
    if not is_whitelisted(message.from_user.id):
        return
    phone = (message.text or "").strip()
    try:
        await message.delete()
    except Exception:
        pass

    client = TelegramClient(StringSession(), settings.TG_API_ID, settings.TG_API_HASH)
    await client.connect()
    try:
        sent = await client.send_code_request(phone)
        pending_tg_logins[message.from_user.id] = {
            "client": client,
            "phone": phone,
            "phone_code_hash": sent.phone_code_hash,
        }
        await state.set_state(DevStates.waiting_code)
        await message.answer(
            "📩 Код отправлен в Telegram технического аккаунта.\n"
            "⚠️ <b>ВАЖНО:</b> Отправьте код <b>через дефис или пробел</b> (например, <code>123-456</code>), "
            "иначе Telegram заблокирует вход при обнаружении кода в переписке!",
            parse_mode="HTML",
        )
    except Exception as e:
        await client.disconnect()
        await state.clear()
        await message.answer(f"❌ Ошибка отправки кода: {e}")


@router.message(DevStates.waiting_code)
async def msg_receive_code(message: Message, state: FSMContext):
    if not is_whitelisted(message.from_user.id):
        return
    raw_code = message.text or ""
    try:
        await message.delete()
    except Exception:
        pass

    digits_code = re.sub(r"\D", "", raw_code)
    login_data = pending_tg_logins.get(message.from_user.id)
    if not login_data:
        await state.clear()
        await message.answer("Сессия входа истекла, начните заново через /dev.")
        return

    client: TelegramClient = login_data["client"]
    try:
        await client.sign_in(
            phone=login_data["phone"],
            code=digits_code,
            phone_code_hash=login_data["phone_code_hash"],
        )
        session_str = client.session.save()
        await tma_auth.save_session(session_str, actor=f"tg:{message.from_user.id}")
        await client.disconnect()
        pending_tg_logins.pop(message.from_user.id, None)
        await state.clear()
        await message.answer(
            "✅ Технический аккаунт успешно подключен! Сессия зашифрована и сохранена в БД.",
            reply_markup=await main_menu_kb(),
        )
    except SessionPasswordNeededError:
        await state.set_state(DevStates.waiting_2fa)
        await message.answer("🔑 На аккаунте включена двухфакторная защита (2FA). Отправьте <b>облачный пароль</b>:", parse_mode="HTML")
    except Exception as e:
        await client.disconnect()
        pending_tg_logins.pop(message.from_user.id, None)
        await state.clear()
        await message.answer(f"❌ Ошибка входа по коду: {e}")


@router.message(DevStates.waiting_2fa)
async def msg_receive_2fa(message: Message, state: FSMContext):
    if not is_whitelisted(message.from_user.id):
        return
    password = (message.text or "").strip()
    try:
        await message.delete()
    except Exception:
        pass

    login_data = pending_tg_logins.get(message.from_user.id)
    if not login_data:
        await state.clear()
        return

    client: TelegramClient = login_data["client"]
    try:
        await client.sign_in(password=password)
        session_str = client.session.save()
        await tma_auth.save_session(session_str, actor=f"tg:{message.from_user.id}")
        await client.disconnect()
        pending_tg_logins.pop(message.from_user.id, None)
        await state.clear()
        await message.answer(
            "✅ Облачный пароль принят! Технический аккаунт подключен и зашифрован.",
            reply_markup=await main_menu_kb(),
        )
    except Exception as e:
        await client.disconnect()
        pending_tg_logins.pop(message.from_user.id, None)
        await state.clear()
        await message.answer(f"❌ Неверный облачный пароль или ошибка входа: {e}")


@router.callback_query(F.data == "menu:limits")
async def cb_limits(callback: CallbackQuery):
    if not is_whitelisted(callback.from_user.id):
        return
    limits = await db.get_limits()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"Макс. сделка: {limits.get('max_trade_ton')} TON", callback_data="edit_limit:max_trade_ton")],
            [InlineKeyboardButton(text=f"Дневной лимит: {limits.get('daily_limit_ton')} TON", callback_data="edit_limit:daily_limit_ton")],
            [InlineKeyboardButton(text=f"Холодный потолок: {limits.get('cold_reserve_ceiling_ton')} TON", callback_data="edit_limit:cold_reserve_ceiling_ton")],
            [InlineKeyboardButton(text=f"Множитель продажи: x{limits.get('profit_multiplier')}", callback_data="edit_limit:profit_multiplier")],
        ]
    )
    await callback.message.answer("⚙️ Нажмите на параметр, чтобы изменить его:", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.startswith("edit_limit:"))
async def cb_edit_limit(callback: CallbackQuery, state: FSMContext):
    if not is_whitelisted(callback.from_user.id):
        return
    key = callback.data.split(":", 1)[1]
    await state.set_state(DevStates.waiting_limit_value)
    await state.update_data(limit_key=key)
    await callback.message.answer(f"Введите новое числовое значение для <b>{key}</b>:", parse_mode="HTML")
    await callback.answer()


@router.message(DevStates.waiting_limit_value)
async def msg_save_limit(message: Message, state: FSMContext):
    if not is_whitelisted(message.from_user.id):
        return
    data = await state.get_data()
    key = data["limit_key"]
    try:
        val = float((message.text or "").replace(",", ".").strip())
        if val < 0:
            raise ValueError("Значение не может быть отрицательным")
        await db.set_limit(key, str(val), actor=f"tg:{message.from_user.id}")
        await state.clear()
        await message.answer(f"✅ Лимит <b>{key}</b> обновлён на <code>{val}</code>", reply_markup=await main_menu_kb(), parse_mode="HTML")
    except Exception as e:
        await message.answer(f"❌ Введите корректное число ({e}):")


@router.callback_query(F.data == "menu:dry_run")
async def cb_dry_run(callback: CallbackQuery, state: FSMContext):
    if not is_whitelisted(callback.from_user.id):
        return
    await state.set_state(DevStates.waiting_dry_run_link)
    await callback.message.answer("🔍 Отправьте ссылку или gift_ref подарка (например PlushPepe-123 или https://t.me/nft/PlushPepe-123):")
    await callback.answer()


@router.message(DevStates.waiting_dry_run_link)
async def msg_dry_run(message: Message, state: FSMContext):
    if not is_whitelisted(message.from_user.id):
        return
    raw = (message.text or "").strip()
    gift_ref = raw.rstrip("/").split("/")[-1]
    await state.clear()

    seetg = SeeTGClient(on_event=lambda _: asyncio.sleep(0))
    info = await seetg.get_gift_info(gift_ref)
    if not info:
        await message.answer(f"❌ Не удалось получить данные по <code>{gift_ref}</code> из see.tg.", parse_mode="HTML")
        return

    limits = await db.get_limits()
    mult = float(limits.get("profit_multiplier", 1.15))
    price = float(info.get("price_ton") or info.get("floor_ton") or 0)
    floor = float(info.get("floor_ton") or price)
    market = info.get("market", "unknown")
    slug = info.get("slug", gift_ref.split("-")[0])

    decision = evaluate_event("listing", market, slug, gift_ref, price, floor, profit_multiplier=mult)
    await message.answer(
        f"🔍 <b>Dry-Run отчёт по {gift_ref}</b>\n"
        f"• Площадка: <b>{market}</b>\n"
        f"• Текущая цена: <b>{price} TON</b>\n"
        f"• Флор коллекции: <b>{floor} TON</b>\n"
        f"• Решение стратегии: <b>{decision.action.upper()}</b> ({decision.reason})\n"
        f"• Расчётная цена продажи: <b>{decision.target_sell_ton} TON</b>",
        parse_mode="HTML",
    )


@router.callback_query(F.data == "menu:trades")
async def cb_trades(callback: CallbackQuery):
    if not is_whitelisted(callback.from_user.id):
        return
    trades = await db.get_recent_trades(10)
    if not trades:
        await callback.message.answer("Сделок пока нет.")
        await callback.answer()
        return
    lines = ["📜 <b>Последние 10 сделок:</b>"]
    for t in trades:
        lines.append(
            f"#{t['id']} [{t['market']}] {t['side'].upper()} <code>{t['gift_ref']}</code> "
            f"— {t['price_ton']} TON | <b>{t['status']}</b>"
        )
    await callback.message.answer("\n".join(lines), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "menu:export_csv")
async def cb_export_csv(callback: CallbackQuery):
    if not is_whitelisted(callback.from_user.id):
        return
    trades = await db.get_recent_trades(1000)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "gift_ref", "market", "side", "price_ton", "target_sell_ton", "status", "tx_hash", "error_msg", "created_at"])
    for t in trades:
        writer.writerow([
            t["id"], t["gift_ref"], t["market"], t["side"], t["price_ton"],
            t["target_sell_ton"], t["status"], t["tx_hash"], t["error_msg"], t["created_at"]
        ])
    doc = BufferedInputFile(buf.getvalue().encode("utf-8"), filename="trades_export.csv")
    await callback.message.answer_document(doc, caption="📥 Экспорт сделок (CSV)")
    await callback.answer()


async def main():
    await db.connect()
    await wallet_manager.load_from_db()
    bot = Bot(token=settings.BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)
    logger.info("Dev-bot запущен.")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
