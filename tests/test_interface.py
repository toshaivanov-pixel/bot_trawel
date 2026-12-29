import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram.ext import CallbackQueryHandler, MessageHandler

from bot import build_application
from current_api import RateError
from storage import Storage


class InterfaceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Storage(str(Path(self.tmp.name) / 'test.sqlite3'))
        app = build_application('123456:ABCdef', 'placeholder', self.db)
        self.handlers = app.handlers[0]
        self.callback = next(h.callback for h in self.handlers if isinstance(h, CallbackQueryHandler))
        self.text = next(h.callback for h in self.handlers if isinstance(h, MessageHandler))
        self.message = SimpleNamespace(text='', reply_text=AsyncMock())
        self.user = SimpleNamespace(id=1, first_name='Анна')
        self.context = SimpleNamespace(user_data={}, args=[])
        self.update = SimpleNamespace(message=self.message, effective_user=self.user)

    def command(self, name):
        return next(h.callback for h in self.handlers if name in getattr(h, 'commands', ()))

    async def click(self, data, user=None):
        query = SimpleNamespace(data=data, message=self.message, answer=AsyncMock())
        update = SimpleNamespace(callback_query=query, effective_chat=SimpleNamespace(type='private'),
                                 effective_user=user or self.user)
        await self.callback(update, self.context)
        query.answer.assert_awaited_once()

    async def test_menu_and_wizard_navigation(self):
        await self.command('start')(self.update, self.context)
        call = self.message.reply_text.call_args
        self.assertIn('Анна', call.args[0])
        keyboard = call.kwargs['reply_markup'].inline_keyboard
        self.assertEqual([len(row) for row in keyboard], [2, 2, 1])
        self.assertEqual([button.text for row in keyboard for button in row],
                         ['Создать путешествие', 'Мои путешествия', 'Баланс', 'История расходов', 'Изменить курс'])
        await self.click('newtrip')
        self.message.text = 'Россия'
        await self.text(self.update, self.context)
        self.assertEqual(self.context.user_data['draft']['step'], 'destination')
        await self.click('menu')
        self.assertNotIn('draft', self.context.user_data)
        self.assertEqual(self.db.trips(1), [])

    async def test_wizard_retry_and_commands_cancel_input(self):
        await self.click('newtrip')
        for value in ('Россия', 'Китай'):
            self.message.text = value
            await self.text(self.update, self.context)
        self.message.text = '1000'
        with patch('bot.get_rate', side_effect=RateError('нет курса')):
            await self.text(self.update, self.context)
        self.assertEqual(self.context.user_data['draft']['step'], 'initial')
        self.assertEqual(self.db.trips(1), [])
        with patch('bot.get_rate', return_value=Decimal('0.1')):
            await self.text(self.update, self.context)
        self.assertNotIn('draft', self.context.user_data)
        await self.click('newtrip')
        await self.command('balance')(self.update, self.context)
        self.assertNotIn('draft', self.context.user_data)

    async def test_select_isolation_and_rate_flow(self):
        first = self.db.create(1, 'Россия', 'Китай', 'RUB', 'CNY', Decimal('1000'), Decimal('0.1'))
        second = self.db.create(1, 'Россия', 'Италия', 'RUB', 'EUR', Decimal('1000'), Decimal('0.01'))
        other = self.db.create(2, 'Россия', 'Китай', 'RUB', 'CNY', Decimal('100'), Decimal('0.1'))
        await self.click('trips')
        buttons = self.message.reply_text.call_args.kwargs['reply_markup'].inline_keyboard
        self.assertEqual(buttons[0][0].callback_data, f'select:{second}')
        await self.click(f'select:{other}')
        self.assertEqual(self.db.active(1)['id'], second)
        await self.click(f'select:{first}')
        self.assertEqual(self.db.active(1)['id'], first)
        await self.click('rate')
        self.message.text = 'не число'
        await self.text(self.update, self.context)
        self.assertEqual(self.context.user_data['rate_input'], first)
        self.message.text = '0,2'
        await self.text(self.update, self.context)
        self.assertEqual(self.context.user_data['rates'][first], Decimal('0.2'))
        self.assertNotIn('rate_input', self.context.user_data)
        await self.click('rate')
        await self.click('rate:auto')
        self.assertNotIn(first, self.context.user_data['rates'])
        await self.click('rate')
        self.db.select(1, second)
        self.message.text = '0.3'
        await self.text(self.update, self.context)
        self.assertNotIn(second, self.context.user_data['rates'])
        self.assertEqual(self.db.history(1, second), [])

    async def test_history_buttons_and_stale_auto(self):
        trip = self.db.create(1, 'Россия', 'Китай', 'RUB', 'CNY', Decimal('1000'), Decimal('1'))
        for _ in range(21):
            self.db.expense(1, trip, Decimal('1'), Decimal('1'), 'еда')
        await self.click('history:1')
        keyboard = self.message.reply_text.call_args.kwargs['reply_markup'].inline_keyboard
        self.assertEqual(keyboard[0][0].callback_data, 'history:2')
        await self.click('history:2')
        keyboard = self.message.reply_text.call_args.kwargs['reply_markup'].inline_keyboard
        self.assertEqual(keyboard[0][0].callback_data, 'history:1')
        await self.click('rate:auto')
        self.assertIn('устарела', self.message.reply_text.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
