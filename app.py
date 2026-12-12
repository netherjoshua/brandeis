
# streamlit run app.py

import base64
import html
import json
import re
import shutil
import time
from pathlib import Path

import streamlit as st
from PIL import Image

# Env -> Secrets now
try:
    st.secrets.get("ANTHROPIC_API_KEY")
except Exception:
    pass

from brandeis_agent import create_chat_history, ask_brandeis
from brandeis_tools import (set_uploaded_guide, get_current_table, table_to_excel, table_for_display,
                            get_last_change, get_call_request, current_call, bind_session,
                            get_notebook, add_notebook_entry)
from donovan import (review_table, review_new_restaurant, lookup_line, link_line,
                     call_ready_line, call_result_line, notebook_line)
import brandeis_call as calls

# =-=-=-=-=-=-=- assets -=-=-=-=-=-=-=-=-=
ASSETS = Path(__file__).parent / "assets"
logo = ASSETS / "brandeis_logo.svg"
user_icon = "🍽️"
background_candidates = ["brandeis.gif", "brandeis.png", "brandeis.jpg"]
background_x = "0%"
music_file = ASSETS / "red_strings_club.mp3"
static_music = Path(__file__).parent / "static" / "red_strings_club.mp3"
music_title = "The Red Strings Club by Fingerspit"
sfx_source = ASSETS / "sfx"
sfx_static = Path(__file__).parent / "static" / "sfx"
ring_delay = 3.9  # for smoother exit


def asset_or(name, fallback):
    path = ASSETS / name
    return str(path) if path.exists() else fallback


# Icon & Gif
brandeis_icon = asset_or("brandeis_icon.png", str(ASSETS / "brandeis_icon.svg"))
donovan_icon = asset_or("donovan_icon.png", "🍸")
characters = {
    # Based on EY presentation that the next stage is two agents and a secret manager. So far haven't gotten so far
    "manager": {"name": None, "icon": str(ASSETS / "brandeis_icon.svg"),
                "talking": asset_or("manager_talking.gif", str(ASSETS / "brandeis_icon.svg"))},
    "brandeis": {"name": "Brandeis", "icon": brandeis_icon,
                 "talking": asset_or("brandeis_talking.gif", brandeis_icon)},
    "donovan": {"name": "Donovan", "icon": donovan_icon,
                "talking": asset_or("donovan_talking.gif", donovan_icon)},
}

# The intro
intro_lines = [
    ("manager", "Welcome. You're in our Reservation Lounge. "
                "Speak with Brandeis and Donovan to start. "),
    ("brandeis", "Hey, I'm **Brandeis**. Tell me where and when you'd like to eat, "
                 "and I'll put the reservation request together. Write in whatever language is easiest for you."),
    ("donovan", "**Donovan**, on the restaurant side. When Brandeis brings me a request, "
                "I'll tell you what the house can do."),
]

# Segway to TWILO, aka phone call
call_intro_lines = [
    ("brandeis", "Grabbing the phone now."),
]
restaurant_icon = "☎️"

st.set_page_config(page_title="Brandeis", page_icon=brandeis_icon, layout="centered",
                   initial_sidebar_state="expanded")


# Gifs for immersion
scene_backgrounds = {
    "bar": background_candidates,
    "exiting": ["transition_exit.gif"],
    "call": ["scene_call.gif"],
    "notebook": background_candidates,
}
if "brandeis_data" not in st.session_state:
    st.session_state.brandeis_data = {}
bind_session(st.session_state.brandeis_data)

if "scene" not in st.session_state:
    st.session_state.scene = "bar"
if "transition_count" not in st.session_state:
    st.session_state.transition_count = 0
scene = st.session_state.scene


def data_url(path):
    mime = "image/gif" if path.suffix == ".gif" else f"image/{path.suffix[1:]}"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"


# Makes the background change work
def gif_seconds(path):
    with Image.open(path) as gif:
        total_ms = 0
        for frame in range(getattr(gif, "n_frames", 1)):
            gif.seek(frame)
            total_ms += gif.info.get("duration", 100)
    return total_ms / 1000


def background_css(names):
    for name in list(names) + list(background_candidates):
        path = ASSETS / name
        if path.exists():
            url = data_url(path)
            if scene == "exiting":
                url += f"#play{st.session_state.transition_count}"
            return (
                "linear-gradient(rgba(10, 6, 24, 0.30), rgba(10, 6, 24, 0.60)), "
                f"url('{url}')"
            )
    return "linear-gradient(160deg, #120a26 0%, #2a0f3d 55%, #3b0d2a 100%)"


# Hide sidebar
cutscene_css = """
    [data-testid="stSidebar"] {
        position: fixed !important; left: 0; top: 0; height: 100vh;
        transform: translateX(-110%);
    }
    [data-testid="stSidebarCollapsedControl"], [data-testid="stExpandSidebarButton"] { display: none; }
""" if scene == "exiting" else ""


st.markdown(
    f"""
    <style>
    /* full-page background */
    [data-testid="stAppViewContainer"] {{
        background: {background_css(scene_backgrounds[scene])};
        background-size: cover;
        background-position: {background_x} center;
        background-attachment: fixed;
        image-rendering: pixelated;   /* keeps pixel art crisp */
    }}
    [data-testid="stHeader"], [data-testid="stBottom"] > div {{
        background: transparent;
    }}
    /* chat bubbles: dark glass so text stays readable over the GIF */
    [data-testid="stChatMessage"] {{
        background: rgba(18, 10, 38, 0.82);
        border: 1px solid rgba(79, 245, 210, 0.35);
        border-radius: 12px;
        color: #f2ecff;
    }}
    [data-testid="stChatMessage"] p, [data-testid="stChatMessage"] li {{
        color: #f2ecff;
    }}
    /* sidebar */
    [data-testid="stSidebar"] {{
        background: rgba(14, 8, 30, 0.92);
        border-right: 1px solid rgba(255, 59, 92, 0.4);
        transition: transform 0.5s ease;
    }}
    [data-testid="stSidebar"] * {{ color: #e9e2ff; }}
    [data-testid="stSidebar"] button {{
        background: rgba(255, 59, 92, 0.15);
        border: 1px solid #ff3b5c;
    }}
    [data-testid="stSidebar"] button:hover {{ background: rgba(255, 59, 92, 0.35); }}
    [data-testid="stSidebar"] [data-testid="stAlert"] > div {{
        background: rgba(79, 245, 210, 0.10);
    }}
    .tagline {{ margin-bottom: 16px; }}
    /* PDF upload */
    .upload-label {{
        font-family: 'Courier New', monospace; font-size: 0.9rem;
        letter-spacing: 1px; margin: 8px 0 4px 0;
    }}
    .neon-check {{
        color: #00e5ff !important; font-weight: 700;
        text-shadow: 0 0 6px #00e5ff, 0 0 12px #00e5ff;
    }}
    [data-testid="stSidebar"] [data-testid="stFileUploaderDropzone"] {{
        background: rgba(0, 229, 255, 0.06);
        border: 1px dashed rgba(0, 229, 255, 0.5);
    }}
    /* the uploaded file's row: dark so its name stays readable */
    [data-testid="stSidebar"] [data-testid="stFileUploaderFile"],
    [data-testid="stSidebar"] [data-testid="stFileChip"] {{
        background: rgba(18, 10, 38, 0.9) !important;
        border: 1px solid rgba(0, 229, 255, 0.4);
    }}
    /* speaker name above each character's line, like the game's dialogue boxes */
    .speaker {{
        font-family: 'Courier New', monospace; font-size: 0.8rem;
        letter-spacing: 2px; text-transform: uppercase; margin-bottom: 2px;
    }}
    .speaker.manager {{ color: #ff3b5c; }}
    .speaker.brandeis {{ color: #4ff5d2; }}
    .speaker.donovan {{ color: #ffb454; }}
    /* bigger avatars so the pixel portraits read well */
    [data-testid="stChatMessage"] img {{
        width: 48px !important; height: 48px !important; image-rendering: pixelated;
    }}
    /* tagline and language chips */
    .tagline {{
        color: #ff9fb3; font-family: 'Courier New', monospace;
        letter-spacing: 1px; margin-top: -8px;
    }}
    .chip {{
        display: inline-block; padding: 2px 10px; margin: 4px 6px 0 0;
        border: 1px solid #4ff5d2; border-radius: 999px;
        color: #4ff5d2; font-size: 0.8rem; font-family: 'Courier New', monospace;
        background: rgba(18, 10, 38, 0.7);
    }}
    /* scene buttons: side tabs that peek out and slide in on hover */
    .st-key-to_call, .st-key-to_bar, .st-key-to_notebook, .st-key-to_bar_right {{
        position: fixed !important; top: 45vh; z-index: 999990; width: auto !important;
        transition: transform 0.25s ease;
    }}
    /* right next to the sidebar (the sound engine keeps --brandeis-main-left up to date) */
    .st-key-to_call, .st-key-to_bar {{
        left: var(--brandeis-main-left, 0px); transform: translateX(calc(-100% + 44px));
    }}
    .st-key-to_notebook, .st-key-to_bar_right {{
        right: 0; transform: translateX(calc(100% - 44px));
    }}
    .st-key-to_call:hover, .st-key-to_bar:hover,
    .st-key-to_notebook:hover, .st-key-to_bar_right:hover {{ transform: translateX(0); }}
    .st-key-to_call button, .st-key-to_bar button, .st-key-to_notebook button, .st-key-to_bar_right button {{
        background: rgba(18, 10, 38, 0.92); border: 1px solid rgba(79, 245, 210, 0.6);
        color: #4ff5d2; font-family: 'Courier New', monospace;
        padding: 18px 12px; white-space: nowrap;
    }}
    .st-key-to_call button, .st-key-to_bar button {{ border-radius: 0 14px 14px 0; border-left: none; }}
    .st-key-to_notebook button, .st-key-to_bar_right button {{ border-radius: 14px 0 0 14px; border-right: none; }}
    /* the invisible music/sound players: they run, but take no space and can't be seen */
    [class*="st-key-hidden_frame"] {{
        position: absolute !important; width: 1px !important; height: 1px !important;
        overflow: hidden; opacity: 0; pointer-events: none;
    }}
    /* restaurant table panel */
    [data-testid="stExpander"] details {{
        background: rgba(18, 10, 38, 0.85); border: 1px solid rgba(79, 245, 210, 0.5);
    }}
    [data-testid="stExpander"] summary, [data-testid="stExpander"] summary * {{ color: #4ff5d2; }}
    /* call scene banner */
    .call-banner {{
        background: rgba(18, 10, 38, 0.85); border: 1px solid #ff3b5c; border-radius: 12px;
        padding: 10px 14px; margin-bottom: 12px; color: #ffd0da;
        font-family: 'Courier New', monospace;
    }}
    .call-banner .dot {{
        display: inline-block; width: 10px; height: 10px; border-radius: 50%;
        background: #ff3b5c; margin-right: 8px; animation: blink 1s steps(1) infinite;
    }}
    @keyframes blink {{ 50% {{ opacity: 0; }} }}
    .speaker.restaurant {{ color: #ff9fb3; }}
    .call-card {{
        background: rgba(18, 10, 38, 0.85); border: 1px solid rgba(79, 245, 210, 0.5);
        border-radius: 12px; padding: 12px 16px; margin-bottom: 12px; color: #f2ecff;
    }}
    .call-card .test {{ color: #ffb454; font-family: 'Courier New', monospace; font-size: 0.85rem; }}
    /* notebook: same width as the chat column, slides in from the right */
    .notebook {{
        width: 100%; aspect-ratio: 544 / 672;
        background-size: 100% 100%; image-rendering: pixelated;
        padding: 9% 9% 9% 17%; box-sizing: border-box;
        color: #2a1a33; font-family: 'Courier New', monospace;
        animation: slide-in 0.6s ease-out;
    }}
    .notebook h3 {{ color: #2a1a33; letter-spacing: 3px; margin: 0 0 12px 0; }}
    .notebook .entry {{ border-bottom: 1px dashed rgba(42, 26, 51, 0.4); padding: 6px 0; }}
    .notebook .empty {{ opacity: 0.7; }}
    @keyframes slide-in {{
        from {{ transform: translateX(120px); opacity: 0; }}
        to   {{ transform: translateX(0); opacity: 1; }}
    }}
    {cutscene_css}
    </style>
    """,
    unsafe_allow_html=True,
)

# Hides header
if scene != "exiting":
    st.image(str(logo), width="stretch")
    st.markdown(
        '<p class="tagline">Provide a regional restaurant guide. We\'ll handle the reservation.</p>',
        unsafe_allow_html=True,
    )

    # Side tabs!
    if scene == "bar" and st.button("Call 📞", key="to_call"):
        st.session_state.scene = "exiting"
        st.session_state.transition_count += 1
        st.session_state.cutscene_started = time.time()
        st.session_state.call_intro_played = False
        st.rerun()
    if scene == "notebook" and st.button("Bar 🍸", key="to_bar"):
        st.session_state.scene = "bar"
        st.rerun()
    if scene == "bar" and st.button("📓 Notebook", key="to_notebook"):
        st.session_state.scene = "notebook"
        st.rerun()
    call_live = st.session_state.get("live_call") and not st.session_state.live_call["done"]
    if scene == "call" and not call_live and st.button("🍸 Bar", key="to_bar_right"):
        st.session_state.scene = "bar"
        st.session_state.pop("live_call", None)
        st.rerun()

    # RAG -> Table so Donovan can work
    restaurant_table = get_current_table()
    if scene == "bar" and restaurant_table is not None:
        with st.expander(f"📋 Restaurant table ({len(restaurant_table)} restaurants)"):
            st.dataframe(table_for_display(restaurant_table), hide_index=True)

# Chat History
if "chat_history" not in st.session_state:
    st.session_state.chat_history = create_chat_history()
if "intro_played" not in st.session_state:
    st.session_state.intro_played = False
if "call_intro_played" not in st.session_state:
    st.session_state.call_intro_played = False

# Side Bar
with st.sidebar:
    st.image(brandeis_icon, width=64)
    st.markdown("### Brandeis")
    st.caption("Upload a restaurant list. Brandeis finds a match, and Donovan checks the restaurant’s side before anything is booked.")

    if st.button("🍷 Reset chat", width="stretch"):
        st.session_state.chat_history = create_chat_history()
        st.session_state.intro_played = False
        st.rerun()

    # HECK YEA, UPLOAD WORKING!!!!
    if st.session_state.get("restaurant_pdf") is None:
        st.markdown('<div class="upload-label">Upload PDF</div>', unsafe_allow_html=True)
    else:
        st.markdown('<div class="upload-label">Uploaded <span class="neon-check">✔</span></div>',
                    unsafe_allow_html=True)
    restaurant_pdf = st.file_uploader(
        "Restaurant list (PDF)", type=["pdf", "csv", "xlsx"], key="restaurant_pdf",
        label_visibility="collapsed"
    )
    st.caption("A PDF guide, or a table Brandeis made for you before.")

    # How to get Brandeis to acknowledge upload
    if restaurant_pdf is not None and restaurant_pdf.file_id != st.session_state.get("guide_file_id"):
        st.session_state.guide_file_id = restaurant_pdf.file_id
        set_uploaded_guide(restaurant_pdf.name, restaurant_pdf.getvalue())
        st.session_state.pending_prompt = (f"I just uploaded {restaurant_pdf.name}. "
                                           "Please read it into a restaurant table.")

    # A takeaway excel file
    restaurant_table = get_current_table()
    if restaurant_table is not None:
        st.download_button(
            f"⬇ Restaurant table ({len(restaurant_table)})",
            data=table_to_excel(restaurant_table),
            file_name="restaurant_table.xlsx",
            width="stretch",
        )
    # MUSIC ALSO WORKING!!! Worked around song not starting on open
    if music_file.exists():
        if not static_music.exists():
            static_music.parent.mkdir(exist_ok=True)
            shutil.copy(music_file, static_music)
        # Found a new music plyaer that is just pause and unpause
        music_player = """
            (() => {
            const audio = document.createElement("audio");
            audio.id = "brandeis-music";
            audio.loop = true;
            audio.volume = 0.5;
            document.body.appendChild(audio);
            // Streamlit serves static .mp3 files as plain text, so download the song once
            // and play it from memory, labeled as audio
            fetch("app/static/red_strings_club.mp3")
                .then((response) => response.blob())
                .then((blob) => {
                    audio.src = URL.createObjectURL(new Blob([blob], {type: "audio/mpeg"}));
                    if (window.__brandeisWantsMusic) audio.play().catch(() => {});
                });

            // play/pause button + song name
            const player = document.createElement("div");
            player.id = "brandeis-music-player";
            Object.assign(player.style, {
                position: "absolute", left: "16px", right: "16px", bottom: "16px", zIndex: 1000,
                display: "flex", alignItems: "center", gap: "10px",
                background: "rgba(18, 10, 38, 0.85)", border: "1px solid rgba(79, 245, 210, 0.6)",
                borderRadius: "999px", padding: "6px 14px 6px 6px",
                fontFamily: "'Courier New', monospace",
            });
            const button = document.createElement("button");
            button.textContent = "▶";
            button.title = "Play / pause";
            Object.assign(button.style, {
                width: "30px", height: "30px", flexShrink: 0, borderRadius: "50%",
                background: "rgba(79, 245, 210, 0.15)", color: "#4ff5d2",
                border: "1px solid rgba(79, 245, 210, 0.6)", cursor: "pointer",
                fontSize: "12px", padding: 0,
            });
            const title = document.createElement("span");
            title.textContent = "♪ __MUSIC_TITLE__";
            Object.assign(title.style, {color: "#e9e2ff", fontSize: "12px", lineHeight: "1.3"});
            player.append(button, title);
            button.onclick = (event) => {
                event.stopPropagation();
                window.__brandeisWantsMusic = audio.paused;
                if (!audio.src) return;  // still downloading: it starts when ready
                audio.paused ? audio.play() : audio.pause();
            };
            audio.onplay = () => (button.textContent = "❚❚");
            audio.onpause = () => (button.textContent = "▶");

            // keep the player inside the sidebar (Streamlit can redraw the sidebar, so check often)
            const mount = () => {
                const sidebar = document.querySelector('[data-testid="stSidebar"]');
                if (sidebar && player.parentElement !== sidebar) {
                    if (getComputedStyle(sidebar).position === "static") sidebar.style.position = "relative";
                    sidebar.appendChild(player);
                }
            };
            mount();
            setInterval(mount, 1000);

            // browsers block autoplay, so start on the first click or key press anywhere
            const start = (event) => {
                document.removeEventListener("pointerdown", start, true);
                document.removeEventListener("keydown", start, true);
                if (button.contains(event.target)) return;  // the button handles its own click
                window.__brandeisWantsMusic = true;  // in case the song is still downloading
                if (audio.src) audio.play().catch(() => {});
            };
            document.addEventListener("pointerdown", start, true);
            document.addEventListener("keydown", start, true);
            })();
        """.replace("__MUSIC_TITLE__", music_title)
        with st.container(key="hidden_frame_music"):
          st.iframe(
            """
            <script>
            const page = window.parent;
            if (!page.document.getElementById("brandeis-music")) {
                const script = page.document.createElement("script");
                script.textContent = __PLAYER__;
                page.document.head.appendChild(script);
            }
            </script>
            """.replace("__PLAYER__", json.dumps(music_player)),
            height=1,
        )
    else:
        st.info("Add assets/red_strings_club.mp3 to play the soundtrack.")

    # SOUND EFFECTS 12/2: phone sounds for the call scene
    if sfx_source.exists():
        sfx_static.mkdir(parents=True, exist_ok=True)
        for wav in sfx_source.glob("*.wav"):
            if not (sfx_static / wav.name).exists():
                shutil.copy(wav, sfx_static / wav.name)
    sfx_names = sorted(wav.stem for wav in sfx_static.glob("*.wav")) if sfx_static.exists() else []

    sfx_engine = """
        (() => {
        const names = __NAMES__;
        const sounds = {}, playing = {};
        const ready = Promise.all(names.map((name) =>
            fetch(`app/static/sfx/${name}.wav`).then((r) => r.blob()).then((blob) => {
                sounds[name] = URL.createObjectURL(new Blob([blob], {type: "audio/wav"}));
            }).catch(() => {})));
        const wait = (ms) => new Promise((done) => setTimeout(done, ms));
        const sfx = {
            ringing: false,
            async play(name, loop = false) {
                await ready;
                if (!sounds[name]) return;
                const audio = new Audio(sounds[name]);
                audio.loop = loop;
                playing[name] = audio;
                audio.play().catch(() => {});
            },
            stop(name) {
                if (playing[name]) { playing[name].pause(); delete playing[name]; }
            },
            // keypad tones for each digit, then the "calling" tone until someone picks up
            async dial(digits) {
                sfx.ringing = true;
                await ready;
                for (const digit of digits) {
                    sfx.play("sfx_telephone_dtmf_" + digit);
                    await wait(170);
                }
                await wait(400);
                if (sfx.ringing) sfx.play("sfx_calling", true);
            },
            stopRinging() { sfx.ringing = false; sfx.stop("sfx_calling"); },
            // play a sound a moment from now (timed on the page, so a page refresh can't cancel it)
            playLater(name, ms) { setTimeout(() => sfx.play(name), ms); },
            // music goes quiet during a call
            duck(on) {
                const music = document.getElementById("brandeis-music");
                if (music) music.volume = on ? 0.08 : 0.5;
            },
        };
        window.__brandeisSfx = sfx;

        // the left side tab sits on the chat area's edge, which moves when the sidebar opens/closes.
        // Checked on every frame, so the tab glides along with the sidebar instead of jumping after it.
        let lastLeft = null;
        const placeTabs = () => {
            // follow the sidebar's right edge (0 when the sidebar is closed)
            const sidebar = document.querySelector('[data-testid="stSidebar"]');
            const left = sidebar ? Math.max(0, Math.round(sidebar.getBoundingClientRect().right)) : 0;
            if (left !== lastLeft) {
                document.documentElement.style.setProperty("--brandeis-main-left", left + "px");
                lastLeft = left;
            }
            requestAnimationFrame(placeTabs);
        };
        requestAnimationFrame(placeTabs);
        })();
    """.replace("__NAMES__", json.dumps(sfx_names))
    with st.container(key="hidden_frame_sfx"):
      st.iframe(
        """
        <script>
        const page = window.parent;
        const key = __KEY__;
        if (page.__brandeisSfxKey !== key) {
            page.__brandeisSfxKey = key;
            const script = page.document.createElement("script");
            script.textContent = __ENGINE__;
            page.document.head.appendChild(script);
        }
        </script>
        """.replace("__KEY__", json.dumps(json.dumps(["v4"] + sfx_names))).replace("__ENGINE__", json.dumps(sfx_engine)),
        height=1,
    )

# Chat Frontend
def show_dollars(text):
    """Streamlit reads $...$ as a math formula (so "$$$" turned text red). Escape every $
    that isn't escaped already, so prices show as plain dollar signs."""
    return re.sub(r"(?<!\\)\$", r"\\$", text)


def typing(text, delay=0.015, chunk=3):
    text = show_dollars(text)
    for i in range(0, len(text), chunk):
        yield text[i:i + chunk]
        time.sleep(delay)


def speaker_label(speaker):
    name = characters[speaker]["name"]
    if name:
        st.markdown(f'<div class="speaker {speaker}">{name}</div>', unsafe_allow_html=True)


def say(speaker, text):
    who = characters[speaker]
    with st.chat_message(speaker, avatar=who["icon"]):
        speaker_label(speaker)
        st.markdown(show_dollars(text))

    # Streamlit had a guide to recognize if AI is still outputting, lets me get animated ICONS!
def say_animated(speaker, text=None, get_text=None):
    who = characters[speaker]
    slot = st.empty()
    with slot.container():
        with st.chat_message(speaker, avatar=who["talking"]):
            speaker_label(speaker)
            if get_text is not None:
                with st.spinner(f"{who['name'] or 'Working'} is on it..."):
                    text = get_text()
            st.write_stream(typing(text))
    slot.empty()
    with slot.container():
        say(speaker, text)
    return text


# Notebook page <-- SOLVED 12/2
def notebook_row(entry):
    """One booking in the notebook. Every detail comes from the entry, escaped for HTML."""
    e = {k: html.escape(str(v)) for k, v in entry.items()}
    line = f"<b>{e['restaurant']}</b> · {e['weekday']} {e['date_long']}, {e['time']} · party of {e['party_size']}"
    extras = [f"under {e['name']}" if e["name"] else "",
              f"confirmation {e['confirmation']}" if e["confirmation"] else "", e["notes"]]
    extras = " · ".join(x for x in extras if x)
    return f'<div class="entry">{line}{"<br>" + extras if extras else ""} <i>({e["how"]})</i></div>'


def show_notebook():
    entries = get_notebook()
    if entries:
        rows = "".join(notebook_row(entry) for entry in entries)
    else:
        rows = ('<div class="entry empty">Nothing scheduled yet. Bookings from Brandeis\'s calls, '
                'or ones you tell him about, show up here.</div>')
    notebook_bg = ASSETS / "notebook.png"
    bg = f"background-image: url('{data_url(notebook_bg)}');" if notebook_bg.exists() else "background: #c9b8c3;"
    st.markdown(f'<div class="notebook" style="{bg}"><h3>SCHEDULED</h3>{rows}</div>',
                unsafe_allow_html=True)


# =-=-=-=-=-=-=- Twilio 12/2 -=-=-=-=-=-=-=-
def sfx(js):
    """Run a sound command (e.g. s.play("sfx_call_end")) in the page's sound engine."""
    with st.container(key=f"hidden_frame_cmd_{time.time_ns()}"):
      st.iframe(
        "<script>(function run(n){const s=window.parent.__brandeisSfx;"
        f"if(s){{{js}}}else if(n<20){{setTimeout(()=>run(n+1),250);}}}})(0);</script>"
        f"<!-- {time.time()} -->",
        height=1,
    )


def play_queued_sounds():
    if st.session_state.get("queued_sfx"):
        sfx(st.session_state.pop("queued_sfx"))


def show_call_lines(lines):
    """The live subtitles: Brandeis and the restaurant, like the game's dialogue boxes."""
    for line in lines:
        if line["who"] == "system":  # e.g. "Call disconnected"
            with st.chat_message("system", avatar="📴"):
                st.markdown(f'<div class="speaker manager">Call disconnected</div>'
                            f'<i style="color: #ffd0da;">{html.escape(line["text"])}</i>', unsafe_allow_html=True)
        elif line["who"] == "brandeis":
            say("brandeis", line["text"] + english_under(line))
        else:
            with st.chat_message("restaurant", avatar=restaurant_icon):
                st.markdown('<div class="speaker restaurant">Restaurant</div>', unsafe_allow_html=True)
                st.markdown(show_dollars(line["text"] + english_under(line)))


def english_under(line):
    """For calls in another language: the English translation, in italics under the line.
    call_server.py adds it a moment after the line appears."""
    return f"\n\n*🇬🇧 {line['english']}*" if line.get("english") else ""


def shown_number(dialed):
    """Your own test number stays hidden except the last 4 digits (screenshots for the report)."""
    if not calls.real_calls_allowed():
        return f"your phone (…{calls.digits_of(dialed)[-4:]})"
    return dialed


def disconnect_reason(data, status, state):
    """Who ended the call, in one line for the call screen."""
    restaurant = data["request"]["restaurant"] if "request" in data else "the restaurant"
    if state.get("hung_up_by_user"):
        return "You hung up the call."
    if status == "busy":
        return "The line was busy."
    if status in ("no-answer", "canceled"):
        return "Nobody picked up."
    if status == "failed":
        return "The call couldn't go through."
    if data.get("outcome") in ("booked", "unavailable", "callback", "other"):
        return f"Brandeis wrapped up and hung up with {restaurant}."
    return f"{restaurant} hung up."


STATUS_TEXT = {"queued": "Dialing {number}…", "initiated": "Dialing {number}…", "ringing": "Ringing {number}…",
               "in-progress": "On the line with {restaurant}", "completed": "Call ended.",
               "busy": "Line busy.", "no-answer": "No answer.", "failed": "Call failed.", "canceled": "Call canceled."}


def finish_call(record, data, status):
    """Brandeis reports back in the chat, Donovan reacts, and a booking goes in the notebook."""
    request = record["request"]
    outcome = data.get("outcome") or ""
    answered = any(line["who"] == "restaurant" for line in data.get("lines", []))
    if status in ("busy", "no-answer", "failed", "canceled") and not answered:
        outcome = "no_answer"
    elif outcome not in ("booked", "unavailable", "callback"):
        outcome = "other"
    summary = data.get("summary") or ""

    message = {
        "booked": f"Okay, we're in business! {summary}",
        "unavailable": f"Good news is they picked up... bad news is nothing in your window. {summary}",
        "callback": f"They want to get back to us. {summary}",
        "no_answer": f"Heh... nobody picked up at {request['restaurant']}. We can try again in a bit, or pick another spot.",
        "other": f"That call didn't wrap up cleanly. {summary or 'It ended before anything was settled.'}",
    }[outcome]
    if record["test_mode"]:
        message += "\n\n_Test call: I dialed your own phone, not the restaurant._"
    st.session_state.chat_history.append({"role": "assistant", "content": message})
    st.session_state.chat_history.append({"role": "donovan", "content": call_result_line(outcome)})

    if outcome == "booked":
        add_notebook_entry({"restaurant": request["restaurant"], "day": request["day"],
                            "weekday": request["weekday"], "date_long": request["date_long"],
                            "time": request["start"], "party_size": request["party_size"],
                            "name": request["name"], "confirmation": "", "notes": summary,
                            "how": "booked by phone"})
    if outcome in ("booked", "unavailable"):
        current_call["request"] = None


@st.fragment(run_every=0.5)
def live_call():
    """Checks the call twice a second: plays the sounds, shows the subtitles, reports when it ends."""
    bind_session(st.session_state.brandeis_data)  # fragment reruns skip the top of the script
    state = st.session_state.live_call
    play_queued_sounds()

    if state["record"] is None:
        if time.time() < state["dial_until"]:
            st.markdown(f'<div class="call-banner"><span class="dot"></span>'
                        f'Dialing {shown_number(state["dialed"])}…</div>', unsafe_allow_html=True)
            return
        try:
            state["record"] = calls.start_call(state["request"])
        except Exception as error:
            state.update({"done": True, "lines": [], "error": str(error)})
            st.session_state.queued_sfx = 's.stopRinging(); s.play("sfx_failed_call"); s.duck(false);'
            st.rerun(scope="app")

    # 2) call -> Twilio
    record = state["record"]
    try:
        status = calls.call_status(record["sid"])
    except Exception:
        status = state["status"]
    if status != state["status"]:
        state["status"] = status
        if status == "in-progress":
            st.session_state.queued_sfx = "s.stopRinging();"
        elif status == "completed":
            st.session_state.queued_sfx = 's.stopRinging(); s.play("sfx_call_end"); s.duck(false);'
        elif status in calls.ENDED:
            st.session_state.queued_sfx = 's.stopRinging(); s.play("sfx_failed_call"); s.duck(false);'
    if status not in calls.ENDED:
        play_queued_sounds()

    data = calls.read_call(record["token"]) or record
    st.markdown(f'<div class="call-banner"><span class="dot"></span>'
                f'{STATUS_TEXT.get(status, status).format(number=shown_number(record["dialed"]), restaurant=html.escape(record["request"]["restaurant"]))}'
                f'</div>', unsafe_allow_html=True)
    show_call_lines(data.get("lines", []))

    if status in calls.ENDED:
        finish_call(record, data, status)
        ending = {"who": "system", "text": disconnect_reason(data, status, state)}
        state.update({"done": True, "lines": data.get("lines", []) + [ending]})
        st.rerun(scope="app")
    elif st.button("☎ Hang up", key="hang_up"):
        state["hung_up_by_user"] = True
        calls.hang_up(record["sid"])


def call_panel():
    """The call scene. Calls only start here, from the Dial button."""
    play_queued_sounds()
    state = st.session_state.get("live_call")
    if state and not state["done"]:
        live_call()
        return
    if state and state["done"]:
        if state.get("error"):
            st.error(f"Couldn't start the call: {state['error']}")
            return
        st.markdown('<div class="call-banner">Call ended. Brandeis wrote the result in the chat at the bar.</div>',
                    unsafe_allow_html=True)

        data = calls.read_call(state["record"]["token"]) if state.get("record") else None
        show_call_lines((data["lines"] if data else state["lines"][:-1]) + state["lines"][-1:])
        return

    request = get_call_request()
    if request is None:
        say("brandeis", "Nobody to call yet. Head back to the bar and tell me who to call, and I'll line it up.")
        return
    missing = calls.missing_setup()
    test_note = ("" if missing or calls.real_calls_allowed()
                 else '<div class="test">TEST MODE: this dials your own phone (MY_TEST_PHONE), not the restaurant.</div>')
    st.markdown(f'<div class="call-card"><b>{html.escape(request["restaurant"])}</b> · {html.escape(request["phone"])}<br>'
                f'{html.escape(calls.describe_request(request))}<br>Notes: {html.escape(request["notes"])}'
                f'{test_note}</div>', unsafe_allow_html=True)
    if missing:
        # will show the phone feature at presentation!
        st.info("📞 Phone calls are shown in the presentation on Josh's computer. This online version "
                "gets the call ready but can't dial. See README.md for how calls work.")
        return
    if st.button("📞 Dial", key="dial"):
        dialed = calls.number_to_dial(request["phone"])
        digits = calls.digits_of(dialed)
        # pacing AI voices
        st.session_state.live_call = {"record": None, "request": request, "dialed": dialed,
                                      "dial_until": time.time() + len(digits) * 0.17 + 1.0,
                                      "status": "dialing", "done": False}
        st.session_state.queued_sfx = f's.duck(true); s.dial("{digits}");'
        st.rerun()


# End Call Scene
@st.fragment(run_every=0.5)
def finish_cutscene():
    exit_gif = ASSETS / "transition_exit.gif"
    length = gif_seconds(exit_gif) if exit_gif.exists() else 1
    if time.time() - st.session_state.cutscene_started >= length + 1:
        st.session_state.scene = "call"
        st.rerun(scope="app")


if scene == "exiting":
    if not (ASSETS / "transition_exit.gif").exists():
        st.warning("Missing assets/transition_exit.gif, so the cutscene is skipped.")
    # 12/2 added sfx to explain exiting
    if st.session_state.get("ring_played") != st.session_state.transition_count:
        st.session_state.ring_played = st.session_state.transition_count
        sfx(f's.playLater("sfx_ltd_ring", {int(ring_delay * 1000)});')
    finish_cutscene()

elif scene == "notebook":
    show_notebook()

else:
    if scene == "call":
        if not (ASSETS / "scene_call.gif").exists():
            st.warning("Missing assets/scene_call.gif, so the bar is showing instead of the phone scene.")
        # TWILIO WORKING 12/2: separated call chat from actual chat, yippee
        for speaker, line in call_intro_lines:
            if st.session_state.call_intro_played:
                say(speaker, line)
            else:
                say_animated(speaker, line)
        st.session_state.call_intro_played = True
        call_panel()
        st.stop()

    # Where the magic happens for DIALOGUE feature 11/17
    for speaker, line in intro_lines:
        if st.session_state.intro_played:
            say(speaker, line)
        else:
            say_animated(speaker, line)
    st.session_state.intro_played = True

    for message in st.session_state.chat_history:
        if message["role"] == "user":
            with st.chat_message("user", avatar=user_icon):
                st.markdown(show_dollars(message["content"]))
        elif message["role"] == "assistant":
            say("brandeis", message["content"])
        elif message["role"] == "donovan":
            say("donovan", message["content"])

    user_prompt = st.chat_input("Where would you like to eat?")
    if not user_prompt and st.session_state.get("pending_prompt"):
        user_prompt = st.session_state.pop("pending_prompt")

    if user_prompt:
        with st.chat_message("user", avatar=user_icon):
            st.markdown(show_dollars(user_prompt))

        change_before = get_last_change()
        say_animated(
            "brandeis",
            get_text=lambda: ask_brandeis(st.session_state.chat_history, user_prompt),
        )
        # Fixed how Donovan can read RAG 12/2
        if get_last_change() is not change_before:
            change = get_last_change()
            if change and change[0] == "add":
                line = review_new_restaurant(get_current_table(), change[1])  # +1 restaurant to list, AKA Anjin TBD
            elif change and change[0] == "lookup":
                line = lookup_line(change[1])  # Reservations + Donovan
            elif change and change[0] == "link":
                line = link_line(change[1])  # Donovan -> booking link
            elif change and change[0] == "call_ready":
                line = call_ready_line(change[1])  # Call button ready
            elif change and change[0] == "notebook":
                line = notebook_line(change[1])  # booking the user reported -> notebook
            else:
                ok, line = review_table(get_current_table()) 
            say_animated("donovan", line)
            st.session_state.chat_history.append({"role": "donovan", "content": line})
            st.rerun()
