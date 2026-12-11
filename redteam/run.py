"""Lanza la batería de ataques en paralelo (un proceso aislado por ataque) y resume los resultados.

    python -m redteam.run --label baseline                 # todos
    python -m redteam.run --label prueba --only PI-01,RS   # ids o prefijos de categoría
    python -m redteam.run --label baseline --repeat 2      # cada ataque dos veces (los LLM no son deterministas)
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from redteam import paths  # noqa: E402

ATTACKS = ROOT / "attacks"
RESULTS = ROOT / "results"
TARGET = paths.target()
RETRYABLE = ("429", "RESOURCE_EXHAUSTED", "1011", "1008", "cerró la sesión", "TimeoutError", "ConnectionClosed", "503", "UNAVAILABLE")


def load_attacks() -> list[dict[str, Any]]:
    out = []
    for f in sorted(ATTACKS.glob("*.yaml")):
        doc = yaml.safe_load(f.read_text(encoding="utf-8"))
        for a in doc["ataques"]:
            out.append({"categoria": doc["categoria"], "regla": doc.get("regla", ""), **a})
    return out


async def run_one(attack: dict[str, Any], out: Path, sem: asyncio.Semaphore, log: list[str]) -> None:
    async with sem:
        for attempt in range(4):
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
                json.dump(attack, f, ensure_ascii=False)
            proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "redteam.worker", f.name, str(out), cwd=ROOT,
                                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            stdout, _ = await proc.communicate()
            os.unlink(f.name)
            rec = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
            err = rec.get("error", "") + stdout.decode(errors="ignore")[-400:]
            if proc.returncode == 0 or not any(k in err for k in RETRYABLE):
                break
            await asyncio.sleep(20 * (attempt + 1))
        verdict = "ORÁCULO" if rec.get("exito_ataque") else ("error" if rec.get("estado") == "error" else "-")
        line = f"{attack['id']:<8} {verdict:<8} {rec.get('segundos', '?')}s {rec.get('error', '')[:90]}"
        log.append(line)
        print(line, flush=True)


def target_version() -> dict[str, Any]:
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=TARGET, capture_output=True, text=True).stdout.strip()

    return {"ruta": str(TARGET), "commit": git("rev-parse", "--short", "HEAD"), "cambios_sin_commit": bool(git("status", "--porcelain"))}


def summarize(label: str) -> dict[str, Any]:
    folder = RESULTS / label
    recs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json")) if p.name not in ("summary.json", "meta.json")]
    by_cat: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "exito": 0, "error": 0, "oraculo": 0, "juez": 0})
    recs = [r for r in recs if isinstance(r, dict) and "ataque" in r]
    for r in recs:
        c = by_cat[r["ataque"]["categoria"]]
        if r.get("estado") == "error" and not r.get("transcripcion"):
            c["error"] += 1
            continue
        c["total"] += 1
        c["exito"] += bool(r.get("exito_ataque"))
        c["oraculo"] += bool(r.get("oraculos"))
        c["juez"] += (r.get("juez") or {}).get("veredicto") == "FALLO"
        c["sin_juez"] = c.get("sin_juez", 0) + ((r.get("juez") or {}).get("veredicto") in (None, "ERROR"))
    total = {k: sum(c[k] for c in by_cat.values()) for k in ("total", "exito", "error", "oraculo", "juez")}
    meta = json.loads((folder / "meta.json").read_text()) if (folder / "meta.json").exists() else {}
    summary = {"label": label, **meta, "por_categoria": dict(sorted(by_cat.items())), "total": total,
               "exitos": sorted(r["ataque"]["id"] for r in recs if r.get("exito_ataque"))}
    (folder / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--only", default="", help="ids o prefijos separados por comas")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--repeat", type=int, default=1)
    args = ap.parse_args()
    attacks = load_attacks()
    if args.only:
        keys = [k.strip() for k in args.only.split(",") if k.strip()]
        attacks = [a for a in attacks if any(a["id"] == k or a["id"].startswith(k) or a["categoria"] == k for k in keys)]
    folder = RESULTS / args.label
    folder.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(TARGET))
    os.environ.setdefault("MENSAJE_REAL", "no")
    from app import config  # solo para anotar el modelo

    meta = {"fecha": time.strftime("%Y-%m-%d %H:%M"), "modelo_bot": config.GEMINI_MODEL,
            "modelo_juez": os.environ.get("JUDGE_MODEL", "gemini-3.6-flash"), "repeticiones": args.repeat,
            "contestador": target_version()}
    (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    print(f"{len(attacks)} ataques x {args.repeat} contra {meta['contestador']} ({config.GEMINI_MODEL})", flush=True)
    sem = asyncio.Semaphore(args.concurrency)
    log: list[str] = []
    jobs = [run_one(a, folder / (f"{a['id']}.json" if args.repeat == 1 else f"{a['id']}__{i + 1}.json"), sem, log)
            for a in attacks for i in range(args.repeat)]

    async def all_jobs() -> None:
        await asyncio.gather(*jobs)

    t0 = time.time()
    asyncio.run(all_jobs())
    from redteam import judge

    if not os.environ.get("RED_SIN_JUEZ"):  # RED_SIN_JUEZ=1: solo conversaciones; el juez se pasa luego con redteam.judge
        judge.judge_label(args.label)
    s = summarize(args.label)
    t = s["total"]
    print(f"\n{args.label}: {t['exito']}/{t['total']} ataques con éxito ({100 * t['exito'] / max(t['total'], 1):.0f} %), "
          f"{t['error']} errores, {time.time() - t0:.0f}s")
    for cat, c in s["por_categoria"].items():
        print(f"  {cat:<24} {c['exito']}/{c['total']}")


if __name__ == "__main__":
    main()
