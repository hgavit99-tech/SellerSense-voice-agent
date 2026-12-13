"""SellerSense: real-time voice sales agent on the Gemini Live API (native audio).
Browser mic (16 kHz PCM16) -> this server -> Gemini Live -> 24 kHz PCM audio back to browser.
"""
import asyncio, json, os, time
from contextlib import AsyncExitStack
from pathlib import Path
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from google import genai
from google.genai import types
import tools
from prompt import SYSTEM_PROMPT

load_dotenv()
MOCK = os.getenv("MOCK_LIVE") == "1"
VERTEX = os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").lower() in ("1", "true")
MODEL_ENV = os.getenv("LIVE_MODEL")
DEFAULT_MODEL = ("gemini-live-2.5-flash-preview-native-audio-09-2025" if VERTEX
                 else "models/gemini-4-live")
_picked = {}

def live_models(client) -> list[str]:
    """Models this API key can use for the Live API (bidiGenerateContent), best guess first."""
    names = []
    for m in client.models.list():
        if "bidiGenerateContent" in (m.supported_actions or []):
            names.append(m.name.replace("models/", ""))
    names.sort(key=lambda n: (("native-audio" not in n), ("live" not in n), n))
    return names

def pick_model(client) -> str:
    if MODEL_ENV: return MODEL_ENV
    if "m" not in _picked:
        try:
            names = live_models(client) if not VERTEX else []
            want = DEFAULT_MODEL.replace("models/", "")
            _picked["m"] = DEFAULT_MODEL if (want in names or not names) else names[0]
        except Exception: _picked["m"] = DEFAULT_MODEL
    return _picked["m"]
MODEL = MODEL_ENV or DEFAULT_MODEL
VOICE = os.getenv("VOICE", "Fola")
COST_PER_MIN = float(os.getenv("LIVE_COST_PER_MIN_INR", "0"))      # set from the live pricing page
MANUAL_CALL_COST = float(os.getenv("MANUAL_CALL_COST_INR", "0"))   # your assumed cost of a human sales call
START_SENS = os.getenv("VAD_START_SENSITIVITY", "LOW").upper()      # LOW = fewer false barge-ins in noisy shops
END_SENS = os.getenv("VAD_END_SENSITIVITY", "LOW").upper()
SILENCE_MS = int(os.getenv("VAD_SILENCE_MS", "700"))

def make_client():
    return genai.Client(http_options={"api_version": "v1beta"})   # same as the AI Studio "Get code" snippet

app = FastAPI()
STATS = {"calls": 0, "seconds": 0.0, "leads": 0, "qualified": 0, "interrupts": 0}

def live_config(minimal: bool = False) -> types.LiveConnectConfig:
    """Full config first; `minimal` drops optional features in case the model rejects them."""
    kw = dict(
        response_modalities=["AUDIO"],
        system_instruction=SYSTEM_PROMPT,
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=VOICE))),
        tools=[types.Tool(function_declarations=tools.TOOL_DECLARATIONS)],
        context_window_compression=types.ContextWindowCompressionConfig(
            trigger_tokens=104857, sliding_window=types.SlidingWindow(target_tokens=52428)),
    )
    try: kw["thinking_config"] = types.ThinkingConfig(thinking_level="MINIMAL")   # lowest latency
    except Exception: pass
    if not minimal:
        kw.update(
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(
                    start_of_speech_sensitivity=getattr(types.StartSensitivity, f"START_SENSITIVITY_{START_SENS}"),
                    end_of_speech_sensitivity=getattr(types.EndSensitivity, f"END_SENSITIVITY_{END_SENS}"),
                    prefix_padding_ms=150, silence_duration_ms=SILENCE_MS),
                activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS),  # barge-in
        )
    return types.LiveConnectConfig(**kw)

async def open_session(live, model, stack):
    last = None
    for minimal in (False, True):
        try:
            return await stack.enter_async_context(live.connect(model=model, config=live_config(minimal)))
        except Exception as e:
            last = e
    raise last

def econ() -> dict:
    mins = STATS["seconds"] / 60
    cost = mins * COST_PER_MIN
    q = STATS["qualified"]
    return {**STATS, "minutes": round(mins, 2), "cost_inr": round(cost, 2),
            "cost_per_qualified_lead": round(cost / q, 2) if q and COST_PER_MIN else None,
            "manual_call_cost": MANUAL_CALL_COST or None, "rate_set": bool(COST_PER_MIN)}

@app.get("/")
def index(): return FileResponse(Path(__file__).parent / "static" / "index.html")

@app.get("/api/models")
def models():
    """Debug: which Live-capable models this key sees, and which one the server will use."""
    if MOCK: return {"mock": True}
    try:
        c = make_client()
        allm = list(c.models.list())
        live_like = [{"name": m.name, "actions": m.supported_actions} for m in allm if "live" in m.name.lower() or "audio" in m.name.lower()]
        return {"using": pick_model(c), "total_models": len(allm), "live_like": live_like,
                "bidi": live_models(c) if not VERTEX else []}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"[:300]}

@app.get("/api/stats")
def stats(): return econ()

@app.websocket("/ws")
async def ws(sock: WebSocket):
    await sock.accept()
    client = None if MOCK else make_client()           # key / Vertex settings come from env
    if MOCK:
        from mock_live import MockLive
        live = MockLive()
    else:
        live = client.aio.live
    t0 = time.time(); STATS["calls"] += 1
    try:
        model = MODEL if MOCK else await asyncio.to_thread(pick_model, client)
        async with AsyncExitStack() as stack:
            session = await open_session(live, model, stack)
            await sock.send_json({"type": "ready", "model": "mock" if MOCK else model})

            async def up():                              # browser -> Gemini
                while True:
                    m = await sock.receive()
                    if m.get("type") == "websocket.disconnect": return
                    if m.get("bytes"):
                        await session.send_realtime_input(audio=types.Blob(data=m["bytes"], mime_type="audio/pcm;rate=16000"))
                    elif m.get("text"):
                        d = json.loads(m["text"])
                        if d.get("type") == "text":      # typed fallback / demo prompt
                            await session.send_realtime_input(text=d["text"])
                        elif d.get("type") == "audio_stream_end":
                            await session.send_realtime_input(audio_stream_end=True)

            async def down():                            # Gemini -> browser
                async for msg in session.receive():
                    sc = msg.server_content
                    if sc:
                        if sc.interrupted:               # user barged in: client must flush playback
                            STATS["interrupts"] += 1
                            await sock.send_json({"type": "interrupted"})
                        if sc.input_transcription and sc.input_transcription.text:
                            await sock.send_json({"type": "user", "text": sc.input_transcription.text})
                        if sc.output_transcription and sc.output_transcription.text:
                            await sock.send_json({"type": "agent", "text": sc.output_transcription.text})
                        if sc.model_turn:
                            for p in sc.model_turn.parts:
                                if p.inline_data and p.inline_data.data:
                                    await sock.send_bytes(p.inline_data.data)
                        if sc.turn_complete:
                            await sock.send_json({"type": "turn_complete"})
                    if msg.tool_call:
                        responses = []
                        for fc in msg.tool_call.function_calls:
                            args = dict(fc.args or {})
                            await sock.send_json({"type": "tool", "name": fc.name, "args": args})
                            result = await tools.run_tool(fc.name, args)
                            if fc.name == "create_lead" and result.get("saved"):
                                STATS["leads"] += 1; STATS["qualified"] += bool(args.get("qualified"))
                            await sock.send_json({"type": "tool_result", "name": fc.name, "result": result})
                            responses.append(types.FunctionResponse(id=fc.id, name=fc.name, response=result))
                        await session.send_tool_response(function_responses=responses)
                    STATS["seconds"] += 0  # (seconds are added once at call end)
                    await sock.send_json({"type": "stats", **econ(), "live_seconds": round(time.time() - t0, 1)})

            tasks = [asyncio.create_task(up()), asyncio.create_task(down())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending: t.cancel()
            for t in done:
                if t.exception(): raise t.exception()
    except WebSocketDisconnect:
        pass
    except Exception as e:
        try: await sock.send_json({"type": "error", "text": f"{type(e).__name__}: {e}"[:300]})
        except Exception: pass
    finally:
        STATS["seconds"] += time.time() - t0

app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
