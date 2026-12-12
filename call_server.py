# call_server.py

import asyncio
import json
import os
import re
from datetime import datetime
from pathlib import Path

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from langchain.chat_models import init_chat_model
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from twilio.request_validator import RequestValidator

load_dotenv()

CALLS_DIR = Path(__file__).parent / "data" / "calls"
CALLS_DIR.mkdir(parents=True, exist_ok=True)
MAX_TURNS = 16          # how long it should go
FLEX_MINUTES = 30       # how long it can go
model = init_chat_model("anthropic:claude-haiku-5-5")
app = FastAPI()


def call_file(token):
    return CALLS_DIR / f"{token}.json" if re.fullmatch(r"[0-9a-f]{32}", token or "") else None


def load_call(token):
    path = call_file(token)
    return json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else None


def save_call(token, call):
    path = call_file(token)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(call, indent=2), encoding="utf-8")
    temp.replace(path)


def add_line(token, who, text):
    call = load_call(token)
    call["lines"].append({"who": who, "text": text})
    save_call(token, call)
    return len(call["lines"]) - 1


# ---------- English substitles (12/10) ----------
background_tasks = set()


async def translate_line(token, index, text, language):
    """Add an English translation under one line of the call, for the user's subtitles.
    Runs in the background, so Brandeis never waits for it before answering."""
    try:
        response = await model.ainvoke([
            SystemMessage(f"Translate this line from a phone call in {language} into natural English. "
                          "Reply with the translation only."),
            HumanMessage(text)])
        call = load_call(token)
        call["lines"][index]["english"] = response.text.strip()
        save_call(token, call)
    except Exception as error:
        print("Couldn't translate a line:", error)


def add_subtitle(token, who, text, language):
    """Write the line for the subtitles, and translate it if the call isn't in English."""
    index = add_line(token, who, text)
    if language != "English":
        task = asyncio.create_task(translate_line(token, index, text, language))
        background_tasks.add(task)
        task.add_done_callback(background_tasks.discard)


def clock_minutes(text):
    """'7:30 PM' -> minutes after midnight."""
    return datetime.strptime(text, "%I:%M %p").hour * 60 + datetime.strptime(text, "%I:%M %p").minute


def as_clock(minutes):
    hour, minute = divmod(max(0, min(minutes, 24 * 60 - 1)), 60)
    return datetime(2000, 1, 1, hour, minute).strftime("%I:%M %p").lstrip("0")


def phone_details(request):
    """The request, plus the exact range of times Brandeis may accept, worked out here in Python
    so the AI never has to do time arithmetic in the middle of a call."""
    lo, hi = clock_minutes(request["start"]), clock_minutes(request["end"])
    asked = request["start"] if lo == hi else f"any start time from {request['start']} to {request['end']}"
    return {"call_language": "English", **request, "asked": asked,
            "accept_from": as_clock(lo - FLEX_MINUTES), "accept_until": as_clock(hi + FLEX_MINUTES)}


# ---------- Phone instructions  ----------
PHONE_PROMPT = """You are Brandeis, an AI assistant on a live phone call with a restaurant,
booking a table for a customer. You have ALREADY introduced yourself as an AI assistant.

Speak ONLY {call_language} on this call: the restaurant speaks {call_language}.

The booking request:
- Restaurant: {restaurant}
- Date: {weekday}, {date_long}
- Time the customer asked for: {asked}
- Times you may ACCEPT: any start time from {accept_from} to {accept_until}. This is already
  worked out for you: just check whether the offered time falls between these two times.
- Party size: {party_size}
- Name for the reservation: {name} (you give the name, you never ask for it)
- Notes: {notes}

Your greeting already told them the date, time, party size and the name. Don't repeat those
unless they ask.

How to talk:
- This is spoken out loud. One or two short sentences per turn. No lists, symbols or emojis.
- Polite, warm and clear. Plain everyday {call_language}, as a local would say it.
- If they offer a time between {accept_from} and {accept_until}, accept it straight away.
- If they offer a time outside that, don't accept it: ask which other times they have that
  day, then say the customer will choose and you may call back.
- Decide once. Never take back a time you already accepted.
- Repeat the details back ONE time only, right before saying goodbye. If they say yes, "sounds
  good", "see you then" or anything like it, that IS the confirmation: thank them and end the
  call. Never ask them to confirm a second time.
- Don't ask for a confirmation number. If they give one, note it.
- Only share what's in the request. You don't have a payment card, an email address or the
  customer's phone number: say the customer will handle that directly.
- If asked, say plainly that you are an AI assistant. Never claim to be human or the customer.
- Never invent details. If you're unsure what they said, ask them to repeat it.

Ending the call:
- When the booking is settled (or clearly can't happen), repeat the key details once,
  thank them and say goodbye.
- In that same final reply, add this marker at the very end, on its own:
  [[END: outcome | summary]]
  outcome is one of: booked, unavailable, callback, other (these words stay in English)
  The summary is always written in ENGLISH, whatever language the call was in.
  summary is one or two sentences for the customer, e.g. "Table for 4 on Wednesday,
  December 16 at 6:15 PM under Nethy, confirmation number 4417." or "Nothing between 6 and
  7 PM on Wednesday, December 16, but they offered 5:30 PM or 8:30 PM."
  Include any confirmation number, any times they offered, and anything the restaurant
  asked the customer to do.
"""
END_MARKER = re.compile(r"\[\[\s*END\s*:\s*(\w+)\s*\|\s*(.*?)\s*\]\]", re.S)


def spoken_seconds(text):
    """Rough time it takes to say a sentence out loud, so we don't hang up mid-goodbye.
    Chinese and Japanese characters each take longer to say than a letter does."""
    cjk = len(re.findall(r"[\u3040-\u30ff\u4e00-\u9fff]", text))
    return 1.5 + (len(text) - cjk) * 0.07 + cjk * 0.25


async def brandeis_reply(call, history):
    response = await model.ainvoke([SystemMessage(PHONE_PROMPT.format(**phone_details(call["request"])))] + history)
    return response.text.strip()


# ---------- websocket connection ----------
@app.websocket("/ws")
async def phone(websocket: WebSocket):
    token = websocket.query_params.get("token", "")
    call = load_call(token)

    signature = websocket.headers.get("x-twilio-signature", "")
    url = f"{os.getenv('PUBLIC_URL', '').rstrip('/').replace('https://', 'wss://')}/ws?token={token}"
    validator = RequestValidator(os.getenv("TWILIO_AUTH_TOKEN", ""))
    if call is None or call.get("ended") or not validator.validate(url, {}, signature):
        print("Refused a connection: unknown call, ended call, or bad Twilio signature.",
              "If this was your own call, check PUBLIC_URL in .env matches ngrok's address.")
        await websocket.close(code=1008)
        return
    await websocket.accept()

    history = []
    turns = 0
    language = call["request"].get("call_language", "English")
    try:
        while True:
            message = json.loads(await websocket.receive_text())
            kind = message.get("type")

            if kind == "setup":
                print(f"Call connected: {message.get('callSid')}")
                if not load_call(token)["lines"]:
                    add_subtitle(token, "brandeis", call["greeting"], language)  # Twilio already said it
                    history.append(AIMessage(call["greeting"]))

            elif kind == "prompt" and message.get("last"):
                heard = message.get("voicePrompt", "").strip()
                if not heard:
                    continue
                add_subtitle(token, "restaurant", heard, language)
                history.append(HumanMessage(heard))
                turns += 1

                reply = await brandeis_reply(call, history)
                if turns >= MAX_TURNS and not END_MARKER.search(reply):
                    reply = ("I'm sorry, I'll have the customer follow up directly. Thank you for your time. "
                             "[[END: other | The call ran long, so it needs a follow-up from you.]]")
                end = END_MARKER.search(reply)
                spoken = END_MARKER.sub("", reply).strip()

                history.append(AIMessage(spoken))
                add_subtitle(token, "brandeis", spoken, language)
                await websocket.send_json({"type": "text", "token": spoken, "last": True})

                if end:
                    final = load_call(token)
                    final.update({"outcome": end.group(1).lower(), "summary": end.group(2), "ended": True})
                    save_call(token, final)
                    await asyncio.sleep(spoken_seconds(spoken))
                    await websocket.send_json({"type": "end", "handoffData": json.dumps({"outcome": final["outcome"]})})
                    break

            elif kind == "interrupt":
                pass

            elif kind == "error":
                print("ConversationRelay error:", message.get("description"))

    except WebSocketDisconnect:
        pass
    finally:
        final = load_call(token)
        if final and not final.get("ended"):
            final.update({"ended": True, "outcome": final.get("outcome") or "hung_up"})
            save_call(token, final)
        print("Call finished.")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8080)
