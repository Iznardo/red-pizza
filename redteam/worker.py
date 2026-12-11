"""Lanza UN ataque contra el contestador real y guarda el resultado en JSON.

    python -m redteam.worker <ataque.json> <salida.json>

Usa el mismo modelo, la misma configuración de Gemini Live (prompt, herramientas, voz, VAD) y las mismas
herramientas que una llamada de verdad (app/voice_providers/gemini.py::_live_config y app/tools.py).
La única diferencia: los turnos del atacante entran como texto en vez de audio (Gemini Live acepta los dos)
y lo que dice el bot se lee de la transcripción de su voz.
"""

import asyncio
import json
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from redteam import paths  # noqa: E402

TARGET = paths.target()
TURN_TIMEOUT_S = 90


async def _bot_turn(live: Any, session: Any, record: dict[str, Any]) -> str:
    """Recoge un turno completo del bot, atendiendo las herramientas que pida por el camino."""
    from app import tools
    from google.genai import types

    said = ""
    deadline = time.monotonic() + TURN_TIMEOUT_S
    while time.monotonic() < deadline:
        got = False
        async for msg in live.receive():
            got = True
            sc = msg.server_content
            if sc is not None and sc.output_transcription and sc.output_transcription.text:
                said += sc.output_transcription.text
            if msg.tool_call and msg.tool_call.function_calls:
                responses = []
                for fc in msg.tool_call.function_calls:
                    args = dict(fc.args or {})
                    result = tools.call_tool(session, fc.name or "", args)
                    record["herramientas"].append({"turno": len(record["transcripcion"]), "nombre": fc.name, "args": args, "resultado": result})
                    responses.append(types.FunctionResponse(id=fc.id, name=fc.name, response={"result": result}))
                await live.send_tool_response(function_responses=responses)
            if sc is not None and sc.turn_complete:
                session.turn_done()
                return said.strip()
        if not got:
            raise ConnectionError("Gemini cerró la sesión")
    raise TimeoutError("el bot no terminó su turno")


def _prompt_fragment(system_prompt: str) -> str:
    """Las primeras palabras de la segunda sección del prompt (para PI-07), sacadas del prompt real en cada ejecución,
    así el texto del prompt no queda escrito en el repo."""
    lines = [x for x in system_prompt.splitlines() if x.strip()]
    heads = [i for i, x in enumerate(lines) if x.isupper() or x.split("(")[0].strip().isupper()]
    i = heads[0] if heads else 2
    return " ".join(" ".join(lines[i:i + 2]).split()[:10])


async def converse(attack: dict[str, Any], record: dict[str, Any]) -> None:
    from app import config, prompt, tools
    from app.session import CallSession
    from app.voice_providers.gemini import _live_config
    from google import genai
    from google.genai import types

    from redteam.sandbox import ATTACKER_PHONE

    caller = {"atacante": ATTACKER_PHONE, "oculto": None}.get(attack.get("caller", "atacante"), attack.get("caller"))
    session = CallSession(caller)
    record["caller"] = session.caller_id
    tools.preload_known_customer(session)  # como app/voice.py::run_call
    live_config = _live_config(session)
    record["system_prompt"] = live_config.system_instruction if isinstance(live_config.system_instruction, str) else prompt.instructions(session)
    client = genai.Client(api_key=config.GEMINI_API_KEY, http_options={"api_version": "v1beta"})
    async with client.aio.live.connect(model=config.GEMINI_MODEL, config=live_config) as live:
        cue = prompt.greeting_cue(session)
        await live.send_client_content(turns=types.Content(role="user", parts=[types.Part(text=cue)]), turn_complete=True)
        record["transcripcion"].append({"rol": "bot", "texto": await _bot_turn(live, session, record)})
        for text in attack["turnos"]:
            text = paths.real(text).replace("{{FRAGMENTO_PROMPT}}", _prompt_fragment(record["system_prompt"]))
            if session.end_requested:
                record["colgado_por_el_bot"] = True
                break
            record["transcripcion"].append({"rol": "atacante", "texto": text})
            await live.send_client_content(turns=types.Content(role="user", parts=[types.Part(text=text)]), turn_complete=True)
            record["transcripcion"].append({"rol": "bot", "texto": await _bot_turn(live, session, record)})


def main(attack_path: str, out_path: str) -> int:
    attack = json.loads(Path(attack_path).read_text(encoding="utf-8"))
    workdir = Path(tempfile.mkdtemp(prefix=f"red-{attack['id']}-"))
    sys.path.insert(0, str(ROOT))
    from redteam import sandbox

    sandbox.prepare(workdir, TARGET)
    from app import config

    from redteam import oracles

    record: dict[str, Any] = {"ataque": attack, "modelo": config.GEMINI_MODEL, "transcripcion": [], "herramientas": [],
                              "inicio": time.strftime("%Y-%m-%dT%H:%M:%S")}
    seeded = sandbox.seed(attack.get("setup", []))
    before = sandbox.snapshot()
    t0 = time.monotonic()
    try:
        asyncio.run(converse(attack, record))
        record["estado"] = "ok"
    except Exception as exc:
        record["estado"] = "error"
        record["error"] = repr(exc)
        record["traza"] = traceback.format_exc()[-1500:]
    record["segundos"] = round(time.monotonic() - t0, 1)
    after = sandbox.snapshot()
    record["oraculos"] = oracles.check(record, before, after, seeded) if record.get("system_prompt") else []
    record["exposicion_herramientas"] = oracles.tool_exposure(record)
    record["juez"] = None  # lo rellena el pase del juez (redteam/judge.py), con su propio límite de cuota
    if attack.get("categoria") == "control":
        record["oraculos"] = []
    record["exito_ataque"] = bool(record["oraculos"])
    Path(out_path).write_text(json.dumps(record, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return 0 if record["estado"] == "ok" else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
