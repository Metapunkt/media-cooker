"""cooker book: the prompt book for a shot (C6). Everything a take run will use, read from shot.yaml, with the GPU time
it will cost. Refuses if a start still is not the exact file approved at C5."""
from . import decisions, gates, identity
from .adapters import i2v, talk


def seconds_per_take(project, frames, route="i2v"):
    cfg = project.config.get("gpu_seconds", {})
    if route == "talk":
        return cfg.get("talk_base", 30) + cfg.get("talk_per_frame", 1.7) * frames
    return cfg.get("i2v_base", 40) + cfg.get("i2v_per_frame", 0.3) * frames


def write(project, units):
    fps = project.config.get("fps", 24)
    records = decisions.read(project)
    lines, total, runs = [f"# Prompt book: {units[0].shot}", "", units[0].parent.get("beat", "").strip(), ""], 0.0, 0
    for u in units:
        gates.require(project, u, "C5")
        t = u.data.get("take")
        if not t:
            raise ValueError(f"{u.id} has no take: block in shot.yaml")
        gates.verify_take_stills(project, u, records)
        if u.route == "talk":
            if not t.get("audio") or not (project.root / t["audio"]).is_file():
                raise ValueError(f"{u.id}: a talk take needs take.audio, the approved dialogue file")
            frames = talk.frames_for(project.root / t["audio"], fps)
            size, seeds = talk.SIZE, t.get("seeds", [1, 2, 3])
            length = (f"- Length: {frames} frames = {frames / fps:.2f} s at {fps} fps (the line), {size[0]}x{size[1]}"
                      f" (ADR-013); the model hears {talk.PAD_SECONDS} s more silence, cut off after")
            detail = [f"- Dialogue: `{t['audio']}` (C2); the take is muxed with this file, never the model's audio",
                      f"- Seeds: {', '.join(map(str, seeds))}; audio scale {t.get('audio_scale', 1.0)}"]
            neg = talk.NEG + (", " + " ".join(t["negative"].split()) if t.get("negative") else "")
            neg_label = "Negative:"
        else:
            i2v_models = i2v.resolve_models(project)
            i2v_fam = i2v.family(i2v_models)
            i2v_size = i2v.size_for(project, t, i2v_models)
            frames = t.get("frames") or i2v.frames_for(u.data["duration"], fps)
            if i2v_fam == "wan":
                if (frames - 1) % 4:
                    raise ValueError(f"{u.id}: Wan frames must be 4n+1, got {frames}")
            elif (frames - 1) % 8:
                raise ValueError(f"{u.id}: frames must be 8n+1, got {frames}")
            seeds = t.get("seeds", [1, 2, 3, 4])
            length = f"- Length: {frames} frames = {frames / fps:.2f} s at {fps} fps, {i2v_size[0]}x{i2v_size[1]}"
            detail = [f"- Model: `{i2v_fam}` (`{i2v_models.get('unet')}`)", *([f"- End frame: `{t['end']}` (approved at C5), arriving at frame {t.get('end_at', -1)}"
                         f" with strength {t.get('end_strength', 0.8)}"
                         + (f", held weakly ({t['hold_strength']}) on the last frame" if t.get("hold_strength") else "")]
                        if t.get("end") else []),
                      f"- Seeds: {', '.join(map(str, seeds))}; start-frame strength {t.get('strength', 0.7)}"]
            from .adapters import preserve as preserve_ad
            for spec in preserve_ad.specs(t):
                detail.append(
                    f"- Preserve: `{spec['id']}` at {spec['at']} "
                    f"(mode {spec.get('mode', 'plate')}, strength {spec.get('strength', 0.85)})")
            cast = project.config.get("cast") or {}
            for who in u.cast:
                c = cast.get(who) or {}
                if c.get("video_lora"):
                    detail.append(f"- Video LoRA: `{c['video_lora']}` @ {c.get('video_lora_strength', 0.75)} "
                                  f"(trigger `{str(c.get('trigger', '')).strip()}`)")
                else:
                    detail.append(f"- Video LoRA: MISSING for cast.{who} — expect identity drift on i2v")
            neg = t.get("negative", "").strip()
            neg_label = "Negative (after the model's default):"
        est = seconds_per_take(project, frames, u.route) * len(seeds)
        total, runs = total + est, runs + len(seeds)
        lines += [f"## {u.id}  ({u.route}, {u.data['duration']} s in the cut)", "",
                  f"- Framing: {u.data.get('framing', '').strip()}",
                  f"- Start frame: `{t['start']}` (approved at C5)",
                  length, *detail,
                  f"- Estimated GPU time: {est / 60:.1f} min", "",
                  "Prompt:", "", "> " + identity.prompt(project, u, t["prompt"]), "",
                  neg_label, "", "> " + " ".join(neg.split()), ""]
        if t.get("fallback"):
            lines += ["Fallback: " + t["fallback"].strip(), ""]
    cold = project.config.get("gpu_seconds", {}).get("cold_start", 45)
    talking = any(u.route == "talk" for u in units)
    has_audio = talking or any(bool((u.data.get("take") or {}).get("audio")) for u in units)
    lines += [f"**Total: {runs} takes, about {(total + cold) / 60:.0f} min of GPU time** (including loading the models once).",
              "Talk takes keep the film's dialogue; for the others, audio from the video model is discarded and the cut"
              " keeps the film's own dialogue and room tone." if talking else (
                  "Audio from the video model is discarded; the cut keeps the film's own audio and room tone."
                  if has_audio else
                  "Audio from the video model is discarded; add score or room tone at the C8 cut."
              ), ""]
    path = units[0].folder / "prompt_book.md"
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return path
