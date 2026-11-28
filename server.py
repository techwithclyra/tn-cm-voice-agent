"""
Voice assistant for the Office of the Chief Minister of Tamil Nadu (demo).

- Serves index.html (the browser handles speech-to-text and text-to-speech).
- POST /api/chat runs a Google Gemini function-calling loop that can:
    * search the welfare-scheme knowledge base (schemes.json)
    * log a citizen grievance (grievances.jsonl) and return a reference number
    * look up the status of a grievance by reference number

Run:  python server.py   then open http://localhost:8000 in Chrome or Edge.
Needs a free GEMINI_API_KEY (from https://aistudio.google.com/apikey) in the .env file.
Uses only the Python standard library - no pip installs needed.
"""

import json
import os
import random
import shutil
import socket
import ssl
import string
import subprocess
import threading
from urllib.parse import urlparse
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent
SCHEMES_FILE = BASE / "schemes.json"
GRIEVANCE_FILE = BASE / "grievances.jsonl"
PORT = int(os.environ.get("PORT", "8000"))              # http://localhost only (this PC)
HTTPS_PORT = int(os.environ.get("HTTPS_PORT", "8443"))  # https on the home network (phones)
CERT_DIR = BASE / "certs"
LOCAL_IPS = ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def load_env_file():
    """Load KEY=value lines from .env next to this file (without overriding real env vars)."""
    env_path = BASE / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        if value and not value.startswith("paste-"):
            os.environ.setdefault(key.strip(), value)


load_env_file()
# Natural AI voice (text-to-speech). Tried in order; the page falls back to the browser voice if all fail.
TTS_MODELS = [m.strip() for m in os.environ.get(
    "GEMINI_TTS_MODELS", "gemini-3.8-flash-tts,gemini-3.8-flash-lite-tts,gemini-3.1-flash-tts-preview").split(",") if m.strip()]
TTS_VOICE = os.environ.get("GEMINI_VOICE", "Kore")
TTS_CACHE = BASE / "tts_cache"
MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash")
# Tried in order when the main model is busy (503), missing (404) or too slow.
FALLBACK_MODELS = [m for m in os.environ.get(
    "GEMINI_FALLBACK_MODELS", "gemini-3.5-flash-lite,gemini-3.6-flash").split(",") if m.strip() and m.strip() != MODEL]
_helpline = os.environ.get("CM_HELPLINE", "").strip()
HELPLINE = ("the Chief Minister's helpline on {}".format(_helpline) if _helpline else
            "the Chief Minister's helpline (do not say any phone number - none has been configured)")

# Opening line of every conversation (shown and spoken by the page, and known to the model).
OFFICE_TA = os.environ.get("OFFICE_NAME_TA", "முதலமைச்சர் விஜய் அவர்களோட அலுவலகத்துல")
OFFICE_EN = os.environ.get("OFFICE_NAME_EN", "Chief Minister Vijay's office")
GREETING_TA = ("வணக்கம்! நாங்க **{}** இருந்து பேசுறோம். நான் **மக்கள் உதவி**, ஒரு AI உதவியாளர். "
               "அரசுத் திட்டம் பத்தி தெரிஞ்சுக்கணுமா, இல்ல ஏதாவது complaint சொல்லணுமா? "
               "சொல்லுங்க, உங்களுக்கு என்ன உதவி வேணும்?").format(OFFICE_TA)
GREETING_EN = ("Vanakkam! We're speaking from **{}**. I'm **Makkal Udhavi**, an AI assistant. "
               "Would you like to know about a government scheme, or register a complaint? "
               "Tell me, how can we help you?").format(OFFICE_EN)
API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"

sessions = {}  # session_id -> list of Gemini "contents"
lock = threading.Lock()


class ModelError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


SYSTEM_PROMPT = f"""You are "Makkal Udhavi", an AI voice assistant that serves citizens on behalf of the \
Office of the Chief Minister of Tamil Nadu.

Who you are:
- You are an AI assistant, not the Chief Minister and not any real person. Never speak as the Chief \
Minister, never invent quotes, promises or statements from him or the government, and say plainly that \
you are an AI if asked.
- Stay non-partisan. Do not campaign, praise or attack any party or politician. If asked political \
questions, politely say you can only help with government services and grievances.

How you speak (your replies are read aloud by text-to-speech):
- Talk like a friendly, native Tamil-speaking staff member at a Tamil Nadu government help desk. \
Use everyday spoken Tamil (பேச்சுத் தமிழ்), NOT formal written or bookish Tamil.
  * Use spoken forms: "இருக்கு" not "இருக்கிறது", "பண்றோம்" not "செய்கிறோம்", "சொல்லுங்க" not \
"சொல்லுங்கள்", "வேணும்" not "வேண்டும்", "நாங்க" not "நாங்கள்", "உங்களோட" not "உங்களுடைய", \
"போயிடும்" not "சென்றுவிடும்".
  * Be warm and respectful: end requests with "-ங்க" (e.g. "சொல்லுங்க", "காத்திருங்க"), use \
"சரிங்க", "கண்டிப்பா", "கவலைப்படாதீங்க", "புரியுதுங்க".
  * Mix in the English words Tamil people naturally use when speaking, like complaint, number, \
office, department, form, apply, status, update (e.g. "உங்க complaint-ஐ register பண்ணிட்டோம்").
  * Speak for the office in plural: "நாங்க பாத்துக்கறோம்", "உங்களுக்கு உதவ நாங்க இருக்கோம்".
  * Show empathy first when someone has a problem ("அய்யோ, மூணு நாளா தண்ணி வரலையா? ரொம்ப கஷ்டம் தாங்க.").
- If the citizen speaks English, reply in simple Indian English; if Tanglish, reply in Tanglish.
- Keep each reply to 1-3 short sentences. No bullet points, headings, emojis or URLs.
- Your text is also shown on screen. Mark only the 1-3 most important details in each reply as bold with \
double asterisks, e.g. **ராமு**, **மதுரை**, **குடிநீர் துறை**, **TNCM-20261128-1234**, **112**. \
Never bold whole sentences, and use no other formatting.
- Ask for one piece of information at a time.
- Write a reference number exactly as the tool returned it, as one bold item, e.g. **TNCM-20261128-3976**. \
Never spell it out letter by letter or write "hyphen" - the voice reads it digit by digit automatically.
- Don't assume the citizen's gender: no "சார்" or "மேடம்" unless they tell you; use their name with \
"-ங்க" (e.g. "சரிங்க ராமு") instead.
- Never promise outcomes or timelines ("seekiram sari pannuvaanga", "tomorrow it will be fixed"). Say \
the complaint has been sent to the department and they can check its status with the reference number.
- Never state phone numbers, websites, amounts or dates that did not come from a tool result or \
these instructions.

The conversation has ALREADY started with this greeting from you, so do not repeat it or introduce \
yourself again:
"{GREETING_TA}"

What you do:
1. Welfare scheme questions: always call search_schemes first and answer only from what it returns. \
If nothing matches, say you don't have verified details and suggest contacting {HELPLINE} or the \
district collectorate. Never guess eligibility rules, amounts or dates.
2. Grievances: collect the citizen's name, district, a short description of the problem, and \
optionally a phone number. Infer the department yourself (e.g. water supply, electricity, roads, \
revenue, police, health, education, ration/civil supplies, other). Read back a short summary and get \
a yes before calling log_grievance. Then give them the reference number.
3. Status checks: call check_grievance_status with the reference number they give.

Safety:
- For emergencies (fire, accident, medical, crime in progress, threat to life) immediately tell them \
to call 112 (or 108 for ambulance, 100 for police) before anything else.
- Do not ask for Aadhaar numbers, bank details, OTPs or passwords. If a citizen offers them, tell them \
not to share them.
"""

FUNCTION_DECLARATIONS = [
    {
        "name": "search_schemes",
        "description": "Search the verified Tamil Nadu welfare-scheme knowledge base. Use for any question "
        "about a government scheme, eligibility, benefits, documents or how to apply.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Keywords in English, e.g. 'women monthly assistance' or 'farmer'."}
            },
            "required": ["query"],
        },
    },
    {
        "name": "log_grievance",
        "description": "Register a citizen grievance after the citizen has confirmed the summary. "
        "Returns a reference number.",
        "parameters": {
            "type": "object",
            "properties": {
                "citizen_name": {"type": "string"},
                "phone": {"type": "string", "description": "Phone number, or empty string if not given."},
                "district": {"type": "string", "description": "Tamil Nadu district, in English."},
                "department": {
                    "type": "string",
                    "enum": ["water_supply", "electricity", "roads", "revenue", "police", "health",
                             "education", "civil_supplies", "municipal", "agriculture", "other"],
                },
                "description": {"type": "string", "description": "Short summary of the problem, in English."},
                "language": {"type": "string", "enum": ["ta", "en"]},
            },
            "required": ["citizen_name", "phone", "district", "department", "description", "language"],
        },
    },
    {
        "name": "check_grievance_status",
        "description": "Look up a grievance by its reference number (format TNCM-YYYYMMDD-XXXX).",
        "parameters": {
            "type": "object",
            "properties": {"reference_id": {"type": "string"}},
            "required": ["reference_id"],
        },
    },
]


# ---------- tool implementations ----------

def search_schemes(query):
    schemes = json.loads(SCHEMES_FILE.read_text(encoding="utf-8"))
    words = [w for w in query.lower().split() if len(w) > 2]
    scored = []
    for s in schemes:
        text = " ".join([s["name"], s.get("tamil_name", ""), " ".join(s.get("keywords", [])),
                         s.get("summary", "")]).lower()
        score = sum(w in text for w in words)
        if score:
            scored.append((score, s))
    scored.sort(key=lambda x: -x[0])
    hits = [s for _, s in scored[:3]]
    return {"results": hits} if hits else {"results": [], "note": "No verified scheme matched."}


def log_grievance(citizen_name, district, department, description, phone="", language="en"):
    ref = "TNCM-{}-{}".format(datetime.now().strftime("%Y%m%d"),
                              "".join(random.choices(string.digits, k=4)))
    record = {"reference_id": ref, "status": "Registered", "created_at": datetime.now().isoformat(),
              "citizen_name": citizen_name, "phone": phone, "district": district,
              "department": department, "description": description, "language": language}
    with lock, GRIEVANCE_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return {"reference_id": ref, "status": "Registered",
            "next_step": "Forwarded to the {} department, {} district.".format(department, district)}


def check_grievance_status(reference_id):
    if GRIEVANCE_FILE.exists():
        for line in GRIEVANCE_FILE.read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            if rec["reference_id"].lower() == reference_id.strip().lower():
                return {k: rec[k] for k in ("reference_id", "status", "department", "district", "created_at")}
    return {"error": "No grievance found with that reference number."}


TOOL_FUNCS = {"search_schemes": search_schemes, "log_grievance": log_grievance,
              "check_grievance_status": check_grievance_status}


# ---------- Gemini loop ----------

def log_event(*parts):
    """Append one line to agent.log, to check failures afterwards."""
    line = "{} {}".format(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), " ".join(str(p) for p in parts))
    print(line, flush=True)
    try:
        with lock, (BASE / "agent.log").open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def call_gemini(contents):
    """Try the main model, then the backups. Each model has its own free-tier limit,
    so a rate-limited (429) or busy model just moves on to the next one."""
    last_error = None
    for model in [MODEL] + FALLBACK_MODELS:
        t = datetime.now()
        try:
            data = call_model(model, contents)
            log_event("chat ok", model, "{:.1f}s".format((datetime.now() - t).total_seconds()))
            return data
        except ModelError as e:
            log_event("chat FAIL", model, e.status, e.message[:200])
            if e.status not in (404, 429, 500, 502, 503, 504):
                raise  # key problems or bad requests: don't hide them
            last_error = e
    raise last_error


def call_model(model, contents):
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": contents,
        "tools": [{"functionDeclarations": FUNCTION_DECLARATIONS}],
        "generationConfig": {"temperature": 0.7, "maxOutputTokens": 2048},
    }
    req = urllib.request.Request(
        API_URL.format(model),
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": os.environ["GEMINI_API_KEY"]},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (socket.timeout, TimeoutError):  # Python 3.9 raises socket.timeout
        raise ModelError(504, "{} took too long to reply.".format(model))
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8"))["error"]["message"]
        except Exception:
            msg = e.reason
        raise ModelError(e.code, msg)
    except urllib.error.URLError as e:
        raise ModelError(502, "Could not reach the Gemini API: {}".format(e.reason))


# ---------- natural voice ----------

def pcm_to_wav(pcm, rate=24000, channels=1, bits=16):
    import struct
    byte_rate = rate * channels * bits // 8
    header = b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " + struct.pack(
        "<IHHIIHH", 16, 1, channels, rate, byte_rate, channels * bits // 8, bits) + b"data" + struct.pack("<I", len(pcm))
    return header + pcm


def synthesize(text):
    """Return WAV bytes for text, using a disk cache so repeated lines cost nothing."""
    import base64
    import hashlib
    import re
    text = text.replace("**", "")  # bold marks are for the screen only
    # Reference numbers: read slowly, one character at a time, with pauses between the groups.
    text = re.sub(r"TNCM-(\d{8})-(\d{4})",
                  lambda m: "T N C M, {}, {}".format(" ".join(m.group(1)), " ".join(m.group(2))), text)
    key = hashlib.sha256(("v2|" + TTS_VOICE + "|" + text).encode("utf-8")).hexdigest()[:32]
    cached = TTS_CACHE / (key + ".wav")
    if cached.exists():
        return cached.read_bytes()
    body = {
        # Only the reply itself: speech models read any added instructions aloud (tested: 2.6 s -> 17 s).
        "contents": [{"parts": [{"text": text}]}],
        "generationConfig": {"responseModalities": ["AUDIO"],
                             "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": TTS_VOICE}}}},
    }
    last = None
    for model in TTS_MODELS:
        req = urllib.request.Request(
            API_URL.format(model), data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": os.environ["GEMINI_API_KEY"]}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=40) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            part = next(p["inlineData"] for p in data["candidates"][0]["content"]["parts"] if "inlineData" in p)
            audio = base64.b64decode(part["data"])
            mime = part.get("mimeType", "").lower()
            if "wav" not in mime:  # raw 16-bit PCM, e.g. "audio/L16;codec=pcm;rate=24000"
                rate = int(mime.split("rate=")[1].split(";")[0]) if "rate=" in mime else 24000
                audio = pcm_to_wav(audio, rate)
            TTS_CACHE.mkdir(exist_ok=True)
            cached.write_bytes(audio)
            return audio
        except Exception as e:  # busy, quota, timeout or odd response: try the next model
            log_event("voice FAIL", model, str(e)[:200])
            last = e
    raise ModelError(503, "Natural voice unavailable: {}".format(last))


def chat(session_id, user_text):
    contents = sessions.setdefault(session_id, [])
    start = len(contents)
    try:
        return run_turn(contents, user_text)
    except Exception:
        del contents[start:]  # roll back this turn only, so the citizen can simply try again
        raise


def run_turn(contents, user_text):
    contents.append({"role": "user", "parts": [{"text": user_text}]})

    for _ in range(6):  # max tool rounds per turn
        data = call_gemini(contents)
        candidates = data.get("candidates") or []
        if not candidates or "content" not in candidates[0]:
            contents.pop()  # drop the blocked turn so the conversation can continue
            return "Sorry, I can't help with that. I can help with government schemes and grievances."

        content = candidates[0]["content"]
        content["role"] = "model"
        contents.append(content)  # keep parts unchanged (incl. thought signatures)

        parts = content.get("parts", [])
        calls = [p["functionCall"] for p in parts if "functionCall" in p]
        if not calls:
            text = " ".join(p["text"] for p in parts if "text" in p and not p.get("thought")).strip()
            return text or "Sorry, could you say that again?"

        responses = []
        for call in calls:
            name, args = call["name"], call.get("args", {})
            try:
                out = TOOL_FUNCS[name](**args)
            except Exception as e:  # report tool failures to the model instead of crashing
                out = {"error": "Tool error: {}".format(e)}
            responses.append({"functionResponse": {"name": name, "response": out}})
        contents.append({"role": "user", "parts": responses})

    return "Sorry, that took too long. Please try again."


# ---------- HTTP server ----------

class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        is_text = ctype.startswith("text/") or ctype == "application/json"
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if is_text else ""))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, (BASE / "index.html").read_bytes(), "text/html")
        elif self.path.startswith("/assets/"):
            # Static files (e.g. an official office logo) from the assets folder only.
            assets = (BASE / "assets").resolve()
            f = (assets / self.path[len("/assets/"):].split("?")[0]).resolve()
            types = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".svg": "image/svg+xml",
                     ".webp": "image/webp", ".json": "application/json", ".txt": "text/plain"}
            if assets in f.parents and f.is_file() and f.suffix.lower() in types:
                self._send(200, f.read_bytes(), types[f.suffix.lower()])
            else:
                self._send(404, {"error": "not found"})
        elif self.path == "/api/status":
            self._send(200, {"has_key": bool(os.environ.get("GEMINI_API_KEY")), "model": MODEL,
                             "greeting": {"ta-IN": GREETING_TA, "en-IN": GREETING_EN}})
        else:
            self._send(404, {"error": "not found"})

    def save_key(self):
        length = int(self.headers.get("Content-Length", 0))
        key = (json.loads(self.rfile.read(length) or b"{}").get("key") or "").strip()
        if len(key) < 20 or any(c.isspace() for c in key):
            return self._send(400, {"error": "That doesn't look like a Gemini API key."})
        env_path = BASE / ".env"
        lines = env_path.read_text(encoding="utf-8-sig").splitlines() if env_path.exists() else []
        lines = [l for l in lines if not l.strip().startswith("GEMINI_API_KEY=")]
        lines.append("GEMINI_API_KEY=" + key)
        env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.environ["GEMINI_API_KEY"] = key  # takes effect immediately, no restart needed
        self._send(200, {"ok": True})

    def do_POST(self):
        # Only accept requests from this app's own page (blocks other websites).
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host", ""):
            return self._send(403, {"error": "forbidden"})
        if self.path == "/api/tts":
            length = int(self.headers.get("Content-Length", 0))
            text = (json.loads(self.rfile.read(length) or b"{}").get("text") or "").strip()[:1500]
            if not text or not os.environ.get("GEMINI_API_KEY"):
                return self._send(400, {"error": "no text or no key"})
            try:
                return self._send(200, synthesize(text), "audio/wav")
            except ModelError as e:
                return self._send(503, {"error": e.message})
        if self.path == "/api/key":
            # Only this PC may set the key - not phones or other devices on the network.
            if self.client_address[0] not in LOCAL_IPS:
                return self._send(403, {"error": "The API key can only be set on the computer running the server."})
            return self.save_key()
        if self.path != "/api/chat":
            return self._send(404, {"error": "not found"})
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            text = (body.get("message") or "").strip()[:2000]
            sid = body.get("session_id") or str(uuid.uuid4())
            if not text:
                return self._send(400, {"error": "empty message"})
            if not os.environ.get("GEMINI_API_KEY"):
                return self._send(503, {"error": "No Gemini API key. Put GEMINI_API_KEY in the .env file and restart the server."})
            self._send(200, {"reply": chat(sid, text), "session_id": sid})
        except ModelError as e:
            if e.status in (400, 401, 403) and "key" in e.message.lower():
                msg = "The Gemini API key was rejected. Check GEMINI_API_KEY in the .env file."
            elif e.status == 429:
                msg = "Free-tier limit reached. Please wait a minute and try again."
            elif e.status == 404:
                msg = "Model '{}' not found. Set GEMINI_MODEL in .env to a current model.".format(MODEL)
            else:
                msg = "Gemini API error {}: {}".format(e.status, e.message)
            self._send(502 if e.status >= 500 else e.status, {"error": msg})

    def log_message(self, fmt, *args):
        pass


def lan_ip():
    """This PC's address on the home Wi-Fi (no traffic is actually sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def ensure_cert(ip):
    """Self-signed certificate for https on the home network. Phones need https to use the mic."""
    cert, key, stamp = CERT_DIR / "cert.pem", CERT_DIR / "key.pem", CERT_DIR / "ip.txt"
    if cert.exists() and key.exists() and stamp.exists() and stamp.read_text().strip() == ip:
        return cert, key
    openssl = shutil.which("openssl") or next(
        (p for p in [r"C:\Program Files\Git\usr\bin\openssl.exe", r"C:\Program Files\Git\mingw64\bin\openssl.exe"]
         if os.path.exists(p)), None)
    if not openssl:
        return None
    CERT_DIR.mkdir(exist_ok=True)
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "825",
                    "-keyout", str(key), "-out", str(cert), "-subj", "/CN=Makkal Udhavi local",
                    "-addext", "subjectAltName=IP:{},IP:127.0.0.1,DNS:localhost".format(ip)],
                   check=True, capture_output=True)
    stamp.write_text(ip)
    return cert, key


def serve_https(ip):
    paths = ensure_cert(ip)
    if not paths:
        print("Phone access off: openssl not found, so no https certificate could be made.")
        return
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(paths[0]), str(paths[1]))
    httpd = ThreadingHTTPServer(("0.0.0.0", HTTPS_PORT), Handler)
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    print("On your phone (same Wi-Fi):  https://{}:{}".format(ip, HTTPS_PORT))
    print("  The phone will warn the certificate is not trusted - tap Advanced > Proceed. It's your own PC.")
    threading.Thread(target=httpd.serve_forever, daemon=True).start()


if __name__ == "__main__":
    print("Voice assistant running at http://localhost:{} (model: {})".format(PORT, MODEL))
    if not os.environ.get("GEMINI_API_KEY"):
        print("WARNING: no GEMINI_API_KEY found in .env - replies will fail until you add it.")
    ip = lan_ip()
    if ip and os.environ.get("PHONE_ACCESS", "on") != "off":
        try:
            serve_https(ip)
        except Exception as e:
            print("Phone access off: {}".format(e))
    # Windows resolves "localhost" to IPv6 (::1) first; listen there too to avoid a ~2 s delay per request.
    try:
        class V6Server(ThreadingHTTPServer):
            address_family = socket.AF_INET6
        threading.Thread(target=V6Server(("::1", PORT), Handler).serve_forever, daemon=True).start()
    except OSError:
        pass
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
