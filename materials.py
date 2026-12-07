"""Material database loader. Reads materials.json (edit THAT to add materials).

JSON over a .py dict so non-coders can add materials without breaking the
add-in: one malformed entry is skipped, not fatal, and no code is executed.

Each entry -> {name, kc11, mc, rake_min, rake_max}. See materials.json header.
"""
import json
import os

_PATH = os.path.join(os.path.dirname(__file__), "materials.json")
DEFAULT_KEY = "al7075"
_FALLBACK_MATERIAL = {
    "name": "Aluminium 7075-T6 (fallback)",
    "kc11": 850.0,
    "mc": 0.23,
    "rake_min": 12.0,
    "rake_max": 20.0,
}


def load_materials(path: str = _PATH) -> dict:
    """Load material definitions from JSON, skipping malformed entries."""
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, json.JSONDecodeError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, m in raw.items():
        if str(key).startswith("_") or not isinstance(m, dict):
            continue
        try:
            rake_lo, rake_hi = sorted((
                float(m.get("rake_min", 0.0)),
                float(m.get("rake_max", 0.0)),
            ))
            entry = {
                "name": str(m["name"]),
                "kc11": float(m["kc11"]),
                "mc": float(m["mc"]),
                "rake_min": rake_lo,
                "rake_max": rake_hi,
            }
        except (KeyError, ValueError, TypeError):
            continue
        if entry["kc11"] <= 0 or not (0.0 < entry["mc"] < 0.5):
            continue
        out[key] = entry
    return out


MATERIALS = load_materials()
if DEFAULT_KEY not in MATERIALS and MATERIALS:
    DEFAULT_KEY = next(iter(MATERIALS))


def get(key: str) -> dict:
    if not MATERIALS:
        return dict(_FALLBACK_MATERIAL)
    return MATERIALS.get(key, MATERIALS[DEFAULT_KEY])
