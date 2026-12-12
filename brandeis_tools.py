# for brandeis_tools.py

import contextvars
import copy
import io
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

import pandas as pd
from pypdf import PdfReader
from pydantic import BaseModel, Field
from langchain.tools import tool
from langchain.chat_models import init_chat_model
from dotenv import load_dotenv
from langchain_core.documents import Document
from langchain_community.vectorstores import FAISS
from langchain_community.embeddings.fastembed import FastEmbedEmbeddings
import donovan_lookup

load_dotenv()

# RAG
GUIDES_DIR = Path(__file__).parent / "data" / "guides"
GUIDES_DIR.mkdir(parents=True, exist_ok=True)

# Restaurant_Table Columns
COLUMNS = ["name", "cuisine", "neighborhood", "address", "phone", "price", "open_for",
           "hours", "booking", "description", "tips", "source", "guide_text"]
EXTRA_COLUMNS = ["website", "google_maps_url", "reservable", "booking_type", "booking_url", "places_note"]

# Current working version of upload V5 - per user (12/8)
_SESSION_DEFAULTS = {
    "uploaded_guide": {"name": None, "data": None},
    "current_table": {"name": None, "df": None, "price_legend": "",
                      "last_change": None},
    "current_index": {"vectorstore": None},
    "current_call": {"request": None},
    "notebook": {"entries": []},
}
_active_session = contextvars.ContextVar("brandeis_session", default=None)
_local_session = {}


def bind_session(store):
    """Called by app.py at the start of every run with a dict kept in st.session_state."""
    _active_session.set(store)


class _PerSession:
    """Looks like a dict, but reads and writes the current user's copy."""
    def __init__(self, key):
        self.key = key

    def _data(self):
        store = _active_session.get()
        store = _local_session if store is None else store
        if self.key not in store:
            store[self.key] = copy.deepcopy(_SESSION_DEFAULTS[self.key])
        return store[self.key]

    def __getitem__(self, item):
        return self._data()[item]

    def __setitem__(self, item, value):
        self._data()[item] = value


uploaded_guide = _PerSession("uploaded_guide")
current_table = _PerSession("current_table")
current_index = _PerSession("current_index")
current_call = _PerSession("current_call")
notebook = _PerSession("notebook")

# For Claude has failed me, FastEmbed to the rescue
EMBEDDING_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
_embeddings = {"model": None}


def get_embeddings():
    """Load the embeddings model the first time it's needed (loading it takes a few seconds)."""
    if _embeddings["model"] is None:
        _embeddings["model"] = FastEmbedEmbeddings(model_name=EMBEDDING_MODEL)
    return _embeddings["model"]


# ---------- the not tools ----------
def set_uploaded_guide(file_name, file_bytes):
    """Called by app.py when the user uploads a file, so the tools can read it."""
    uploaded_guide["name"] = file_name
    uploaded_guide["data"] = file_bytes


def get_current_table():
    """Called by app.py to show and download the restaurant table."""
    return current_table["df"]


def get_last_change():
    """Called by app.py to know if Brandeis just read a guide or added one restaurant."""
    return current_table["last_change"]


def table_for_display(df):
    """The table without the long guide_text column, for showing on screen."""
    return df.drop(columns=["guide_text"], errors="ignore")


def table_to_excel(df):
    """Turn the table into Excel bytes for the download button."""
    buffer = io.BytesIO()
    df.to_excel(buffer, index=False, sheet_name="Restaurants")
    return buffer.getvalue()


# ---------- Handy Dandy Definitions courtesy of BLAW201 ----------
class Restaurant(BaseModel):
    name: str = Field(description="Restaurant name exactly as written in the guide")
    cuisine: str = Field(default="", description="Type of food, e.g. Japanese, BBQ, Italian deli. Infer from the description if not stated")
    neighborhood: str = Field(default="", description="Neighborhood or city, e.g. Westport, Crossroads, Gladstone")
    address: str = Field(default="", description="Street address if given")
    phone: str = Field(default="", description="Phone number if given")
    price: str = Field(default="", description="Price range as written, e.g. $, $$, $$$")
    open_for: str = Field(default="", description="Meals served, e.g. Lunch, dinner")
    description: str = Field(default="", description="One or two sentence summary of the guide's description")
    hours: str = Field(default="", description="Opening hours if given, e.g. 'Tue-Sun 5:30pm-10pm'")
    booking: str = Field(default="", description="How to reserve if mentioned, e.g. 'OpenTable', 'Resy', 'walk-in only', 'call'")
    tips: str = Field(default="", description="Any 'know before you go' advice, shortened")


class RestaurantList(BaseModel):
    restaurants: list[Restaurant]


extraction_prompt = """You are reading pages from a restaurant guide that was saved as a PDF.
Pull out every restaurant that has its own entry. Ignore ads, page headers and footers,
website menus, 'related maps' sections, and restaurants only mentioned in passing.
If an entry is cut off at the edge of these pages, include whatever is there.
Only use information written in the pages. Leave a field empty if it isn't there.

Pages:
{pages}"""

# Makes Haiku use RAG
extractor = init_chat_model("anthropic:claude-haiku-5-5").with_structured_output(RestaurantList)


def read_pdf_pages(file_bytes):
    """Return the text of each PDF page. Images are skipped, which is why even a 68 MB PDF reads fast."""
    reader = PdfReader(io.BytesIO(file_bytes))
    return [page.extract_text() or "" for page in reader.pages]


def pdf_to_table(file_bytes, source_name, pages_per_chunk=10):
    """Send the PDF to Claude a few pages at a time and combine the rows into one table.
    Chunks overlap by one page so an entry split across pages isn't lost."""
    pages = read_pdf_pages(file_bytes)
    rows = []
    start = 0
    while start < len(pages):
        chunk = pages[start:start + pages_per_chunk + 1]
        result = extractor.invoke(extraction_prompt.format(pages="\n\n".join(chunk)))
        rows += [r.model_dump() for r in result.restaurants]
        start += pages_per_chunk

    df = pd.DataFrame(rows, columns=COLUMNS[:-2])
    df["source"] = source_name
    df = df[df["name"].str.strip() != ""]
    df["filled"] = (df != "").sum(axis=1)
    df["key"] = df["name"].str.lower().str.replace("’", "'").str.strip()  # <-- Solution to CURLY apostrophe's sob. Silliest fix in the big 2 6
    df = (df.sort_values("filled", ascending=False)
            .drop_duplicates("key")
            .drop(columns=["filled", "key"])
            .sort_values("name")
            .reset_index(drop=True))
    # RAG
    entries = split_into_entries(pages, list(df["name"]))
    df["guide_text"] = df["name"].map(entries).fillna("")
    return df


# This is here to add context to remove website print PDF noise, made Brandeis break
NOISE = re.compile(r"(eater\.com|^\d{1,2}/\d{1,2}/\d{2,4}|^Loved it|Want to try|Visit Website|^A P P$)",
                   re.IGNORECASE)


# EATER Specific, want a better solution. TBD 11/15
DEFAULT_PRICE_LEGEND = ("This guide doesn't explain its price symbols. Describe them in words: "
                        "$ = budget-friendly, $$ = moderate, $$$ = pricey, $$$$ = a splurge.")


def find_price_legend(pages):
    """Look for the sentence where the guide explains its $ symbols (e.g. Eater's intro)."""
    text = " ".join(" ".join(page.split()) for page in pages)
    match = re.search(r"[^.]*\$\$\$\$[^.]*(under|over|exceed|less than|more than)[^.]*\.", text, re.IGNORECASE)
    if not match:
        match = re.search(r"[^.]*\$[^.$]*(under|less than)[^.]*\$\$\$\$[^.]*\.", text, re.IGNORECASE)
    return "From the guide: " + match.group(0).strip() if match else DEFAULT_PRICE_LEGEND


def split_into_entries(pages, names):
    """RAG chunking, semantic style: one chunk per restaurant entry.
    Finds the line where each restaurant's name starts its entry and cuts the text there,
    so every chunk is one complete restaurant (description, tips, address, phone)."""
    lines = [line.strip() for page in pages for line in page.splitlines()]
    lines = [line for line in lines if line and not NOISE.search(line)]

    starts = {}
    for i, line in enumerate(lines):
        for name in names:
            if name not in starts and line.lower() == name.lower():
                starts[name] = i
    order = sorted(starts.items(), key=lambda item: item[1])

    entries = {}
    for n, (name, start) in enumerate(order):
        end = order[n + 1][1] if n + 1 < len(order) else len(lines)
        entries[name] = "\n".join(lines[start:end])[:4000]
    return entries


def load_table_file(file_bytes, file_name):
    """Load a table the user saved earlier (CSV or Excel), so they never need the big PDF again."""
    if file_name.lower().endswith(".csv"):
        df = pd.read_csv(io.BytesIO(file_bytes))
    else:
        df = pd.read_excel(io.BytesIO(file_bytes))
    # keeps screening results if the table was saved after look_up_restaurants ran
    df = df.reindex(columns=COLUMNS + EXTRA_COLUMNS).fillna("").astype(str)
    return df


def build_index(df):
    """RAG indexing: chunks -> embeddings -> FAISS vector store.
    Each restaurant is one chunk. If the full entry text is missing (e.g. an old table),
    the chunk is built from the table's columns instead."""
    documents = []
    for _, row in df.iterrows():
        text = row["guide_text"] or (f"{row['name']}\n{row['cuisine']} in {row['neighborhood']}. "
                                     f"Price: {row['price']}. {row['description']} {row['tips']}")
        documents.append(Document(page_content=text,
                                  metadata={"name": row["name"], "source": row["source"]}))
    return FAISS.from_documents(documents, get_embeddings())


# ---------- tools Brandeis can call ----------
@tool
def read_restaurant_guide():
    """
    Use this tool when the user has uploaded a restaurant guide (PDF, CSV or Excel) and asks
    you to read it, convert it, or load it. It turns the guide into a restaurant table
    (for search_restaurants) and a searchable index of the full entries (for search_guide).
    Takes no arguments: it reads the most recent upload.
    Returns how many restaurants were found and a few example names.

    Do NOT use it to answer questions about restaurants (use search_restaurants or
    search_guide), and don't run it again for a guide that's already been read.
    """
    print("The agent is using read_restaurant_guide tool")
    if uploaded_guide["data"] is None:
        return "No guide has been uploaded yet. Ask the user to upload one in the sidebar."

    name = uploaded_guide["name"]
    try:
        if name.lower().endswith(".pdf"):
            df = pdf_to_table(uploaded_guide["data"], source_name=Path(name).stem)
            current_table["price_legend"] = find_price_legend(read_pdf_pages(uploaded_guide["data"]))
            # save a small copy the user can download and reuse
            df.to_csv(GUIDES_DIR / f"{Path(name).stem}.csv", index=False)
        else:
            df = load_table_file(uploaded_guide["data"], name)
            current_table["price_legend"] = DEFAULT_PRICE_LEGEND
    except Exception as error:
        return f"Could not read {name}: {error}"

    if df.empty:
        return f"I read {name} but found no restaurant entries in it."

    try:
        current_index["vectorstore"] = build_index(df)
        current_index["vectorstore"].save_local(str(GUIDES_DIR / f"{Path(name).stem}_faiss"))
    except Exception as error:
        current_index["vectorstore"] = None
        print(f"Could not build the search index: {error}")

    current_table["name"] = name
    current_table["df"] = df
    current_table["last_change"] = ("read", None)
    examples = ", ".join(df["name"].head(5))
    return f"Read {name}: {len(df)} restaurants, including {examples}."


# FIX 12/11 - hand holding context
SAME_WORD = [
    ["bbq", "barbecue", "barbeque", "bar-b-q", "bar-b-que"],
    ["sushi", "japanese"],
    ["pizza", "pizzeria"],
]


def word_variants(word):
    """'BBQ' -> ['bbq', 'barbecue', ...]: every spelling that should match it."""
    word = word.lower()
    for group in SAME_WORD:
        if word in group:
            return group
    return [word]


def matches_word(text, word):
    """True where the text contains the word in ANY of its spellings."""
    pattern = "|".join(re.escape(v) for v in word_variants(word))
    return text.str.contains(pattern, case=False, na=False, regex=True)


@tool
def search_restaurants(query: str = "", neighborhood: str = "", cuisine: str = "",
                       max_price: str = "", limit: int = 10):
    """
    Use this tool to answer questions about the restaurants in the user's uploaded guide:
    finding restaurants by neighborhood, cuisine, price, or keywords (e.g. 'patio', 'tasting menu'),
    or looking up one restaurant's details. Only use it after read_restaurant_guide has run.

    Arguments (all optional, combine as needed):
    - query: words to look for in the name, description and tips
    - neighborhood: e.g. 'Westport', 'Crossroads'
    - cuisine: e.g. 'Japanese', 'BBQ'
    - max_price: highest price allowed, written as '$', '$$', '$$$' or '$$$$'
    - limit: how many results to return

    Returns matching restaurants with their guide details, or a message if none match.

    Do NOT use it for open-ended questions about what a place is like (use search_guide), or
    for current hours, phone numbers or how to book (use look_up_restaurants).
    """
    print(f"The agent is using search_restaurants tool: {query=} {neighborhood=} {cuisine=} {max_price=}")
    df = current_table["df"]
    if df is None:
        return "No restaurant table yet. Use read_restaurant_guide first, or ask the user to upload a guide."

    results = df.copy()
    if neighborhood:
        results = results[results["neighborhood"].str.contains(neighborhood, case=False, na=False)
                          | results["address"].str.contains(neighborhood, case=False, na=False)]
    if cuisine:
        text = results["name"] + " " + results["cuisine"] + " " + results["description"]
        results = results[matches_word(text, cuisine)]
    if max_price:
        results = results[results["price"].str.count(r"\$") <= max_price.count("$")]
    if query:
        text = (results["name"] + " " + results["cuisine"] + " " + results["description"]
                + " " + results["tips"])
        for word in dict.fromkeys(word_variants(w)[0] for w in query.split()):
            results = results[matches_word(text, word)]
            text = text[results.index]

    if results.empty:
        return "No restaurants in the guide match that. Suggest loosening the filters."
    return {"price_scale": current_table["price_legend"] or DEFAULT_PRICE_LEGEND,
            "restaurants": table_for_display(results).head(limit).to_dict(orient="records")}


@tool
def search_guide(question: str, k: int = 3):
    """
    Use this tool for open-ended questions about the restaurants in the user's guide that
    a simple filter can't answer: recommendations ('good for a first date', 'cozy', 'best
    for a big group'), what to order, what a place is like, or anything described in the
    guide's own words. It searches the full guide entries by meaning, in any language.
    Use search_restaurants instead for exact filters like neighborhood, cuisine or price.

    Arguments:
    - question: the user's question, in their own words
    - k: how many restaurant entries to return (default 3)

    Returns the most relevant guide entries. Answer ONLY from these entries.

    Do NOT use it for exact filters or one restaurant's address or phone (use
    search_restaurants), or for current hours and booking (use look_up_restaurants).
    """
    print(f"The agent is using search_guide tool: {question=} {k=}")
    if not 1 <= k <= 10:
        return "k must be between 1 and 10. Use the default of 3."
    vectorstore = current_index["vectorstore"]
    if vectorstore is None:
        return "The guide hasn't been indexed yet. Use read_restaurant_guide first."

    docs = vectorstore.similarity_search(question, k=k)

    print(f"Retrieved {len(docs)} chunks:")
    for i, doc in enumerate(docs):
        print(f"\n--- Chunk {i + 1} ---")
        print(f"Source: {doc.metadata['name']} ({doc.metadata['source']})")
        print(doc.page_content[:400] + ("..." if len(doc.page_content) > 400 else ""))
    context = "\n\n".join(f"[{doc.metadata['name']}]\n{doc.page_content}" for doc in docs)
    return (f"Price scale: {current_table['price_legend'] or DEFAULT_PRICE_LEGEND}\n\n"
            f"Guide entries most relevant to the question:\n\n{context}")


@tool
def check_date(day: str = "", weekday: str = ""):
    """
    Use this tool EVERY time a specific date or weekday comes up, before you repeat it back,
    because you cannot reliably work out weekdays yourself. Also use it for relative dates
    like "this Wednesday", "next Friday" or "tomorrow".

    Arguments (use one or both):
    - day: a date written as YYYY-MM-DD, e.g. '2026-12-11'. Use 'today' to get today's date.
    - weekday: a weekday name, e.g. 'Wednesday', to list the next few dates that fall on it.

    Returns the real weekday of the date, how far away it is, and/or the upcoming dates for
    the weekday. If the user's weekday and date don't match, point it out and ask which they meant.

    Do NOT use it for times of day or time windows (use fit_time_window).
    """
    print(f"The agent is using check_date tool: {day=} {weekday=}")
    today = date.today()
    lines = [f"Today is {today:%A, %B %d, %Y}."]

    if day and day.lower() != "today":
        try:
            d = datetime.strptime(day.strip(), "%Y-%m-%d").date()
        except ValueError:
            return lines[0] + f" '{day}' isn't a date in YYYY-MM-DD format."
        gap = (d - today).days
        when = ("today" if gap == 0 else f"in {gap} days" if gap > 0 else f"{-gap} days ago (in the past)")
        lines.append(f"{d:%B %d, %Y} is a {d:%A}, {when}.")

    if weekday:
        names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
        if weekday.lower() not in names:
            return " ".join(lines) + f" '{weekday}' isn't a weekday name."
        target = names.index(weekday.lower())
        start = (datetime.strptime(day, "%Y-%m-%d").date() - timedelta(days=7)
                 if day and day.lower() != "today" else today)
        upcoming = [start + timedelta(days=i) for i in range(1, 22) if (start + timedelta(days=i)).weekday() == target]
        upcoming = [x for x in upcoming if x >= today][:3]
        lines.append(f"Upcoming {weekday.title()}s: " + ", ".join(f"{x:%B %d}" for x in upcoming) + ".")

    return " ".join(lines)


@tool
def add_restaurant(name: str, cuisine: str = "", neighborhood: str = "", address: str = "",
                   phone: str = "", price: str = "", open_for: str = "", hours: str = "",
                   booking: str = "", description: str = "", tips: str = ""):
    """
    Use this tool when the user asks you to add a restaurant that isn't in their guide,
    usually by describing it or pasting its details (e.g. from Google Maps or a website).
    Fill in the fields ONLY with what the user gave you; leave the rest empty.
    It adds the restaurant to the table and the search index, marked as added by the user.

    Arguments:
    - name (required), cuisine, neighborhood, address, phone
    - price: as written, e.g. '$40-100 per person' or '$$'
    - open_for: meals served; hours: opening hours as given, e.g. 'Opens 5:30 PM'
    - booking: how to reserve, e.g. 'OpenTable', 'Resy', 'call', 'walk-in only'
    - description, tips: short, in your own words, from the user's text

    Returns a confirmation, or a message if the restaurant is already in the table.

    Do NOT use it for restaurants already in the table, to change an existing entry, or with
    details the user didn't give you.
    """
    print(f"The agent is using add_restaurant tool: {name=}")
    row = {"name": name.strip(), "cuisine": cuisine, "neighborhood": neighborhood,
           "address": address, "phone": phone, "price": price, "open_for": open_for,
           "hours": hours, "booking": booking, "description": description, "tips": tips,
           "source": "Added by user", "guide_text": ""}
    if not row["name"]:
        return "A restaurant needs a name before I can add it."

    df = current_table["df"]
    if df is None:
        df = pd.DataFrame(columns=COLUMNS)
    key = row["name"].lower().replace("’", "'")
    if (df["name"].str.lower().str.replace("’", "'") == key).any():
        return f"{row['name']} is already in the table."

    row["guide_text"] = (f"{row['name']}\n{cuisine} in {neighborhood or address}. Hours: {hours}. "
                         f"Price: {price}. Booking: {booking}. {description} {tips}").strip()
    df = pd.concat([df, pd.DataFrame([row])], ignore_index=True).fillna("")
    current_table["df"] = df
    current_table["last_change"] = ("add", row["name"])

    try:
        doc = Document(page_content=row["guide_text"], metadata={"name": row["name"], "source": row["source"]})
        if current_index["vectorstore"] is None:
            current_index["vectorstore"] = FAISS.from_documents([doc], get_embeddings())
        else:
            current_index["vectorstore"].add_documents([doc])
    except Exception as error:
        print(f"Could not add {row['name']} to the search index: {error}")

    missing = [col for col in ("neighborhood", "address", "phone", "price", "hours", "booking") if not row[col]]
    note = f" Still missing: {', '.join(missing)}." if missing else ""
    return f"Added {row['name']} to the table ({len(df)} restaurants now).{note}"


def to_minutes(text):
    """'5', '5pm', '5:30 PM', '17:30' -> minutes after midnight. Bare hours 1-11 count as PM (dinner)."""
    t = text.strip().lower().replace(".", "").replace(" ", "")
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?(am|pm)?", t)
    if not match:
        raise ValueError(f"'{text}' isn't a time I understand")
    hour, minute, ampm = int(match.group(1)), int(match.group(2) or 0), match.group(3)
    if ampm == "pm" and hour != 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    elif ampm is None and 1 <= hour <= 11:
        hour += 12  # "5-6" for dinner means 5-6 PM <-- praise Github guide
    return hour * 60 + minute


def between(lo, hi):
    """'between 5:30 PM and 6:00 PM'."""
    return f"between {as_clock(lo)} and {as_clock(hi)}"


def as_clock(minutes):
    """Minutes after midnight -> '5:30 PM'."""
    hour, minute = divmod(minutes % (24 * 60), 60)
    return f"{(hour - 1) % 12 + 1}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


@tool
def fit_time_window(start: str, end: str, opens: str = "", closes: str = ""):
    """
    Use this tool whenever the user gives a time window like '5-6 pm' or 'between 7 and 8',
    and again whenever you learn a restaurant's opening or closing time.
    A window means ANY start time inside it works (5-6 pm = a table starting anywhere from
    5:00 to 6:00 PM), not one time with a backup.

    Arguments:
    - start, end: the user's window, e.g. '5pm' and '6pm' (bare numbers count as PM)
    - opens, closes: the restaurant's hours that day, if known, e.g. '5:30pm', '10pm'

    Returns the part of the window that actually works for that restaurant, or says that
    they don't overlap. Use the returned window when you summarize or check availability.

    Do NOT use it for dates or weekdays (use check_date), or when the user gave one exact time.
    """
    print(f"The agent is using fit_time_window tool: {start=} {end=} {opens=} {closes=}")
    try:
        lo, hi = to_minutes(start), to_minutes(end)
        if hi <= lo:
            return f"The window {start} to {end} ends before it starts. Ask the user to clarify."
        usable_lo = max(lo, to_minutes(opens)) if opens else lo
        usable_hi = min(hi, to_minutes(closes) - 60) if closes else hi
    except ValueError as error:
        return str(error)

    window = f"{as_clock(lo)} to {as_clock(hi)}"
    if usable_lo > usable_hi:
        return (f"The user's window ({window}) doesn't overlap with when the restaurant takes guests"
                f"{' (opens ' + as_clock(to_minutes(opens)) + ')' if opens else ''}"
                f"{' (last seating about an hour before closing, ' + as_clock(to_minutes(closes)) + ')' if closes else ''}."
                " Suggest the nearest workable time.")
    if (usable_lo, usable_hi) == (lo, hi):
        return f"Look for any table starting {between(lo, hi)}."
    return (f"The user's window is {window}, but only {as_clock(usable_lo)} to {as_clock(usable_hi)} works "
            f"for this restaurant. Look for any table starting {between(usable_lo, usable_hi)}.")


@tool
def look_up_restaurants(restaurants: list[str]):
    """
    Donovan's lookup. Use this tool when specific restaurants come up and the user wants
    details the guide may not have or may have wrong: opening hours, phone number, whether
    they take reservations, or how to book (OpenTable, Resy, Tock, SevenRooms links found on
    the restaurant's own website). It checks Google Maps and the restaurant's website.
    Only look up the restaurants being discussed, never the whole table: each one costs a
    Google request. Restaurants already looked up are answered from the table for free.

    Arguments:
    - restaurants: the names to look up, e.g. ["Joe's Kansas City Bar-B-Que", "Harp Barbecue"]
      (at most 5)

    Returns each restaurant's real hours, phone, booking type and booking link.
    Donovan reports how they book, so after using it, answer the user's question
    (e.g. the hours) and let him add the booking details.

    Do NOT use it for the whole table, for restaurants that aren't in the table, or for things
    the guide answers (what a place is like, what to order: use search_guide).
    """
    print(f"The agent is using look_up_restaurants tool: {restaurants=}")
    df = current_table["df"]
    if df is None or df.empty:
        return "No restaurant table yet. Use read_restaurant_guide first."
    if not restaurants:
        return "Name the restaurants to look up."
    if len(restaurants) > 5:
        return "That's a lot of restaurants. Narrow it to 5 or fewer, the ones the user is weighing."

    df = df.copy()
    for column in EXTRA_COLUMNS:
        if column not in df.columns:
            df[column] = ""

    names = df["name"].str.lower().str.replace("’", "'").str.strip()
    rows, unknown_names = [], []
    for wanted in restaurants:
        key = wanted.lower().replace("’", "'").strip()
        match = df.index[names == key]
        if len(match) == 0:
            match = df.index[names.str.contains(key, regex=False)]
        if len(match) == 1:
            rows.append(match[0])
        else:
            unknown_names.append(wanted)

    new_rows = [i for i in dict.fromkeys(rows) if df.loc[i, "booking_type"] == ""]
    results = donovan_lookup.screen_all(df.loc[new_rows].to_dict(orient="records")) if new_rows else []
    for r in results:
        i = df.index[df["name"] == r["name"]][0]
        if not r["found"]:
            df.loc[i, ["booking_type", "places_note"]] = ["Unknown", r["note"]]
            continue
        df.loc[i, "website"] = r["website"]
        df.loc[i, "google_maps_url"] = r["google_maps_url"]
        df.loc[i, "reservable"] = {True: "Yes", False: "No"}.get(r["reservable"], "")
        df.loc[i, "booking_type"] = r["booking_type"]
        df.loc[i, "booking_url"] = r["booking_url"]
        df.loc[i, "places_note"] = ("" if r["status"] in ("", "OPERATIONAL")
                                    else r["status"].replace("_", " ").lower())
        # Google > RAG, just because API has current data imo. Hope this doesn't violate RAG expectations
        if r["hours"]:
            df.loc[i, "hours"] = r["hours"]
        for column in ("phone", "address"):
            if not str(df.loc[i, column]).strip() and r[column]:
                df.loc[i, column] = r[column]
        if r["platform"] and not str(df.loc[i, "booking"]).strip():
            df.loc[i, "booking"] = r["platform"]

    if results:
        current_table["df"] = df
        current_table["last_change"] = ("lookup", df.loc[new_rows, ["name", "booking_type", "booking_url",
                                        "places_note"]].to_dict(orient="records"))

    details = df.loc[list(dict.fromkeys(rows)), ["name", "hours", "phone", "reservable", "booking_type",
                                                 "booking_url", "places_note"]].to_dict(orient="records")
    answer = {"restaurants": details}
    if unknown_names:
        answer["not_in_table"] = unknown_names
    return answer


# ---------- links for I am but a poor student, not a mogul ----------
def find_restaurant(name):
    """Find one restaurant in the table by name (ignores case and apostrophe style)."""
    df = current_table["df"]
    if df is None or not name:
        return None
    key = name.lower().replace("’", "'").strip()
    names = df["name"].str.lower().str.replace("’", "'").str.strip()
    match = df[names == key]
    if match.empty:
        match = df[names.str.contains(key, regex=False)]
    return match.iloc[0].to_dict() if len(match) == 1 else None


def prefilled_opentable(url, day, minutes, party_size):
    """Add party size and date/time to an OpenTable link.
    Format confirmed by testing on The Antler Room: ...?restref=ID&covers=4&dateTime=2026-12-11T18:00"""
    parts = urlparse(url)
    query = {k: v for k, v in parse_qsl(parts.query) if k.lower() in ("restref", "rid", "lang")}
    restaurant_id = query.get("restref") or query.get("rid")
    if "widget" in parts.path and restaurant_id:

        parts = urlparse("https://www.opentable.com/restref/client/")
        query = {"rid": restaurant_id, "restref": restaurant_id}
    hour, minute = divmod(minutes, 60)
    query.update({"covers": str(party_size), "dateTime": f"{day.isoformat()}T{hour:02d}:{minute:02d}"})
    return urlunparse(parts._replace(query=urlencode(query, safe=":")))


@tool
def save_booking_link(restaurant: str, url: str):
    """
    Use this tool when the user gives you a reservation link for a restaurant in the table
    (e.g. an OpenTable page they copied). It saves the link so booking_link can use it.

    Arguments:
    - restaurant: the restaurant's name as it appears in the table
    - url: the full link the user pasted

    Returns a confirmation and whether the link can be pre-filled.

    Do NOT use it for links you found or guessed yourself, or for links that aren't
    reservation pages (a menu or a homepage).
    """
    print(f"The agent is using save_booking_link tool: {restaurant=}")
    row = find_restaurant(restaurant)
    if row is None:
        return f"I can't find exactly one restaurant called '{restaurant}' in the table."
    url = url.strip()
    if not url.startswith("http"):
        return "That doesn't look like a full link (it should start with https://)."
    df = current_table["df"]
    for column in EXTRA_COLUMNS:
        if column not in df.columns:
            df[column] = ""
    can_fill = "opentable." in url
    platform = "OpenTable" if can_fill else urlparse(url).netloc
    df.loc[df["name"] == row["name"], "booking_url"] = url
    df.loc[df["name"] == row["name"], "booking_type"] = ("OpenTable (pre-fill link)" if can_fill
                                                         else f"{platform} (link)")
    return (f"Saved the {platform} link for {row['name']}. "
            + ("It can be pre-filled with date, time and party size." if can_fill
               else "This platform can't be pre-filled yet, so the link will open their page as is."))


@tool
def booking_link(restaurant: str, day: str, time: str, party_size: int):
    """
    Use this tool to give the user a link to the restaurant's REAL, live availability for
    their date, time and party size. OpenTable links get the date, time and party size filled
    in; other platforms (Resy, Tock, SevenRooms) open the restaurant's page as is.
    The user clicks it and picks a table themselves; you never open or read the page.
    Use check_date first so the date is right, and look_up_restaurants first if the
    restaurant hasn't been looked up yet (that's where its booking link comes from).

    Arguments:
    - restaurant: the restaurant's name as it appears in the table
    - day: the date as YYYY-MM-DD
    - time: the start of the user's window or their exact time, e.g. '6pm'
    - party_size: number of people

    Returns the link, or what's missing. Donovan hands the link to the user, so after using
    it, don't repeat the link yourself.

    Do NOT use it for restaurants that only take reservations by phone (use prepare_call
    if the user wants a call), or before the date has been checked with check_date.
    """
    print(f"The agent is using booking_link tool: {restaurant=} {day=} {time=} {party_size=}")
    row = find_restaurant(restaurant)
    if row is None:
        return f"I can't find exactly one restaurant called '{restaurant}' in the table."
    url = str(row.get("booking_url", "") or "")
    if not url:
        if not str(row.get("booking_type", "") or ""):
            return f"{row['name']} hasn't been looked up yet. Use look_up_restaurants first, then try again."
        return (f"There's no booking link for {row['name']} (booking type: {row['booking_type']}). "
                "Suggest calling, or ask the user to paste the restaurant's booking link.")
    try:
        d = datetime.strptime(day.strip(), "%Y-%m-%d").date()
        minutes = to_minutes(time)
    except ValueError as error:
        return f"Couldn't read that: {error}. Dates are YYYY-MM-DD, times like '6pm'."
    if d < date.today():
        return f"{d:%B %d, %Y} is in the past. Check the date with check_date."

    if not 1 <= int(party_size) <= 20:
        return "Party size should be between 1 and 20. Ask the user how many people."
    prefilled = "opentable." in url
    platform = "OpenTable" if prefilled else (row.get("booking_type", "").replace(" (link)", "")
                                              or urlparse(url).netloc)
    result = {"restaurant": row["name"], "date": d.isoformat(), "weekday": d.strftime("%A"),
              "time": as_clock(minutes), "party_size": int(party_size), "platform": platform,
              "url": prefilled_opentable(url, d, minutes, int(party_size)) if prefilled else url,
              "prefilled": prefilled}
    current_table["last_change"] = ("link", result)
    return result


# ---------- le phone ----------


def get_call_request():
    """Called by app.py: the call Brandeis lined up, or None."""
    return current_call["request"]


@tool
def prepare_call(restaurant: str, day: str, start: str, end: str, party_size: int, name: str,
                 notes: str = "", call_language: str = "English"):
    """
    Use this tool when the user wants you to phone a restaurant to book, e.g. because it has
    no booking link, only takes reservations by phone, or the user asks you to call.
    It does NOT call. It lines the call up; the user starts it themselves with the 📞 Call
    button. Use check_date first. You need every argument before using it.

    Arguments:
    - restaurant: the restaurant's name as it appears in the table (it needs a phone number)
    - day: the date as YYYY-MM-DD
    - start, end: the user's time window, e.g. '6pm' and '7pm' (same time twice for an exact time)
    - party_size: number of people
    - name: the name for the reservation
    - notes: dietary needs, accessibility, occasions, or '' if none
    - call_language: the language the RESTAURANT speaks: English (default), Chinese, German,
      Spanish or Japanese. Not the user's language.

    Returns the call summary, or what's missing. After it runs, tell the user to hit the
    📞 Call button when they're ready. Never say the call happened or that anything is booked.

    Do NOT use it unless the user asked for a call, or when the restaurant has a working
    booking link (use booking_link instead).
    """
    print(f"The agent is using prepare_call tool: {restaurant=} {day=} {start=} {end=} {party_size=} {name=} {call_language=}")
    row = find_restaurant(restaurant)
    if row is None:
        return f"I can't find exactly one restaurant called '{restaurant}' in the table."
    phone = str(row.get("phone", "") or "").strip()
    if not phone:
        return f"{row['name']} has no phone number in the table. Ask the user for it, or use look_up_restaurants."
    if not name.strip():
        return "I need a name for the reservation."
    if not 1 <= int(party_size) <= 20:
        return "Party size should be between 1 and 20. Ask the user how many people."
    call_language = call_language.strip().title()
    if call_language not in ("English", "Chinese", "German", "Spanish", "Japanese"):
        return "Calls can be in English, Chinese, German, Spanish or Japanese. Ask which one the restaurant speaks."
    try:
        d = datetime.strptime(day.strip(), "%Y-%m-%d").date()
        lo, hi = to_minutes(start), to_minutes(end or start)
    except ValueError as error:
        return f"Couldn't read that: {error}. Dates are YYYY-MM-DD, times like '6pm'."
    if d < date.today():
        return f"{d:%B %d, %Y} is in the past. Check the date with check_date."
    if hi < lo:
        return "The time window ends before it starts. Ask the user to clarify."

    request = {"restaurant": row["name"], "phone": phone, "day": d.isoformat(),
               "weekday": d.strftime("%A"), "date_long": d.strftime("%B %d").replace(" 0", " "),
               "start": as_clock(lo), "end": as_clock(hi), "party_size": int(party_size),
               "name": name.strip(), "notes": notes.strip() or "none", "call_language": call_language}
    current_call["request"] = request
    current_table["last_change"] = ("call_ready", request)
    return {"call_lined_up": request,
            "next_step": "Tell the user to hit the 📞 Call button when they're ready. Nothing is booked yet."}


# ---------- the notebook 12/11 ----------
def get_notebook():
    """Called by app.py: every booking in the notebook, oldest first."""
    return notebook["entries"]


def add_notebook_entry(entry):
    """Put one booking in the notebook, unless the same restaurant, date and time is already there.
    Used by add_to_notebook (bookings the user tells Brandeis about) and app.py (bookings from a call)."""
    for old in notebook["entries"]:
        if (old["restaurant"].lower(), old["day"], old["time"]) == (entry["restaurant"].lower(), entry["day"], entry["time"]):
            return False
    notebook["entries"].append(entry)
    return True


@tool
def add_to_notebook(restaurant: str, day: str, time: str, party_size: int, name: str = "",
                    confirmation: str = "", notes: str = ""):
    """
    Use this tool when the user tells you a reservation is DONE: they booked it themselves
    (e.g. through Donovan's booking link) or the restaurant confirmed it to them.
    It writes the booking in the notebook, marked as reported by the user.
    Use check_date first so the date is right.

    Arguments:
    - restaurant: the restaurant's name
    - day: the date as YYYY-MM-DD
    - time: the booked time, e.g. '7pm'
    - party_size: number of people
    - name: the name on the reservation, if the user said it
    - confirmation: a confirmation number, only if the user gave one
    - notes: anything else the user mentioned (occasion, deposit, etc.), or ''

    Returns a confirmation, or a message if it's already in the notebook.

    Do NOT use it for a request that isn't booked yet, a call you only lined up, or a phone
    call result (calls that end in a booking go in the notebook on their own).
    Never fill in details the user didn't give you.
    """
    print(f"The agent is using add_to_notebook tool: {restaurant=} {day=} {time=} {party_size=}")
    if not restaurant.strip():
        return "I need the restaurant's name."
    row = find_restaurant(restaurant)
    restaurant = row["name"] if row else restaurant.strip()
    try:
        d = datetime.strptime(day.strip(), "%Y-%m-%d").date()
        minutes = to_minutes(time)
    except ValueError as error:
        return f"Couldn't read that: {error}. Dates are YYYY-MM-DD, times like '7pm'."
    if d < date.today():
        return f"{d:%B %d, %Y} is in the past. Check the date with check_date."
    if not 1 <= int(party_size) <= 20:
        return "Party size should be between 1 and 20. Ask the user how many people."

    entry = {"restaurant": restaurant, "day": d.isoformat(), "weekday": d.strftime("%A"),
             "date_long": d.strftime("%B %d").replace(" 0", " "), "time": as_clock(minutes),
             "party_size": int(party_size), "name": name.strip(), "confirmation": confirmation.strip(),
             "notes": notes.strip(), "how": "you told Brandeis"}
    if not add_notebook_entry(entry):
        return f"{restaurant} on {entry['date_long']} at {entry['time']} is already in the notebook."
    current_table["last_change"] = ("notebook", entry)
    return {"added_to_notebook": entry,
            "next_step": "Tell the user it's in the notebook. Donovan confirms right after you."}
