import csv
import io
import json
import re
from dataclasses import dataclass
from string import Formatter
from urllib.parse import urlsplit

DEFAULT_TEMPLATE = "Спасибо за покупку!\nТовар: {product}\n\n{payload}"
MAX_DELIVERY = 3500
MAX_TEMPLATE = 3500
PLAYEROK_MESSAGE_LIMIT = 1000
COMMON_FIELDS = {"product", "title", "payload", "instructions", "buyer", "order_id"}
LEGACY_ACCOUNT_SCHEMA = {
    "fields": ["email", "account_pass", "email_pass"],
    "format": "delimited",
    "delimiter": "auto",
}


def delivery_parts(text: str) -> list[str]:
    """Fit Playerok messages, keeping paragraphs and Unicode characters intact."""
    parts = []
    remaining = text.strip()
    while remaining:
        size, end = 0, 0
        for char in remaining:
            width = 2 if ord(char) > 0xFFFF else 1
            if size + width > PLAYEROK_MESSAGE_LIMIT:
                break
            size += width
            end += 1
        if end < len(remaining):
            boundary = remaining.rfind("\n", 0, end + 1)
            if boundary < end // 2:
                boundary = remaining.rfind(" ", 0, end + 1)
            if boundary >= end // 2:
                end = boundary
        part = remaining[:end].strip()
        if part:
            parts.append(part)
        remaining = remaining[end:].lstrip()
    return parts


def legacy_schema(template: str, kind: str) -> dict:
    """Migration compatibility for templates saved before configurable fields existed."""
    if kind == "account" and any(
        "{" + field + "}" in template for field in LEGACY_ACCOUNT_SCHEMA["fields"]
    ):
        return LEGACY_ACCOUNT_SCHEMA.copy()
    return {}


def validate_schema(schema: dict) -> dict:
    if not isinstance(schema, dict):
        raise ValueError("Настройки полей должны быть объектом")
    if not schema:
        return {}
    fields = schema.get("fields")
    if (
        not isinstance(fields, list)
        or not 1 <= len(fields) <= 16
        or any(
            not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", name)
            for name in fields
        )
    ):
        raise ValueError("Укажите 1–16 полей: латинские строчные буквы, цифры и подчёркивание")
    if len(set(fields)) != len(fields) or set(fields) & COMMON_FIELDS:
        raise ValueError("Имена полей должны быть уникальны и не совпадать со стандартными полями")
    mode = schema.get("format")
    if not isinstance(mode, str) or mode not in {"delimited", "json"}:
        raise ValueError("Формат данных: разделитель или JSON")
    if set(schema) - {"fields", "format", "delimiter"}:
        raise ValueError("Неизвестная настройка полей")
    result = {"fields": fields.copy(), "format": mode}
    if mode == "delimited":
        delimiter = schema.get("delimiter")
        if not isinstance(delimiter, str) or delimiter not in {"|", ":", ";", ",", "\t", "auto"}:
            raise ValueError("Разделитель: |, :, ;, запятая или tab")
        result["delimiter"] = delimiter
    elif "delimiter" in schema:
        raise ValueError("Для JSON разделитель не нужен")
    return result


def delivery_schema(product: dict) -> dict:
    value = product.get("delivery_schema") or "{}"
    try:
        return validate_schema(json.loads(value) if isinstance(value, str) else value)
    except (ValueError, TypeError) as exc:
        raise ValueError("Проверьте настройки полей выдачи товара") from exc


def parse_schema_form(value: str) -> dict:
    if value.strip() == "-":
        return {}
    lines = value.strip().splitlines()
    if len(lines) != 2:
        raise ValueError("Первая строка: имена полей через запятую. Вторая: разделитель или json")
    fields = [name.strip() for name in lines[0].split(",")]
    mode = lines[1].strip()
    schema = {"fields": fields, "format": "json" if mode == "json" else "delimited"}
    if mode != "json":
        schema["delimiter"] = "\t" if mode == "tab" else mode
        if mode == "auto":
            raise ValueError("Выберите явный разделитель данных")
    return validate_schema(schema)


def schema_description(product: dict) -> str:
    schema = delivery_schema(product)
    if not schema:
        return "строка целиком: {payload}"
    variables = ", ".join("{" + name + "}" for name in schema["fields"])
    mode = (
        "JSON"
        if schema["format"] == "json"
        else (
            "разделитель "
            + {"\t": "tab", "auto": ": или |"}.get(schema["delimiter"], schema["delimiter"])
        )
    )
    return f"{variables}; {mode}"


def delivery_text(product: dict) -> str:
    """Inline legacy instructions as literal text without reinterpreting their braces."""
    parts = []
    try:
        for literal, name, spec, conversion in Formatter().parse(product["template"]):
            parts.append(literal.replace("{", "{{").replace("}", "}}"))
            if name == "instructions" and not spec and not conversion:
                parts.append(
                    (product.get("instructions") or "").replace("{", "{{").replace("}", "}}")
                )
            elif name is not None:
                parts.append(
                    "{"
                    + name
                    + (f"!{conversion}" if conversion else "")
                    + (f":{spec}" if spec else "")
                    + "}"
                )
    except ValueError:
        # Let the owner open and repair an already malformed legacy template.
        return product["template"]
    return "".join(parts)


def validate_template(
    template: str, kind: str | None = None, schema: dict | None = None
) -> set[str]:
    schema = validate_schema(schema or {})
    custom = set(schema.get("fields", []))
    allowed = COMMON_FIELDS | custom
    fields = set()
    if len(template) > MAX_TEMPLATE:
        raise ValueError(f"Текст выдачи длиннее {MAX_TEMPLATE} символов")
    for _, name, spec, conversion in Formatter().parse(template):
        if name is not None and (name not in allowed or spec or conversion):
            raise ValueError(
                "Используйте стандартные поля или поля, заданные в «Поля выдачи». "
                "Доступно: " + ", ".join("{" + field + "}" for field in sorted(allowed))
            )
        if name is not None:
            fields.add(name)
    if "payload" not in fields and not fields & custom:
        raise ValueError("Добавьте {payload} или хотя бы одно настроенное поле данных товара")
    return fields


def validate_payload(value: str) -> str:
    value = value.strip()
    if not value or len(value) > 1500:
        raise ValueError("Данные товара: от 1 до 1500 символов")
    return value


def validate_download_url(url: str):
    parsed = urlsplit(url.strip())
    if parsed.scheme != "https" or not parsed.hostname or parsed.username:
        raise ValueError("Для программы первое значение должно быть HTTPS-ссылкой скачивания")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Повторяющееся поле JSON")
        result[key] = value
    return result


def validate_delivery_payload(product: dict, payload: str) -> dict[str, str]:
    schema = delivery_schema(product)
    validate_template(product["template"], product["kind"], schema)
    payload = validate_payload(payload)
    if not schema:
        if product["kind"] == "link":
            validate_download_url(payload.splitlines()[0])
        return {}
    names = schema["fields"]
    try:
        if schema["format"] == "json":
            values = json.loads(payload, object_pairs_hook=_unique_object)
            if not isinstance(values, dict) or set(values) != set(names):
                raise ValueError("Поля JSON не совпадают с настройками")
        else:
            delimiter = schema["delimiter"]
            if delimiter == "auto":
                delimiter = "|" if payload.count("|") == 2 else ":"
            row = next(csv.reader([payload], delimiter=delimiter, strict=True))
            if len(row) != len(names):
                raise ValueError("Неверное количество полей")
            values = dict(zip(names, row, strict=True))
            if schema["delimiter"] == "auto":
                values = {name: value.strip() for name, value in values.items()}
        if any(not isinstance(v, str) or not v.strip() for v in values.values()):
            raise ValueError("Каждое поле должно быть непустой строкой")
    except (ValueError, TypeError, csv.Error, StopIteration) as exc:
        raise ValueError(
            "Данные не соответствуют «Поля выдачи». Ожидается: " + ", ".join(names)
        ) from exc
    if product["kind"] == "link":
        validate_download_url(values[names[0]])
    return values


@dataclass(frozen=True)
class DeliveryKind:
    code: str
    label: str
    unique_stock: bool

    def validate(self, value: str) -> str:
        value = validate_payload(value)
        if not self.unique_stock:
            validate_download_url(value.splitlines()[0])
        return value


KINDS = {
    "account": DeliveryKind("account", "Аккаунт / уникальный ключ", True),
    "link": DeliveryKind("link", "Программа / ссылка", False),
}


def render_delivery(product: dict, payload: str, buyer: str, deal_id: str) -> str:
    values = validate_delivery_payload(product, payload)
    body = (
        product["template"]
        .format(
            product=product["name"],
            title=product["name"],
            payload=payload,
            instructions=product["instructions"],
            buyer=buyer,
            order_id=deal_id,
            **values,
        )
        .strip()
    )
    if len(body) > MAX_DELIVERY:
        raise ValueError("Готовая выдача длиннее 3500 символов; сократите текст выдачи")
    return body


def _preview_value(name: str) -> str:
    words = set(name.split("_"))
    if words & {"password", "pass", "pwd"}:
        return "MailDemo!739" if words & {"email", "mail"} else "AccountDemo!482"
    if words & {"email", "mail"}:
        return "player@example.com"
    if words & {"login", "username", "user"}:
        return "demo_player"
    if words & {"url", "link"}:
        return "https://example.com/download/program.zip"
    if words & {"key", "code", "license"}:
        return "DEMO-1234-ABCD-5678"
    return f"Пример значения для {name}"


def preview_delivery(product: dict, payload: str | None = None) -> str:
    if payload is not None:
        return render_delivery(product, payload, "Алексей", "DEMO-12345")
    schema = delivery_schema(product)
    if schema:
        values = {name: _preview_value(name) for name in schema["fields"]}
        if product["kind"] == "link":
            values[schema["fields"][0]] = "https://example.com/download/program.zip"
        if schema["format"] == "json":
            payload = json.dumps(values, ensure_ascii=False)
        else:
            buffer = io.StringIO()
            delimiter = ":" if schema["delimiter"] == "auto" else schema["delimiter"]
            csv.writer(buffer, delimiter=delimiter).writerow(values.values())
            payload = buffer.getvalue().rstrip("\r\n")
    else:
        payload = (
            "DEMO-1234-ABCD-5678"
            if product["kind"] == "account"
            else ("https://example.com/download/program.zip")
        )
    return render_delivery(product, payload, "Алексей", "DEMO-12345")
