# brandeis_call.py

import json
import os
import re
import secrets
from datetime import date, datetime
from pathlib import Path
from xml.sax.saxutils import quoteattr

from dotenv import load_dotenv
from twilio.rest import Client

load_dotenv()

CALLS_DIR = Path(__file__).parent / "data" / "calls"
CALLS_DIR.mkdir(parents=True, exist_ok=True)
ENDED = {"completed", "busy", "failed", "no-answer", "canceled"}

LANGUAGES = {
    "English": {"code": "en-US", "extra": "",
                "greeting": "Hello! This is Brandeis, an AI translator speaking on behalf of {name}. "
                            "I'd like to make a reservation for {party_size} on {weekday}, {date_long}, around {start}."},
    "Spanish": {"code": "es-US", "extra": "",
                "greeting": "¡Hola! Habla Brandeis, un traductor con inteligencia artificial, en nombre de {name}. "
                            "Quisiera reservar una mesa para {party_size} personas el {d} de {month_es}, sobre las {time_24}."},
    "German": {"code": "de-DE", "extra": "",
               "greeting": "Guten Tag! Hier spricht Brandeis, ein KI-Übersetzer, im Auftrag von {name}. "
                           "Ich möchte einen Tisch für {party_size} Personen am {d}. {month_de} gegen {time_24} Uhr reservieren."},
    "Japanese": {"code": "ja-JP", "extra": "",
                 "greeting": "もしもし、{name}様の代わりにお電話しているAI通訳のブランダイスです。"
                             "{m}月{d}日の{time_24}頃に{party_size}名で予約をお願いしたいのですが。"},
    # Mandarin isn't in Twilio's table of default voices, so found deepgram
    "Chinese": {"code": "zh-CN",
                "extra": ' ttsProvider="ElevenLabs" transcriptionProvider="Deepgram" speechModel="nova-2-general"',
                "greeting": "您好！我是Brandeis，代表{name}打电话的AI翻译。"
                            "我想预订{m}月{d}日{time_24}左右{party_size}位的座位。"},
}
MONTHS_ES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
             "septiembre", "octubre", "noviembre", "diciembre"]
MONTHS_DE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
             "September", "Oktober", "November", "Dezember"]


def greeting_for(request):
    language = LANGUAGES[request.get("call_language", "English")]
    m, d = int(request["day"][5:7]), int(request["day"][8:10])
    time_24 = datetime.strptime(request["start"], "%I:%M %p").strftime("%H:%M")  # "7:30 PM" -> "19:30"
    return language["greeting"].format(m=m, d=d, month_es=MONTHS_ES[m - 1], month_de=MONTHS_DE[m - 1],
                                       time_24=time_24, **request)


def real_calls_allowed():
    return os.getenv("ALLOW_REAL_CALLS", "").strip().lower() == "yes"


def number_to_dial(restaurant_phone):
    """Test mode (the default): always your own phone."""
    return restaurant_phone if real_calls_allowed() else os.getenv("MY_TEST_PHONE", "")


def missing_setup():
    names = ["TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_PHONE_NUMBER", "PUBLIC_URL"]
    if not real_calls_allowed():
        names.append("MY_TEST_PHONE")
    return [name for name in names if not os.getenv(name)]


def digits_of(phone):
    """'+1 (913) 914-3028' -> '19139143028' (for the keypad sounds)."""
    return re.sub(r"\D", "", phone or "")


def start_call(request):
    """Dial. Returns the call record (token, call SID, number dialed)."""
    token = secrets.token_hex(16)
    to = number_to_dial(request["phone"])
    greeting = greeting_for(request)
    language = LANGUAGES[request.get("call_language", "English")]
    record = {"token": token, "request": request, "greeting": greeting, "dialed": to,
              "test_mode": not real_calls_allowed(), "lines": [], "ended": False,
              "outcome": "", "summary": ""}
    (CALLS_DIR / f"{token}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")

    ws_url = os.getenv("PUBLIC_URL").rstrip("/").replace("https://", "wss://") + f"/ws?token={token}"
    twiml = (f"<Response><Connect><ConversationRelay url={quoteattr(ws_url)} "
             f"welcomeGreeting={quoteattr(greeting)} language=\"{language['code']}\"{language['extra']} />"
             f"</Connect><Hangup/></Response>")
    client = Client(os.getenv("TWILIO_ACCOUNT_SID"), os.getenv("TWILIO_AUTH_TOKEN"))
    call = client.calls.create(to=to, from_=os.getenv("TWILIO_PHONE_NUMBER"), twiml=twiml,
                               time_limit=300)  # 5 minutes time limit
    record["sid"] = call.sid
    return record


def call_status(sid):
    """queued, ringing, in-progress, completed, busy, failed, no-answer or canceled."""
    client = Client(os.getenv("TWILIO_ACCOUNT_SID"), os.getenv("TWILIO_AUTH_TOKEN"))
    return client.calls(sid).fetch().status


def hang_up(sid):
    client = Client(os.getenv("TWILIO_ACCOUNT_SID"), os.getenv("TWILIO_AUTH_TOKEN"))
    client.calls(sid).update(status="completed")


def read_call(token):
    """The subtitles and outcome call_server.py has written so far."""
    path = CALLS_DIR / f"{token}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def describe_request(request):
    return (f"Table for {request['party_size']} on {request['weekday']}, {request['date_long']}, "
            f"starting between {request['start']} and {request['end']}, under {request['name']}. "
            f"Call in {request.get('call_language', 'English')}.")
