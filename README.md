<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="brand/svg/media_cooker_white_transparent.svg">
    <source media="(prefers-color-scheme: light)" srcset="brand/svg/media_cooker_black_transparent.svg">
    <img alt="Media Cooker — The Generative Media Kit" src="brand/svg/media_cooker_black_transparent.svg" width="540">
  </picture>
</p>

# Media Cooker — The Generative Media Kit

**Media Cooker** is a director-gated production pipeline for generative film, stills, video, and music. It coordinates **Blender**, **ComfyUI**, local/remote AI agents (via **CLI** and **MCP**), and human creative direction through explicit checkpoints (**C1–C8**), append-only decision logs, and seamless **Open → Edit → Save → Resume** handoffs.

## Key Capabilities

- **Director Checkpoints (C1–C8)**: Every stage — Brief (`C1`), Script/Voice (`C2`), Cast (`C3`), 3D Blocking Board (`C4`), Keyframe Stills (`C5`), Motion Prompt Book (`C6`), Video Takes (`C7`), and Final Cut (`C8`) — is gated by verifiable SHA-256 hashes in `decisions.log`.
- **Open → Edit → Save → Resume**: Step into any stage's underlying tool (`.blend` set, `cooker_hook.py`, `shot.yaml`, ComfyUI workflow JSON, `prompt_book.md`, `edit.blend`), edit and save manually, toggle custom ComfyUI workflow overrides, and hand control back cleanly with `cooker resume`.
- **Cooker Studio (Blender 5.1+ Extension)**: Thin-client N-panel UI in Blender's 3D View and Sequencer (`blender/extensions/media_cooker/`) with shot checklists, thumbnail grids, one-click stage file launchers, ComfyUI workflow overrides, and local Ollama chat.
- **MCP Server & Agent Harness**: Built-in `cooker mcp` server and `skills/film-pipeline/SKILL.md` harness so AI assistants and human directors share the exact same state, claims, and gates.
- **Fail-Closed Review, Critic Subagent & Bounded Auto-Reroll (`ADR 0004` / `ADR 0011`)**: Pre-present quality gate (default ON) with deterministic stand-in/washout guards, an independent read-only Critic playbook (`skills/cooker-critic/SKILL.md`), sub-frontier VLM preflight warnings, and director-togglable autonomous re-rolling (max 2 targeted re-rolls across boards, stills, and takes).
- **Per-Project Model Overrides & GGUF Support**: Configure `models.still`, `models.i2v` (LTX 2.3 or built-in Wan 2.2 TI2V/GGUF), `models.talk`, and `models.score` (ACE-Step 1.5 turbo) in `project.yaml`; `.gguf` weights automatically select `UnetLoaderGGUF` / `CLIPLoaderGGUF` for lower-VRAM GPUs.
- **Finishing & Delivery (`C8`)**: Build `edit/edit.blend` with `cooker cut` (Standard view transform, declarative title/intertitle/end cards, optional score WAV), generate instrumental film scores via `cooker score` (ACE-Step 1.5), and master final MP4s with `cooker deliver` (Lanczos upscale, temporal grain, linear EBU R128 loudness check).
- **Song & Music-Video Pipeline**: Bar-map scoring, YuE2/LMMS/Blender DAW rendering, and beat-synced FX (`glow`, `warp`).

## Quick Start

### 1. Install

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
```

Or add `bin/cooker` to your `PATH` (e.g. symlink into `~/.local/bin/cooker`).

### 2. Initialize or Inspect a Project

```bash
cooker new my_film --kind film   # or --kind song | music_video | video
cooker --project my_film status
```

### 3. Director Control Commands

```bash
# List every editable source & artifact for a shot (C4–C7)
cooker --project my_film files 2.01

# Export a shot's ComfyUI workflow JSON for manual editing, or toggle custom override
cooker --project my_film workflow 2.01 still
cooker --project my_film workflow 2.01 still --use
cooker --project my_film workflow 2.01 still --reset

# Re-sync hashes, optionally mark C4 board dirty, release director claim, and resume
cooker --project my_film resume 2.01 --dirty-board
```

### 4. Install Cooker Studio in Blender (5.1+)

1. Open Blender → **Edit → Preferences → Get Extensions → Repositories → + → Add Local Repository**.
2. Point **Custom Directory** to `media_cooker/blender/extensions`.
3. Enable **Cooker Studio** (`media_cooker`) under **Add-ons**.

### 5. Connect an IDE Agent via MCP (Standalone Workspace)

Register `cooker mcp` once in your global MCP config (e.g. `~/.cursor/mcp.json`), then open **only your film repository** in the IDE — Media Cooker runs outside the project workspace as a standalone service (`mcp 1.x` & `2.x` compatible):

```json
{
  "mcpServers": {
    "media_cooker": {
      "command": "/path/to/media_cooker/bin/cooker",
      "args": ["mcp"],
      "env": { "COOKER_ACTOR": "agent:cursor" }
    }
  }
}
```

## Running Tests

```bash
.venv/bin/python -m unittest discover -s tests -p "test_*.py" -v
```

## Documentation

- [docs/SYSTEM_MAP.md](docs/SYSTEM_MAP.md) — System map, layer invariants, and governance checklist
- [docs/architectural-decisions/README.md](docs/architectural-decisions/README.md) — Architecture Decision Records (`ADR 0001`–`0011`)
- [docs/product-requirements/README.md](docs/product-requirements/README.md) — Product Requirement Documents (`REQ-PIPE-*`, `REQ-REV-*`, `REQ-GOV-*`)
- [HOWTO.md](HOWTO.md) — Day-to-day workflow guide and CLI reference
- [DESIGN.md](DESIGN.md) — Architecture, gate model, and folder layout
- [LESSONS.md](LESSONS.md) — Hard-won production guardrails encoded into Media Cooker
- [skills/film-pipeline/SKILL.md](skills/film-pipeline/SKILL.md) — Agent harness instructions
