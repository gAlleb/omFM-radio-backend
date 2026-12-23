#!/usr/bin/env python3
"""Проверка расчёта стоимости по журналу Liquidsoap, без ключей и API."""

from pathlib import Path
import subprocess
import sys
import unittest


REPORT = Path(__file__).with_name("dj-usage.py")
AUTO = ("2026/12/23 09:20:10 [lang:3] omfm-dj usage total=736 input_text=430 "
        "cached_text=0 output_text=61 output_audio=245 model=gpt-audio-1.5")
SCRIPT = ("omfm-dj usage total=908 input_text=299 cached_text=0 output_text=123 "
          "output_audio=486 model=gpt-audio-1.5")


def report(*lines):
    return subprocess.run([sys.executable, str(REPORT)], input="\n".join(lines),
                          capture_output=True, text=True)


class TestDJUsage(unittest.TestCase):
    def test_pays_for_generated_audio_even_if_not_played(self):
        result = report(AUTO, "omfm-dj: ready for the next transition", SCRIPT,
                        "omfm-dj: late, invalid or superseded clip discarded")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("запросов — 2, токенов — 1644", result.stdout)
        self.assertIn("Всего около $0.0504465", result.stdout)

    def test_cached_tokens_count_once(self):
        result = report(AUTO.replace("cached_text=0", "cached_text=128"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("из кэша — 128", result.stdout)
        self.assertIn("Всего около $0.0173650", result.stdout)

    def test_rejects_other_models_and_inconsistent_totals(self):
        result = report(AUTO, "omfm-dj usage unavailable", SCRIPT.split(" model=")[0],
                        SCRIPT.replace("gpt-audio-1.5", "other"),
                        SCRIPT.replace("cached_text=0", "cached_text=300"),
                        SCRIPT.replace("total=908", "total=907"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("запросов — 1, токенов — 736", result.stdout)
        self.assertIn("GPT-Audio-1.5 — 5", result.stdout)
        self.assertIn("Всего около $0.0173650", result.stdout)

    def test_missing_data_is_not_zero_cost(self):
        for line in ("", "omfm-dj usage unavailable", "omfm-dj transcript " + SCRIPT):
            with self.subTest(line=line):
                result = report(line)
                self.assertEqual(result.returncode, 1)
                self.assertIn("Нет данных", result.stdout)
                self.assertNotIn("$", result.stdout)


if __name__ == "__main__":
    unittest.main()
