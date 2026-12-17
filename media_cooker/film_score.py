"""cooker score: generate instrumental film-score candidates via ACE-Step 1.5 turbo in ComfyUI."""
from pathlib import Path

from .adapters import acestep
from .comfy import Comfy


def generate(
    project,
    *,
    tags: str | None = None,
    duration: float | None = None,
    seeds: list[int] | None = None,
    name: str = "score",
    lyrics: str | None = None,
    bpm: int | None = None,
    keyscale: str | None = None,
    steps: int | None = None,
) -> dict:
    """Render 1..4 film score WAV candidates under music/ via ACE-Step 1.5."""
    cfg = project.config.get("score") or {}
    use_tags = str(tags or cfg.get("tags") or cfg.get("prompt") or "").strip()
    if not use_tags:
        raise ValueError("score needs --tags/--prompt or a `score: {tags: ...}` block in project.yaml")
    use_dur = float(duration if duration is not None else cfg.get("duration", 30.0))
    use_seeds = list(seeds) if seeds else list(cfg.get("seeds") or [1, 2, 3])
    if len(use_seeds) > 4:
        raise ValueError("at most 4 score seeds per run")
    use_lyrics = lyrics if lyrics is not None else str(cfg.get("lyrics") or "[instrumental]")
    use_bpm = bpm if bpm is not None else cfg.get("bpm")
    use_key = keyscale if keyscale is not None else str(cfg.get("keyscale") or "")
    use_steps = int(steps if steps is not None else cfg.get("steps", 8))

    models = acestep.resolve_models(project)
    out_dir = project.root / "music"
    out_dir.mkdir(parents=True, exist_ok=True)
    comfy = Comfy(project)
    made = []
    for seed in use_seeds:
        g = acestep.graph(
            use_tags, use_dur, int(seed), f"cooker/{name}",
            lyrics=use_lyrics, bpm=use_bpm, keyscale=use_key, steps=use_steps, models=models,
        )
        dst = out_dir / f"{name}_s{int(seed)}.wav"
        comfy.fetch(comfy.run(g), dst, node="10")
        made.append(project.rel(dst))
    return {"files": made, "duration": use_dur, "tags": use_tags, "model": models["unet"]}
