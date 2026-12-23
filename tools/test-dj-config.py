#!/usr/bin/env python3
"""Проверки реестра ведущих без ключей, Docker и работающих станций."""

from contextlib import redirect_stderr
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


spec = spec_from_file_location("gen_config", Path(__file__).with_name("gen-config.py"))
gen = module_from_spec(spec)
spec.loader.exec_module(gen)


def render(*, secrets=False, **stations):
    registry = ['[paths]', 'hls_root="/hls"', 'music="/music"',
                'googledrive="/drive"', 'playlists="./playlists"']
    for n, (key, settings) in enumerate(stations.items()):
        registry.extend([f'[stations.{json.dumps(key)}]', f'name="Station {n}"', f'mount="/{n}"'])
        if key == "relay":
            registry.extend(['kind="relay"', 'upstream="https://example.com/stream"'])
        else:
            registry.extend(['kind="local"', f'shortcode="code{n}"', f'harbor_port={8000+n}',
                             f'telnet_port={1234+n}', f'hls_playlist="{n}.m3u8"'])
        registry.append(settings)
    with TemporaryDirectory() as work, patch.object(gen, "REGISTRY", Path(work) / "stations.toml"):
        gen.REGISTRY.write_text("\n".join(registry), encoding="utf-8")
        stations, paths, _ = gen.load()
        if secrets:
            return gen.gen_dj_secrets(stations)
        return gen.gen_compose_services(stations, paths)


class TestDJConfig(unittest.TestCase):
    def test_opt_in(self):
        self.assertNotIn("DJ_", render(cdp="", other=""))
        off = render(other="dj_enabled=false")
        self.assertIn('DJ_ENABLED: "false"', off)
        self.assertIn('DJ_VOICE: "ash"', off)
        self.assertIn('DJ_INTERVAL: "4"', off)
        self.assertNotIn("secrets:", off)
        self.assertEqual(render(secrets=True, other="dj_enabled=false"), "")

    def test_two_independent_hosts(self):
        brief = 'Say "hello".\n$5 and ${NAME}.'
        settings = dict(
            cdp='dj_enabled=true\ndj_interval=8\ndj_prompt="Jazz"',
            other=f'dj_enabled=true\ndj_voice="cedar"\ndj_interval=3\ndj_prompt={json.dumps(brief)}',
        )
        cdp, other = render(**settings).split("\n\n")
        sources = render(secrets=True, **settings)
        for service, key, prompt in [(cdp, "cdp", "Jazz"), (other, "other", brief)]:
            self.assertEqual(service.count("target: openai.key"), 1)
            self.assertIn(f"source: dj_{key}", service)
            self.assertIn(f"dj_{key}:\n    environment: OPENAI_{key.upper()}_API_KEY", sources)
            self.assertNotIn("API_KEY: ${OPENAI_", service)
            self.assertIn("DJ_PROMPT: " + json.dumps(prompt.replace("$", "$$")), service)
        self.assertIn('DJ_VOICE: "cedar"', other)
        self.assertIn('DJ_INTERVAL: "3"', other)

    def test_chat_completions_voices(self):
        for voice in ("ash", "cedar"):
            with self.subTest(voice=voice):
                service = render(cdp=f'dj_enabled=true\ndj_prompt="Jazz"\ndj_voice="{voice}"')
                self.assertIn(f'DJ_VOICE: "{voice}"', service)

    def test_cdp_interval_independent_of_jingles(self):
        for interval in (1, 2, 3, 4, 5, 6, 8, 15, 20):
            with self.subTest(interval=interval):
                settings = f'dj_enabled=true\ndj_prompt="Jazz"\ndj_interval={interval}'
                self.assertIn(f'DJ_INTERVAL: "{interval}"', render(cdp=settings))

    def test_secret_names(self):
        on = 'dj_enabled=true\ndj_prompt="Hello"'
        self.assertIn("OPENAI_NIGHT_FM_API_KEY", render(secrets=True, **{"night-fm": on}))
        with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
            render(**{"night-fm": on, "night_fm": on})

    def test_bad_settings(self):
        for key, settings in [
            ("relay", "dj_enabled=false"), ("../other", "dj_enabled=false"),
            ("cdp", "dj_interval=0"), ("cdp", "dj_interval=-1"), ("cdp", "dj_interval=1.5"),
            ("cdp", 'dj_interval="6"'), ("other", "dj_interval=0"), ("other", "dj_interval=true"),
            ("other", 'dj_enabled=true\ndj_prompt="  "'), ("other", 'dj_voice="unknown"'),
            ("other", 'dj_prompt="' + "a" * 8001 + '"'), ("other", "dj_foo=true"),
            ("cdp", 'dj_model="unknown"'),
        ]:
            with self.subTest(key=key, field=settings.split("=")[0]), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit):
                    render(**{key: settings})


if __name__ == "__main__":
    unittest.main()
