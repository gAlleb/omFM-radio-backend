# Show metadata in log (Debug)
def show_meta(m)
    label="show_meta"
    l = list.sort.natural(metadata.cover.remove(m))
    list.iter(fun(v) -> log(level=4, label=label, "#{v}"), l)
    
    nowplaying = ref(m["artist"] ^ " - " ^ m["title"])
    
    if m["artist"] == "" then
        if string.contains(substring=" - ", m["title"]) then
            let (a, t) = string.split.first(separator=" - ", m["title"])
            nowplaying := a ^ " - " ^ t
        end
    end
    
    # show `liq_` & other metadata in level 3
    def fl(k, _) =
        tags = ["duration", "replaygain_track_gain", "replaygain_reference_loudness"]
        string.contains(prefix="liq_", k) or list.mem(k, tags)
    end
    
    liq = list.assoc.filter((fl), l)
    list.iter(fun(v) -> log(level=3, label=label, "#{v}"), liq)
    log(level=3, label=label, "Now playing: #{nowplaying()}")
    
    if m["liq_amplify"] == "" then
        log(level=2, label=label, "Warning: No liq_amplify found, expect loudness jumps!")
    end
    if m["liq_blank_skipped"] == "true" then
        log(level=2, label=label, "Blank (silence) detected in track, ending early.")
    end
end


# Liquidsoap 2.5 с cross.plan. Тип из тегов имеет приоритет над настройками станции.
def music_crossfade(ending, starting) =
  plan = cross.plan(
    fade_in=settings.autocue.cue_file.fade_in(),
    fade_out=settings.autocue.cue_file.fade_out(),
    ending,
    starting
  )

  add(normalize=false, [
    fade.in(
      duration=plan.starting.fade_duration,
      delay=plan.starting.start,
      type=list.assoc(default=settings.fade.in.type(), "liq_fade_in_type", starting.metadata),
      curve=plan.starting.curve,
      starting.source
    ),
    fade.out(
      duration=plan.ending.fade_duration,
      delay=plan.ending.fade_start,
      type=list.assoc(default=settings.fade.out.type(), "liq_fade_out_type", ending.metadata),
      curve=plan.ending.curve,
      ending.source
    )
  ])
end

def live_aware_crossfade(ending, starting) =
  # Не кладём вокал или музыку поверх первых и последних слов ведущего.
  if ending.metadata["dj_mode"] == "true" or starting.metadata["dj_mode"] == "true" then
    sequence([ending.source, starting.source])
  else
    music_crossfade(ending, starting)
  end
end

# Показ метаданных в логе и собственно кроссфейд.
def crossfaded(src)
    src.on_metadata(synchronous=false, show_meta)
    cross(
        duration=settings.autocue.cue_file.fade_out(),
        live_aware_crossfade,
        src
    )
end
