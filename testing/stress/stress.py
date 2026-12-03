"""Ступенчатый тест смешанного профиля в изолированной сети Compose."""
import asyncio
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from math import ceil
import os
from pathlib import Path
import random
from time import perf_counter

import httpx
from flower_profile import MIX, PATHS, QUOTE, TARGET_MS, prepare, request

RATES = (5, 10, 20, 40, 80, 160, 320)
WINDOW = 30
DEADLINE = 5
MAX_PENDING = 512
BASE_URL = "http://frontend:8080/api/"


@dataclass
class Stage:
    rate: int
    planned: int
    elapsed: float = 0
    missed: int = 0
    results: Counter = field(default_factory=Counter)
    details: Counter = field(default_factory=Counter)
    times: dict = field(default_factory=lambda: defaultdict(list))

    @property
    def failures(self):
        return self.results["timeout"] + self.results["5xx"] + self.results["network"]

    @property
    def sent(self):
        return sum(self.results.values())

    @property
    def verdict(self):
        if self.missed > self.planned * 0.05 or self.results["pool"]:
            return "Предел генератора"
        if self.results["invalid"]:
            return "Ошибка сценария"
        if self.failures * 100 >= self.sent:
            return "Отказ"
        return "Ниже порога отказа"

    def slow_operations(self):
        slow = []
        for op, samples in self.times.items():
            value = sorted(samples)[ceil(len(samples) * 0.95) - 1]
            if value >= TARGET_MS[op]:
                slow.append(f"{PATHS[op]} — {value:.0f} мс (n={len(samples)})")
        return slow


async def sample(client, setup, stage, op, index):
    start = perf_counter()
    result = "ok"
    try:
        await asyncio.wait_for(request(client, setup, op, index), timeout=DEADLINE)
    except httpx.PoolTimeout:
        result = "pool"
    except (asyncio.TimeoutError, httpx.TimeoutException):
        result = "timeout"
    except httpx.TransportError as exc:
        result = "network"
        stage.details[type(exc).__name__] += 1
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        message = str(exc)
        result = "5xx" if message.startswith("HTTP 5") else "invalid"
        stage.details[message] += 1
    else:
        stage.times[op].append((perf_counter() - start) * 1000)
    stage.results[result] += 1


async def measure(client, setup, rate):
    block = [op for op, count in MIX.items() for _ in range(count)]
    blocks = ceil(WINDOW * rate / len(block))
    stage = Stage(rate, len(block) * blocks)
    rng = random.Random(42)
    pending = set()
    start = perf_counter()
    for cycle in range(blocks):
        rng.shuffle(block)
        for offset, op in enumerate(block):
            index = cycle * len(block) + offset
            due = start + index / rate
            await asyncio.sleep(max(0, due - perf_counter()))
            # Пропускаем запоздавшие старты, чтобы не создавать искусственные всплески.
            if perf_counter() - due > 1 / rate or len(pending) >= MAX_PENDING:
                stage.missed += 1
                continue
            task = asyncio.create_task(sample(client, setup, stage, op, index))
            pending.add(task)
            task.add_done_callback(pending.discard)
    await asyncio.gather(*pending)
    await asyncio.sleep(max(0, start + stage.planned / rate - perf_counter()))
    stage.elapsed = perf_counter() - start
    if stage.sent + stage.missed != stage.planned:
        raise RuntimeError("Неполная статистика генератора")
    return stage


async def ready(client):
    for _ in range(10):
        try:
            if (await client.get("health/db", timeout=2)).status_code == 200:
                return
        except httpx.TransportError:
            pass
        await asyncio.sleep(2)
    raise RuntimeError("После паузы стенд не ответил на /health/db")


async def search(probe):
    low = None
    high = None

    async def confirm(rate):
        # Одинаковая процедура для устойчивой и отказавшей ступени.
        first = await probe(rate)
        if first not in ("Отказ", "Ниже порога отказа"):
            return first
        second = await probe(rate)
        if first != second:
            return f"Расходящиеся повторы ({first} / {second})"
        return first

    async def classify(rate):
        nonlocal low, high
        verdict = await confirm(rate)
        if verdict == "Отказ":
            high = rate
        elif verdict == "Ниже порога отказа":
            low = rate
        else:
            return f"{rate} запр/с — {verdict}."
        return ""

    for rate in RATES:
        issue = await classify(rate)
        if issue or high is not None:
            break
    if not issue and high == RATES[0] and low is None:
        issue = await classify(1)
    if not issue and low is not None and high is not None and high - low > 1:
        issue = await classify((low + high) // 2)
    if high is None:
        text = "Верхняя граница отказа не установлена."
    else:
        text = f"Минимальная проверенная нагрузка с подтверждённым отказом — {high} запр/с."
    if low is not None:
        text += f" Максимальная подтверждённая ступень ниже критерия отказа — {low} запр/с."
    if issue:
        text += f" Эксперимент ограничен: {issue}"
    return text


def save(stages, started, environment, conclusion):
    text = ["# Нагрузочный тест до отказа", "", f"Начало (UTC) — {started}.",
            f"Коммит — `{os.getenv('SOURCE_REVISION', 'unknown')}`.", "",
            "Стенд — nginx → FastAPI → PostgreSQL 16, доставка mock. Генератор и сервер работают на одной машине.",
            "", "```text", environment.strip(), "```", "",
            "Профиль — каталог / карточки / расчёт доставки / вход / заказ в пропорции 60/100/2/10/1. "
            "Окно подачи ≥30 с, между замерами пауза 10 с и проверка доступности БД. "
            "Критерий отказа — ≥1% ответов HTTP 5xx, таймаутов (5 с) или транспортных ошибок "
            "среди отправленных запросов в каждом из двух повторов. Пропуск более 5% запланированных "
            "стартов или исчерпание клиентского пула делает измерение непригодным для вывода о сервере.",
            "", "| План, запр/с | Запланировано | Отправлено | Пропуски | Успешно, запр/с¹ | 5xx | Таймауты | Сеть | Прочие² | Доля отказов | Оценка |",
            "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for s in stages:
        percent = f"{100*s.failures/s.sent:.2f}%" if s.sent else "—"
        text.append(f"| {s.rate} | {s.planned} | {s.sent} | {s.missed} | {s.results['ok']/s.elapsed:.2f} | "
                    f"{s.results['5xx']} | {s.results['timeout']} | {s.results['network']} | "
                    f"{s.results['invalid']+s.results['pool']} | {percent} | {s.verdict} |")
    text += ["", "¹ С учётом времени ожидания последних ответов. ² Ошибки проверки ответа или пула клиента.",
             "", "### Время ответа", "", "p95 рассчитан по успешным запросам каждой операции. Превышения целей из README:"]
    for i, s in enumerate(stages, 1):
        slow = ", ".join(s.slow_operations()) or "превышений среди полученных успешных ответов нет"
        text.append(f"- Замер {i}, {s.rate} запр/с — {slow}.")
        if s.details:
            text.append("  Подробности: " + ", ".join(f"{k} ×{v}" for k, v in s.details.items()))
    text += ["", "### Вывод", "", conclusion, ""]
    for file in (Path("/reports/stress-result.md"), Path("/results/stress-result.md")):
        tmp = file.with_suffix(".tmp")
        tmp.write_text("\n".join(text), encoding="utf-8")
        tmp.replace(file)


async def main():
    stages = []
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    env = Path("/reports/environment.txt").read_text()
    save(stages, started, env, "Прогон начат.")
    try:
        limits = httpx.Limits(max_connections=MAX_PENDING, max_keepalive_connections=64)
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=DEADLINE, limits=limits, trust_env=False) as client:
            setup = await prepare(client)

            async def probe(rate):
                if stages:
                    await asyncio.sleep(10)
                await ready(client)
                warm = await client.get("delivery/quote", params=QUOTE)
                warm.raise_for_status()
                print(f"Замер {len(stages)+1}: {rate} запр/с", flush=True)
                stage = await measure(client, setup, rate)
                stages.append(stage)
                save(stages, started, env, "Прогон продолжается.")
                print(stage.verdict, flush=True)
                return stage.verdict

            conclusion = await search(probe)
    except Exception as exc:
        save(stages, started, env, f"Прогон прерван: {type(exc).__name__}: {exc}. Итоговый порог не установлен.")
        raise
    save(stages, started, env, conclusion)
    print(conclusion, flush=True)


if __name__ == "__main__":
    asyncio.run(main())
