"""Хранилище поездок. Все суммы и курсы в SQLite сохраняются строками Decimal."""
import sqlite3
from contextlib import contextmanager
from decimal import Decimal

from money import rounded


class Storage:
    def __init__(self, path: str):
        self.path = path
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS trips (
                    id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
                    origin TEXT NOT NULL, destination TEXT NOT NULL,
                    source TEXT NOT NULL, target TEXT NOT NULL,
                    initial TEXT NOT NULL, balance TEXT NOT NULL,
                    rate TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS trips_user ON trips(user_id);
                CREATE TABLE IF NOT EXISTS expenses (
                    id INTEGER PRIMARY KEY, trip_id INTEGER NOT NULL REFERENCES trips(id),
                    amount TEXT NOT NULL, source_amount TEXT NOT NULL, rate TEXT NOT NULL,
                    category TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS selected (
                    user_id INTEGER PRIMARY KEY, trip_id INTEGER NOT NULL REFERENCES trips(id)
                );
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, user, origin, destination, source, target, initial, rate):
        # Создание поездки и выбор её активной выполняются в одной транзакции:
        # при ошибке обе операции откатятся, а не оставят неполные данные.
        with self.connect() as db:
            cur = db.execute("INSERT INTO trips(user_id,origin,destination,source,target,initial,balance,rate) VALUES(?,?,?,?,?,?,?,?)",
                             (user, origin, destination, source, target, str(initial), str(initial), str(rate)))
            db.execute("INSERT OR REPLACE INTO selected VALUES (?,?)", (user, cur.lastrowid))
            return cur.lastrowid

    def trips(self, user):
        with self.connect() as db:
            return db.execute("SELECT * FROM trips WHERE user_id=? ORDER BY id DESC", (user,)).fetchall()

    def select(self, user, trip_id):
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM trips WHERE id=? AND user_id=?", (trip_id, user)).fetchone():
                return False
            db.execute("INSERT OR REPLACE INTO selected VALUES (?,?)", (user, trip_id))
            return True

    def active(self, user):
        with self.connect() as db:
            return db.execute("SELECT t.* FROM trips t JOIN selected s ON s.trip_id=t.id AND s.user_id=t.user_id WHERE t.user_id=?", (user,)).fetchone()

    def expense(self, user, trip_id, value, rate, category):
        # BEGIN IMMEDIATE защищает проверку остатка и запись от параллельных расходов.
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            trip = db.execute("SELECT * FROM trips WHERE id=? AND user_id=?", (trip_id, user)).fetchone()
            if not trip:
                raise ValueError("Поездка не найдена.")
            # Курс выражен в единицах валюты назначения за единицу исходной.
            # Поэтому для перевода расхода обратно в исходную валюту делим.
            # Округление до копеек происходит до вычитания из остатка.
            source_amount = rounded(value / rate)
            if source_amount <= 0:
                raise ValueError("Расход слишком мал для пересчёта в исходную валюту.")
            balance = Decimal(trip["balance"])
            if source_amount > balance:
                raise ValueError("Недостаточно средств для этого расхода.")
            # Изменение баланса и запись истории фиксируются вместе. Если одна
            # операция завершится ошибкой, контекстный менеджер откатит обе.
            db.execute("UPDATE trips SET balance=?, rate=? WHERE id=? AND user_id=?", (str(balance - source_amount), str(rate), trip_id, user))
            db.execute("INSERT INTO expenses(trip_id,amount,source_amount,rate,category) VALUES(?,?,?,?,?)", (trip_id, str(value), str(source_amount), str(rate), category))

    def history(self, user, trip_id, limit=20, offset=0):
        with self.connect() as db:
            return db.execute("SELECT e.* FROM expenses e JOIN trips t ON t.id=e.trip_id WHERE t.user_id=? AND t.id=? ORDER BY e.id DESC LIMIT ? OFFSET ?", (user, trip_id, limit, offset)).fetchall()
