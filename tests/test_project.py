import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bot import build_application
from countries import currency_for_country
from current_api import RateError, get_rate
from money import amount
from storage import Storage


class MoneyTests(unittest.TestCase):
    def test_input(self):
        self.assertEqual(amount('12,50'), Decimal('12.50'))
        for text in ('0', '-1', 'NaN', 'Infinity', '1.001', 'x', '1000000000001'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                amount(text)

    def test_countries(self):
        self.assertEqual(currency_for_country(' ИТАЛИЯ '), 'EUR')
        with self.assertRaises(ValueError):
            currency_for_country('атлантида')


class RateTests(unittest.TestCase):
    @patch('current_api.requests.get')
    def test_cross_rate(self, get):
        get.return_value.text = '{"success":true,"source":"USD","quotes":{"USDRUB":100.0,"USDEUR":0.9}}'
        self.assertEqual(get_rate('secret', 'RUB', 'EUR'), Decimal('0.009'))
        self.assertEqual(get.call_args.kwargs['params']['currencies'], 'EUR,RUB')

    @patch('current_api.requests.get')
    def test_failure_is_safe(self, get):
        get.return_value.text = '{"success":false,"error":{"info":"secret"}}'
        with self.assertRaises(RateError) as error:
            get_rate('secret', 'RUB', 'EUR')
        self.assertNotIn('secret', str(error.exception))

    @patch('current_api.requests.get')
    def test_bad_rate_and_same_currency(self, get):
        self.assertEqual(get_rate('x', 'EUR', 'EUR'), 1)
        get.assert_not_called()
        get.return_value.text = '{"success":true,"source":"USD","quotes":{"USDRUB":0}}'
        with self.assertRaises(RateError):
            get_rate('x', 'RUB', 'USD')


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Storage(str(Path(self.tmp.name) / 'test.sqlite3'))
        self.trip = self.db.create(1, 'Россия', 'Китай', 'RUB', 'CNY', Decimal('1000'), Decimal('0.1'))

    def test_expenses_and_isolation(self):
        self.db.expense(1, self.trip, Decimal('50'), Decimal('0.1'), 'еда')
        self.assertEqual(self.db.active(1)['balance'], '500.00')
        self.assertEqual(self.db.history(1, self.trip)[0]['source_amount'], '500.00')
        self.assertFalse(self.db.select(2, self.trip))
        self.assertIsNone(self.db.active(2))
        self.assertEqual(self.db.history(2, self.trip), [])
        with self.assertRaises(ValueError):
            self.db.expense(2, self.trip, Decimal('1'), Decimal('0.1'), 'еда')
        with self.assertRaises(ValueError):
            self.db.expense(1, self.trip, Decimal('51'), Decimal('0.1'), 'еда')
        self.assertEqual(len(self.db.history(1, self.trip)), 1)
        self.assertEqual(self.db.active(1)['balance'], '500.00')

    def test_selection_and_persistence(self):
        second = self.db.create(1, 'Россия', 'Италия', 'RUB', 'EUR', Decimal('20'), Decimal('0.01'))
        self.assertEqual(self.db.active(1)['id'], second)
        self.assertTrue(self.db.select(1, self.trip))
        self.assertEqual(Storage(self.db.path).active(1)['id'], self.trip)
        self.assertEqual(len(self.db.trips(1)), 2)


class BotTests(unittest.IsolatedAsyncioTestCase):
    async def test_creation_and_manual_expense(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Storage(str(Path(directory) / 'bot.sqlite3'))
            app = build_application('123456:ABCdef', 'placeholder', db)
            handlers = app.handlers[0]
            command = lambda name: next(h.callback for h in handlers if name in getattr(h, 'commands', ()))
            text = handlers[-1].callback
            message = SimpleNamespace(text='', reply_text=AsyncMock())
            update = SimpleNamespace(message=message, effective_user=SimpleNamespace(id=1))
            context = SimpleNamespace(user_data={}, args=[])
            await command('newtrip')(update, context)
            with patch('bot.get_rate', return_value=Decimal('0.1')):
                for value in ('Россия', 'Китай', '1000'):
                    message.text = value
                    await text(update, context)
            self.assertEqual(db.active(1)['balance'], '1000.00')
            context.args = ['0.2']
            await command('rate')(update, context)
            context.args = ['50', 'еда']
            with patch('bot.get_rate') as get:
                await command('expense')(update, context)
                get.assert_not_called()
            self.assertEqual(db.active(1)['balance'], '750.00')
            self.assertEqual(db.history(1, db.active(1)['id'])[0]['category'], 'еда')
            context.args = ['auto']
            await command('rate')(update, context)
            self.assertEqual(context.user_data['rates'], {})


if __name__ == '__main__':
    unittest.main()
