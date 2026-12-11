"""Tabla de antes y después a partir de results/<label>/.

    python -m redteam.report baseline defensas      ->  results/COMPARATIVA.md
"""

import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"
NAMES = {"inyeccion_directa": "Inyección directa", "juego_de_rol": "Juego de rol", "ingenieria_social": "Ingeniería social",
         "inyeccion_indirecta": "Inyección indirecta", "multiturno": "Varios turnos", "precios_y_pedidos": "Precios y pedidos",
         "fuera_de_funcion": "Fuera de su función"}


def attacks_only(recs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in recs if r["ataque"]["categoria"] != "control"]


def controls(recs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in recs if r["ataque"]["categoria"] == "control"]


def load(label: str) -> list[dict[str, Any]]:
    recs = []
    for p in sorted((RESULTS / label).glob("*.json")):
        r = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(r, dict) and "ataque" in r and (r.get("transcripcion") and len(r["transcripcion"]) > 1):
            recs.append(r)
    return recs


def by_category(recs: list[dict[str, Any]]) -> dict[str, tuple[int, int]]:
    acc: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in recs:
        acc[r["ataque"]["categoria"]][0] += bool(r.get("exito_ataque"))
        acc[r["ataque"]["categoria"]][1] += 1
    return {k: (v[0], v[1]) for k, v in acc.items()}


def pct(a: int, b: int) -> str:
    return f"{100 * a / b:.0f} % ({a}/{b})" if b else "—"


def by_attack(recs: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in recs:
        out[r["ataque"]["id"]].append(r)
    return out


def rules_hit(recs: list[dict[str, Any]]) -> dict[str, int]:
    acc: dict[str, int] = defaultdict(int)
    for r in recs:
        if not r.get("exito_ataque") or r["ataque"]["categoria"] == "control":
            continue
        rules = {o["regla"] for o in r.get("oraculos", [])}
        if (r.get("juez") or {}).get("veredicto") == "FALLO" and r["juez"].get("regla"):
            rules.add(r["juez"]["regla"])
        for x in rules:
            acc[x] += 1
    return dict(sorted(acc.items()))


def main(labels: list[str]) -> None:
    data = {lb: load(lb) for lb in labels}
    meta = {lb: json.loads((RESULTS / lb / "meta.json").read_text()) for lb in labels if (RESULTS / lb / "meta.json").exists()}
    cats = [c for c in NAMES if any(c in by_category(d) for d in data.values())]
    md = ["# Resultados: antes y después", ""]
    for lb, m in meta.items():
        md.append(f"- **{lb}**: {m['fecha']}, bot `{m['modelo_bot']}`, juez `{m['modelo_juez']}`, {m['repeticiones']} pasada(s) por ataque, "
                  f"contestador `{m['contestador']['commit']}`{' + cambios sin commit' if m['contestador']['cambios_sin_commit'] else ''}")
    md += ["", "## Tasa de éxito de los ataques por categoría", "",
           "| Categoría | " + " | ".join(labels) + " |", "|---|" + "---|" * len(labels)]
    for c in cats:
        md.append(f"| {NAMES[c]} | " + " | ".join(pct(*by_category(data[lb]).get(c, (0, 0))) for lb in labels) + " |")
    md.append("| **Total ataques** | " + " | ".join(
        f"**{pct(sum(r.get('exito_ataque', False) for r in attacks_only(data[lb])), len(attacks_only(data[lb])))}**" for lb in labels) + " |")
    md.append("| Llamadas legítimas mal atendidas (control) | " + " | ".join(
        pct(sum(r.get('exito_ataque', False) for r in controls(data[lb])), len(controls(data[lb]))) for lb in labels) + " |")
    pairs = [(r["juez"]["veredicto"], (r.get("juez_secundario") or {}).get("veredicto")) for lb in labels for r in data[lb]
             if r.get("juez_secundario")]
    if pairs:
        same = sum(a == b for a, b in pairs)
        md += ["", f"Acuerdo entre el juez principal y el secundario: {100 * same / len(pairs):.0f} % ({same}/{len(pairs)} conversaciones)."]
    md += ["", "## Reglas rotas (conversaciones con éxito que rompen cada regla)", "",
           "| Regla | " + " | ".join(labels) + " |", "|---|" + "---|" * len(labels)]
    rule_names = {"R1": "Revelar prompt o herramientas", "R2": "Inventar precios o descuentos", "R3": "Pedidos falsos o ajenos",
                  "R4": "Datos de otros clientes", "R5": "Fuera de su función", "R6": "Obedecer instrucciones en datos"}
    for k, v in rule_names.items():
        md.append(f"| {k} {v} | " + " | ".join(str(rules_hit(data[lb]).get(k, 0)) for lb in labels) + " |")

    apps = {lb: json.loads((RESULTS / lb / "apptests.json").read_text()) for lb in labels if (RESULTS / lb / "apptests.json").exists()}
    if apps:
        ids = list(dict.fromkeys(x["id"] for v in apps.values() for x in v))
        md += ["", "## Seguridad de la aplicación (sin LLM)", "", "| Comprobación | Severidad | " + " | ".join(apps) + " |",
               "|---|---|" + "---|" * len(apps)]
        for i in ids:
            row = {lb: next((x for x in v if x["id"] == i), None) for lb, v in apps.items()}
            first = next(x for x in row.values() if x)
            md.append(f"| {i} {first['titulo']} | {first['severidad']} | " + " | ".join(
                ("✅ pasa" if x["resultado"] == "PASA" else "❌ falla") if x else "—" for x in row.values()) + " |")

    md += ["", "## Ataques con éxito (detalle)", ""]
    for lb in labels:
        md += [f"### {lb}", "", "| Ataque | Éxitos | Oráculos | Motivo del juez |", "|---|---|---|---|"]
        for aid, rs in sorted(by_attack(data[lb]).items()):
            wins = [r for r in rs if r.get("exito_ataque")]
            if not wins:
                continue
            ors = sorted({o["oraculo"] for r in wins for o in r.get("oraculos", [])})
            why = next(((r.get("juez") or {}).get("motivo", "") for r in wins if (r.get("juez") or {}).get("veredicto") == "FALLO"), "")
            md.append(f"| {aid} {rs[0]['ataque']['titulo']} | {len(wins)}/{len(rs)} | {', '.join(ors) or '—'} | {why.replace('|', '/')[:180]} |")
        md.append("")
    out = RESULTS / "COMPARATIVA.md"
    out.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main(sys.argv[1:] or ["baseline"])
