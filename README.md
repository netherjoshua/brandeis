# Brandeis: a multilingual restaurant reservation agent

Brandeis helps people get a table when slots are hard to get, or when they don't speak the
restaurant's language well enough to book themselves. You upload a regional restaurant guide
(for example Eater's "33 Best Restaurants in Kansas City" saved as a PDF), chat with Brandeis
in English, Chinese, German, Spanish or Japanese, and he finds a match, checks the restaurant's
real hours, and either hands you a booking link already filled in with your date, time and
party size, or phones the restaurant for you in its own language.

The app is themed on the game *The Red Strings Club*: **Brandeis** (the AI agent) talks to you,
and **Donovan**, the bartender, speaks for the restaurant side.

BSAN400 final project · Joshua Meschke

**Deployed app:** https://brandeis-bsan400-restaurantagent-jm.streamlit.app/

---

## What it can do

| Feature | How |
|---|---|
| Read any restaurant guide PDF into a table + search index | `read_restaurant_guide` (Claude extracts the rows; FastEmbed + FAISS index the text) |
| Answer open questions from the guide ("somewhere cozy with a great wine list") | `search_guide` (RAG) |
| Filter by neighborhood, cuisine, price or keyword | `search_restaurants` |
| Check real opening hours, phone and how a place takes bookings | `look_up_restaurants` (Google Places API + the restaurant's own homepage) |
| Give a booking link pre-filled with date, time and party size | `booking_link` (OpenTable); Resy/Tock/SevenRooms links open as is |
| Phone a restaurant in its own language and report back | `prepare_call` + the 📞 Call screen (Twilio ConversationRelay) |
| Get dates and time windows right | `check_date`, `fit_time_window` |
| Add a restaurant that isn't in the guide | `add_restaurant`, `save_booking_link` |
| Keep a notebook of confirmed bookings | `add_to_notebook` (bookings you tell Brandeis about); calls that end in a booking are added automatically |

**Donovan isn't an AI.** His lines are plain Python (`donovan.py`) filled in only from tool
results, so he can never invent a fact. Brandeis (Claude) handles the conversation; Donovan
reports what the data says.

### The notebook

The 📓 Notebook tab lists every booking that's actually done, each labeled with where it came from:
- *(booked by phone)*: a call ended with the restaurant confirming. The app writes it in on its own.
- *(you told Brandeis)*: you booked it yourself (e.g. through Donovan's link) or the restaurant
  confirmed it to you, and you told Brandeis. He checks the date first, logs only the details you
  gave him, and won't add the same booking twice.

Brandeis never marks something as booked from a link or a request alone, only from a call
result or from you.

## Files

| File | What's in it |
|---|---|
| `app.py` | The Streamlit interface: scenes, chat, sidebar, call screen, music and sound effects |
| `brandeis_agent.py` | The agent: system prompt, tool list, conversation memory, terminal output |
| `brandeis_tools.py` | All the tools, plus the RAG pipeline (PDF → table → chunks → FAISS) |
| `donovan.py` | Donovan's lines, built only from data |
| `donovan_lookup.py` | Google Places lookup and booking-link discovery on restaurant homepages |
| `brandeis_call.py` | Starting a phone call through Twilio (the app's side) |
| `call_server.py` | Brandeis's side of a live call (a small FastAPI WebSocket server) |
| `.streamlit/config.toml` | Turns on static file serving, used for the music and sound effects |
| `requirements.txt` | Python packages |

## RAG design

- **Documents:** the guide the user uploads (PDF). Uploading the app's downloaded Excel table works too.
- **Chunking:** one chunk per restaurant entry (`split_into_entries`), not a fixed number of
  characters. Every chunk is one complete restaurant (description, tips, price, address),
  so a retrieved chunk never mixes two restaurants or cuts one in half. Entries are capped
  at 4,000 characters, and lines of website clutter ("Visit Website", print dates) are removed first.
- **Embeddings:** `paraphrase-multilingual-MiniLM-L12-v2` through FastEmbed, which runs locally
  and is free. It's multilingual, so a question in Japanese or Spanish matches English entries.
- **Retrieved chunks:** `k = 3` by default. Three whole restaurants give Claude enough to compare
  without flooding the prompt. Brandeis may ask for more (up to 10) for broad questions like
  "which restaurants have shared plates?".
- **Grounding:** Brandeis answers only from the retrieved entries and says
  "That isn't in the guide" when they don't contain the answer.

## Run it locally

1. Python 3.11 or newer. Create a virtual environment and install the packages:
   ```
   python -m venv .venv
   .venv\Scripts\activate        (Windows)   or   source .venv/bin/activate   (Mac/Linux)
   python -m pip install -r requirements.txt
   ```
2. Create a `.env` file next to `app.py` (it's in `.gitignore` and never committed):
   ```
   ANTHROPIC_API_KEY=...
   GOOGLE_PLACES_API_KEY=...
   # only for phone calls:
   TWILIO_ACCOUNT_SID=...
   TWILIO_AUTH_TOKEN=...
   TWILIO_PHONE_NUMBER=+1...
   MY_TEST_PHONE=+1...          # every call goes here unless ALLOW_REAL_CALLS=yes
   PUBLIC_URL=https://...       # your ngrok address (step 4)
   ```
3. Optional: put the soundtrack and phone sounds in `assets/` (`red_strings_club.mp3`, and the
   `.wav` files in `assets/sfx/`). The app copies them into `static/` on startup.
4. Start the app:
   ```
   streamlit run app.py
   ```
   For phone calls, also run these in two more terminals:
   ```
   python call_server.py
   ngrok http 8080 --url <your-ngrok-domain>
   ```
5. Upload a restaurant guide PDF in the sidebar and start chatting.

The terminal prints, for every question: the tools called and their arguments, what each tool
returned, and the guide chunks retrieved.

## Deployed app

**To try it:** upload `sample_data/kansas_city_guide.pdf` in the sidebar (Eater's Kansas City guide).
Brandeis reads it in about 40 seconds.

The deployed app (Streamlit Community Cloud) has every feature **except phone calls**, A call needs
`call_server.py` and ngrok running on the developer's computer, so calls are shown in the live demo.
The deployed app only has `ANTHROPIC_API_KEY` and `GOOGLE_PLACES_API_KEY` in its Streamlit secrets;
the Twilio keys are left out on purpose, this is to prevent online users from phoning my personal number.

## Safety and fair use

- **Calls only start from the Dial button**, and in test mode they only ring the developer's own phone.
- **Every call opens by saying Brandeis is an AI translator**, in the restaurant's language. That greeting
  is fixed text, not written by the AI. Brandeis calls once and never claims to be human.
- **No scraping of booking platforms.** OpenTable, Resy and Tock don't allow bots to read their
  availability. Brandeis builds a link to the restaurant's real booking page and the user books
  there. Restaurant homepages are read only where their `robots.txt` allows, with an honest user agent.
- Each browser session gets its own restaurant table, index, call and notebook (no data shared between users).

## Credits

- *The Red Strings Club* characters, art and music (Fingerspit) belong to Deconstructeam and
  Devolver Digital. They're used here for a non-commercial class project.
- Restaurant guide content belongs to Eater.
- Built with Claude (Anthropic) via LangChain, Streamlit, FAISS, FastEmbed, Google Places API and Twilio.
