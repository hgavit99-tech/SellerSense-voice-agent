"""Offline stand-in for the Gemini Live session so the UI/relay can be demoed without an API key (MOCK_LIVE=1)."""
import asyncio, math, struct
from types import SimpleNamespace as NS

def _beep(ms=400, hz=440, rate=24000):
    n = int(rate * ms / 1000)
    return b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * hz * i / rate))) for i in range(n))

class MockSession:
    def __init__(self): self.q = asyncio.Queue(); self.bytes_in = 0; self.fired = False
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def send_realtime_input(self, audio=None, **kw):
        self.bytes_in += len(audio.data)
        if not self.fired and self.bytes_in > 16000 * 2 * 1.5:   # after ~1.5 s of speech
            self.fired = True
            await self.q.put(NS(server_content=NS(input_transcription=NS(text="Mera soap ka business hai, website hai asha-soaps.example"), output_transcription=None, model_turn=None, interrupted=False, turn_complete=False), tool_call=None, usage_metadata=None))
            await self.q.put(NS(server_content=None, tool_call=NS(function_calls=[NS(id="1", name="create_lead", args={"name": "Demo Seller", "phone": "98xxxxxx00", "business": "Handmade soaps", "industry": "beauty", "language": "Hinglish", "qualified": True})]), usage_metadata=None))
    async def send_tool_response(self, function_responses):
        await self.q.put(NS(server_content=NS(input_transcription=None, output_transcription=NS(text="Theek hai, maine aapki details sales team ko bhej di hain."), model_turn=NS(parts=[NS(inline_data=NS(data=_beep()))]), interrupted=False, turn_complete=True), tool_call=None, usage_metadata=None))
    async def receive(self):
        while True:
            yield await self.q.get()

class MockLive:
    def connect(self, model=None, config=None): return MockSession()
