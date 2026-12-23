#!/usr/bin/env python3
"""Изолированная проверка эфира CDP и второй тестовой станции. Нужны Docker, ffmpeg и собранный образ станции."""
import argparse
from array import array
import base64
import cmath
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import wave


ROOT = Path(__file__).resolve().parents[1]
LIQ = ROOT / "docker/liquidsoap/rootfs/home/radio/liquidsoap"
# Подменяем только адрес API в копии библиотеки. В контейнере с --network none
# работает весь путь от http.post до декодирования полученного WAV.
ENDPOINT = "https://api.openai.com/v1/chat/completions"
PROMPT = 'Welcome to "Café de Paris".\nGive the next title last.'
# Теги из эфира CDP. Ведущий убирает повторы и соединяет последние имена союзом.
CREDITS = {
    6: {"artist": "Bob Wilber, Bob Wilber And The Scott Hamilton Quartet, The Scott Hamilton Quartet",
        "title": "Treasure"},
    7: {"artist": "Quintette du Hot Club de France, Stéphane Grappelli, Django Reinhardt",
        "title": "It Was So Beautiful"},
}
CREDITS_LINE = ("That was Treasure by Bob Wilber and the Scott Hamilton Quartet. "
                "Next, Quintette du Hot Club de France, Stéphane Grappelli and Django Reinhardt "
                "with It Was So Beautiful.")
MOCK = r"""
dj_calls = ref(0)
release_reply = ref(false)
def reply(req) =
  ref.incr(dj_calls)
  call = {headers=req.headers, body=req.body()}
  file.write(append=true, data=json.stringify(compact=true, call) ^ "\n", "/fixtures/calls.jsonl")
  test = environment.get("TEST_CASE")
  # Ждём начала нужного трека, чтобы не зависеть от скорости подготовки файлов.
  if test == "eight" or test == "late" then
    for _ = 1 to 200 do
      if not release_reply() then thread.pause(0.05) end
    end
  end
  if test == "error" then
    http.response(status_code=429, data="private API error")
  else
    http.response(content_type="application/json", data=file.contents("/fixtures/reply#{dj_calls()}.json"))
  end
end
harbor.http.register.simple("/v1/chat/completions", reply, port=harbor_port, method="POST")
"""


def tone(path, freq, seconds, title=None, artist=None):
    artist = artist or f"Artist {title}"
    options = (["-ac", "2", "-metadata", f"artist={artist}", "-metadata", f"title={title}"]
               if title else ["-ac", "1", "-ar", "24000"])
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"sine=frequency={freq}:duration={seconds}", *options,
                    str(path)], check=True)


def mock_api(work, case, breaks):
    voice = b"broken" if case == "broken" else (work / "voice.wav").read_bytes()
    if case == "ready":
        # У потокового WAV OpenAI длины RIFF и data до конца ответа неизвестны.
        with wave.open(str(work / "voice.wav")) as audio:
            pcm = audio.readframes(audio.getnframes())
        unknown = b"\xff" * 4
        voice = b"RIFF" + unknown + voice[8:36] + b"data" + unknown + pcm
    for idx, n in enumerate(breaks, 1):
        next_song = n + 3 if case == "wrong" else n + 1
        line = f"Artist Song{n}, Song{n}. Next up, Artist Song{next_song} with Song{next_song}."
        if case == "credits":
            line = CREDITS_LINE
        elif case == "unsafe":
            line = "Private marker: fictional-dj-key. Visit example.org."
        answer = {
            "choices": [{"finish_reason": "stop", "message": {"audio": {
                "data": base64.b64encode(voice).decode(),
                "transcript": line
            }}}],
            "usage": {"total_tokens": 133, "prompt_tokens": 50, "completion_tokens": 83,
                      "prompt_tokens_details": {"cached_tokens": 0},
                      "completion_tokens_details": {"audio_tokens": 60}},
        }
        (work / f"reply{idx}.json").write_text(json.dumps(answer))
    (work / "calls.jsonl").touch()
    library = work / "dj.liq"
    code = (LIQ / "lib/dj.liq").read_text()
    assert code.count(ENDPOINT) == 1
    library.write_text(code.replace(ENDPOINT, "http://127.0.0.1:8008/v1/chat/completions"))
    return library


def read_calls(work):
    calls = []
    for obj in (work / "calls.jsonl").read_text().splitlines():
        call = json.loads(obj)
        headers = {key.lower(): value for key, value in call["headers"]}
        assert headers["authorization"] == "Bearer fictional-dj-key"
        assert headers["content-type"].startswith("application/json")
        body = json.loads(call["body"])
        assert body["model"] == "gpt-audio-1.5" and body["store"] is False
        assert body["audio"] == {"voice": "ash", "format": "wav"}
        assert set(body["modalities"]) == {"text", "audio"}
        system, user = body["messages"]
        assert system["role"] == "system" and PROMPT in system["content"]
        assert "Choose a lead artist or group" in system["content"]
        assert "exact artist" not in system["content"]
        assert user["role"] == "user"
        calls.append(json.loads(user["content"]))
    return calls


def check_autocue(log, case, count):
    # Сопоставляем метаданные на старте именно реплики с анализом её WAV.
    # Соседние песни и ID тоже имеют liq_autocue, но другие границы.
    reports = {filename: json.loads(data) for filename, data in
               re.findall(r'cue_file result for "(/tmp/omfm-dj-[^"]+\.wav)": (.+)', log)}
    clips = [json.loads(data) for data in re.findall(r"\] DJ_CUE (.+)", log)]
    assert len(clips) == count, clips
    if case == "silent":
        assert len(reports) == 1, reports
        silent = next(iter(reports.values()))
        assert silent["analysis"]["performed"] and silent["duration"] == 3.0, silent
        assert silent["liq_true_peak_db"] == "-inf dBFS", silent
        assert "omfm-dj: late, invalid or superseded clip discarded" in log
    for clip in clips:
        analysis = reports[clip["filename"]]
        assert analysis["analysis"]["performed"] and clip["autocue"] == "cue_file", clip
        assert float(clip["duration"]) == analysis["duration"] == 3.0, clip
        assert float(clip["cue_in"]) == analysis["liq_cue_in"] == 0.0, clip
        assert float(clip["cue_out"]) == analysis["liq_cue_out"] == 2.9, clip
        assert clip["gain"] == analysis["liq_amplify"] and clip["gain"].endswith(" dB"), clip


def check_audio(path, case, expected):
    # Ищем в готовом эфире тон ведущего (1300 Гц) в окнах по 0,1 с.
    # На стыке двух других тонов подсчёт переходов через ноль даёт ложные
    # срабатывания, поэтому измеряем долю энергии именно на этой частоте.
    with wave.open(str(path)) as audio:
        # У тестовых сигналов частоты до 1600 Гц. Достаточно каждого пятого отсчёта.
        rate = audio.getframerate() // 5
        width = rate // 10
        samples = array("h", audio.readframes(audio.getnframes()))[::5 * audio.getnchannels()]
    # В six и silent сверяем весь порядок после кроссфейдов.
    markers = {1300: "Radio host"}
    if case in ("six", "silent"):
        markers[900] = "ID"
        markers.update({220 + 30*n: f"Song{n}" for n in range(1, 14)})
    tones = {label: [cmath.exp(2j * cmath.pi * freq * n / rate) for n in range(width)]
             for freq, label in markers.items()}
    heard = []
    voice = []
    last_voice = -2 * width
    for i in range(0, len(samples) - width, width):
        part = samples[i:i+width]
        energy = width * sum(x * x for x in part)
        if case == "silent" and "Song1" in heard:
            assert energy > width**2, f"Тишина в эфире на {i/rate:.1f} с"
        for label, tone_ref in tones.items():
            power = 2 * abs(sum(x * w for x, w in zip(part, tone_ref))) ** 2
            if power > 0.9 * energy:
                if label == "Radio host":
                    # Отдельно у каждой реплики проверяем непрерывный чистый
                    # тон без наложения песни или джингла. Одно окно может
                    # попасть на стык и содержать только часть тона.
                    if power <= 0.99 * energy:
                        continue
                    if i != last_voice + width:
                        voice.append(0)
                    voice[-1] += 1
                    last_voice = i
                if not heard or heard[-1] != label:
                    heard.append(label)
                break
    expected_count = expected.count("Radio host")
    assert len(voice) == expected_count and all(28 <= n <= 29 for n in voice), voice
    if case in ("six", "silent"):
        assert heard[heard.index("Song1"):] == expected, heard


def run(work, case, image):
    standalone = case == "standalone"
    station_id = "demo" if standalone else "cdp"
    name = 'Club "A", Jazz' if standalone else "Cafe De Paris"
    station = work / "liquidsoap" / station_id
    shutil.copytree(LIQ / "cdp", station, ignore=shutil.ignore_patterns("log", "hls"))
    (station / "log").mkdir()
    (station / "hls").mkdir()
    jingles = work / "music/jingles/cdp"
    jingles.mkdir(parents=True)
    (work / "playlist").mkdir()
    tone(jingles / "id.flac", 900, 2, "ID")
    tone(work / "voice.wav", 0 if case == "silent" else 1300, 3)
    tone(work / "manual.flac", 1600, 4, "Manual")

    def label(n):
        if case == "credits" and n in CREDITS:
            return CREDITS[n]
        return {"artist": f"Artist Song{n}", "title": f"Song{n}"}

    # Завершаем после начала первой песни за последним проверяемым выходом.
    interval = {"one": 1, "late": 2, "manual": 2, "standalone": 3,
                "repeat": 3, "six": 6, "credits": 6, "eight": 8}.get(case, 4)
    count = interval * {"one": 4, "repeat": 2, "six": 2}.get(case, 1) + 1
    with (work / "playlist/icecast-playlist-cdp.m3u").open("w") as playlist:
        for i in range(1, count + 5):
            # В one каждая песня вызывает запрос. Следующая за последней
            # без тегов, чтобы станция не запрашивала ещё одну подводку.
            tags = {} if case == "one" and i == count + 1 else label(i)
            tone(work / f"{i}.flac", 220 + 30*i, 6, **tags)
            print(f"/fixtures/{i}.flac", file=playlist)
    breaks = [] if case in ("off", "missing-key") else list(range(interval, count, interval))
    library = mock_api(work, case, breaks)
    index = station / "index.liq"
    # Сохраняем обработчики станции, обе очереди, autocue, кроссфейд и mksafe.
    # Порядок файлов фиксирован. Вместо Icecast и HLS пишем локальный эфир.
    source = index.read_text().replace("playlist(check_next=", 'playlist(mode="normal", check_next=')
    if standalone:
        # Другой плейлист с интервалом 3, без джинглов и ручных очередей.
        source = """
%include "../lib/settings.liq"
%include "../lib/nowplaying.liq"
%include "../lib/dj.liq"
songs = playlist(mode="normal", prefetch=1, prefix='annotate:playlist="Demo":',
                 "/home/radio/playlist/icecast-playlist-demo.m3u")
omfm_0 = with_dj(next_queue=songs.queue, is_song=fun (m) -> m["playlist"] == "Demo",
                 songs)
# Подстраховка для обложек
%include "../lib/crossfade.liq"
omfm_0 = amplify(1., override="liq_amplify", with_nowplaying(omfm_0))
omfm = mksafe(crossfaded(omfm_0))
outputs(omfm)
"""
        (work / "playlist/icecast-playlist-cdp.m3u").rename(work / "playlist/icecast-playlist-demo.m3u")
    trigger = ""
    if case == "credits":
        # Снимаем те же сообщения, которые в эфире уходят в omfmapi для плеера.
        source += r"""
def save_np(req) =
  file.write(append=true, data=req.body() ^ "\n", "/fixtures/np.jsonl")
  http.response(data="OK")
end
harbor.http.register.simple("/np/cdp", save_np, port=harbor_port, method="POST")
"""
    if case == "late":
        trigger = '  if m["title"] == "Song3" then release_reply := true end'
    if case == "eight":
        trigger = '  if m["jingle_mode"] == "true" and dj_calls() > 0 then release_reply := true end'
    if case == "manual":
        trigger = """
  if m["title"] == "Song2" then
    thread.run(delay=2.0, fast=false, {default_queue.push.uri("/fixtures/manual.flac")})
  end
"""
    if case == "repeat":
        # Дополнительный джингл непосредственно между пятой и шестой песнями.
        # Его нельзя ни засчитать как песню, ни передать в previous.
        trigger = """
  if m["title"] == "Song5" then
    thread.run(delay=2.0, fast=false, {
      default_queue.push.uri('annotate:playlist="Cafe De Paris",jingle_mode=true:/fixtures/music/jingles/cdp/id.flac')
    })
  end
"""
    source = source.replace("# Подстраховка для обложек", MOCK + """
def track(m) =
  log.important("AIR #{m['title']}")
  if m["dj_mode"] == "true" then
    meta = {filename=m["filename"], duration=m["duration"], autocue=m["liq_autocue"],
            cue_in=m["liq_cue_in"], cue_out=m["liq_cue_out"], gain=m["liq_amplify"]}
    log.important("DJ_CUE " ^ json.stringify(compact=true, meta))
  end
""" + trigger + """
end
omfm_0.on_track(synchronous=true, track)
# Подстраховка для обложек""")
    source = source.replace("outputs(omfm)", f"""
def finish(m) =
  if m["title"] == {json.dumps(label(count)["title"])} then
    thread.run(delay=2.0, {{shutdown()}})
  end
end
omfm.on_metadata(synchronous=true, finish)
output.file(%wav, "/fixtures/air.wav", omfm)""")
    index.write_text(source)
    env = dict(STATION=station_id, STATION_NAME=name, STATION_SHORTCODE=station_id,
               STATION_TIMEZONE="Europe/Moscow", STATION_MOUNT="/cdp", HARBOR_PORT="8008",
               TELNET_PORT="1235", HLS_PLAYLIST="cdp.m3u8", OMFMAPI_URL="http://127.0.0.1:8888/",
               DJ_ENABLED="false" if case == "off" else "true", TEST_CASE=case,
               DJ_PROMPT=PROMPT, DJ_VOICE="ash",
               DJ_INTERVAL=str(interval))
    if case == "credits":
        env["OMFMAPI_URL"] = "http://127.0.0.1:8008/np/cdp"
    cmd = ["docker", "run", "--rm", "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}",
           "-v", f"{work}:/fixtures", "-v", f"{work}/music:/home/radio/music:ro",
           "-v", f"{work}/playlist:/home/radio/playlist:ro",
           "-v", f"{station}:/home/radio/liquidsoap/{station_id}",
           "-v", f"{LIQ}/lib:/home/radio/liquidsoap/lib:ro",
           "-v", f"{library}:/home/radio/liquidsoap/lib/dj.liq:ro"]
    if case != "missing-key":
        (work / "openai.key").write_text("fictional-dj-key\n")
        cmd.extend(["-v", f"{work}/openai.key:/run/secrets/openai.key:ro"])
    for key, value in env.items():
        cmd.extend(["-e", f"{key}={value}"])
    cmd.extend(["--entrypoint", "sh", image, "-ec",
                f"timeout 130 liquidsoap /home/radio/liquidsoap/{station_id}/index.liq; "
                "ls /tmp/omfm-dj-*.wav 2>/dev/null || true"])
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    log = result.stdout
    (work / "station.log").write_text(log)
    played = re.findall(r"\] AIR (.+)", log)
    calls = read_calls(work)
    assert "fictional-dj-key" not in log and "private API error" not in log
    assert "Ignoring maximum wav data size" not in log and "Packet corrupt" not in log
    print(case, result.returncode, played, calls, flush=True)
    if result.returncode:
        # После ошибки проверки типов Liquidsoap может вывести несколько
        # экранов сигнатур. Сохраняем в диагностике само место ошибки.
        error = re.search(r"^Error \d+:", log, re.M)
        print(log[max(0, error.start() - 300):error.start() + 1400] if error else log[-1700:])
        raise RuntimeError("Liquidsoap failed")
    # При холодном старте до первого готового файла rotate может дать несколько ID.
    expected = []
    on_air = breaks if case in ("ready", "eight", "standalone", "repeat", "six", "one", "credits") else []
    for i in range(1, count + 1):
        expected.append(label(i)["title"])
        if i == 2 and case == "manual":
            expected.append("Manual")
        if (not standalone and i % 4 == 0) or (case == "repeat" and i == 5):
            expected.append("ID")
        if i in on_air:
            expected.append("Radio host")
    start = played.index("Song1")
    assert played[start:start + len(expected)] == expected, (expected, played)
    assert not re.search(r"^/tmp/omfm-dj-.*\.wav$", log, re.M), "WAV остался после перехода"
    if on_air:
        assert f"Now playing: {name} - Radio host" in log, "Неверное имя станции у ведущего"
    check_autocue(log, case, len(on_air))

    assert calls == [{"previous": label(n-1) if n > 1 else None, "played": label(n), "next": label(n+1)}
                     for n in breaks], calls
    # Учитывать расходы и на те ответы, которые не попали в эфир.
    usage = ("omfm-dj usage total=133 input_text=50 cached_text=0 "
             "output_text=23 output_audio=60 model=gpt-audio-1.5")
    assert log.count(usage) == (0 if case == "error" else len(breaks)), "Потеряны токены"
    if case == "credits":
        assert f"omfm-dj transcript {CREDITS_LINE}" in log, "Имена исполнителей изменились"
        # В эфире есть реплика, в omfmapi между двумя песнями нет новой карточки.
        frames = [json.loads(row) for row in (work / "np.jsonl").read_text().splitlines()]
        titles = [np["now_playing"]["song"]["title"] for np in frames]
        assert "Radio host" not in titles and "ID" not in titles, titles
        transition = titles.index(CREDITS[7]["title"])
        assert transition > 0
        previous = frames[transition - 1]
        assert previous["now_playing"]["song"]["title"] == CREDITS[6]["title"]
        assert previous["now_playing"]["playlist"] == name
        assert previous["playing_next"]["song"]["title"] == CREDITS[7]["title"]
        assert frames[-1]["song_history"][1]["song"]["title"] == CREDITS[6]["title"]
    if case == "wrong":
        assert "omfm-dj rejected transcript Artist Song4, Song4. Next up, Artist Song7 with Song7." in log
        assert "omfm-dj: next title mismatch, continuing rotation" in log
    if case == "unsafe":
        assert "omfm-dj: unsafe transcript, continuing rotation" in log
        assert "Private marker" not in log and "omfm-dj rejected transcript" not in log
    if case == "late":
        assert log.index("] AIR Song3") < log.index(usage), "Эфир ждал ответа от API"
    if case == "eight":
        jingle = log.index("] AIR ID", log.index("] AIR Song8"))
        assert jingle < log.index(usage) < log.index("] AIR Radio host"), "Ответ пришёл вне джингла"
    if case == "manual":
        assert log.index("omfm-dj: ready") < log.index("] AIR Manual"), "Выход не был подготовлен"
    check_audio(work / "air.wav", case, expected)
    history = json.loads((station / "log/song_history.json").read_text())
    titles = [entry["song"]["title"] for entry in history]
    assert "Radio host" not in titles and "ID" not in titles and label(count)["title"] in titles, titles


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default="omfm-cdp:local-dj")
    parser.add_argument("case", choices=["off", "ready", "error", "late", "broken", "eight",
                                         "manual", "standalone", "repeat", "missing-key", "wrong",
                                         "six", "one", "silent", "credits", "unsafe"])
    parser.add_argument("--keep", type=Path)
    args = parser.parse_args()
    if args.keep:
        args.keep.mkdir()
        run(args.keep.resolve(), args.case, args.image)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp), args.case, args.image)
