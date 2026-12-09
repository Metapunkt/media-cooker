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
cooker new my_film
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

## Running Tests

```bash
.venv/bin/python -m unittest discover -s tests -p "test_*.py" -v
```

## Documentation

- [HOWTO.md](HOWTO.md) — Day-to-day workflow guide and CLI reference
- [DESIGN.md](DESIGN.md) — Architecture, gate model, and folder layout
- [LESSONS.md](LESSONS.md) — Hard-won production guardrails encoded into Media Cooker
- [skills/film-pipeline/SKILL.md](skills/film-pipeline/SKILL.md) — Agent harness instructions
