import random


def list_names(names, most=3):
    """'A, B and C' or 'A, B, C and 2 more' for Donovan's lines."""
    names = list(names)
    if len(names) <= most:
        return ", ".join(names[:-1]) + (" and " if len(names) > 1 else "") + names[-1]
    return ", ".join(names[:most]) + f" and {len(names) - most} more"


# My Donovan Variant Lines
LINES = {
    "empty": [
        "Mmm... nothing. Not a single name on here, Brandeis. Wanna give the guide another read?",
        "Oh, oh. It came back empty, man. Try the guide again for me?",
        "Huh. Blank page. Run it through one more time, will ya?",
    ],
    "good": [
        "Bingo! All {n} of them, every address, phone and price right where it should be. Attaboy.",
        "Got it! {n} restaurants, every one of them ready to call. I'll pour you something for that, genius.",
        "Ha! {n} out of {n}, clean as a freshly polished glass. Okay, Brandeis, I'm impressed.",
    ],
    "mostly": [
        "Mmm... {n} restaurants, and most of them check out. Small stuff, though. {details}. Eh, we can live with that.",
        "Okay, okay. Not perfect, but close! {details}. I'll keep an eye on those for you.",
        "Not bad, not bad! {details}. Don't worry, I've worked with messier lists than this.",
    ],
    "hold": [
        "Yikes! {details}. This guide's giving us a hard time, Brandeis. Got a different PDF we could try?",
        "Whoa, whoa. Easy there, man. {details}. I'm not sending anyone to a place we can't even call.",
        "Mmm... no. Out of {n}, {details}. Fix those first, then we talk tables, okay?",
    ],
}


def say_line(verdict, **details):
    """Pick one of Donovan's lines for a verdict and fill in the facts."""
    return random.choice(LINES[verdict]).format(**details)


def review_table(df):
    """Donovan looks over the restaurant table Brandeis made and gives an OK or flags problems.
    Returns (ok, line): ok is True if the table is good enough to work from."""
    if df is None or df.empty:
        return False, say_line("empty")

    def missing(column):
        return df.loc[df[column].astype(str).str.strip() == "", "name"]

    no_address = missing("address")
    no_phone = missing("phone")
    no_price = missing("price")
    # DIE CURLY APOSTROPHE, PLAGUE MINE TEXTS NOT
    duplicates = df.loc[df["name"].str.lower().str.replace("’", "'").duplicated(), "name"]

    def missing_note(names, one, many):
        """'Harp Barbecue is missing a phone number' / 'A and B are missing phone numbers'."""
        return f"{list_names(names)} {'is' if len(names) == 1 else 'are'} missing {one if len(names) == 1 else many}"

    notes = []
    if len(no_address):
        notes.append(missing_note(no_address, "an address", "addresses"))
    if len(no_phone):
        notes.append(missing_note(no_phone, "a phone number", "phone numbers"))
    if len(no_price):
        notes.append(missing_note(no_price, "a price range", "price ranges"))
    if len(duplicates):
        notes.append(f"{list_names(duplicates)} {'shows' if len(duplicates) == 1 else 'show'} up twice")

    n = len(df)
    if not notes:
        return True, say_line("good", n=n)

    # This is for the eh, good enough times.
    unreachable = df[(df["address"].astype(str).str.strip() == "") & (df["phone"].astype(str).str.strip() == "")]
    ok = len(unreachable) <= n * 0.1 and not len(duplicates)
    # conversationalist upgrade, thank you Micheal Reeves
    details = ". ".join(notes[:2])
    if len(notes) > 2:
        details += ". Plus a couple other gaps"
    return ok, say_line("mostly" if ok else "hold", n=n, details=details)


# New Restaurant who dis, update! 11/22
ADD_LINES = {
    "complete": [
        "Got it! {name}'s on the list now, and it came with everything I need.",
        "Bingo! {name} is in. Hours, phone, the works.",
        "Done! {name} just joined the lineup. Nice find.",
    ],
    "partial": [
        "Got it! {name}'s on the list. Mmm... I'm still missing its {missing}, though.",
        "Okay, okay, {name} is in. No {missing} yet, but we'll manage.",
        "{name}, added! Heads up, I don't have its {missing} yet.",
    ],
}
FIELD_WORDS = {"address": "address", "phone": "phone number", "hours": "hours",
               "booking": "booking method", "price": "price"}


def review_new_restaurant(df, name):
    """Donovan confirms a restaurant Brandeis just added and names what's still missing."""
    row = df[df["name"] == name]
    if row.empty:
        return f"Hmm... I can't find {name} on the list, Brandeis. Try adding it again?"
    row = row.iloc[0]
    missing = [word for col, word in FIELD_WORDS.items() if not str(row.get(col, "")).strip()]
    if not missing:
        return random.choice(ADD_LINES["complete"]).format(name=name)
    words = ", ".join(missing[:-1]) + (" or " if len(missing) > 1 else "") + missing[-1]
    return random.choice(ADD_LINES["partial"]).format(name=name, missing=words)


# GOOGLE PLACES AI UPGRADE YIPEEEEE 11/29
LOOKUP_OPENERS = ["Okay, I asked around.", "Mmm... made some calls.", "Got it. Checked them myself."]
LOOKUP_CLOSERS = ["", " Nothing's ever simple, huh?", " That's what I've got."]


def how_it_books(place):
    """One short phrase per restaurant, straight from its booking_type, booking_url and places_note."""
    name, kind, note = place["name"], place["booking_type"], place["places_note"]
    link = place.get("booking_url", "")
    if "closed" in note:
        return f"Google says {name} is {note}, so scratch that one"
    if kind.startswith("OpenTable"):
        return f"{name} books through OpenTable. Give me a day and a time and I'll fill the page in for you"
    if "(link)" in kind:
        return f"{name} books through {kind.replace(' (link)', '')}"
    if kind.startswith("Takes reservations"):
        return f"{name} takes reservations, but no link on their site. Phone's your best bet"
    if kind == "Call":
        return f"{name}, you'd have to call"
    return f"{name}, I couldn't pin down"


def lookup_line(places):
    """Donovan reports how the restaurants he just looked up take bookings."""
    phrases = [how_it_books(p) for p in places]
    body = ". ".join(p[0].upper() + p[1:] for p in phrases) + "."
    return f"{random.choice(LOOKUP_OPENERS)} {body}{random.choice(LOOKUP_CLOSERS)}"


# Donovan hands over a booking link (brandeis_tools.booking_link) 12/2
LINK_LINES = {
    "prefilled": [
        "Searching... Bingo! {restaurant}, {weekday} {date_long}, {time}, party of {party_size}. [{platform}'s got it loaded as we speak]({url}). Make good use of it!",
        "Already on it. (...) Got it! [{restaurant}, {date_long}, party of {party_size}, {time}]({url}). You know I always hit the spot.",
        "Found a match! Lemme see...? Yes, that's our spot, no doubt about it: [{restaurant}, {weekday} at {time}, party of {party_size}]({url}). You can thank me later.",
    ],
    "plain": [
        "Mmm... {platform} won't take our details from here. [Here's {restaurant}'s page]({url}). {weekday} {date_long}, party of {party_size}. The clicking's your specialty, dude.",
        "Ok, ok. [{restaurant} on {platform}]({url}). I can't fill it in from here, so set {weekday} {date_long} and {party_size} people once you're in. Make good use of it!",
    ],
}


def link_line(data):
    """Donovan hands over a booking link. Every detail comes from booking_link's result."""
    from datetime import date
    date_long = date.fromisoformat(data["date"]).strftime("%B %d").replace(" 0", " ")
    kind = "prefilled" if data["prefilled"] else "plain"
    return random.choice(LINK_LINES[kind]).format(date_long=date_long, **data)


# Phone calls (Twilio) 12/2. Lines pulled from his phone-support scenes.
CALL_READY_LINES = [
    "Request relayed. {restaurant}'s number is on the pad. Hit Call when you're ready.",
    "Got it! {restaurant}, party of {party_size}, {weekday}. Phone's yours when you hit Call.",
    "Mmm... a place you can only reach by phone, huh? Line's ready. Hit Call and Brandeis takes it from there.",
]
CALL_RESULT_LINES = {
    "booked": [
        "Bingo! I put it in the notebook. Well done!",
        "Attaboy. It's in the notebook.",
    ],
    "unavailable": [
        "Oh, oh. No table this time. Don't sweat it, we'll find another spot.",
        "Mmm... full house. Happens to the best of us.",
    ],
    "callback": [
        "They want to call back, huh? Keep your phone close.",
    ],
    "no_answer": [
        "Nobody picked up. Try again a bit later, would ya?",
        "Oh, oh. The line just rang out.",
    ],
    "other": [
        "Mmm... not quite a yes. Read what Brandeis wrote down, then we'll decide.",
    ],
}


def call_ready_line(request):
    """Donovan confirms Brandeis lined up a call (brandeis_tools.prepare_call)."""
    return random.choice(CALL_READY_LINES).format(**request)


def call_result_line(outcome):
    """Donovan reacts to how the call went."""
    return random.choice(CALL_RESULT_LINES.get(outcome, CALL_RESULT_LINES["other"]))


# Notebook entries the user reports (brandeis_tools.add_to_notebook) 12/11
NOTEBOOK_LINES = [
    "Got it! {restaurant}, {weekday} {date_long}, {time}, party of {party_size}. It's in the notebook.",
    "Attaboy. {restaurant}, {date_long} at {time}. Written down, nice and neat.",
    "Bingo! I put {restaurant} in the notebook. {weekday} at {time}, party of {party_size}. Well done!",
]


def notebook_line(entry):
    """Donovan confirms a booking went in the notebook. Every detail comes from the entry."""
    return random.choice(NOTEBOOK_LINES).format(**entry)
