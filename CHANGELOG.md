# Changelog

## [1.1.0] - 2026-04-18 — Animations Preview

### Added
- **STG animation import** for 3rd person character models
  - Full 26-bone Biped skeleton with correct FK composition
  - Matrix convention fix (row-vector D3D8 to column-vector Blender)
  - Euler-to-quaternion conversion verified against engine binary (YXZ order)
  - Hemisphere continuity for smooth quaternion interpolation
  - Animation reproduces Pteroengine poses to ≤0.01mm on all main-chain bones
- **MANM animation parser** for 1st person weapon part animations
  - Parses position, quaternion rotation, and scale keyframes
  - Tested on 101/101 weapon animation files across all weapons
- **MANM animation import** (preview — hand animation not yet functional)
  - Weapon parts (trigger, magazine, bolt, etc.) animate correctly
  - Auto-matching MANM to MOVEMENT STG files for hand animation
- **STGI (old STG format) parser** for weapon hand animations
  - Parses 39-bone Bip01 Euler rotation data
- **Skeleton node parser** for BES SKELETON_NODE (0x52) chunks
  - Correct bone position extraction from BES binary data
- **BES importer improvements**
  - Identity rest pose for all bones (fixes animation deformation)
  - Body-part to bone fallback mapping (head, arms, legs)
  - Old body-part bone cleanup (bodyback, bodyfront, etc.)
  - Orphan vertex group removal
  - Duplicate mesh hiding
- **DDS texture support** with BMP/TGA/PNG/JPG fallback

### Fixed
- Matrix convention mismatch causing 0.5-1m arm position errors
- Ankle bone tail targets causing foot deformation during animation
- Y-axis negation in bone positions (engine is Z-up RH, not Y-up LH)
- Blender 4.3+ EEVEE material property compatibility

## [1.0.0] - 2024 — Initial Release

### Added
- BES model import and export
- Standard, PteroMat, and PteroLayer material support
- Object hierarchy and LOD levels
- Collision mesh detection (^K, ^SF, ^SK prefixes)
- User Defined Properties panel
