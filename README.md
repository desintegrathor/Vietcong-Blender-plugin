# Vietcong Blender Plugin

Import/export plugin for Vietcong BES model files and STG/MANM animations (Blender 4.x / 5.x).

## Features

- **BES Import/Export**: Full geometry, materials (Standard, PteroMat, PteroLayer), textures, hierarchy
- **LOD Management**: Import/export LOD levels with visibility controls
- **STG/STO Animations**: Import and export skeletal animations with events
- **MANM Weapon Animations**: Import 1st person weapon part animations (preview)
- **User Properties**: Wobble, LOD distances, lighting, physics, doors, collision
- **Skeletal Models**: Bone hierarchy with damage states and body parts
- **Collision Materials**: Surface type assignment and management

### Animation Import (v1.1.0 — Animations Preview)
- **3rd person character animations (STG)** — fully functional, reproduces Pteroengine poses to ≤0.01mm
- **1st person weapon animations (MANM)** — weapon parts work, hand animation under development
- **STGI old format** parser for weapon movement animations

## Installation

1. Pack the `vietcong_bes/` folder into a `.zip` — the zip must contain the folder itself (not just its contents)
2. Open Blender and drag-and-drop the `.zip` onto the Blender window
3. Or: Edit > Preferences > Add-ons > Install > select the `.zip`

## Usage

- **Import BES**: File > Import > Vietcong BES (.bes)
- **Export BES**: File > Export > Vietcong BES (.bes)
- **Import STG Animation**: File > Import > Vietcong STG Animation (.stg)
- **Import MANM Animation**: File > Import > Vietcong MANM Weapon Animation (.manm)
- **Export Animation**: File > Export > Vietcong STG Animation (.stg)

## Companion Addon

This plugin works together with [Mesh Enhance Tools (MET)](https://github.com/erik-blasko/mesh-enhance-tools) — an AI-powered mesh enhancement toolkit for Blender that provides:
- Multi-view rendering and AI texture enhancement
- Texture baking from renders (projection method)
- Animation browser with 400+ game animations
- Model pipeline management (Original → AI Enhanced → UE5 Ready)

## Credits

- **Original plugin**: [desintegrathor](https://github.com/desintegrathor/Vietcong-Blender-plugin) — initial BES import/export implementation
- **Fork maintainer**: [Erik Blasko](https://github.com/erik-blasko) — extended features, Blender 5.x compatibility, STG/STO support, export, materials
- **Animation pipeline**: Engine reverse-engineering assisted by Claude (Anthropic)
- **Vietcong game**: Ptero-Engine-II by Pterodon / Illusion Softworks (2003)

## License

GPL-3.0-or-later
