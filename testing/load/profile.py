"""Нагрузочный профиль из README. Запуск на отдельной БД через check-stack.sh."""
import asyncio
from collections import Counter
from datetime import datetime, timezone
from math import ceil
import os
from pathlib import Path
import random
from time import perf_counter
from uuid import uuid4

import httpx

# На 20 условных сессий; один цикл воспроизводит все пять операций.
MIX = {"catalog": 60, "card": 100, "quote": 2, "login": 10, "order": 1}
TARGET_MS = {"catalog": 300, "card": 200, "quote": 1000, "login": 400, "order": 500}
PATHS = {"catalog": "GET /goods", "card": "GET /goods/{id}", "quote": "GET /delivery/quote",
         "login": "POST /login", "order": "POST /orders"}
QUOTE = {"address": "Санкт-Петербург, Невский проспект 1", "weight_category": "light"}
# 86 500 запросов в сутки и тот же профиль при десятикратном росте.
BASE_RPS = 86500 / 86400
FULL = [("Базовый", BASE_RPS, 1), ("Десятикратный", 10 * BASE_RPS, 10)]
SMOKE = [("Проверка сценария CI", 10 * BASE_RPS, 1)]


async def prepare(client):
    credentials = {"email": f"load-{uuid4().hex}@example.test", "password": "flower-test123"}
    user = await client.post("register", json={**credentials, "name": "Проверка"})
    user.raise_for_status()
    catalog = await client.get("goods")
    catalog.raise_for_status()
    products = catalog.json()["items"]
    if not products:
        raise ValueError("Каталог пуст после миграций")
    return credentials, {"Authorization": "Bearer " + user.json()["access_token"]}, products


async def request(client, setup, operation, index):
    credentials, headers, products = setup
    product = products[index % len(products)]
    if operation == "catalog":
        response = await client.get("goods", params={"sort": "price_asc", "category": "birthday"})
    elif operation == "card":
        response = await client.get("goods/" + product["id"])
    elif operation == "quote":
        response = await client.get("delivery/quote", params=QUOTE)
    elif operation == "login":
        response = await client.post("login", json=credentials)
    else:
        response = await client.post("orders", headers=headers, json={
            "items": [{"product_id": product["id"], "quantity": 1}], "delivery_type": "pickup"})

    expected = 201 if operation == "order" else 200
    if response.status_code != expected:
        raise ValueError(f"HTTP {response.status_code}")
    data = response.json()
    if operation == "catalog":
        items = data["items"]
        valid = len(items) == data["total"] > 0 and all(p["category"] == "birthday" for p in items)
    elif operation == "card":
        valid = data["id"] == product["id"]
    elif operation == "quote":
        valid = data["source"] == "cache" and float(data["cost"]) > 0
    elif operation == "login":
        valid = bool(data["access_token"]) and data["user"]["email"] == credentials["email"]
    else:
        valid = bool(data["id"]) and data["status"] == "created" and data["items"][0]["product_id"] == product["id"]
    if not valid:
        raise ValueError("Ответ не соответствует сценарию")


async def phase(client, setup, name, rate, cycles, enforce_sla):
    # Прогреваем именно этот ключ перед каждой фазой (TTL начинается при первом промахе).
    warm = await client.get("delivery/quote", params=QUOTE)
    warm.raise_for_status()
    rng = random.Random(42)
    schedule = []
    for _ in range(cycles):
        block = [op for op, count in MIX.items() for _ in range(count)]
        rng.shuffle(block)
        schedule.extend(block)

    durations = {op: [] for op in MIX}
    errors = {op: Counter() for op in MIX}
    peak_lag = 0.0

    async def sample(op, index, due):
        nonlocal peak_lag
        started = perf_counter()
        peak_lag = max(peak_lag, started - due)
        try:
            await request(client, setup, op, index)
        except (httpx.HTTPError, KeyError, TypeError, IndexError, ValueError) as exc:
            errors[op][str(exc) or type(exc).__name__] += 1
        finally:
            durations[op].append((perf_counter() - started) * 1000)

    start = perf_counter()
    tasks = []
    for index, op in enumerate(schedule):
        due = start + index / rate
        await asyncio.sleep(max(0, due - perf_counter()))
        tasks.append(asyncio.create_task(sample(op, index, due)))
    await asyncio.gather(*tasks)
    await asyncio.sleep(max(0, start + len(schedule) / rate - perf_counter()))
    elapsed = perf_counter() - start
    achieved = len(schedule) / elapsed
    schedule_ok = achieved >= 0.95 * rate and peak_lag <= 1 / rate
    passed = schedule_ok if enforce_sla else True
    rows = [f"### {name}", "", f"{len(schedule)} запросов за {elapsed:.1f} с. "
            f"План {rate:.3f} запр/с, фактически {achieved:.3f}. "
            f"Максимальное опоздание старта запроса {peak_lag * 1000:.1f} мс.", "",
            "| Операция | Запросы | Ошибки | p95, мс | Цель p95, мс | Итог |",
            "|---|---:|---:|---:|---:|---|"]
    for op, samples in durations.items():
        p95 = sorted(samples)[ceil(len(samples) * 0.95) - 1]
        failed = sum(errors[op].values())
        ok = failed == 0 and p95 < TARGET_MS[op]
        passed &= (ok if enforce_sla else failed == 0)
        rows.append(f"| {PATHS[op]} | {len(samples)} | {failed} | {p95:.2f} | < {TARGET_MS[op]} | "
                    f"{'PASS' if ok else 'FAIL'} |")
    for op, causes in errors.items():
        for cause, count in causes.items():
            rows.append(f"\n{PATHS[op]} — {cause} ({count}).")
    rows.append(f"\nРасписание подачи нагрузки — {'PASS' if schedule_ok else 'FAIL'}.")
    if not enforce_sla:
        rows.append("В режиме smoke итог определяется корректностью всех ответов. Столбец «Итог» учитывает и p95.")
    rows += ["", f"**Итог фазы — {'PASS' if passed else 'FAIL'}.**", ""]
    return rows, passed


async def main():
    profile = os.environ.get("LOAD_PROFILE", "full")
    phases = {"full": FULL, "smoke": SMOKE}[profile]
    target = os.environ.get("API_URL", "http://frontend:8080/api/")
    report = Path(os.environ.get("REPORT_DIR", "/reports")) / "load.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    environment = os.getenv("STAND_DESCRIPTION", "Docker Compose, nginx, FastAPI, PostgreSQL 16, mock-доставка")
    lines = ["# Результат нагрузочного теста", "", f"Начало (UTC) — {datetime.now(timezone.utc).isoformat()}.",
             f"Профиль — {profile}. Ревизия до локальных изменений — {os.getenv('SOURCE_REVISION', 'unknown')}.",
             f"Стенд — {environment}.", f"Точка входа — {target}.", ""]
    passed = True
    try:
        async with httpx.AsyncClient(base_url=target, timeout=8, trust_env=False) as client:
            setup = await prepare(client)
            for name, rate, cycles in phases:
                rows, ok = await phase(client, setup, name, rate, cycles, profile == "full")
                passed &= ok
                lines.extend(rows)
    except Exception as exc:
        lines.append(f"Прогон прерван ({type(exc).__name__}): {exc}")
        passed = False
    lines.append(f"\n**Общий результат — {'PASS' if passed else 'FAIL'}.**")
    output = "\n".join(lines) + "\n"
    report.write_text(output, encoding="utf-8")
    print(output)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
