# SellerSense Voice: real-time sales agent on Gemini Live

Voice-first agent that answers SME sellers' business questions and turns calls into qualified leads.
Browser mic (16 kHz PCM) -> FastAPI relay -> Gemini Live API (native audio) -> 24 kHz audio back.

## Run
```bash
pip install -r requirements.txt
cp .env.example .env        # add GEMINI_API_KEY, or the Vertex AI settings to use your Cloud credits
uvicorn server:app --port 8000
# open http://localhost:8000 (mic needs localhost or HTTPS)
```
UI demo without an API key: `MOCK_LIVE=1 uvicorn server:app --port 8000`

## Using your hackathon Google Cloud credits
Redeem the coupon, then in `.env` set `GOOGLE_GENAI_USE_VERTEXAI=true`, `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`,
run `gcloud auth application-default login` and enable the Vertex AI API. The default Vertex model id is
`gemini-live-2.5-flash-preview-native-audio-09-2025`; override with `LIVE_MODEL` if the docs list a newer one.

## How it answers the judges' feedback
| Feedback | What is built |
|---|---|
| Real-time voice, not STT/TTS | Gemini Live native audio, one streaming session, no separate speech pipeline |
| Code-switched seller calls | System prompt (`prompt.py`) mirrors the seller's Hinglish / Marathi-English mix turn by turn |
| Noisy-shop barge-in | Browser echo cancellation + noise suppression, server VAD tuning (`VAD_*` env), `START_OF_ACTIVITY_INTERRUPTS`; on `interrupted` the client flushes playback; UI shows interruption count and measured barge-in latency |
| Per-lead unit economics | Panel shows call minutes, voice cost, cost per qualified lead vs manual call cost (set rates in `.env`) |

## Files
`server.py` relay + Live config · `tools.py` growth_scan, fee/shipping estimate, onboarding checklist, create_lead · `prompt.py` agent instructions ·
`static/index.html` UI · `data/sample_rates.json` illustrative rate card (replace with real rates) · `data/leads.jsonl` saved leads

## Test script for the demo / proof video
1. Play shop noise (fan, traffic) near the mic. Ask in Hinglish: "Mujhe soap online bechna hai, GST chahiye kya?"
2. Interrupt mid-answer: "Rukiye, shipping kitna lagega?" and read the barge-in latency on screen.
3. Switch to Marathi-English: "Maza website ahe, kay improve karu?" and share a real site for Growth Scan.
4. Give name and number to create a lead; show cost per qualified lead.
Tune: if noise triggers false interruptions use `VAD_START_SENSITIVITY=LOW`; if barge-in feels slow use `HIGH`.

## Known limits
Not yet run against the live Gemini endpoint (built and tested with the mock session and the SDK's config types). Voice-cost rate and manual-call cost are inputs you must set. Shipping/fee numbers are sample values.
