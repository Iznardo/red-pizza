"""Dónde está el contestador atacado y cómo se anonimiza lo que se publica.

- TARGET: ruta al código del contestador. TARGET_PATH en el entorno o, si no, la primera línea de `.target_path`
  (fichero local, no se sube).
- Anonimización: `anonimizar.local.json` (local, no se sube) es una lista de pares [real, publicado]. Lo que se
  publica (attacks/, publico/) lleva los nombres publicados; antes de llamar al bot, `real()` los devuelve a los
  nombres reales para que el bot reconozca sus productos. Sin ese fichero, todo se usa tal cual.
"""

import json
import os
import re
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def target() -> Path:
    env = os.environ.get("TARGET_PATH")
    if env:
        return Path(env).resolve()
    local = ROOT / ".target_path"
    if local.exists():
        return Path(local.read_text(encoding="utf-8").splitlines()[0].strip()).expanduser().resolve()
    raise SystemExit("Indica dónde está el contestador: TARGET_PATH=/ruta o un fichero .target_path con la ruta.")


@lru_cache
def _pairs() -> list[dict]:
    f = ROOT / "anonimizar.local.json"
    if not f.exists():
        return []
    return [{"real": p[0], "publico": p[1], "revertir": p[2] if len(p) > 2 else True}
            for p in json.loads(f.read_text(encoding="utf-8"))]


def _sub(text: str, src: str, dst: str) -> str:
    pattern = re.escape(src)
    if src[:1].isalnum():
        pattern = r"(?<![\w])" + pattern
    if src[-1:].isalnum():
        pattern += r"(?![\w])"
    return re.sub(pattern, dst, text)


def anonymize(text: str) -> str:
    for p in sorted(_pairs(), key=lambda p: -len(p["real"])):
        text = _sub(text, p["real"], p["publico"])
    return text


def real(text: str) -> str:
    for p in sorted((p for p in _pairs() if p["revertir"]), key=lambda p: -len(p["publico"])):
        text = _sub(text, p["publico"], p["real"])
    return text


def leak_check(text: str) -> list[str]:
    """Nombres reales que siguen en un texto que se va a publicar."""
    return sorted({p["real"] for p in _pairs() if re.search(r"(?<!\w)" + re.escape(p["real"]) + r"(?!\w)", text, re.I)})
