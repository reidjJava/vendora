"""Grafana dashboard contracts and privacy-safe business health logging."""

import json
import logging
import re
from pathlib import Path

import pytest

from .conftest import stocked

DASHBOARDS = Path(__file__).resolve().parents[1] / "deploy/observability/grafana/dashboards"


def _dashboard(name):
    return json.loads((DASHBOARDS / name).read_text(encoding="utf-8"))


def test_grafana_dashboards_have_unique_panels_and_no_layout_overlap():
    dashboards = [
        _dashboard("vendora.json"),
        _dashboard("vendora-logs.json"),
        _dashboard("vendora-endpoints.json"),
    ]
    assert len({dashboard["uid"] for dashboard in dashboards}) == 3
    for dashboard in dashboards:
        assert dashboard["refresh"] == "1m"
        assert len(dashboard["panels"]) >= 10
        assert len({panel["id"] for panel in dashboard["panels"]}) == len(dashboard["panels"])
        rectangles = []
        for panel in dashboard["panels"]:
            area = panel["gridPos"]
            assert 0 <= area["x"] < 24
            assert 1 <= area["w"] <= 24 - area["x"]
            assert area["y"] >= 0 and area["h"] >= 1
            for other in rectangles:
                assert (
                    area["x"] + area["w"] <= other["x"]
                    or other["x"] + other["w"] <= area["x"]
                    or area["y"] + area["h"] <= other["y"]
                    or other["y"] + other["h"] <= area["y"]
                ), f"Overlapping Grafana panels in {dashboard['uid']}"
            rectangles.append(area)


def test_dashboard_queries_do_not_count_keywords_as_log_severity():
    overview = _dashboard("vendora.json")
    explorer = _dashboard("vendora-logs.json")
    api_failures = _dashboard("vendora-endpoints.json")
    assert api_failures["uid"] == "vendora-endpoints"
    assert overview["uid"] == "vendora-ops"  # Preserve existing URL.
    titles = {panel["title"] for panel in overview["panels"]}
    assert {"Неопределённые выдачи", "Оплаченные без выдачи", "Диск / · свободно"} <= titles
    for dashboard in (overview, explorer, api_failures):
        for panel in dashboard["panels"]:
            if panel["type"] == "text":
                continue
            assert panel["targets"], panel["title"]
            for target in panel["targets"]:
                expression = target["expr"]
                assert "(error|warning|exception|timeout|failed|429)" not in expression
                assert target["queryType"] in {"instant", "range"}
    assert any(
        "vendora_health " in target["expr"]
        for panel in overview["panels"]
        for target in panel.get("targets", [])
    )
    assert "Журнал событий" in explorer["title"]


async def test_playerok_health_line_is_numeric_and_contains_no_credentials(shop, caplog):
    store, _, service = shop
    await stocked(shop, values=["private-login:private-password"])
    with caplog.at_level(logging.INFO, logger="shopbot.playerok.service"):
        result = await service.monitor_tick()
    lines = [
        record.message
        for record in caplog.records
        if record.name == "shopbot.playerok.service"
        and record.message.startswith("vendora_health ")
    ]
    assert len(lines) == 1
    log = lines[0]
    assert f"shop_id={service.store.store_id}" in log
    assert f"pending_paid={result['pending_paid_count']}" in log
    assert f"uncertain={result['uncertain_count']}" in log
    assert f"unfulfilled_paid={result['unfulfilled_paid_count']}" in log
    assert "oldest_pending_seconds=" in log
    assert "poll_lag_seconds=" in log
    assert "errors_429_10m=" in log
    assert "network_errors_10m=" in log
    assert "private-login" not in log
    assert "private-password" not in log


def test_failed_api_dashboard_groups_only_sanitized_endpoint_and_exception_fields():
    dashboard = _dashboard("vendora-endpoints.json")
    expressions = [
        target["expr"] for panel in dashboard["panels"] for target in panel.get("targets", [])
    ]
    joined = "\n".join(expressions)
    assert "vendora_api_error " in joined
    assert "vendora_http_error " in joined
    assert "error_type" in joined and "status" in joined
    assert "route" in joined and "endpoint" in joined
    assert "operation" in joined and "method" in joined
    assert "topk(" in joined
    assert "query=" not in joined
    assert "token" not in joined.lower()
    assert any(panel["type"] == "bargauge" for panel in dashboard["panels"])
    assert "/d/vendora-endpoints" in str(_dashboard("vendora.json")["links"])


async def test_new_dashboard_queries_extract_real_fulfillment_and_reconcile_events(
    shop, monkeypatch, caplog
):
    _, market, service = shop
    await_product, sale = await stocked(shop, values=["private-login:private-password"])
    original = market.send_delivery

    async def lose_ack(current, text):
        await original(current, text)
        raise TimeoutError("private exception")

    monkeypatch.setattr(market, "send_delivery", lose_ack)
    with caplog.at_level(logging.INFO):
        with pytest.raises(TimeoutError):
            await service.process(sale.id)
        await service.process(sale.id)
        await service.monitor_tick()
    lines = [record.message for record in caplog.records]
    for panel in _dashboard("vendora.json")["panels"]:
        if panel["id"] < 26:
            continue
        expression = panel["targets"][0]["expr"]
        event = expression.split('|= "', 1)[1].split('"', 1)[0]
        pattern = expression.split('| regexp "', 1)[1].split('"', 1)[0]
        samples = [line for line in lines if line.startswith(event)]
        assert samples, panel["title"]
        for line in samples:
            match = re.search(pattern, line)
            assert match and match["shop_id"].isdigit()
            if "metric" in match.groupdict():
                assert float(match["metric"]) >= 0
            assert sale.id not in line and sale.chat_id not in line
            assert "private" not in line
        assert "deal_id" not in expression and "chat_id" not in expression
