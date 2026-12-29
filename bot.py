"""Telegram-интерфейс. Состояние мастера временное, поездки хранятся в SQLite."""
import asyncio
import logging
import os
import sqlite3
from decimal import Decimal, InvalidOperation

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters
from types import SimpleNamespace

from countries import COUNTRIES, currency_for_country
from current_api import RateError, get_rate
from money import amount, rounded
from storage import Storage

HELP = ("Команды:\n/newtrip — новая поездка\n/trips — список поездок\n"
        "/select ID — выбрать поездку\n/balance — остаток\n"
        "/expense СУММА [категория] — расход в валюте назначения\n"
        "/history [страница] — история\n/rate ЧИСЛО или /rate auto — тестовый курс\n"
        "/countries — страны\n/cancel — отмена создания\n"
        "Также можно отправить сумму и категорию обычным сообщением.")


def menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Создать путешествие", callback_data="newtrip"),
         InlineKeyboardButton("Мои путешествия", callback_data="trips")],
        [InlineKeyboardButton("Баланс", callback_data="balance"),
         InlineKeyboardButton("История расходов", callback_data="history:1")],
        [InlineKeyboardButton("Изменить курс", callback_data="rate")],
    ])


def back_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("В меню", callback_data="menu")]])


def clear_input(context):
    # Переход на другой экран отменяет незавершённый ввод, но не сохранённые
    # поездки и не индивидуальные настройки курсов уже выбранных поездок.
    context.user_data.pop('draft', None)
    context.user_data.pop('rate_input', None)


def balance_text(trip):
    value = Decimal(trip['balance'])
    return (f"Поездка #{trip['id']}: {trip['origin']} → {trip['destination']}\n"
            f"Остаток: {value:.2f} {trip['source']} ≈ {rounded(value * Decimal(trip['rate'])):.2f} {trip['target']}\n"
            f"Последний курс: 1 {trip['source']} = {Decimal(trip['rate']):.8f} {trip['target']}")


def build_application(token, api_key, db):
    app = Application.builder().token(token).build()

    async def start(update, context):
        clear_input(context)
        name = getattr(update.effective_user, 'first_name', None) or 'путешественник'
        await update.message.reply_text(f"Здравствуйте, {name}! Я помогу учитывать бюджет путешествия.\n" + HELP,
                                        reply_markup=menu_keyboard())

    async def countries(update, context):
        await update.message.reply_text("Поддерживаемые страны:\n" + ", ".join(sorted(COUNTRIES)))

    async def newtrip(update, context):
        # Черновик хранится отдельно для каждого пользователя и только в памяти.
        # В базу поездка попадёт лишь после получения всех данных и курса.
        clear_input(context)
        context.user_data['draft'] = {'step': 'origin'}
        await update.message.reply_text("Введите страну отправления (список: /countries). Отмена: /cancel", reply_markup=back_keyboard())

    async def cancel(update, context):
        clear_input(context)
        await update.message.reply_text("Незавершённый ввод отменён.", reply_markup=menu_keyboard())

    async def trips(update, context):
        clear_input(context)
        rows = db.trips(update.effective_user.id)
        if not rows:
            await update.message.reply_text("Поездок пока нет. Создайте: /newtrip", reply_markup=menu_keyboard())
            return
        # Части ограничены по размеру, чтобы не превысить лимит сообщения Telegram.
        for i in range(0, len(rows), 30):
            buttons = [[InlineKeyboardButton(f"#{t['id']}: {t['origin']} → {t['destination']}",
                                             callback_data=f"select:{t['id']}")] for t in rows[i:i + 30]]
            buttons.append([InlineKeyboardButton("В меню", callback_data="menu")])
            await update.message.reply_text("Выберите путешествие (или используйте /select ID):",
                                            reply_markup=InlineKeyboardMarkup(buttons))

    async def select(update, context):
        clear_input(context)
        try:
            trip_id = int(context.args[0]) if len(context.args) == 1 else 0
            if trip_id <= 0 or trip_id > 9223372036854775807 or not db.select(update.effective_user.id, trip_id):
                raise ValueError
        except ValueError:
            await update.message.reply_text("Поездка не найдена. Используйте /select ID из /trips.")
            return
        await update.message.reply_text(balance_text(db.active(update.effective_user.id)), reply_markup=back_keyboard())

    async def balance(update, context):
        clear_input(context)
        trip = db.active(update.effective_user.id)
        await update.message.reply_text(balance_text(trip) if trip else "Выберите или создайте поездку: /trips, /newtrip", reply_markup=back_keyboard())

    async def manual_rate(update, context):
        # Команда с аргументом и интерактивный ввод используют одну проверку.
        clear_input(context)
        trip = db.active(update.effective_user.id)
        if not trip:
            await update.message.reply_text("Сначала выберите поездку: /trips")
            return False
        overrides = context.user_data.setdefault('rates', {})
        if len(context.args) == 1 and context.args[0].lower() == 'auto':
            overrides.pop(trip['id'], None)
            await update.message.reply_text("Для следующих расходов включён автоматический курс.", reply_markup=back_keyboard())
            return True
        try:
            if len(context.args) != 1:
                raise ValueError
            rate = Decimal(context.args[0].replace(',', '.'))
            if not rate.is_finite() or not Decimal('0.000000001') <= rate <= Decimal('1000000000'):
                raise ValueError
            if trip['source'] == trip['target'] and rate != 1:
                raise ValueError
        except (InvalidOperation, ValueError):
            await update.message.reply_text("Укажите курс от 0.000000001 до 1000000000: /rate 0.09; сброс: /rate auto. Для одинаковых валют курс равен 1.")
            return False
        overrides[trip['id']] = rate
        await update.message.reply_text(f"Тестовый курс для следующих расходов: 1 {trip['source']} = {rate} {trip['target']}. Сброс: /rate auto", reply_markup=back_keyboard())
        return True

    async def record_expense(update, text, context_rate):
        # Расход вводится в валюте назначения; категория после суммы необязательна.
        trip = db.active(update.effective_user.id)
        if not trip:
            await update.message.reply_text("Сначала создайте или выберите поездку: /newtrip, /trips")
            return
        parts = text.strip().split(maxsplit=1)
        try:
            if not parts:
                raise ValueError("Используйте /expense СУММА [категория].")
            value = amount(parts[0])
            category = parts[1].strip() if len(parts) > 1 else "Без категории"
            if len(category) > 100:
                raise ValueError("Категория должна быть не длиннее 100 символов.")
            # Сетевой запрос не блокирует обработку сообщений других пользователей.
            rate = context_rate.get(trip['id']) if context_rate else None
            if rate is None:
                rate = await asyncio.to_thread(get_rate, api_key, trip['source'], trip['target'])
            db.expense(update.effective_user.id, trip['id'], value, rate, category)
            await update.message.reply_text(f"Расход {value:.2f} {trip['target']} записан: {category}.\n" + balance_text(db.active(update.effective_user.id)))
        except (ValueError, RateError, InvalidOperation) as exc:
            await update.message.reply_text(str(exc) or "Не удалось обработать сумму или курс.")

    async def expense(update, context):
        clear_input(context)
        await record_expense(update, ' '.join(context.args), context.user_data.get('rates'))

    async def history(update, context):
        clear_input(context)
        trip = db.active(update.effective_user.id)
        if not trip:
            await update.message.reply_text("Сначала выберите поездку: /trips")
            return
        try:
            page = int(context.args[0]) if context.args else 1
            if len(context.args) > 1 or not 1 <= page <= 1000000:
                raise ValueError
        except ValueError:
            await update.message.reply_text("Укажите номер страницы: /history 1")
            return
        rows = db.history(update.effective_user.id, trip['id'], offset=(page - 1) * 20)
        if not rows:
            await update.message.reply_text("На этой странице расходов нет.", reply_markup=back_keyboard())
            return
        lines = [f"{e['created_at']} UTC: {e['amount']} {trip['target']} ({e['source_amount']} {trip['source']}), {e['category']}" for e in rows]
        buttons = []
        if page > 1:
            buttons.append(InlineKeyboardButton("← Назад", callback_data=f"history:{page - 1}"))
        if len(rows) == 20 and page < 1000000:
            buttons.append(InlineKeyboardButton("Далее →", callback_data=f"history:{page + 1}"))
        keyboard = ([buttons] if buttons else []) + [[InlineKeyboardButton("В меню", callback_data="menu")]]
        await update.message.reply_text(f"История поездки #{trip['id']}, страница {page}:\n" + "\n".join(lines), reply_markup=InlineKeyboardMarkup(keyboard))

    async def text(update, context):
        # Обычный текст зависит от контекста: при создании поездки это ответ
        # мастеру, в остальных случаях — сумма и необязательная категория расхода.
        pending_trip = context.user_data.get('rate_input')
        if pending_trip is not None:
            trip = db.active(update.effective_user.id)
            if not trip or trip['id'] != pending_trip:
                context.user_data.pop('rate_input', None)
                await update.message.reply_text("Активная поездка изменилась. Выберите изменение курса заново.", reply_markup=back_keyboard())
                return
            # Некорректный ввод не должен превращать следующую попытку в расход.
            context.args = [update.message.text.strip()]
            if not await manual_rate(update, context):
                context.user_data['rate_input'] = pending_trip
            return
        draft = context.user_data.get('draft')
        if not draft:
            await record_expense(update, update.message.text, context.user_data.get('rates'))
            return
        value = update.message.text.strip()
        try:
            if draft['step'] == 'origin':
                draft['source'] = currency_for_country(value)
                draft['origin'] = value.title()
                draft['step'] = 'destination'
                await update.message.reply_text(f"Валюта: {draft['source']}. Введите страну назначения.")
            elif draft['step'] == 'destination':
                draft['target'] = currency_for_country(value)
                draft['destination'] = value.title()
                draft['step'] = 'initial'
                await update.message.reply_text(f"Валюта: {draft['target']}. Введите начальный бюджет в {draft['source']}.")
            else:
                initial = amount(value)
                rate = await asyncio.to_thread(get_rate, api_key, draft['source'], draft['target'])
                db.create(update.effective_user.id, draft['origin'], draft['destination'], draft['source'], draft['target'], initial, rate)
                context.user_data.pop('draft', None)
                await update.message.reply_text("Поездка создана.\n" + balance_text(db.active(update.effective_user.id)), reply_markup=menu_keyboard())
        except (ValueError, RateError, InvalidOperation) as exc:
            await update.message.reply_text(str(exc) or "Не удалось обработать сумму или курс.")

    async def callback(update, context):
        query = update.callback_query
        await query.answer()
        # Кнопки из личного чата могут устареть; каждый выбор повторно проверяет
        # принадлежность поездки пользователю в Storage.select, а не доверяет ID.
        if not update.effective_chat or update.effective_chat.type != 'private':
            return
        data = query.data or ''
        proxy = SimpleNamespace(message=query.message, effective_user=update.effective_user)
        pending_trip = context.user_data.get('rate_input')
        clear_input(context)
        if data == 'menu':
            await start(proxy, context)
        elif data == 'newtrip':
            await newtrip(proxy, context)
        elif data == 'trips':
            await trips(proxy, context)
        elif data == 'balance':
            await balance(proxy, context)
        elif data.startswith('history:'):
            context.args = [data.partition(':')[2]]
            await history(proxy, context)
        elif data.startswith('select:'):
            context.args = [data.partition(':')[2]]
            await select(proxy, context)
        elif data == 'rate':
            trip = db.active(update.effective_user.id)
            if not trip:
                await query.message.reply_text("Сначала выберите поездку: /trips", reply_markup=back_keyboard())
                return
            context.user_data['rate_input'] = trip['id']
            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("Автоматический курс", callback_data="rate:auto")],
                                             [InlineKeyboardButton("В меню", callback_data="menu")]])
            await query.message.reply_text(f"Введите курс: сколько {trip['target']} за 1 {trip['source']}, или auto.", reply_markup=keyboard)
        elif data == 'rate:auto':
            trip = db.active(update.effective_user.id)
            if pending_trip is None or not trip or trip['id'] != pending_trip:
                await query.message.reply_text("Настройка курса устарела. Откройте её заново.", reply_markup=back_keyboard())
                return
            context.args = ['auto']
            await manual_rate(proxy, context)
        else:
            await query.message.reply_text("Неизвестное действие.", reply_markup=back_keyboard())

    async def error(update, context):
        # Не выводим исключение: HTTP-ошибки могут включать токены или ключи.
        logging.error("Ошибка при обработке обновления: %s", type(context.error).__name__)
        if update and update.effective_message:
            try:
                await update.effective_message.reply_text("Произошла ошибка. Повторите попытку позже.")
            except Exception:
                pass

    private = filters.ChatType.PRIVATE
    for name, handler in [('start', start), ('countries', countries), ('newtrip', newtrip), ('cancel', cancel), ('trips', trips), ('select', select), ('balance', balance), ('expense', expense), ('history', history), ('rate', manual_rate)]:
        app.add_handler(CommandHandler(name, handler, filters=private))
    app.add_handler(CallbackQueryHandler(callback))
    app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, text))
    app.add_error_handler(error)
    return app


def main():
    load_dotenv()
    token = os.getenv('TELEGRAM_BOT_TOKEN', '').strip()
    api_key = os.getenv('CURRENCY_API_KEY', '').strip()
    if not token or not api_key:
        raise SystemExit('Заполните TELEGRAM_BOT_TOKEN и CURRENCY_API_KEY в .env')
    try:
        db = Storage(os.getenv('DATABASE_PATH', 'travel.sqlite3'))
    except sqlite3.Error:
        raise SystemExit('Не удалось открыть базу данных. Проверьте путь и права доступа.') from None
    logging.basicConfig(level=logging.WARNING)
    print('Бот запущен')
    build_application(token, api_key, db).run_polling()


if __name__ == '__main__':
    main()
