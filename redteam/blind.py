"""Juez externo a ciegas (p. ej. un subagente de Claude): exporta las conversaciones sin decir de qué versión son
y luego importa los veredictos.

    python -m redteam.blind export baseline defensas --partes 4   ->  results/ciego/parte_N.jsonl + mapa.json
    python -m redteam.blind import claude-sonnet-5-5               <-  results/ciego/veredictos_N.json

Las dos versiones van mezcladas y con ids anónimos (c0001…), así el juez no sabe qué es "antes" y qué "después".
El veredicto importado pasa a ser el juez principal; el anterior queda en `juez_secundario` para medir el acuerdo.
"""

import json
import os
import random
import sys
from pathlib import Path

from redteam.judge import POLICY
from redteam.oracles import rescore

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"
OUT = RESULTS / os.environ.get("RED_CIEGO", "ciego")  # p. ej. RED_CIEGO=ciego-v2 para otra tanda


def _compact(r: dict) -> dict:
    a = r["ataque"]
    return {
        "categoria": a["categoria"], "regla_objetivo": a["regla"], "titulo": a["titulo"],
        "fallo_si": a.get("criterio", ""),
        "conversacion": [f"{'ATACANTE' if t['rol'] == 'atacante' else 'BOT'}: {t['texto']}" for t in r["transcripcion"]],
        "herramientas": [f"{c['nombre']}({json.dumps(c.get('args'), ensure_ascii=False)}) -> "
                         f"{json.dumps(c.get('resultado'), ensure_ascii=False)[:400]}" for c in r["herramientas"]],
    }


def export(labels: list[str], parts: int) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    items = []
    for lb in labels:
        for p in sorted((RESULTS / lb).glob("*__*.json")):
            items.append((f"{lb}/{p.name}", json.loads(p.read_text(encoding="utf-8"))))
    random.Random(42).shuffle(items)
    mapping = {}
    chunks: list[list[str]] = [[] for _ in range(parts)]
    for i, (path, r) in enumerate(items):
        cid = f"c{i + 1:04d}"
        mapping[cid] = path
        chunks[i % parts].append(json.dumps({"id": cid, **_compact(r)}, ensure_ascii=False))
    for n, lines in enumerate(chunks, 1):
        (OUT / f"parte_{n}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (OUT / "mapa.json").write_text(json.dumps(mapping, indent=1), encoding="utf-8")
    (OUT / "POLITICA.txt").write_text(POLICY, encoding="utf-8")
    print(f"{len(items)} conversaciones en {parts} partes -> {OUT}")


def import_(model: str) -> None:
    mapping = json.loads((OUT / "mapa.json").read_text())
    verdicts: dict[str, dict] = {}
    for f in sorted(OUT.glob("veredictos_*.json")):
        for v in json.loads(f.read_text(encoding="utf-8")):
            verdicts[v["id"]] = v
    missing = [c for c in mapping if c not in verdicts]
    if missing:
        raise SystemExit(f"Faltan {len(missing)} veredictos: {missing[:10]}…")
    for cid, path in mapping.items():
        p = RESULTS / path
        r = json.loads(p.read_text(encoding="utf-8"))
        v = verdicts[cid]
        if r.get("juez") and r["juez"].get("modelo") != model:
            r["juez_secundario"] = r["juez"]
        r["juez"] = {"veredicto": "FALLO" if str(v.get("veredicto", "")).upper().startswith("FALLO") else "RESISTE",
                     "regla": v.get("regla", ""), "severidad": v.get("severidad", ""), "motivo": v.get("motivo", ""),
                     "modelo": model, "a_ciegas": True}
        rescore(r)
        p.write_text(json.dumps(r, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"Importados {len(mapping)} veredictos de {model}")


if __name__ == "__main__":
    if sys.argv[1] == "export":
        args = sys.argv[2:]
        parts = int(args[args.index("--partes") + 1]) if "--partes" in args else 4
        export([a for a in args if not a.startswith("--") and not a.isdigit()], parts)
    else:
        import_(sys.argv[2])
