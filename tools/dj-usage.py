#!/usr/bin/env python3
"""Оценка расходов на ведущего станции по сохранённым логам.

docker logs --since 168h "liquidsoap-$STATION" 2>&1 | python3 tools/dj-usage.py
"""

import re
import sys
from decimal import Decimal


USAGE = re.compile(
    r"(?:^|\] )omfm-dj usage total=(\d+) input_text=(\d+) cached_text=(\d+) "
    r"output_text=(\d+) output_audio=(\d+) model=gpt-audio-1\.5\s*$"
)


def main(lines):
    requests = missing = total = inputs = cached = text = audio = 0
    for line in lines:
        if "omfm-dj usage" not in line:
            continue
        match = USAGE.search(line)
        if not match:  # В том числе «omfm-dj usage unavailable».
            missing += 1
            continue
        count, incoming, hit, outgoing, voice = map(int, match.groups())
        if hit > incoming or count != incoming + outgoing + voice:
            missing += 1
            continue
        requests += 1
        total += count
        inputs += incoming
        cached += hit
        text += outgoing
        audio += voice

    print("После пересоздания контейнера или ротации логов часть периода может отсутствовать.")
    if missing:
        print(f"Пропущено записей без корректной статистики GPT-Audio-1.5 — {missing}.")
    if not requests:
        print("Нет данных о расходах станции. Проверьте доступ к логам и выбранный период.")
        return 1

    # Доллары за миллион токенов. На входе только текст, отдельной цены кэша нет.
    # https://developers.openai.com/api/docs/models/gpt-audio-1.5
    categories = (
        ("Входной текст", inputs, Decimal("2.50")),
        ("Выходной текст", text, 10),
        ("Выходное аудио", audio, 64),
    )
    print(f"GPT-Audio-1.5 · учтено запросов — {requests}, токенов — {total}")
    print(f"{'Категория':<25} {'Токены':>10}   Оценка за период")
    cost = Decimal(0)
    for label, tokens, rate in categories:
        amount = Decimal(tokens) * rate / 1_000_000
        cost += amount
        print(f"{label:<25} {tokens:>10}   ${amount:.7f}")
    if cached:
        print(f"Входных токенов из кэша — {cached}. В оценке учтены по обычной цене входа.")
    print(f"Всего около ${cost:.7f}. В среднем за генерацию выхода — ${cost / requests:.7f}.")
    print("В подсчёт входят и дубли, которые не попали в эфир.")
    return 0


if __name__ == "__main__":
    if sys.stdin.isatty() or sys.argv[1:] in (["-h"], ["--help"]):
        print(__doc__)
    else:
        sys.exit(main(sys.stdin))
