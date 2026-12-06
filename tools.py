"""Server-side tools the Gemini Live agent can call."""
import ipaddress, json, re, socket, time
from pathlib import Path
from urllib.parse import urlparse
import httpx

DATA = Path(__file__).parent / "data"
LEADS = DATA / "leads.jsonl"
RATES = json.loads((DATA / "sample_rates.json").read_text())

TOOL_DECLARATIONS = [
    {"name": "growth_scan",
     "description": "Scan the seller's public website or shop page and return a growth report with scores and the top actions. Use when the seller shares a website/shop link or asks how to grow online.",
     "parameters_json_schema": {"type": "object", "properties": {"website_url": {"type": "string", "description": "Seller website or online shop URL"}}, "required": ["website_url"]}},
    {"name": "estimate_fees_shipping",
     "description": "Estimate marketplace commission and shipping cost for a product using the SAMPLE rate card. Always tell the seller it is an estimate.",
     "parameters_json_schema": {"type": "object", "properties": {
         "category": {"type": "string", "description": "Product category e.g. apparel, electronics, home, beauty, food"},
         "price_inr": {"type": "number", "description": "Selling price in INR"},
         "weight_kg": {"type": "number", "description": "Packed weight in kg"},
         "zone": {"type": "string", "enum": ["local", "regional", "national", "remote"]}},
         "required": ["category", "price_inr", "weight_kg", "zone"]}},
    {"name": "onboarding_checklist",
     "description": "Return the documents and steps a seller needs to start selling, based on business type.",
     "parameters_json_schema": {"type": "object", "properties": {"business_type": {"type": "string", "enum": ["individual", "proprietorship", "partnership", "pvt_ltd", "unknown"]}, "has_gst": {"type": "boolean"}}, "required": ["business_type"]}},
    {"name": "create_lead",
     "description": "Save a sales lead once the seller has shared their name and a way to contact them, or asked to talk to a sales expert. Set qualified=true only if the seller has a real product, is ready to sell and gave contact details.",
     "parameters_json_schema": {"type": "object", "properties": {
         "name": {"type": "string"}, "phone": {"type": "string"}, "business": {"type": "string"},
         "industry": {"type": "string"}, "language": {"type": "string", "description": "Language the seller spoke, e.g. Hinglish, Marathi-English"},
         "interest": {"type": "string", "description": "What the seller wants help with"},
         "qualified": {"type": "boolean"}, "notes": {"type": "string"}},
         "required": ["name", "qualified"]}},
]

def _safe_url(url: str) -> str:
    if not re.match(r"^https?://", url):
        url = "https://" + url
    host = urlparse(url).hostname or ""
    for info in socket.getaddrinfo(host, None):
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise ValueError("URL points to a private address")
    return url

async def growth_scan(website_url: str) -> dict:
    try:
        url = _safe_url(website_url)
        async with httpx.AsyncClient(follow_redirects=True, timeout=8, headers={"User-Agent": "SellerSenseScan/0.1"}) as c:
            r = await c.get(url)
        html = r.text[:400_000]; low = html.lower()
    except Exception as e:
        return {"ok": False, "error": f"Could not open the site ({type(e).__name__}). Ask the seller to confirm the link."}
    title = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    imgs = len(re.findall(r"<img\b", low))
    has = lambda *k: any(x in low for x in k)
    checks = {
        "Catalogue quality": min(100, 25 + imgs * 6 + (25 if has("add to cart", "buy now", "add-to-cart") else 0)),
        "Pricing visibility": 80 if has("₹", "rs.", "inr", "price") else 30,
        "Trust & contact": 30 + (25 if has("mailto:", "tel:") else 0) + (25 if has("wa.me", "whatsapp") else 0) + (20 if str(r.url).startswith("https") else 0),
        "Mobile & discoverability": 30 + (35 if has('name="viewport"') else 0) + (35 if has('name="description"') else 0),
    }
    weakest = min(checks, key=checks.get)
    advice = {
        "Catalogue quality": "Add clear photos (5+ per product) and a visible buy button.",
        "Pricing visibility": "Show prices clearly on every product.",
        "Trust & contact": "Add phone/WhatsApp contact and use HTTPS.",
        "Mobile & discoverability": "Make the site mobile-friendly and add a meta description."}[weakest]
    return {"ok": True, "site": title.group(1).strip()[:80] if title else str(r.url), "scores": checks, "top_action": advice}

def estimate_fees_shipping(category: str, price_inr: float, weight_kg: float, zone: str) -> dict:
    cat = RATES["commission_pct"].get(category.lower(), RATES["commission_pct"]["default"])
    z = RATES["shipping_inr"].get(zone, RATES["shipping_inr"]["national"])
    ship = z["base"] + max(0, weight_kg - 0.5) / 0.5 * z["per_extra_500g"]
    comm = price_inr * cat / 100
    return {"commission_pct": cat, "commission_inr": round(comm), "shipping_inr": round(ship),
            "seller_receives_inr": round(price_inr - comm - ship),
            "disclaimer": RATES["disclaimer"]}

def onboarding_checklist(business_type: str, has_gst: bool = False) -> dict:
    docs = ["PAN card", "Bank account with cancelled cheque", "Pickup address", "5+ clear product photos"]
    if business_type in ("proprietorship", "partnership", "pvt_ltd") or has_gst:
        docs.append("GSTIN")
    if business_type == "pvt_ltd": docs.append("Certificate of incorporation")
    if business_type == "partnership": docs.append("Partnership deed")
    return {"documents": docs, "steps": ["Register the account", "Upload documents", "List products", "Schedule first pickup"]}

def create_lead(**lead) -> dict:
    lead["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    with LEADS.open("a") as f: f.write(json.dumps(lead, ensure_ascii=False) + "\n")
    return {"saved": True, "message": "Lead sent to the sales team."}

async def run_tool(name: str, args: dict) -> dict:
    if name == "growth_scan": return await growth_scan(**args)
    if name == "estimate_fees_shipping": return estimate_fees_shipping(**args)
    if name == "onboarding_checklist": return onboarding_checklist(**args)
    if name == "create_lead": return create_lead(**args)
    return {"error": f"unknown tool {name}"}
