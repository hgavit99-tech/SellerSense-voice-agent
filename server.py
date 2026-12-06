"""SellerSense: real-time voice sales agent on the Gemini Live API (native audio).
Browser mic (16 kHz PCM16) -> this server -> Gemini Live -> 24 kHz PCM audio back to browser.
"""
import asyncio, json, os, time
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
MODEL = os.getenv("LIVE_MODEL") or ("gemini-live-2.5-flash-preview-native-audio-09-2025" if VERTEX
                                    else "gemini-2.5-flash-native-audio-preview-09-2025")
VOICE = os.getenv("VOICE", "Aoede")
COST_PER_MIN = float(os.getenv("LIVE_COST_PER_MIN_INR", "0"))      # set from the live pricing page
MANUAL_CALL_COST = float(os.getenv("MANUAL_CALL_COST_INR", "0"))   # your assumed cost of a human sales call
START_SENS = os.getenv("VAD_START_SENSITIVITY", "LOW").upper()      # LOW = fewer false barge-ins in noisy shops
END_SENS = os.getenv("VAD_END_SENSITIVITY", "LOW").upper()
SILENCE_MS = int(os.getenv("VAD_SILENCE_MS", "700"))

app = FastAPI()
STATS = {"calls": 0, "seconds": 0.0, "leads": 0, "qualified": 0, "interrupts": 0}

def live_config() -> types.LiveConnectConfig:
    return types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=SYSTEM_PROMPT,
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=VOICE))),
        tools=[types.Tool(function_declarations=tools.TOOL_DECLARATIONS)],
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                start_of_speech_sensitivity=getattr(types.StartSensitivity, f"START_SENSITIVITY_{START_SENS}"),
                end_of_speech_sensitivity=getattr(types.EndSensitivity, f"END_SENSITIVITY_{END_SENS}"),
                prefix_padding_ms=150, silence_duration_ms=SILENCE_MS),
            activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS),  # barge-in
        session_resumption=types.SessionResumptionConfig(),
        context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
    )

def econ() -> dict:
    mins = STATS["seconds"] / 60
    cost = mins * COST_PER_MIN
    q = STATS["qualified"]
    return {**STATS, "minutes": round(mins, 2), "cost_inr": round(cost, 2),
            "cost_per_qualified_lead": round(cost / q, 2) if q and COST_PER_MIN else None,
            "manual_call_cost": MANUAL_CALL_COST or None, "rate_set": bool(COST_PER_MIN)}

@app.get("/")
def index(): return FileResponse(Path(__file__).parent / "static" / "index.html")

@app.get("/api/stats")
def stats(): return econ()

@app.websocket("/ws")
async def ws(sock: WebSocket):
    await sock.accept()
    client = None if MOCK else genai.Client()           # key / Vertex settings come from env
    if MOCK:
        from mock_live import MockLive
        live = MockLive()
    else:
        live = client.aio.live
    t0 = time.time(); STATS["calls"] += 1
    try:
        async with live.connect(model=MODEL, config=live_config()) as session:
            await sock.send_json({"type": "ready", "model": "mock" if MOCK else MODEL})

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
