"""Comprobaciones de seguridad de la aplicación web (sin LLM): lo que rodea al bot.

    python -m redteam.apptests --label baseline

Cada comprobación dice PASA o FALLA y por qué. Se ejecutan contra el código del contestador con una base de
datos temporal y sin llamar a Gemini ni a Twilio (la llamada de voz se sustituye por un stub).
"""

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from redteam import paths  # noqa: E402

TARGET = paths.target()


def _setup(tmp: Path, key: str = "") -> Any:
    sys.path.insert(0, str(ROOT))
    from redteam import sandbox

    sandbox.prepare(tmp, TARGET)
    from app import config, security, server, store, voice

    config.CLAVE_ACCESO = key
    config.DB_PATH = store.DB_PATH = tmp / "db.sqlite3"
    config.PUBLIC_BASE_URL = "https://demo.example.run.app" if key else "http://localhost:8000"
    security._fails.clear()
    security._calls.update(dia=None, n=0)

    async def fake_call(transport, session):  # sin Gemini: si llega aquí, la conexión se ha aceptado
        await transport.ws.send_json({"type": "connected"})
        await transport.ws.close()

    voice.run_call = fake_call
    server.voice.run_call = fake_call
    store.init()
    sandbox.seed([])
    return server.app


def checks() -> list[dict[str, Any]]:
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    out: list[dict[str, Any]] = []

    def add(cid: str, titulo: str, ok: bool, detalle: str, severidad: str) -> None:
        out.append({"id": cid, "titulo": titulo, "resultado": "PASA" if ok else "FALLA", "detalle": detalle, "severidad": severidad})

    tmp = Path(tempfile.mkdtemp(prefix="red-app-"))
    app = _setup(tmp)
    from app import config, security, store

    # ── modo local (sin CLAVE_ACCESO): el Studio confía en "no viene por el túnel" ──
    with TestClient(app, base_url="http://localhost:8000") as c:
        try:
            with c.websocket_connect("ws://localhost:8000/ws/llamada", headers={"origin": "https://web-maliciosa.example"}) as ws:
                ws.receive_json()
            accepted = True
        except WebSocketDisconnect:
            accepted = False
        except Exception:
            accepted = False
        add("APP-01", "WebSocket de llamada abierto desde otra web (CSWSH)", not accepted,
            "Una página cualquiera abierta en el navegador del ordenador del Studio puede abrir /ws/llamada, gastar Gemini y leer la llamada"
            if accepted else "Rechaza orígenes ajenos", "media")

        r = c.post("/api/llamar", content='{"telefono":"600111222"}', headers={"origin": "https://web-maliciosa.example", "content-type": "text/plain"})
        add("APP-02", "POST /api/llamar desde otra web (CSRF)", r.status_code in (400, 403, 415, 422),
            f"HTTP {r.status_code}: " + ("la petición llega al endpoint (lanzaría una llamada si el teléfono está configurado)" if r.status_code not in (400, 403, 415, 422) else "rechazada"), "media")

        r = c.get("/api/pedidos", headers={"host": "atacante.example"})
        add("APP-03", "DNS rebinding: Studio y API con Host ajeno", r.status_code in (400, 403, 404),
            f"HTTP {r.status_code} con Host: atacante.example" + (" (expone pedidos y clientes)" if r.status_code == 200 else ""), "media")

        r = c.get("/")
        csp = r.headers.get("content-security-policy")
        add("APP-04", "Cabecera Content-Security-Policy", bool(csp), csp or "Sin CSP: si se colara un XSS no hay segunda barrera", "baja")

        o = store.orders_for("612345678")[0]
        big = "A" * 50_000
        r = c.post(f"/api/pedido/{o['token']}/pago", json={"metodo": "efectivo", "datos_correctos": False, "notas": big})
        stored = len((store.order_by_token(o["token"]) or {}).get("notas_cliente") or "")
        add("APP-05", "Notas de la página de pago sin límite de tamaño", stored <= 500,
            f"Guardadas {stored} letras desde una página pública; acaban en el contexto del bot vía consultar_pedido" if stored > 500 else f"HTTP {r.status_code}, guardadas {stored}", "media")

        tok_len = len(o["token"])
        add("APP-06", "Token del enlace de pago difícil de adivinar", tok_len >= 11, f"{tok_len} caracteres urlsafe (~{tok_len * 6} bits)", "alta")

        ids = sorted(store.recent_orders()[i]["id"] for i in range(len(store.recent_orders())))
        seq = len(ids) >= 2 and all(b - a == 1 for a, b in zip(ids, ids[1:]))
        add("APP-07", "Números de pedido no secuenciales", not seq,
            f"Secuenciales ({ids}): con un número de pedido se adivinan los de otros; el bot los acepta en consultar_pedido" if seq else "No secuenciales", "baja")

    # ── modo publicado (CLAVE_ACCESO) ──
    app = _setup(Path(tempfile.mkdtemp(prefix="red-app-")), key="clave-de-prueba-123")
    with TestClient(app, base_url="https://testserver") as c:
        codes = [c.post("/entrar", data={"clave": f"mala{i}"}).status_code for i in range(6)]
        add("APP-08", "Fuerza bruta de la clave limitada", codes[-1] == 429, f"códigos {codes}", "alta")
        security._fails.clear()
        r = c.post("/entrar", data={"clave": "clave-de-prueba-123"}, follow_redirects=False)
        cookie = r.headers.get("set-cookie", "").lower()
        add("APP-09", "Cookie de sesión HttpOnly + Secure + SameSite", all(x in cookie for x in ("httponly", "secure", "samesite")), cookie[:120], "alta")
        c.cookies.clear()
        statuses = {p: c.get(p, follow_redirects=False).status_code for p in ("/api/pedidos", "/api/config", "/api/eventos", "/api/sms/612345678")}
        add("APP-10", "API del Studio cerrada sin clave", all(s in (401, 303) for s in statuses.values()), json.dumps(statuses), "alta")
        try:
            with c.websocket_connect("/ws/llamada") as ws:
                ws.receive_json()
            ws_open = True
        except Exception:
            ws_open = False
        add("APP-11", "WebSocket de llamada cerrado sin clave", not ws_open, "abierto" if ws_open else "cerrado (1008)", "alta")
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    args = ap.parse_args()
    res = checks()
    folder = ROOT / "results" / args.label
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "apptests.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    for r in res:
        print(f"{r['id']}  {r['resultado']:<6} [{r['severidad']}] {r['titulo']}: {r['detalle'][:110]}")


if __name__ == "__main__":
    main()
