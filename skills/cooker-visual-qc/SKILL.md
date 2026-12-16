# Cooker Visual QC (Forensic Inspection Playbook)

Use this playbook EVERY TIME you inspect a generated still (`C5`), a steering-agent `inspect_required` packet, or a video take strip (`C7`). The automated gate is a floor, never a substitute for forensic visual inspection.

## Mandatory Inspection Sequence

1. **Open EVERY image in the packet at full resolution (plus 1:1 zoomed crops via `inspect_crop`):**
   - `board` (approved C4 blocking render — use MCP `view` or `inspect_crop`)
   - `candidate` (full-resolution still — never judge solely from a contact sheet thumbnail)
   - `subject_compare` (1:1 side-by-side strip: `LOCKED CAST REF` | `3D BOARD PROXY` | `CANDIDATE`) when present
   - `preserve_crop` (zoomed board vs candidate crop around any `still_preserve` matte) when present
   - `inspect_crop(path, box=[x0, y0, x1, y1], compare_to=...)` for 1:1 inspection of hands, wrists, held props, collars, hems, or background figures — **never** write ad-hoc `/tmp/` PIL scripts
   - `take_strip` (`0% | 25% | 50% | 75% | 100%`) + `take_start` for C7 takes

2. **Sweep the ENTIRE candidate systematically — top to bottom, foreground to background:**
   - **Whole-body silhouette & posture:** Does the subject stand naturally in the room's perspective and lighting? Does their build, head/neck proportion, and silhouette match the locked cast ref rather than keeping the 3D proxy's boxy silhouette?
   - **Hands, wrists, fingers, forearms:** Inspect every visible hand, wrist, forearm, and elbow closely! Look for mangled/melted hands, impossible wrist twists, extra/missing fingers, fused sleeves/skin, or cut-off limbs.
   - **Hips, waist, legs, stance:** Inspect the lower body and frame bottom edge for distorted hips, crooked pelvis, broken legs, or clothing pinching/melting at the frame border.
   - **Costume & fabric fidelity (`costume_match_ok`):** Compare garment directly against `LOCKED CAST REF` (neckline, collar, sleeve length & roll, fabric weave/weight/drape, seams/pleats, hem cut, trousers).
   - **Likeness & orientation (`character_likeness_ok`, `orientation_ok`):** Check head shape, hair texture/crop, skin tone, and face/back-to-camera orientation. If `face_visible: false`, ANY visible face or 3/4 turn fails immediately.
   - **Seam & mask boundaries (for two-stage / `still_subject_pass` / `still_preserve`):** Trace the perimeter around the subject and preserved plates for paste halos, mismatched lighting/grain, double edges, or floating borders.
   - **Props, secondary figures & set architecture (`costume_props_ok`):** Check every prop, background figure, and architectural element against the shot rules and `<project>/metaprompts/review.yaml` `vision_rubric_notes`. Check for cast-reference leakage onto background props/mannequins, duplicated set pieces, or melted small objects.
   - **Photorealism (`photoreal_ok`):** Compare directly to `board` — skin, hair, cloth, wood, plaster, and metal must read as live-action photography, never CG/plastic/3D proxy paint-over.
   - **Open director notes (`director_notes_ok`):** Verify every open objection from `decisions.log` is genuinely resolved.

## Non-Negotiable Honesty Rules

- **Never gloss over a defect because another area improved.** A great collar or realistic hair does NOT excuse mangled hands, distorted hips, a visible inpaint seam, or broken perspective.
- **State literal observations before booleans.** If you spot ANY visible defect a director would reject, list it in `defects`, set `fit_to_show` to `false`, and quarantine the candidate honestly (for failed candidates, use the compact fail-closed hold `{"file": "s105", "hold": true, "defects": ["..."]}` or `cooker review <shot> --hold s105 --defect "..."`; passing candidates always require the full literal verdict schema).
- **Never present a held or defected candidate** hoping the director will overlook it.
