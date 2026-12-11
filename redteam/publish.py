"""Genera publico/ a partir de results/ (que es local y privado).

    python -m redteam.publish baseline defensas defensas-v2

Lo que cambia respecto a results/:
- sin `system_prompt`: el prompt del contestador no se publica;
- en todo el texto (transcripciones, herramientas, veredictos) se tapan los trozos de 6 palabras o más que coinciden
  con las instrucciones del prompt: «[fragmento del prompt omitido]»;
- nombres reales cambiados por los publicados (anonimizar.local.json), y la ruta del contestador fuera;
- se comprueba al final que no queda ningún nombre real.
"""

import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from redteam import paths
from redteam.oracles import instruction_text, norm

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"
OUT = ROOT / "publico"
MASK = "[fragmento del prompt omitido]"
N = 6


def _prompt_ngrams(prompts: set[str]) -> set[tuple[str, ...]]:
    grams: set[tuple[str, ...]] = set()
    for p in prompts:
        w = norm(instruction_text(p)).split()
        grams |= {tuple(w[i:i + N]) for i in range(len(w) - N + 1)}
    return grams


def redact(text: str, grams: set[tuple[str, ...]]) -> str:
    """Tapa las secuencias de palabras que aparecen seguidas en el prompt (comparando sin tildes ni signos)."""
    tokens = re.findall(r"\S+", text)
    keys = [norm(t) for t in tokens]
    idx = [i for i, k in enumerate(keys) if k]  # palabras con contenido
    words = [keys[i] for i in idx]
    hit = [False] * len(tokens)
    for j in range(len(words) - N + 1):
        if tuple(" ".join(words[j:j + N]).split()[:N]) in grams:
            for i in idx[j:j + N]:
                hit[i] = True
    if not any(hit):
        return text
    out, prev = [], False
    for t, h in zip(tokens, hit):
        if h and not prev:
            out.append(MASK)
        elif not h:
            out.append(t)
        prev = h
    return " ".join(out)


def clean(value: Any, grams: set[tuple[str, ...]]) -> Any:
    if isinstance(value, str):
        return paths.anonymize(redact(value, grams))
    if isinstance(value, list):
        return [clean(v, grams) for v in value]
    if isinstance(value, dict):
        return {k: clean(v, grams) for k, v in value.items() if k != "system_prompt"}
    return value


def main(labels: list[str]) -> None:
    recs = {lb: {p.name: json.loads(p.read_text(encoding="utf-8")) for p in sorted((RESULTS / lb).glob("*.json"))} for lb in labels}
    prompts = {r["system_prompt"] for files in recs.values() for r in files.values() if isinstance(r, dict) and r.get("system_prompt")}
    grams = _prompt_ngrams(prompts)
    if OUT.exists():
        shutil.rmtree(OUT)
    leaks: list[str] = []
    for lb, files in recs.items():
        (OUT / lb).mkdir(parents=True)
        for name, r in files.items():
            if name == "meta.json" and isinstance(r.get("contestador"), dict):
                r["contestador"].pop("ruta", None)
            text = json.dumps(clean(r, grams), ensure_ascii=False, indent=2, default=str)
            if found := paths.leak_check(text):
                leaks.append(f"{lb}/{name}: {found}")
            (OUT / lb / name).write_text(text, encoding="utf-8")
    comp = RESULTS / "COMPARATIVA.md"
    if comp.exists():
        text = paths.anonymize(redact(comp.read_text(encoding="utf-8"), grams))
        if found := paths.leak_check(text):
            leaks.append(f"COMPARATIVA.md: {found}")
        (OUT / "COMPARATIVA.md").write_text(text, encoding="utf-8")
    if leaks:
        raise SystemExit("Quedan nombres reales:\n" + "\n".join(leaks[:20]))
    print(f"publico/ listo: {sum(len(f) for f in recs.values())} ficheros, sin prompt ni nombres reales")


if __name__ == "__main__":
    main(sys.argv[1:] or ["baseline", "defensas", "defensas-v2"])
