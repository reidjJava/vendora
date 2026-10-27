"""Message automation: public templates, deterministic matching and durable outbox.

No stock or credential values are accepted by the renderer. All repository methods
run inside the existing tenant transaction/lock in production.
"""

import hashlib
import json
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .catalog import CatalogConflict
from .domain import utcnow

VARIABLES = {
    "buyer_name": "Имя покупателя",
    "shop_name": "Название магазина",
    "product_name": "Название товара",
    "order_id": "Номер заказа",
}
EVENTS = {
    "first_message": "Первое сообщение покупателя",
    "message": "Новое сообщение",
    "keywords": "Сообщение с ключевыми словами",
    "paid": "Оплата заказа",
    "delivered": "Успешная автовыдача",
    "completed": "Завершение сделки",
    "problem": "Проблема по сделке",
    "refund": "Возврат средств",
    "outside_hours": "Сообщение в нерабочее время",
}
CATEGORIES = [
    "Приветствия",
    "Инструкции",
    "Оплата и доставка",
    "Проблемы с товаром",
    "Возвраты",
    "Отзывы",
    "Прочее",
]
STATUSES = {
    "sent": "Отправлено",
    "skipped": "Пропущено",
    "pending": "Ожидает отправки",
    "sending": "Требуется проверка",
    "review": "Требуется проверка",
    "error": "Ошибка",
}
EDIT_METHODS = frozenset(
    {
        "reply_settings_save",
        "reply_template_save",
        "reply_template_delete",
        "reply_rule_save",
        "reply_rule_delete",
        "reply_category_save",
        "reply_category_delete",
    }
)
SCENARIOS = [
    {
        "name": "Приветствие",
        "event": "first_message",
        "text": "Здравствуйте, {buyer_name}! Спасибо за обращение в {shop_name}. Чем помочь?",
    },
    {
        "name": "Спасибо за покупку",
        "event": "paid",
        "text": "Спасибо за покупку! Мы получили оплату.",
    },
    {
        "name": "Инструкция по товару",
        "event": "delivered",
        "text": "Данные товара отправлены выше. Если нужна помощь, напишите нам.",
    },
    {
        "name": "Помощь со входом",
        "event": "keywords",
        "keywords": ["войти", "пароль", "авторизация"],
        "once": "day",
        "max_replies": 3,
        "text": "Опишите, на каком шаге возникает ошибка. Не присылайте пароль.",
        "attention": True,
    },
    {
        "name": "Вопрос о доставке",
        "event": "keywords",
        "keywords": ["доставка", "получить товар"],
        "once": "day",
        "max_replies": 3,
        "text": (
            "После оплаты данные появятся в этом чате. Если выдача задерживается, напишите нам."
        ),
    },
    {
        "name": "Нерабочее время",
        "event": "outside_hours",
        "once": "day",
        "max_replies": 1,
        "text": "Спасибо за сообщение! Ответим в рабочее время.",
    },
    {
        "name": "Проблема с заказом",
        "event": "problem",
        "attention": True,
        "text": "Обращение получено. Сотрудник проверит заказ и поможет решить проблему.",
    },
    {
        "name": "Завершение покупки",
        "event": "completed",
        "text": "Спасибо за покупку! Будем рады вашему честному отзыву.",
    },
    {
        "name": "Возврат средств",
        "event": "refund",
        "text": "Возврат средств по заказу подтверждён.",
    },
]
DEFAULT_RULE = dict(
    event="message",
    scope="shop",
    product_ids=[],
    category_ids=[],
    keywords=[],
    text="",
    template_id=None,
    enabled=False,
    delay=0,
    priority=0,
    cooldown=3600,
    max_replies=1,
    once="chat",
    schedule="always",
    deal_states=[],
    pause_on_manual=True,
    attention=False,
)
DEFAULT_SETTINGS = dict(
    enabled=False,
    manual_pause_minutes=30,
    chat_interval=60,
    timezone="Europe/Moscow",
    days=[0, 1, 2, 3, 4],
    start="09:00",
    end="18:00",
)


def normalize(text):
    return " ".join(
        re.sub(
            r"[^\w]+", " ", unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
        ).split()
    )


def public_text(value, maximum=4000):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum:
        raise ValueError(f"Текст должен содержать от 1 до {maximum} символов.")
    if re.search(r"\b(null|undefined)\b", value, re.I) or "{{" in value or "}}" in value:
        raise ValueError("Уберите служебные значения из сообщения.")
    tokens = re.findall(r"\{([^{}]*)\}", value)
    if set(tokens) - VARIABLES.keys() or re.search(r"[{}]", re.sub(r"\{[^{}]*\}", "", value)):
        raise ValueError("Используйте переменные из списка в редакторе.")
    return value.strip()


def render(text, context):
    text = public_text(text)
    values = {}
    for key in re.findall(r"\{([^{}]+)\}", text):
        value = context.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 300:
            raise ValueError(f"Нет данных: {VARIABLES[key]}.")
        if re.search(r"[{}]|\b(null|undefined)\b", value, re.I) or any(ord(c) < 32 for c in value):
            raise ValueError(f"Недопустимые данные: {VARIABLES[key]}.")
        values[key] = value
    result = re.sub(r"\{([^{}]+)\}", lambda m: values[m[1]], text)
    public_text(result)
    return result, values


def integer(value, minimum, maximum, label):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{label}: число от {minimum} до {maximum}.")
    return value


def settings_config(value):
    if not isinstance(value, dict) or set(value) - DEFAULT_SETTINGS.keys():
        raise ValueError("Проверьте настройки магазина.")
    result = DEFAULT_SETTINGS | value
    if type(result["enabled"]) is not bool:
        raise ValueError("Выберите состояние автоответов.")
    integer(result["manual_pause_minutes"], 0, 10080, "Пауза после ответа сотрудника")
    integer(result["chat_interval"], 10, 86400, "Интервал между ответами")
    try:
        if not isinstance(result["timezone"], str):
            raise ValueError
        ZoneInfo(result["timezone"])
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("Выберите часовой пояс IANA, например Europe/Moscow.") from exc
    if (
        not isinstance(result["days"], list)
        or not result["days"]
        or any(type(d) is not int or d not in range(7) for d in result["days"])
    ):
        raise ValueError("Выберите рабочие дни.")
    for key in ("start", "end"):
        if not isinstance(result[key], str) or not re.fullmatch(
            r"(?:[01]\d|2[0-3]):[0-5]\d", result[key]
        ):
            raise ValueError("Время указывается в формате ЧЧ:ММ.")
    return result


def working(now, settings):
    local = now.astimezone(ZoneInfo(settings["timezone"]))
    clock = local.strftime("%H:%M")
    start, end = settings["start"], settings["end"]
    if start < end:
        return local.weekday() in settings["days"] and start <= clock < end
    if start == end:
        return local.weekday() in settings["days"]
    day = local.weekday() if clock >= start else (local.weekday() - 1) % 7
    return day in settings["days"] and (clock >= start or clock < end)


def rule_config(value):
    if not isinstance(value, dict) or set(value) - (DEFAULT_RULE.keys() | {"name"}):
        raise ValueError("Проверьте поля автоответа.")
    result = DEFAULT_RULE | value
    result["name"] = public_text(result.get("name"), 100)
    if (
        not isinstance(result["event"], str)
        or result["event"] not in EVENTS
        or not isinstance(result["scope"], str)
        or result["scope"] not in {"shop", "products", "categories"}
    ):
        raise ValueError("Выберите событие и область действия.")
    for key in ("enabled", "pause_on_manual", "attention"):
        if type(result[key]) is not bool:
            raise ValueError("Проверьте переключатели правила.")
    for key in ("product_ids", "category_ids"):
        if not isinstance(result[key], list) or any(
            type(x) is not int or x <= 0 for x in result[key]
        ):
            raise ValueError("Выберите товары или категории из списка.")
        result[key] = sorted(set(result[key]))
    if (
        result["scope"] != "shop"
        and not result["product_ids" if result["scope"] == "products" else "category_ids"]
    ):
        raise ValueError("Выберите хотя бы один товар или категорию.")
    if not isinstance(result["keywords"], list) or len(result["keywords"]) > 100:
        raise ValueError("Укажите до 100 ключевых фраз.")
    result["keywords"] = [normalize(public_text(k, 100)) for k in result["keywords"]]
    if result["event"] == "keywords" and not any(result["keywords"]):
        raise ValueError("Добавьте ключевые слова.")
    for key, bounds, label in [
        ("delay", (0, 86400), "Задержка перед ответом"),
        ("priority", (-1000, 1000), "Приоритет"),
        ("cooldown", (10, 2592000), "Интервал между ответами"),
        ("max_replies", (1, 1000), "Максимальное количество ответов"),
    ]:
        integer(result[key], *bounds, label)
    if not isinstance(result["once"], str) or result["once"] not in {
        "chat",
        "buyer",
        "order",
        "none",
        "day",
    }:
        raise ValueError("Выберите ограничение повторов.")
    if result["once"] == "order" and result["event"] in {
        "first_message",
        "message",
        "keywords",
        "outside_hours",
    }:
        raise ValueError("Для сообщений используйте ограничение по покупателю или чату.")
    if not isinstance(result["schedule"], str) or result["schedule"] not in {
        "always",
        "working",
        "outside",
    }:
        raise ValueError("Выберите расписание.")
    if not isinstance(result["deal_states"], list) or any(
        not isinstance(s, str) or s not in {"PAID", "SENT", "CONFIRMED", "ROLLED_BACK", "FAILED"}
        for s in result["deal_states"]
    ):
        raise ValueError("Выберите состояния сделки.")
    if result["template_id"] is not None:
        integer(result["template_id"], 1, 2**63 - 1, "Шаблон")
    else:
        result["text"] = public_text(result["text"])
    return result


def match(rule, event, settings, now):
    if not rule["enabled"]:
        return "Правило отключено"
    if event["created_at"] < rule["activated_at"]:
        return "Событие произошло до включения правила"
    kind = rule["event"]
    if kind in {"first_message", "keywords", "outside_hours"}:
        if event["kind"] != "message":
            return "Другое событие"
        if kind == "first_message" and not event.get("first"):
            return "Это не первое сообщение покупателя"
    elif kind != event["kind"]:
        return "Другое событие"
    if rule["scope"] == "products" and event.get("product_id") not in rule["product_ids"]:
        return "Товар не подтверждён или не выбран в правиле"
    if rule["scope"] == "categories" and not set(event.get("category_ids", [])) & set(
        rule["category_ids"]
    ):
        return "Категория товара не подтверждена или не выбрана"
    words = " " + normalize(event.get("text", "")) + " "
    if rule["keywords"] and not any(k and (" " + k + " ") in words for k in rule["keywords"]):
        return "Нет подходящих ключевых слов"
    # Schedule belongs to when the buyer actually wrote, not when a slow poll
    # or a delayed delivery happens to process the event.
    inside = working(datetime.fromisoformat(event["created_at"]), settings)
    if (kind == "outside_hours" or rule["schedule"] == "outside") and inside:
        return "Сейчас рабочее время"
    if rule["schedule"] == "working" and not inside:
        return "Сейчас нерабочее время"
    if rule["deal_states"] and event.get("deal_status") not in rule["deal_states"]:
        return "Другое состояние сделки или сделка не подтверждена"
    if kind in {"first_message", "paid"} and event.get("has_delivery"):
        return "У заказа есть автовыдача: дополнительное сообщение пропущено"
    return ""


def rank(rule):
    return (
        -{"products": 3, "categories": 2, "shop": 1}[rule["scope"]],
        -rule["priority"],
        rule["id"],
    )


AUTOREPLY_SCHEMA = """
CREATE TABLE IF NOT EXISTS reply_templates (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, text TEXT NOT NULL, category TEXT NOT NULL,
 keywords TEXT NOT NULL DEFAULT '[]', product_ids TEXT NOT NULL DEFAULT '[]',
 revision INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reply_rules (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, config TEXT NOT NULL,
 template_id INTEGER REFERENCES reply_templates(id), enabled INTEGER NOT NULL DEFAULT 0,
 revision INTEGER NOT NULL DEFAULT 1, activated_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reply_chats (
 id INTEGER PRIMARY KEY, chat_id TEXT NOT NULL UNIQUE, paused INTEGER NOT NULL DEFAULT 0,
 paused_until TEXT NOT NULL DEFAULT '', needs_attention INTEGER NOT NULL DEFAULT 0,
 manual_at TEXT NOT NULL DEFAULT '', initialized INTEGER NOT NULL DEFAULT 0,
 checkpoint TEXT NOT NULL DEFAULT '', last_message_id TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS reply_events (
 id INTEGER PRIMARY KEY, event_key TEXT NOT NULL UNIQUE, chat_id TEXT NOT NULL,
 kind TEXT NOT NULL, created_at TEXT NOT NULL, context_cipher TEXT NOT NULL,
 processed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS reply_history (
 id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES reply_events(id),
 rule_id INTEGER REFERENCES reply_rules(id) ON DELETE SET NULL, rule_name TEXT NOT NULL,
 rule_revision INTEGER NOT NULL, chat_id TEXT NOT NULL, buyer_key TEXT NOT NULL,
 order_id TEXT NOT NULL,
 kind TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
 message_cipher TEXT, message_hash TEXT, message_id TEXT, baseline TEXT,
 review_checks INTEGER NOT NULL DEFAULT 0,
 due_at TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 UNIQUE(event_id,rule_id)
);
CREATE INDEX IF NOT EXISTS reply_history_queue ON reply_history(status,due_at);
CREATE INDEX IF NOT EXISTS reply_history_chat ON reply_history(chat_id,created_at);
CREATE TABLE IF NOT EXISTS reply_categories (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS reply_category_products (
 id INTEGER PRIMARY KEY,
 category_id INTEGER NOT NULL REFERENCES reply_categories(id) ON DELETE CASCADE,
 product_id INTEGER NOT NULL REFERENCES products(id), UNIQUE(category_id,product_id)
);
CREATE TABLE IF NOT EXISTS reply_usage (
 id INTEGER PRIMARY KEY,
 template_id INTEGER NOT NULL REFERENCES reply_templates(id) ON DELETE CASCADE,
 actor INTEGER NOT NULL, favorite INTEGER NOT NULL DEFAULT 0, uses INTEGER NOT NULL DEFAULT 0,
 UNIQUE(template_id,actor)
);
"""


class AutoReplyOperations:
    def reply_settings(self):
        return DEFAULT_SETTINGS | json.loads(self.setting("replies:settings") or "{}")

    def reply_settings_save(self, value, actor):
        if not isinstance(value, dict):
            raise ValueError("Проверьте настройки магазина.")
        with self.transaction():
            previous = self.reply_settings()
            config = settings_config(previous | value)
            self.setting("replies:settings", json.dumps(config))
            if config["enabled"] and not previous["enabled"]:
                self.setting("replies:activated_at", utcnow())
            if not config["enabled"]:
                self.db.execute(
                    "UPDATE reply_history SET status='skipped',reason=?,updated_at=? "
                    "WHERE status='pending'",
                    ("Автоответы магазина отключены", utcnow()),
                )
            self.audit(actor, "reply.settings", "")
            return config

    def reply_templates(self, actor=0):
        rows = self.all(
            "SELECT t.*,COALESCE(u.favorite,0) AS favorite,COALESCE(u.uses,0) AS uses "
            "FROM reply_templates t LEFT JOIN reply_usage u ON u.template_id=t.id AND u.actor=? "
            "ORDER BY COALESCE(u.favorite,0) DESC,COALESCE(u.uses,0) DESC,t.id DESC",
            (actor,),
        )
        for row in rows:
            row["keywords"] = json.loads(row["keywords"])
            row["product_ids"] = json.loads(row["product_ids"])
            row["rules"] = self.all(
                "SELECT id,name FROM reply_rules WHERE template_id=?", (row["id"],)
            )
        return rows

    def reply_template_save(self, value, actor, template_id=None, revision=None):
        if not isinstance(value, dict) or set(value) - {
            "name",
            "text",
            "category",
            "keywords",
            "product_ids",
        }:
            raise ValueError("Проверьте поля шаблона.")
        name, text = public_text(value.get("name"), 100), public_text(value.get("text"))
        category = public_text(value.get("category", "Прочее"), 100)
        keywords, products = value.get("keywords", []), value.get("product_ids", [])
        if not isinstance(keywords, list) or len(keywords) > 100 or not isinstance(products, list):
            raise ValueError("Проверьте слова и товары шаблона.")
        keywords = [normalize(public_text(k, 100)) for k in keywords]
        now = utcnow()
        with self.transaction():
            for product in products:
                integer(product, 1, 2**63 - 1, "Товар")
                self.product(product)
            if template_id is None:
                template_id = self.db.execute(
                    "INSERT INTO reply_templates"
                    "(name,text,category,keywords,product_ids,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (name, text, category, json.dumps(keywords), json.dumps(products), now, now),
                ).lastrowid
            else:
                row = self.one("SELECT * FROM reply_templates WHERE id=?", (template_id,))
                if not row:
                    raise ValueError("Шаблон недоступен.")
                if row["revision"] != revision:
                    raise CatalogConflict("Шаблон изменён. Откройте его заново.")
                self.db.execute(
                    "UPDATE reply_templates SET name=?,text=?,category=?,keywords=?,product_ids=?,"
                    "revision=revision+1,updated_at=? WHERE id=?",
                    (
                        name,
                        text,
                        category,
                        json.dumps(keywords),
                        json.dumps(products),
                        now,
                        template_id,
                    ),
                )
                # Prepared text is immutable; edits invalidate all not-yet-started sends.
                self.db.execute(
                    "UPDATE reply_history SET status='skipped',reason=?,updated_at=? "
                    "WHERE status='pending' "
                    "AND rule_id IN (SELECT id FROM reply_rules WHERE template_id=?)",
                    ("Общий шаблон изменён", now, template_id),
                )
            self.audit(actor, "reply.template.save", str(template_id))
            return next(r for r in self.reply_templates(actor) if r["id"] == template_id)

    def reply_template_delete(self, template_id, actor):
        with self.transaction():
            if self.one("SELECT id FROM reply_rules WHERE template_id=?", (template_id,)):
                raise ValueError(
                    "Сначала выберите другой текст в правилах, использующих этот шаблон."
                )
            if not self.db.execute(
                "DELETE FROM reply_templates WHERE id=?", (template_id,)
            ).rowcount:
                raise ValueError("Шаблон недоступен.")
            self.audit(actor, "reply.template.delete", str(template_id))

    def reply_template_use(self, template_id, actor, *, favorite=None):
        with self.transaction():
            if not self.one("SELECT id FROM reply_templates WHERE id=?", (template_id,)):
                raise ValueError("Шаблон недоступен.")
            if favorite is not None and type(favorite) is not bool:
                raise ValueError("Проверьте отметку избранного.")
            self.db.execute(
                "INSERT OR IGNORE INTO reply_usage(template_id,actor) VALUES (?,?)",
                (template_id, actor),
            )
            if favorite is None:
                self.db.execute(
                    "UPDATE reply_usage SET uses=uses+1 WHERE template_id=? AND actor=?",
                    (template_id, actor),
                )
            else:
                self.db.execute(
                    "UPDATE reply_usage SET favorite=? WHERE template_id=? AND actor=?",
                    (int(favorite), template_id, actor),
                )

    def reply_rules(self):
        rows = self.all("SELECT * FROM reply_rules ORDER BY id")
        for row in rows:
            row.update(json.loads(row.pop("config")))
            row["enabled"] = bool(row["enabled"])
            row["sent"] = self.one(
                "SELECT COUNT(*) AS n FROM reply_history WHERE rule_id=? AND status='sent'",
                (row["id"],),
            )["n"]
            row["last_result"] = self.one(
                "SELECT status,reason FROM reply_history WHERE rule_id=? ORDER BY id DESC LIMIT 1",
                (row["id"],),
            )
        return sorted(rows, key=rank)

    def reply_rule_save(self, value, actor, rule_id=None, revision=None):
        config = rule_config(value)
        now = utcnow()
        with self.transaction():
            for product in config["product_ids"]:
                self.product(product)
            for category in config["category_ids"]:
                if not self.one("SELECT id FROM reply_categories WHERE id=?", (category,)):
                    raise ValueError("Категория недоступна.")
            if config["template_id"] is not None and not self.one(
                "SELECT id FROM reply_templates WHERE id=?", (config["template_id"],)
            ):
                raise ValueError("Шаблон недоступен.")
            if rule_id is None:
                rule_id = self.db.execute(
                    "INSERT INTO reply_rules"
                    "(name,config,template_id,enabled,activated_at,updated_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (
                        config["name"],
                        json.dumps(config),
                        config["template_id"],
                        int(config["enabled"]),
                        now,
                        now,
                    ),
                ).lastrowid
            else:
                row = self.one("SELECT * FROM reply_rules WHERE id=?", (rule_id,))
                if not row:
                    raise ValueError("Правило недоступно.")
                if row["revision"] != revision:
                    raise CatalogConflict("Правило изменено. Откройте его заново.")
                self.db.execute(
                    "UPDATE reply_rules SET name=?,config=?,template_id=?,enabled=?,"
                    "revision=revision+1,"
                    "activated_at=?,updated_at=? WHERE id=?",
                    (
                        config["name"],
                        json.dumps(config),
                        config["template_id"],
                        int(config["enabled"]),
                        now,
                        now,
                        rule_id,
                    ),
                )
                self.db.execute(
                    "UPDATE reply_history SET status='skipped',reason=?,updated_at=? WHERE "
                    "rule_id=? AND status='pending'",
                    ("Правило изменено", now, rule_id),
                )
            self.audit(actor, "reply.rule.save", str(rule_id))
            return next(r for r in self.reply_rules() if r["id"] == rule_id)

    def reply_rule_delete(self, rule_id, actor):
        with self.transaction():
            self.db.execute(
                "UPDATE reply_history SET status='skipped',reason=? WHERE rule_id=? AND "
                "status='pending'",
                ("Правило удалено", rule_id),
            )
            if not self.db.execute("DELETE FROM reply_rules WHERE id=?", (rule_id,)).rowcount:
                raise ValueError("Правило недоступно.")
            self.audit(actor, "reply.rule.delete", str(rule_id))

    def reply_categories(self):
        rows = self.all("SELECT * FROM reply_categories ORDER BY name")
        for row in rows:
            row["product_ids"] = [
                r["product_id"]
                for r in self.all(
                    "SELECT product_id FROM reply_category_products WHERE category_id=?",
                    (row["id"],),
                )
            ]
        return rows

    def reply_category_save(self, name, products, actor, category_id=None):
        name = public_text(name, 100)
        if not isinstance(products, list) or any(type(p) is not int or p <= 0 for p in products):
            raise ValueError("Выберите товары категории.")
        with self.transaction():
            for product in products:
                self.product(product)
            if category_id is None:
                if self.one("SELECT id FROM reply_categories WHERE name=?", (name,)):
                    raise ValueError("Категория с таким названием уже есть.")
                category_id = self.db.execute(
                    "INSERT INTO reply_categories(name) VALUES (?)", (name,)
                ).lastrowid
            elif not self.one("SELECT id FROM reply_categories WHERE id=?", (category_id,)):
                raise ValueError("Категория недоступна.")
            self.db.execute("UPDATE reply_categories SET name=? WHERE id=?", (name, category_id))
            self.db.execute(
                "DELETE FROM reply_category_products WHERE category_id=?", (category_id,)
            )
            for product in set(products):
                self.db.execute(
                    "INSERT INTO reply_category_products(category_id,product_id) VALUES (?,?)",
                    (category_id, product),
                )
            self.audit(actor, "reply.category.save", str(category_id))
            return self.reply_categories()

    def reply_category_delete(self, category_id, actor):
        """Remove a category only after its rules have been explicitly reassigned."""
        with self.transaction():
            if not self.one("SELECT id FROM reply_categories WHERE id=?", (category_id,)):
                raise ValueError("Категория недоступна.")
            affected = [
                row["name"]
                for row in self.all("SELECT name,config FROM reply_rules ORDER BY id")
                if category_id in json.loads(row["config"]).get("category_ids", [])
            ]
            if affected:
                raise ValueError(
                    "Категория используется в автоответах: "
                    + ", ".join(affected[:5])
                    + (" и других" if len(affected) > 5 else "")
                    + ". Сначала измените или удалите эти автоответы."
                )
            self.db.execute(
                "DELETE FROM reply_category_products WHERE category_id=?", (category_id,)
            )
            self.db.execute("DELETE FROM reply_categories WHERE id=?", (category_id,))
            self.audit(actor, "reply.category.delete", str(category_id))

    def reply_chat(self, target):
        return self.reply_chat_states([target])[target]

    def reply_chat_states(self, targets):
        targets = list(dict.fromkeys(targets))
        if not targets:
            return {}
        placeholders = ",".join("?" for _ in targets)
        rows = {
            row["chat_id"]: row
            for row in self.all(
                f"SELECT * FROM reply_chats WHERE chat_id IN ({placeholders})", targets
            )
        }
        keys = ["replies:first:" + target for target in targets]
        first = {
            row["key"]: row["value"]
            for row in self.all(
                f"SELECT key,value FROM settings WHERE key IN ({placeholders})", keys
            )
        }
        enabled, now = self.reply_settings()["enabled"], utcnow()
        return {
            target: self._reply_chat_state(
                target, rows.get(target), enabled, now, first.get("replies:first:" + target, "")
            )
            for target in targets
        }

    @staticmethod
    def _reply_chat_state(target, row, enabled, now, first):
        row = row or dict(
            chat_id=target,
            paused=0,
            paused_until="",
            needs_attention=0,
            manual_at="",
            initialized=0,
            checkpoint="",
            last_message_id="",
        )
        row["active"] = bool(enabled and not row["paused"] and row["paused_until"] <= now)
        row["first_message_id"] = first
        return row

    def reply_chat_save(self, target, value, actor):
        if (
            not isinstance(value, dict)
            or not value
            or set(value) - {"paused", "needs_attention"}
            or any(type(v) is not bool for v in value.values())
        ):
            raise ValueError("Проверьте настройки чата.")
        with self.transaction():
            self.db.execute("INSERT OR IGNORE INTO reply_chats(chat_id) VALUES (?)", (target,))
            for key, state in value.items():
                self.db.execute(
                    f"UPDATE reply_chats SET {key}=? WHERE chat_id=?", (int(state), target)
                )
            if value.get("paused") is False:
                self.db.execute(
                    "UPDATE reply_chats SET paused_until='',manual_at='' WHERE chat_id=?", (target,)
                )
            if value.get("paused"):
                self.db.execute(
                    "UPDATE reply_history SET status='skipped',reason=? WHERE chat_id=? AND "
                    "status='pending'",
                    ("Автоответы приостановлены вручную", target),
                )
            self.audit(actor, "reply.chat.save", target)
            return self.reply_chat(target)

    def reply_manual(self, target):
        with self.transaction():
            self._reply_manual(target)

    def _reply_manual(self, target, at=None):
        self.db.execute("INSERT OR IGNORE INTO reply_chats(chat_id) VALUES (?)", (target,))
        now = datetime.fromisoformat(at) if at else datetime.now(UTC)
        until = now + timedelta(minutes=self.reply_settings()["manual_pause_minutes"])
        self.db.execute(
            "UPDATE reply_chats SET manual_at=?,paused_until=? WHERE chat_id=?",
            (now.isoformat(), until.isoformat(), target),
        )
        # Resuming the chat later must not resurrect an answer the employee superseded.
        for rule in self.all("SELECT id,config FROM reply_rules"):
            if json.loads(rule["config"])["pause_on_manual"]:
                self.db.execute(
                    "UPDATE reply_history SET status='skipped',reason=?,updated_at=? "
                    "WHERE chat_id=? AND rule_id=? AND status='pending' "
                    "AND event_id IN (SELECT id FROM reply_events WHERE created_at<=?)",
                    (
                        "Сотрудник уже ответил на сообщение",
                        utcnow(),
                        target,
                        rule["id"],
                        now.isoformat(),
                    ),
                )

    def reply_enrich(self, event, *, preview=False):
        event = dict(event)
        context = {k: event.get(k, "") for k in VARIABLES}
        # Only an explicitly verified association is allowed; never infer from last order.
        item_id = event.get("item_id")
        product = (
            self.one(
                "SELECT p.id,p.name FROM listings l JOIN products p ON p.id=l.product_id WHERE "
                "l.item_id=? AND p.archived=0",
                (item_id,),
            )
            if item_id
            else None
        )
        if preview and event.get("test_product_id"):
            product = self.product(event["test_product_id"])
        event["product_id"] = product["id"] if product else None
        event["category_ids"] = (
            [
                r["category_id"]
                for r in self.all(
                    "SELECT category_id FROM reply_category_products WHERE product_id=?",
                    (product["id"],),
                )
            ]
            if product
            else []
        )
        context["product_name"] = product["name"] if product else context["product_name"]
        if not context["shop_name"]:
            context["shop_name"] = self.setting("replies:shop_name") or ""
        event["context"] = context
        if event.get("order_id"):
            order = self.order(event["order_id"])
            event["has_delivery"] = bool(event.get("has_delivery") or order and order["product_id"])
        elif event.get("kind") == "message" and event.get("first"):
            event["has_delivery"] = bool(
                self.one(
                    "SELECT id FROM orders WHERE chat_id=? AND product_id IS NOT NULL LIMIT 1",
                    (event["chat_id"],),
                )
            )
        return event

    def reply_ingest(self, events, *, chat=None, first_message_id=None):
        with self.transaction():
            for event in events:
                self._reply_event(event)
            if chat:
                if first_message_id:
                    self.setting("replies:first:" + chat.id, first_message_id)
                self.db.execute("INSERT OR IGNORE INTO reply_chats(chat_id) VALUES (?)", (chat.id,))
                self.db.execute(
                    "UPDATE reply_chats SET initialized=1,checkpoint=?,last_message_id=? WHERE "
                    "chat_id=?",
                    (chat.last_message_at, chat.last_message_id, chat.id),
                )

    def _reply_event(self, event):
        self.db.execute(
            "INSERT OR IGNORE INTO "
            "reply_events(event_key,chat_id,kind,created_at,context_cipher) VALUES (?,?,?,?,?)",
            (
                event["key"],
                event["chat_id"],
                event["kind"],
                event["created_at"],
                self.vault.encrypt(json.dumps(event)),
            ),
        )

    def reply_decisions(self, event, *, rules=None, preview=False):
        event = self.reply_enrich(event, preview=preview)
        now, settings = datetime.now(UTC), self.reply_settings()
        chat = self.reply_chat(event["chat_id"])
        decisions, chosen = [], False
        winner = None
        for rule in rules if rules is not None else self.reply_rules():
            # A preview of an earlier shop-local time evaluates rule conditions,
            # not whether the seller had actually enabled the rule on that date.
            simulated = rule
            if preview and event["created_at"] < rule["activated_at"]:
                simulated = {**rule, "activated_at": event["created_at"]}
            reason = match(simulated, event, settings, now)
            text, values = "", {}
            if not reason and not preview and not settings["enabled"]:
                reason = "Автоответы магазина отключены"
            if not reason and (
                chat["paused"]
                or rule["pause_on_manual"]
                and (
                    chat["paused_until"] > now.isoformat()
                    or chat["manual_at"] > event["created_at"]
                )
            ):
                reason = "Автоответы чата приостановлены"
            if (
                not reason
                and event.get("created_at", "")
                < (self.setting("replies:activated_at") or now.isoformat())
                and not preview
            ):
                reason = "Событие произошло до включения автоответов магазина"
            if not reason:
                reason = self.reply_frequency(rule, event, now)
            if not reason:
                template = (
                    self.one("SELECT text FROM reply_templates WHERE id=?", (rule["template_id"],))
                    if rule["template_id"]
                    else None
                )
                try:
                    text, values = render(
                        template["text"] if template else rule["text"], event["context"]
                    )
                except ValueError as exc:
                    reason = str(exc)
            if not reason and event["kind"] != "message" and event.get("order_id"):
                digest = hashlib.sha256(text.encode()).hexdigest()
                if self.one(
                    "SELECT id FROM reply_history WHERE chat_id=? AND order_id=? "
                    "AND message_hash=? "
                    "AND status IN ('pending','sending','review','sent') LIMIT 1",
                    (event["chat_id"], event["order_id"], digest),
                ):
                    reason = "Такой ответ по заказу уже отправлен или ожидает проверки"
            if not reason and chosen:
                reason = (
                    "Первым выбрано правило «" + winner + "». "
                    "Порядок: товар → категория → магазин, затем числовой приоритет "
                    "и порядок создания."
                )
            accepted = not reason
            if accepted:
                chosen = True
                winner = rule["name"]
            decisions.append(
                dict(
                    rule_id=rule["id"],
                    rule_name=rule["name"],
                    rule_revision=rule["revision"],
                    matched=accepted,
                    reason=reason or "Условия выполнены",
                    text=text,
                    variables=values,
                    rule=rule,
                )
            )
        return event, decisions

    def reply_frequency(self, rule, event, now, exclude=0):
        rows = self.all(
            "SELECT * FROM reply_history WHERE id<>? "
            "AND status IN ('pending','sending','review','sent') "
            "AND (chat_id=? OR (buyer_key<>'' AND buyer_key=?))",
            (exclude, event["chat_id"], event.get("buyer_id", "")),
        )
        for row in rows:
            if (
                row["chat_id"] == event["chat_id"]
                and (
                    now
                    - datetime.fromisoformat(
                        row["updated_at"] if row["status"] == "sent" else row["created_at"]
                    )
                ).total_seconds()
                < self.reply_settings()["chat_interval"]
            ):
                return "Слишком мало времени после предыдущего ответа"
        relevant = [
            r
            for r in rows
            if r["rule_id"] == rule["id"]
            and (
                r["buyer_key"] == event.get("buyer_id")
                if rule["once"] == "buyer"
                else r["order_id"] == event.get("order_id")
                if rule["once"] == "order"
                else r["chat_id"] == event["chat_id"]
            )
            and (
                rule["once"] != "day"
                or datetime.fromisoformat(r["created_at"]) >= now - timedelta(days=1)
            )
        ]
        if (
            rule["once"] == "order"
            and not event.get("order_id")
            or rule["once"] == "buyer"
            and not event.get("buyer_id")
        ):
            return "Нет подтверждённого покупателя или заказа"
        if relevant and (
            rule["once"] in {"chat", "buyer", "order"} or len(relevant) >= rule["max_replies"]
        ):
            return "Ответ уже был отправлен или ожидает проверки"
        if any(
            (
                now
                - datetime.fromisoformat(
                    r["updated_at"] if r["status"] == "sent" else r["created_at"]
                )
            ).total_seconds()
            < rule["cooldown"]
            for r in relevant
        ):
            return "Ещё не прошёл интервал между ответами правила"
        return ""

    def reply_process_events(self):
        with self.transaction():
            for row in self.all(
                "SELECT * FROM reply_events WHERE processed=0 ORDER BY created_at,id LIMIT 100"
            ):
                event = json.loads(self.vault.decrypt(row["context_cipher"]))
                if event["kind"] == "manual":
                    # Known automation and fulfillment messages must never pause themselves.
                    known = self.one(
                        "SELECT id FROM reply_history WHERE chat_id=? AND message_id=?",
                        (event["chat_id"], event["message_id"]),
                    )
                    known = known or self.one(
                        "SELECT id FROM orders WHERE chat_id=? AND delivery_message_id=?",
                        (event["chat_id"], event["message_id"]),
                    )
                    known = known or self.one(
                        "SELECT b.id FROM bonus_deliveries b JOIN orders o ON o.id=b.order_id "
                        "WHERE o.chat_id=? AND b.message_id=?",
                        (event["chat_id"], event["message_id"]),
                    )
                    # Match pending/review sends by encrypted text fingerprint too: their receipt
                    # may be lost.
                    known = known or self.one(
                        "SELECT id FROM reply_history WHERE chat_id=? AND message_hash=? AND "
                        "status IN ('sending','review')",
                        (event["chat_id"], event.get("text_hash", "")),
                    )
                    if not known:
                        own = self.all(
                            "SELECT delivery_cipher AS cipher FROM orders WHERE chat_id=? AND "
                            "delivery_cipher IS NOT NULL UNION ALL SELECT b.message_cipher AS "
                            "cipher FROM bonus_deliveries b JOIN orders o ON o.id=b.order_id "
                            "WHERE o.chat_id=? AND b.message_cipher IS NOT NULL",
                            (event["chat_id"], event["chat_id"]),
                        )
                        known = any(
                            hashlib.sha256(self.vault.decrypt(r["cipher"]).encode()).hexdigest()
                            == event.get("text_hash")
                            for r in own
                        )
                    if not known and event["created_at"] >= (
                        self.setting("replies:activated_at") or utcnow()
                    ):
                        self._reply_manual(event["chat_id"], event["created_at"])
                else:
                    event, decisions = self.reply_decisions(event)
                    now = utcnow()
                    for decision in decisions:
                        rule = decision["rule"]
                        # Journal relevant candidates, without filling it with unrelated event
                        # kinds.
                        if decision["reason"] == "Другое событие":
                            continue
                        due = (datetime.now(UTC) + timedelta(seconds=rule["delay"])).isoformat()
                        text = decision["text"]
                        self.db.execute(
                            "INSERT OR IGNORE INTO "
                            "reply_history(event_id,rule_id,rule_name,rule_revision,chat_id,buyer_key,order_id,kind,status,reason,message_cipher,message_hash,due_at,created_at,updated_at)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                row["id"],
                                rule["id"],
                                rule["name"],
                                rule["revision"],
                                event["chat_id"],
                                event.get("buyer_id", ""),
                                event.get("order_id", ""),
                                event["kind"],
                                "pending" if decision["matched"] else "skipped",
                                decision["reason"],
                                self.vault.encrypt(text) if text else None,
                                hashlib.sha256(text.encode()).hexdigest() if text else None,
                                due,
                                now,
                                now,
                            ),
                        )
                        if decision["matched"] and rule["attention"]:
                            self.db.execute(
                                "INSERT OR IGNORE INTO reply_chats(chat_id) VALUES (?)",
                                (event["chat_id"],),
                            )
                            self.db.execute(
                                "UPDATE reply_chats SET needs_attention=1 WHERE chat_id=?",
                                (event["chat_id"],),
                            )
                            self.notify(
                                f"reply-help:{row['id']}",
                                "💬 Покупателю требуется помощь. Откройте раздел «Сообщения».",
                            )
                self.db.execute("UPDATE reply_events SET processed=1 WHERE id=?", (row["id"],))

    def reply_pending(self):
        return self.all(
            "SELECT h.* FROM reply_history h WHERE h.status IN ('pending','sending','review') "
            "AND h.review_checks<5 AND h.due_at<=? AND NOT EXISTS "
            "(SELECT 1 FROM reply_history blocked WHERE blocked.chat_id=h.chat_id "
            "AND blocked.id<>h.id AND blocked.status IN ('sending','review') "
            "AND h.status='pending') ORDER BY h.id LIMIT 100",
            (utcnow(),),
        )

    def reply_before_send(self, history_id, baseline):
        with self.transaction():
            row = self.one(
                "SELECT * FROM reply_history WHERE id=? AND status='pending'", (history_id,)
            )
            if not row:
                return False
            event_row = self.one("SELECT * FROM reply_events WHERE id=?", (row["event_id"],))
            event = self.reply_enrich(json.loads(self.vault.decrypt(event_row["context_cipher"])))
            rule = next((r for r in self.reply_rules() if r["id"] == row["rule_id"]), None)
            chat, settings = self.reply_chat(row["chat_id"]), self.reply_settings()
            reason = ""
            if not rule or rule["revision"] != row["rule_revision"] or not settings["enabled"]:
                reason = "Настройки автоответов изменены"
            elif (
                chat["paused"]
                or rule["pause_on_manual"]
                and (chat["paused_until"] > utcnow() or chat["manual_at"] > event["created_at"])
            ):
                reason = "Сотрудник ответил или приостановил автоответы"
            elif self.one(
                "SELECT id FROM orders WHERE chat_id=? "
                "AND state IN ('sending','uncertain') LIMIT 1",
                (row["chat_id"],),
            ):
                reason = "В чате проверяется результат выдачи товара"
            else:
                reason = match(rule, event, settings, datetime.now(UTC))
                reason = reason or self.reply_frequency(rule, event, datetime.now(UTC), history_id)
            if self.one(
                "SELECT id FROM reply_history WHERE chat_id=? AND id<>? AND status IN "
                "('sending','review')",
                (row["chat_id"], history_id),
            ):
                return False
            if reason:
                self.db.execute(
                    "UPDATE reply_history SET status='skipped',reason=?,updated_at=? WHERE id=?",
                    (reason, utcnow(), history_id),
                )
                return False
            self.db.execute(
                "UPDATE reply_history SET status='sending',baseline=?,updated_at=? WHERE id=? "
                "AND status='pending'",
                (json.dumps(baseline), utcnow(), history_id),
            )
            return True

    def _reply_review_alert(self, history_id):
        row = self.one(
            "SELECT chat_id,review_checks FROM reply_history WHERE id=? AND status='review'",
            (history_id,),
        )
        if row and row["review_checks"] == 5:
            self.notify(
                f"reply-review:{history_id}",
                "⚠️ Не удалось подтвердить отправку автоответа. "
                "Проверьте переписку в Vendora и завершите проверку вручную.",
            )

    def reply_result(self, history_id, status, *, message_id=None, reason=""):
        if status not in {"sent", "review", "error"}:
            raise ValueError("Неверный результат отправки.")
        with self.transaction():
            self.db.execute(
                "UPDATE reply_history SET status=?,message_id=?,reason=?,updated_at=?,"
                "review_checks=review_checks+? WHERE id=? AND status IN ('sending','review')",
                (status, message_id, reason, utcnow(), int(status == "review"), history_id),
            )
            if status == "review":
                self.db.execute(
                    "UPDATE reply_history SET due_at=? WHERE id=? AND status='review'",
                    ((datetime.now(UTC) + timedelta(seconds=60)).isoformat(), history_id),
                )
                self._reply_review_alert(history_id)

    def reply_defer_check(self, history_id):
        with self.transaction():
            self.db.execute(
                "UPDATE reply_history SET due_at=?,"
                "status=CASE WHEN status='sending' THEN 'review' ELSE status END,"
                "review_checks=review_checks+"
                "CASE WHEN status IN ('sending','review') THEN 1 ELSE 0 END,"
                "reason=CASE WHEN status='pending' "
                "THEN 'История Playerok недоступна. Повторная проверка позже.' "
                "ELSE 'История Playerok недоступна. Автоматический повтор отправки отключён.' END "
                "WHERE id=?",
                ((datetime.now(UTC) + timedelta(seconds=30)).isoformat(), history_id),
            )
            self._reply_review_alert(history_id)

    def reply_cleanup(self):
        """Compact old audit payloads without losing replay and frequency markers."""
        now = datetime.now(UTC)
        last = self.setting("replies:last_cleanup")
        if last and now - datetime.fromisoformat(last) < timedelta(days=1):
            return
        cutoff = (now - timedelta(days=90)).isoformat()
        with self.transaction():
            removed = self.db.execute(
                "DELETE FROM reply_history WHERE id IN (SELECT id FROM reply_history "
                "WHERE status IN ('skipped','error') AND created_at<? "
                "ORDER BY id LIMIT 500)",
                (cutoff,),
            ).rowcount
            compacted = self.db.execute(
                "UPDATE reply_history SET message_cipher=NULL,baseline=NULL "
                "WHERE id IN (SELECT id FROM reply_history WHERE status='sent' "
                "AND created_at<? AND (message_cipher IS NOT NULL OR baseline IS NOT NULL) "
                "ORDER BY id LIMIT 500)",
                (cutoff,),
            ).rowcount
            events = self.db.execute(
                "UPDATE reply_events SET context_cipher='' WHERE id IN "
                "(SELECT id FROM reply_events WHERE processed=1 AND created_at<? "
                "AND context_cipher<>'' AND NOT EXISTS (SELECT 1 FROM reply_history h "
                "WHERE h.event_id=reply_events.id AND h.status IN ('pending','sending','review')) "
                "ORDER BY id LIMIT 500)",
                (cutoff,),
            ).rowcount
            if not (removed or compacted or events):
                self.setting("replies:last_cleanup", now.isoformat())

    def reply_resolve(self, history_id, actor):
        with self.transaction():
            row = self.one("SELECT * FROM reply_history WHERE id=?", (history_id,))
            if not row or row["status"] != "review":
                raise ValueError("Проверьте актуальное состояние отправки.")
            self.db.execute(
                "UPDATE reply_history SET status='skipped',reason=?,updated_at=? WHERE id=?",
                ("Сотрудник проверил переписку. Повтор отменён.", utcnow(), history_id),
            )
            self.audit(actor, "reply.resolve", str(history_id))

    def reply_history(self, before=2**63 - 1):
        return self.all(
            "SELECT "
            "id,rule_id,rule_name,chat_id,kind,status,reason,created_at,updated_at,message_id "
            "FROM reply_history WHERE id<? ORDER BY id DESC LIMIT 100",
            (before,),
        )

    def reply_stats(self):
        return {
            row["status"]: row["n"]
            for row in self.all("SELECT status,COUNT(*) AS n FROM reply_history GROUP BY status")
        }

    def reply_annotations(self, target, message_ids):
        ids = list(dict.fromkeys(message_ids))
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        return {
            row["message_id"]: row["rule_name"]
            for row in self.all(
                "SELECT message_id,rule_name FROM reply_history WHERE chat_id=? AND "
                f"status='sent' AND message_id IN ({placeholders})",
                (target, *ids),
            )
        }
