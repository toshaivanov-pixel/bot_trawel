"""Telegram-интерфейс. Состояние мастера временное, поездки хранятся в SQLite."""
import asyncio
import logging
import os
import sqlite3
from decimal import Decimal, InvalidOperation

from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters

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


def balance_text(trip):
    value = Decimal(trip['balance'])
    return (f"Поездка #{trip['id']}: {trip['origin']} → {trip['destination']}\n"
            f"Остаток: {value:.2f} {trip['source']} ≈ {rounded(value * Decimal(trip['rate'])):.2f} {trip['target']}\n"
            f"Последний курс: 1 {trip['source']} = {Decimal(trip['rate']):.8f} {trip['target']}")


def build_application(token, api_key, db):
    app = Application.builder().token(token).build()

    async def start(update, context):
        await update.message.reply_text("Здравствуйте! Я помогу учитывать бюджет путешествия.\n" + HELP)

    async def countries(update, context):
        await update.message.reply_text("Поддерживаемые страны:\n" + ", ".join(sorted(COUNTRIES)))

    async def newtrip(update, context):
        # Черновик хранится отдельно для каждого пользователя и только в памяти.
        # В базу поездка попадёт лишь после получения всех данных и курса.
        context.user_data['draft'] = {'step': 'origin'}
        await update.message.reply_text("Введите страну отправления (список: /countries). Отмена: /cancel")

    async def cancel(update, context):
        context.user_data.pop('draft', None)
        await update.message.reply_text("Создание поездки отменено.")

    async def trips(update, context):
        rows = db.trips(update.effective_user.id)
        if not rows:
            await update.message.reply_text("Поездок пока нет. Создайте: /newtrip")
            return
        # Части ограничены по размеру, чтобы не превысить лимит сообщения Telegram.
        lines = [f"#{t['id']}: {t['origin']} → {t['destination']} ({t['source']}/{t['target']})" for t in rows]
        for i in range(0, len(lines), 30):
            await update.message.reply_text("\n".join(lines[i:i + 30]) + "\nВыбрать: /select ID")

    async def select(update, context):
        try:
            trip_id = int(context.args[0]) if len(context.args) == 1 else 0
            if trip_id <= 0 or trip_id > 9223372036854775807 or not db.select(update.effective_user.id, trip_id):
                raise ValueError
        except ValueError:
            await update.message.reply_text("Поездка не найдена. Используйте /select ID из /trips.")
            return
        await update.message.reply_text(balance_text(db.active(update.effective_user.id)))

    async def balance(update, context):
        trip = db.active(update.effective_user.id)
        await update.message.reply_text(balance_text(trip) if trip else "Выберите или создайте поездку: /trips, /newtrip")

    async def manual_rate(update, context):
        trip = db.active(update.effective_user.id)
        if not trip:
            await update.message.reply_text("Сначала выберите поездку: /trips")
            return
        overrides = context.user_data.setdefault('rates', {})
        if len(context.args) == 1 and context.args[0].lower() == 'auto':
            overrides.pop(trip['id'], None)
            await update.message.reply_text("Для следующих расходов включён автоматический курс.")
            return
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
            return
        overrides[trip['id']] = rate
        await update.message.reply_text(f"Тестовый курс для следующих расходов: 1 {trip['source']} = {rate} {trip['target']}. Сброс: /rate auto")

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
        await record_expense(update, ' '.join(context.args), context.user_data.get('rates'))

    async def history(update, context):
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
            await update.message.reply_text("На этой странице расходов нет.")
            return
        lines = [f"{e['created_at']} UTC: {e['amount']} {trip['target']} ({e['source_amount']} {trip['source']}), {e['category']}" for e in rows]
        await update.message.reply_text(f"История поездки #{trip['id']}, страница {page}:\n" + "\n".join(lines) + f"\nСледующая: /history {page + 1}")

    async def text(update, context):
        # Обычный текст зависит от контекста: при создании поездки это ответ
        # мастеру, в остальных случаях — сумма и необязательная категория расхода.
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
                await update.message.reply_text("Поездка создана.\n" + balance_text(db.active(update.effective_user.id)))
        except (ValueError, RateError, InvalidOperation) as exc:
            await update.message.reply_text(str(exc) or "Не удалось обработать сумму или курс.")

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
