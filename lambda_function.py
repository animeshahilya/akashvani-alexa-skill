import difflib
import json
import logging
import random
import re
import time
import unicodedata
import urllib.request
from datetime import timedelta
from urllib.parse import urlsplit
from xml.sax.saxutils import escape
from ask_sdk_core.skill_builder import SkillBuilder
from ask_sdk_core.dispatch_components import AbstractRequestHandler
from ask_sdk_core.dispatch_components import AbstractExceptionHandler
from ask_sdk_core.utils import is_request_type, is_intent_name
from ask_sdk_model.interfaces.audioplayer import (
    AudioItem, PlayBehavior, PlayDirective, StopDirective, Stream
)
from ask_sdk_model.ui import SimpleCard

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

STATIONS_JSON_URL = "https://tarang-origin.animeshh-pr.workers.dev/data/stations.json"

# Lambda containers are reused across invocations ("warm start"), so this cache saves a ~380KB
# fetch on every single utterance within the same warm container, not just within one session.
_stations_cache = {"data": None, "fetched_at": 0.0}
CACHE_TTL_SECONDS = 600


# Alexa's own request timeout is roughly 8 seconds including TTS generation, so the fetch loop's
# own worst case has to leave real room in that budget for everything else the Lambda still has to
# do (JSON parsing, station matching, response-building, TTS synthesis). Three attempts sum to
# 2 + 1 + 0.6 = 3.6s of network time, plus up to 0.6s of jittered backoff between them - ~4.2s
# worst case, leaving comfortably more than half of Alexa's total budget for the rest of the
# request. The Worker itself already does the heavy resilience lifting server-side (stale-while-
# revalidate, its own GitHub-side fallback), so this loop only needs to ride out a short transient
# blip on the Lambda-to-Worker hop, not a sustained outage. Timeouts shrink on later attempts (a
# server that's slow to respond at all is less likely to suddenly become fast) so a doomed attempt
# doesn't eat the same budget as the first.
_FETCH_ATTEMPT_TIMEOUTS = (2, 1, 0.6)

def fetch_stations():
    now = time.time()
    if _stations_cache["data"] is not None and (now - _stations_cache["fetched_at"]) < CACHE_TTL_SECONDS:
        return _stations_cache["data"]

    last_exception = None
    for attempt, timeout in enumerate(_FETCH_ATTEMPT_TIMEOUTS):
        if attempt > 0:
            # A short jittered delay so a transient blip (e.g. a dropped packet) isn't immediately
            # retried into the exact same failure - random.uniform, not a fixed sleep, so many
            # concurrent cold starts retrying at once don't all hammer the Worker in lockstep.
            time.sleep(random.uniform(0.1, 0.3))
        try:
            req = urllib.request.Request(STATIONS_JSON_URL, headers={"User-Agent": "akashvani-alexa-skill"})
            with urllib.request.urlopen(req, timeout=timeout) as response:
                data = json.loads(response.read().decode("utf-8"))
            _stations_cache["data"] = data
            _stations_cache["fetched_at"] = now
            return data
        except Exception as e:
            last_exception = e
            logger.warning(f"fetch_stations attempt {attempt + 1} failed: {e}")

    logger.error(f"Failed to fetch stations after retries: {last_exception}")
    if _stations_cache["data"] is not None:
        # Degrade to a stale list rather than an empty one - a few-minutes-old station list
        # is far more useful to a user than "I can't find any stations at all."
        logger.warning("Serving stale cached station list after fetch failure.")
        return _stations_cache["data"]
    return []

# Not dead - these play fine in the Tarang app and pass this skill's own probe - but fail
# specifically on a real Echo device. CloudWatch-verified 2026-08-19: both this station's primary
# and its own independently-hosted backup mirror (added the same day, see akashvani/scraper's
# dedupe_stations()) returned AudioPlayer.PlaybackFailed with MEDIA_ERROR_INVALID_REQUEST - an
# HTTP-level rejection from the server, not a network/TLS failure (the TLS certificate chain was
# checked and validates cleanly). Both URLs are hosted by the same CDN operator
# (mystreaming.net/uber.radio), which most likely blocks Amazon's own request path specifically -
# Radio Browser's full public database has no third, independently-hosted mirror for this station
# to fall back to. The catalog's own daily checks drop dead
# stations, so only ones that play everywhere but on an Echo belong here.
ALEXA_INCOMPATIBLE_STATIONS = frozenset([
    "Mirchi Love",
])

def playable_urls(station):
    """[station]'s links an Echo accepts, main link first. Alexa refuses a Play directive whose URL is
    not HTTPS, and documents port 443 only, so links on other ports are tried last."""
    links = [station.get("stream_url"), station.get("backup_url"), *(station.get("backup_urls") or [])]
    links = [u for u in dict.fromkeys(links) if u and u.lower().startswith("https://")]
    return sorted(links, key=lambda u: urlsplit(u).netloc.rpartition("]")[2].partition(":")[2] not in ("", "443"))

def is_playable(station):
    return station.get("name") not in ALEXA_INCOMPATIBLE_STATIONS and bool(playable_urls(station))

def find_unplayable_match(stations, requested_name, whole_name=True):
    """The name of the station [requested_name] refers to when the catalog has it but an Echo cannot
    play it, or None. Part of a name is enough only without [whole_name], and when it fits just one."""
    requested = match_key(requested_name)
    if not requested:
        return None
    names = [*ALEXA_INCOMPATIBLE_STATIONS, *(s["name"] for s in stations if s.get("name") and not is_playable(s))]
    exact = next((name for name in names if match_key(name) == requested), None)
    if exact or whole_name:
        return exact
    partial = [name for name in names if set(requested.split()) <= set(match_key(name).split())]
    return partial[0] if len(partial) == 1 else None

_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90,
}

def _normalize_spoken_numbers(text):
    """Alexa's ASR transcribes digits as words ("24" -> "twenty four"), but station names in the
    catalog keep the literal digits, so "twenty four fm" would never match "24 FM" without this."""
    words = text.split()
    out = []
    i = 0
    while i < len(words):
        if words[i] not in _NUMBER_WORDS:
            out.append(words[i])
            i += 1
            continue
        value = _NUMBER_WORDS[words[i]]
        i += 1
        if 0 < value < 10 and i < len(words) and words[i] == "hundred":  # "one hundred and four"
            value *= 100
            i += 1
            if i + 1 < len(words) and words[i] == "and" and words[i + 1] in _NUMBER_WORDS:
                i += 1
            if i < len(words) and _NUMBER_WORDS.get(words[i], 0) > 0:
                value += _NUMBER_WORDS[words[i]]
                i += 1
        if value % 100 >= 20 and value % 10 == 0 and i < len(words) and 0 < _NUMBER_WORDS.get(words[i], 0) < 10:
            value += _NUMBER_WORDS[words[i]]
            i += 1
        out.append(str(value))
    return " ".join(out)

def spoken_name(name):
    """[name] as plain words: letters, digits and the vowel signs Indian scripts are written with
    (which str.isalnum() alone would drop); every other character separates words."""
    name = name.replace("'", "").replace("\u2019", "")
    kept = "".join(c if c.isalnum() or unicodedata.category(c)[0] == "M" else " " for c in name)
    return " ".join(kept.split())

# One spelling for words that people, Alexa and the catalog spell differently.
_SAME_WORD = {
    "bharti": "bharati", "aakashvani": "akashvani", "akashwani": "akashvani", "aakashwani": "akashvani",
}

def match_key(name):
    """What two spellings of one station name have in common: "All India Radio F. M. Gold" and
    "AIR FM Gold" give the same key, and so do "ninety two point seven" and "92.7"."""
    text = _normalize_spoken_numbers(spoken_name(name or "").lower())
    text = re.sub(r"(?<=\d) (?:point|dot) (?=\d)", " ", text)
    text = re.sub(r"\b(?:[a-z] )+[a-z]\b", lambda m: m.group().replace(" ", ""), text)  # "b b c"
    text = re.sub(r"\ball india radio\b|\ba?akash vani\b|^air\b", "akashvani", text)
    words = [_SAME_WORD.get(w, w) for w in text.split()]
    return " ".join(w for i, w in enumerate(words) if i == 0 or w != words[i - 1])

# Network names that many stations carry: which one a listener means by the bare name.
_MAIN_STATIONS = {
    "vividh bharati": ("Vividh Bharti Online", "Air Vividh Bharti"),
    "fm gold": ("FM Gold Delhi",),
    "fm rainbow": ("FM Rainbow Delhi",),
}

def is_foreign(station):
    return (station.get("country") or "India") != "India"

def say(station):
    """[station]'s name for speech, with its country when it is not Indian - "Radio City" is a
    station in Nepal too, and a listener has no screen to tell them apart."""
    name = station["name"]
    if is_foreign(station) and station["country"].lower() not in name.lower():
        name = f"{name} from {station['country']}"
    return escape(name)

# What about() may say aloud. Everything else in these fields ("NATIONAL", "Pew", "General", a
# Canadian province) is left out rather than read to the listener.
_SPOKEN_LANGUAGES = frozenset("""Assamese Balochi Bengali Bhojpuri Chhattisgarhi Dogri English Garhwali Gujarati
    Haryanvi Hindi Kannada Kashmiri Khasi Kokborok Konkani Kumaoni Ladakhi Maithili Malayalam Manipuri Marathi Mizo
    Nagamese Nagpuri Nepali Odia Pashto Punjabi Rajasthani Sanskrit Santali Sindhi Tamil Telugu Tulu Urdu""".split())
_SPOKEN_STATES = frozenset([
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chandigarh", "Chhattisgarh", "Delhi", "Goa", "Gujarat",
    "Haryana", "Himachal Pradesh", "Jammu and Kashmir", "Jharkhand", "Karnataka", "Kerala", "Ladakh", "Lakshadweep",
    "Madhya Pradesh", "Maharashtra", "Manipur", "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Puducherry", "Punjab",
    "Rajasthan", "Sikkim", "Tamil Nadu", "Telangana", "Tripura", "Uttar Pradesh", "Uttarakhand", "West Bengal",
])
_SPOKEN_KINDS = {
    "Music": "music", "News/Music": "news and music", "Devotional": "devotional", "Community Radio": "community",
    "Bollywood": "Bollywood", "News/Talk": "news and talk", "News": "news", "Kids": "children's",
    "Classical": "classical", "Sports": "sports", "Talk": "talk",
}

def about(station, said=""):
    """A sentence on [station] from the catalog - "It's a Hindi music station from Rajasthan." - or
    "" if that holds nothing worth saying. What [said], the line before it, already has is left out."""
    said = said.lower()
    languages = [t.strip() for t in re.split(r"[,/]", station.get("language") or "")]
    languages = [t for t in languages if t in _SPOKEN_LANGUAGES]
    # All or none: after "Some Hindi radio", "a Haryanvi and Punjabi station" sounds like the wrong one.
    languages = [] if any(t.lower() in said for t in languages) else languages[:2]
    kind = _SPOKEN_KINDS.get(station.get("tags") or "", "")
    if kind.lower() in said:
        kind = ""
    state = unicodedata.normalize("NFKD", station.get("state") or "")
    state = "".join(c for c in state if not unicodedata.combining(c))
    if station.get("country") != "India" or state not in _SPOKEN_STATES or state.lower() in said:
        state = ""
    if not (languages or kind or state):
        return ""
    words = " ".join(w for w in (" and ".join(languages), kind, "station") if w)
    article = "an" if words[0] in "AEIOU" else "a"
    return f"It's {article} {words}{' from ' + state if state else ''}."

# Covers the small range find_station() ever hands back (max_options=3, so nobody legitimately
# needs to say "the ninth one") - a short hand-picked map rather than trying to derive ordinals
# from _NUMBER_WORDS programmatically, since "first"/"second"/"third" aren't a regular
# transformation of "one"/"two"/"three" the way twenty-four's compounding is.
_ORDINAL_WORDS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5,
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
}

def resolve_selection_index(ordinal_slot, number_slot):
    """Turns whichever of SelectOptionIntent's two slots got filled ("the first one" -> an
    AMAZON.Ordinal slot, "number two" -> an AMAZON.NUMBER slot) into a 0-based index, or None if
    neither slot carries a value this function can make sense of. AMAZON.NUMBER is checked first
    since its slot value is already a plain digit string ("2") with nothing left to interpret;
    AMAZON.Ordinal's raw spoken value ("first", "1st") needs the word map above."""
    if number_slot and number_slot.value:
        try:
            return int(number_slot.value) - 1
        except ValueError:
            pass
    if ordinal_slot and ordinal_slot.value:
        value = ordinal_slot.value.lower().strip()
        if value in _ORDINAL_WORDS:
            return _ORDINAL_WORDS[value] - 1
        match = re.match(r"^(\d+)(?:st|nd|rd|th)?$", value)
        if match:
            return int(match.group(1)) - 1
    return None

def find_station(stations, requested_name, max_options=3):
    """Returns (matched_station, options).

    matched_station is set only when there's a single, confident match. Anything less certain comes
    back as a short options list instead of silently guessing which one the user meant. Indian
    stations go before foreign ones, then the closest name, then the most votes.
    """
    requested = match_key(requested_name)
    if not requested:
        return None, []
    keyed = [(s, match_key(s.get("name"))) for s in stations if is_playable(s)]
    network = requested.startswith("akashvani ")
    bare = requested[len("akashvani "):] if network else requested

    for name in _MAIN_STATIONS.get(bare, ()):
        for s, _ in keyed:
            if s["name"] == name:
                return s, []

    def ranked(matches):
        return [s for s, key in sorted(matches, key=lambda m: (
            is_foreign(m[0]), sum(not w.isdigit() for w in m[1].split()), len(m[1].split()), not m[0].get("country"), -(m[0].get("votes") or 0)))]

    exact = ranked((s, key) for s, key in keyed if key == requested)
    if exact and not is_foreign(exact[0]):
        return exact[0], []

    requested_words = set(requested.split())
    containing = [(s, key) for s, key in keyed if requested_words <= set(key.split())]
    if exact:
        # Only foreign stations have this very name: ask when several countries do, or when an Indian
        # one adds just its frequency ("Red FM" in Nepal and Canada, "RED FM 93.7" in India).
        indian = ranked((s, key) for s, key in containing if not is_foreign(s)
                        and all(w.isdigit() for w in set(key.split()) - requested_words))
        per_country = {}
        for s in exact:
            per_country.setdefault(s["country"], s)
        if len(per_country) == 1 and not indian:
            return exact[0], []
        return None, [*indian[:1], *per_country.values()][:max_options]

    if not containing and network:
        # "All India Radio Delhi" when no station is called just that: its stations there.
        containing = [(s, key) for s, key in keyed
                      if s.get("source") == "akashvani" and set(bare.split()) <= set(key.split())]
    if containing:
        options = ranked(containing)
        return (options[0], []) if len(options) == 1 else (None, options[:max_options])

    by_key = {key: s for s, key in reversed(keyed)}
    close = difflib.get_close_matches(requested, list(by_key), n=max_options, cutoff=0.72)
    return None, [by_key[key] for key in close]

def spoken_values(slot):
    """What was heard for [slot], then the names Alexa itself resolved it to from the station list."""
    values = [slot.value] if slot and slot.value else []
    per_authority = (slot.resolutions.resolutions_per_authority or []) if slot and slot.resolutions else []
    for authority in per_authority:
        values += [v.value.name for v in authority.values or [] if v.value and v.value.name]
    return list(dict.fromkeys(values))

# AudioPlayer Error.type values (confirmed against the installed ask_sdk_model 1.82.0's
# ErrorType enum) that plausibly describe a transient/network-side blip rather than a real,
# durable rejection of this specific stream - worth one same-URL retry before the station's
# next link. MEDIA_ERROR_INVALID_REQUEST (a real HTTP-level rejection - see
# ALEXA_INCOMPATIBLE_STATIONS above for a confirmed real-world example) and
# MEDIA_ERROR_INTERNAL_DEVICE_ERROR (the *device's* decoder/hardware, not the network - retrying
# the same URL can't fix that) are deliberately excluded and go straight to the next link.
_TRANSIENT_ERROR_TYPES = frozenset([
    "MEDIA_ERROR_UNKNOWN",
    "MEDIA_ERROR_SERVICE_UNAVAILABLE",
    "MEDIA_ERROR_INTERNAL_SERVER_ERROR",
])

def station_id(station):
    return station.get("stationuuid") or station["name"]

def find_by_id(stations, wanted):
    """By id, not name: around a hundred names in the catalog belong to two or more stations."""
    return next((s for s in stations if wanted and s.get("name") and station_id(s) == wanted), None)

# How many previously-played stations "go back" can reach.
_STATION_HISTORY_LIMIT = 5

def make_token(station, history=(), language=None, link=0, retried=False):
    """What Alexa hands back with every later request (context.AudioPlayer.token), also in a new
    session: the station playing (i, n), the ids of those before it (h), the language it was asked
    for in (l), which of its links is in use (u) and whether one was retried (r). Session attributes
    cannot hold this, because a session ends as soon as a station starts. Alexa's limit is 1,024
    characters; this stays under half of it."""
    state = {"i": station_id(station), "n": station["name"][:140], "h": list(history)[-_STATION_HISTORY_LIMIT:],
             "l": language, "u": link, "r": int(retried)}
    return json.dumps({k: v for k, v in state.items() if v}, ensure_ascii=False, separators=(",", ":"))

def read_token(token):
    """The state make_token() wrote, or {}."""
    try:
        state = json.loads(token or "")
    except ValueError:
        return {}
    return state if isinstance(state, dict) else {}

def playing_state(handler_input):
    """The state of the station playing, paused or last played by this skill on this device, or {}."""
    player = getattr(handler_input.request_envelope.context, "audio_player", None)
    return read_token(getattr(player, "token", None))

def find_stations_by_language(stations, requested_language):
    """Returns every playable station whose `language` field carries [requested_language] as
    one of its whole comma/slash-separated entries (the catalog stores multi-language stations as
    "Rajasthani, Hindi" or "Tamil/English") - a plain substring check would also match "english"
    against "American English", which isn't what someone asking for English radio means."""
    if not requested_language:
        return []
    requested = requested_language.lower().strip()
    if not requested:
        return []
    matches = []
    for s in stations:
        if not is_playable(s):
            continue
        tokens = {t.strip().lower() for t in re.split(r"[,/]", s.get("language", "")) if t.strip()}
        if requested in tokens:
            matches.append(s)
    return matches

def pick_random_station(stations):
    available = [s for s in stations if is_playable(s)]
    return random.choice(available) if available else None

def pick_next_station(stations, language=None, current=None, recent=()):
    """A random station to follow the one with id [current]: Indian and in [language] if there is
    one, then from anywhere in [language], then any Indian one, then any. Those with ids in
    [recent] are passed over while [language] has others. A station with no country listed does not
    count as Indian here: one was from the Dominican Republic."""
    def indian(pool):
        return [s for s in pool if s.get("country") == "India"]

    available = [s for s in stations if is_playable(s)]
    others = [s for s in available if station_id(s) != current]
    same = find_stations_by_language(others, language)
    fresh = [s for s in same if station_id(s) not in recent]
    for pool in (indian(fresh), fresh, same, indian(others), others, available):
        if pool:
            return random.choice(pool)
    return None

def _play_directive(station, link=0, **state):
    return PlayDirective(
        play_behavior=PlayBehavior.REPLACE_ALL,
        # Model objects, not dicts: a dict's keys are sent as written, not in the camelCase Alexa reads.
        audio_item=AudioItem(stream=Stream(
            token=make_token(station, link=link, **state),
            url=playable_urls(station)[link],
            offset_in_milliseconds=0,
        ))
    )

def _history_with_current(handler_input, station):
    """The "go back" history once [station] takes over from the one playing now."""
    state = playing_state(handler_input)
    history = state.get("h", [])
    current = state.get("i")
    return history + [current] if current and current != station_id(station) else history

# Added to one in three introductions: often enough to learn from, not enough to nag.
TIPS = [
    "If it's not quite your thing, just say next.",
    "Say next to wander around, and previous to come back.",
    "Forget the name? Just ask Tarang what's playing.",
    "And if you need a break, say pause.",
]

def _play_response(handler_input, station, speech, card_title="Now Playing", language=None, history=None, introduce=True):
    """Every spoken playback path funnels through here. [language] is set only when the station was
    chosen by language, so "another station" stays in it; [history] only by "go back" and "resume",
    which also leave out the introduction: the listener has heard it."""
    if introduce:
        speech = " ".join(filter(None, [speech, about(station, speech), random.choice(TIPS) if random.random() < 1 / 3 else ""]))
    # Once anything starts playing, a list offered earlier must never be answered out of context.
    handler_input.attributes_manager.session_attributes["pending_options"] = None
    if history is None:
        history = _history_with_current(handler_input, station)
    return (
        handler_input.response_builder
            .speak(speech)
            .set_card(SimpleCard(card_title, station["name"]))
            .add_directive(_play_directive(station, history=history, language=language))
            .response
    )

def _another_station(handler_input):
    """(station, language) for "another station": still in the language asked for, or else the
    playing station's own, the first if it lists several. The language goes along with the new
    station, so a run of "next" does not drift through stations in two languages."""
    state = playing_state(handler_input)
    stations = fetch_stations()
    language = state.get("l")
    if not language:
        playing = find_by_id(stations, state.get("i")) or {}
        language = re.split(r"[,/]", playing.get("language") or "")[0].strip() or None
    station = pick_next_station(stations, language, state.get("i"), state.get("h", []))
    return station, language if station and find_stations_by_language([station], language) else None

def _previous_station(handler_input):
    """(station, history left) for "go back", passing over stations no longer in the catalog."""
    history = list(playing_state(handler_input).get("h", []))
    stations = fetch_stations() if history else []
    while history:
        station = find_by_id(stations, history.pop())
        if station and is_playable(station):
            return station, history
    return None, []

def _paused_station(handler_input):
    station = find_by_id(fetch_stations(), playing_state(handler_input).get("i"))
    return station if station and is_playable(station) else None

# What a pending option needs to be played on the next turn without looking it up again.
_OPTION_FIELDS = ("name", "country", "language", "state", "tags", "stationuuid", "stream_url", "backup_url", "backup_urls")

def _list_options(options):
    names = [say(o) for o in options]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f", or {names[-1]}"

def _hello(handler_input):
    """"Good evening" and so on, where the hour is known: a request carries only UTC, and en-IN is
    the one locale with a single time zone."""
    request = handler_input.request_envelope.request
    if getattr(request, "locale", None) != "en-IN" or not getattr(request, "timestamp", None):
        return "Hello there"
    hour = (request.timestamp + timedelta(hours=5, minutes=30)).hour
    return ("Good morning" if 5 <= hour < 12 else "Good afternoon" if 12 <= hour < 17
            else "Good evening" if 17 <= hour < 22 else "Hello there")

class LaunchRequestHandler(AbstractRequestHandler):
    # A handful of well-known stations (not a random pull from the full ~4300-
    # entry catalog) to name in the very first thing the skill ever says to someone - a brand-new
    # user has no station names to reach for, and naming one specific option ("want to hear X?")
    # is a much smaller ask than an open-ended "which station would you like?" with nothing to
    # anchor on. Kept as a short curated list rather than pick_random_station()'s full pool so a
    # first impression is never a station nobody outside its home city would recognize.
    FEATURED_STATIONS = ["Vividh Bharati", "FM Gold", "FM Rainbow"]

    # Varied so a skill someone opens daily doesn't greet them with the exact same line every
    # time - a standard Alexa VUI convention for anything a user hits repeatedly.
    GREETING_TEMPLATES = [
        "{hello}, and welcome to Tarang! I've got thousands of live radio stations ready for you. Shall we start with {name}, or is there something else you'd like?",
        "{hello}! It's Tarang, and I'm so glad you're here. How about some {name}? Or just name any station you like.",
        "{hello}! Tarang here, all tuned up and ready to go. Would you like {name}, or do you have another station in mind?",
    ]
    WELCOME_BACK_TEMPLATES = [
        "{hello}, and welcome back to Tarang! Last time you were listening to {name}. Shall I put it on again, or do you fancy something different?",
        "{hello}! Lovely to have you back. Want to pick up where we left off, with {name}? Or tell me what you're in the mood for.",
        "{hello}! Tarang here, so happy you're back. Shall we go back to {name}, or try something new today?",
    ]

    def can_handle(self, handler_input):
        return is_request_type("LaunchRequest")(handler_input)

    def handle(self, handler_input):
        featured_name = random.choice(self.FEATURED_STATIONS)
        session_attr = handler_input.attributes_manager.session_attributes
        templates, offered = self.GREETING_TEMPLATES, featured_name
        last = _paused_station(handler_input) if playing_state(handler_input) else None
        if last:
            # By its own details, not its name: "yes" must play this very station.
            session_attr["pending_options"] = [{field: last[field] for field in _OPTION_FIELDS if last.get(field)}]
            templates, featured_name, offered = self.WELCOME_BACK_TEMPLATES, last["name"], say(last)
        else:
            session_attr["suggested_station_name"] = featured_name

        speech_text = random.choice(templates).format(hello=_hello(handler_input), name=offered)
        reprompt = f"Take your time! Say yes for {offered}, name another station, or say surprise me and I'll pick one."
        return (
            handler_input.response_builder
                .speak(speech_text)
                .ask(reprompt)
                .set_card(SimpleCard(
                    "Tarang",
                    f"Want to hear {featured_name}? Say yes, name another station, or say \"discover a station.\""
                ))
                .response
        )

class PlayStationIntentHandler(AbstractRequestHandler):
    # One short sentence each: _play_response() adds the introduction, and the radio is waiting.
    PLAYING_PHRASES = [
        "Lovely choice! Here's {name}.",
        "You've got it! Tuning in to {name}.",
        "Coming right up, {name}.",
        "Ooh, good pick! Let's listen to {name}.",
        "Sure thing! Here comes {name}.",
    ]

    def can_handle(self, handler_input):
        return is_intent_name("PlayStationIntent")(handler_input)

    def handle(self, handler_input):
        slots = handler_input.request_envelope.request.intent.slots
        heard = spoken_values(slots.get("station_name"))

        if not heard:
            speech = "I'd love to! Which station shall I play for you?"
            return handler_input.response_builder.speak(speech).ask(speech).response

        stations = fetch_stations()
        results = [find_station(stations, value) for value in heard]
        matched_station = next((station for station, _ in results if station), None)
        options = next((found for _, found in results if found), [])
        asked_for = escape(heard[0])

        if not matched_station:
            unplayable_name = find_unplayable_match(stations, heard[0], whole_name=bool(options))
            if unplayable_name:
                speech = (
                    f"Oh, I'm sorry, I know {escape(unplayable_name)}, but its stream doesn't work on "
                    "Echo devices. It may still play in the Tarang app, though. "
                    "What else can I put on for you?"
                )
                return handler_input.response_builder.speak(speech).ask(
                    "Which other station would you like? Or say surprise me, and I'll pick one."
                ).response

            if options:
                # Stored so SelectOptionIntentHandler can resolve "the first one" / "number two"
                # against this exact list - many of these catalog names are regional-language
                # names an ASR mangles just as easily the second time, so asking the user to say
                # one back verbatim is a much harder ask than letting them point at a position.
                handler_input.attributes_manager.session_attributes["pending_options"] = [
                    {field: o[field] for field in _OPTION_FIELDS if o.get(field)} for o in options
                ]

                if len(options) == 1:
                    speech = f"Hmm, I don't have {asked_for} exactly, but I think I've got something close. Did you mean {say(options[0])}? Say yes and I'll put it on, or try another name."
                else:
                    speech = f"Ah, I know a few stations like {asked_for}! There's {_list_options(options)}. Which one sounds right? You can say the name, or just the first one."
                return handler_input.response_builder.speak(speech).ask(speech).response

            speech = f"Hmm, I looked everywhere, but I couldn't find a station called {asked_for}. Shall we try another name? Or say surprise me, and I'll find you something nice."
            return handler_input.response_builder.speak(speech).ask("Which station shall we try? You can also say surprise me.").response

        speech = random.choice(self.PLAYING_PHRASES).format(name=say(matched_station))
        return _play_response(handler_input, matched_station, speech)

class DiscoverStationIntentHandler(AbstractRequestHandler):
    """Handles "discover a station" / "surprise me" / "I don't know" - the easiest possible way
    for someone with zero familiarity with the catalog to get audio playing on their very first
    try, instead of the skill's only path forward being "you must already know an exact station
    name.\""""
    DISCOVER_PHRASES = [
        "Ooh, I love surprises! Let's try {name}.",
        "Let me see what I can find. How about this one: {name}.",
        "Feeling adventurous? Great! Here's {name}.",
        "Let's explore together! This is {name}.",
    ]

    def can_handle(self, handler_input):
        return is_intent_name("DiscoverStationIntent")(handler_input)

    def handle(self, handler_input):
        station = pick_random_station(fetch_stations())
        if not station:
            speech = "Oh dear, I can't reach my list of stations just now. Give me a minute, and then please try me again."
            return handler_input.response_builder.speak(speech).response

        speech = random.choice(self.DISCOVER_PHRASES).format(name=say(station))
        return _play_response(handler_input, station, speech, card_title="Discover Pick")

class PlayLanguageIntentHandler(AbstractRequestHandler):
    """Handles "play hindi radio" / "play tamil music" / "punjabi station" - a listener who wants
    *a* station in a language, not one specific name, previously had no path to that short of
    already knowing a station name in that language. RADIO_LANGUAGE's values in the interaction
    model are the catalog's own most common single-language tokens (see generate_model.py)."""
    PLAYING_PHRASES = [
        "Some {language} radio, coming right up! Here's {name}.",
        "{language}, lovely! Let's tune in to {name}.",
        "I've got just the thing for {language}. This is {name}.",
    ]

    def can_handle(self, handler_input):
        return is_intent_name("PlayLanguageIntent")(handler_input)

    def handle(self, handler_input):
        slots = handler_input.request_envelope.request.intent.slots
        language_slot = slots.get("language")

        if not language_slot or not language_slot.value:
            speech = "Happy to! Which language are you in the mood for? Hindi, Tamil, Bengali, or something else?"
            return handler_input.response_builder.speak(speech).ask(speech).response

        language = escape(language_slot.value)
        matches = find_stations_by_language(fetch_stations(), language_slot.value)
        if not matches:
            speech = (
                f"Oh, I'm sorry, I don't have any {language} stations right now. "
                "Shall we try another language? Or say surprise me, and I'll pick something for you."
            )
            return handler_input.response_builder.speak(speech).ask(
                "Which station would you like? You can also say surprise me."
            ).response

        station = random.choice(matches)
        speech = random.choice(self.PLAYING_PHRASES).format(name=say(station), language=language)
        return _play_response(handler_input, station, speech, language=language_slot.value)

class SelectOptionIntentHandler(AbstractRequestHandler):
    """Handles "the first one" / "number two" / "the second" right after PlayStationIntentHandler
    has offered a short disambiguation list (session_attr["pending_options"]) - saying one of
    those station names back verbatim is a hard ask for many catalog names an ASR mangles just as
    easily the second time, so pointing at a position is offered as an alternative."""
    def can_handle(self, handler_input):
        return is_intent_name("SelectOptionIntent")(handler_input)

    def handle(self, handler_input):
        session_attr = handler_input.attributes_manager.session_attributes
        pending_options = session_attr.get("pending_options")

        if not pending_options:
            speech = "I haven't given you a list to pick from yet, sorry! Which station would you like to hear?"
            return handler_input.response_builder.speak(speech).ask(speech).response

        slots = handler_input.request_envelope.request.intent.slots
        index = resolve_selection_index(slots.get("ordinal"), slots.get("number"))

        if index is None or index < 0 or index >= len(pending_options):
            speech = f"Sorry, I missed which one you'd like. I've got {_list_options(pending_options)}. Just say the name, or the first one."
            return handler_input.response_builder.speak(speech).ask(speech).response

        chosen = pending_options[index]
        speech = f"Great, that one it is! Here's {say(chosen)}."
        return _play_response(handler_input, chosen, speech)

class WhatIsPlayingIntentHandler(AbstractRequestHandler):
    """Handles "what's playing" / "what station is this" - purely informational, so unlike every
    intent above it never touches playback (no Stop/Play directive, just .speak()) - matches the
    non-intrusive pattern other informational responses in this file already use."""
    def can_handle(self, handler_input):
        return is_intent_name("WhatIsPlayingIntent")(handler_input)

    def handle(self, handler_input):
        station_name = playing_state(handler_input).get("n")
        if not station_name:
            speech = "It's nice and quiet here, I'm not playing anything right now. Shall we change that? Which station would you like?"
            return handler_input.response_builder.speak(speech).ask(speech).response

        activity = handler_input.request_envelope.context.audio_player.player_activity
        if getattr(activity, "value", activity) in ("PLAYING", "BUFFER_UNDERRUN"):
            speech = f"You're listening to {escape(station_name)}."
            station = _paused_station(handler_input)
            speech = " ".join(filter(None, [speech, about(station, speech) if station else "", "Enjoy!"]))
            return handler_input.response_builder.speak(speech).response
        speech = f"Nothing's playing just now, but your last station was {escape(station_name)}. Want it back? Just say resume."
        return handler_input.response_builder.speak(speech).ask("Say resume, or name another station.").response

class AnotherStationIntentHandler(AbstractRequestHandler):
    """Handles "another station" / "next station" / "something else," and AMAZON.NextIntent -
    NextIntent has no real track-list semantics for a live-radio AudioPlayer skill, so "give me a
    different station" is the closest sensible meaning here.

    It stays with Indian stations in the language being listened to - see pick_next_station()."""
    PLAYING_PHRASES = [
        "No problem, let's move on! How about {name}?",
        "Let's see what else is on. Here's {name}.",
        "Okay, next stop, {name}!",
        "Sure, let's try this one. It's called {name}.",
    ]

    def can_handle(self, handler_input):
        return (is_intent_name("AnotherStationIntent")(handler_input) or
                is_intent_name("AMAZON.NextIntent")(handler_input))

    def handle(self, handler_input):
        station, language = _another_station(handler_input)
        if not station:
            speech = "Oh dear, I couldn't find another station just now. Please try me again in a minute."
            return handler_input.response_builder.speak(speech).response

        speech = random.choice(self.PLAYING_PHRASES).format(name=say(station))
        return _play_response(handler_input, station, speech, language=language)

class GoBackIntentHandler(AbstractRequestHandler):
    """Handles "go back" / "previous station," and AMAZON.PreviousIntent, from the history in the
    playing station's token (see make_token)."""
    def can_handle(self, handler_input):
        return (is_intent_name("GoBackIntent")(handler_input) or
                is_intent_name("AMAZON.PreviousIntent")(handler_input))

    def handle(self, handler_input):
        previous, history = _previous_station(handler_input)
        if not previous:
            speech = "We've only just started, so there's no earlier station to go back to. What would you like to hear?"
            return handler_input.response_builder.speak(speech).ask(speech).response

        speech = f"Of course! Going back to {say(previous)}."
        return _play_response(handler_input, previous, speech, history=history, introduce=False)

class YesIntentHandler(AbstractRequestHandler):
    """Answers "did you mean X?" (pending_options), or else LaunchRequestHandler's "want to hear
    X?" - session_attr["suggested_station_name"] is how that suggestion survives to this turn. A
    bare "yes" with nothing suggested has nothing to confirm, so it gets a fresh "which station"."""
    def can_handle(self, handler_input):
        return is_intent_name("AMAZON.YesIntent")(handler_input)

    def handle(self, handler_input):
        session_attr = handler_input.attributes_manager.session_attributes
        pending_options = session_attr.get("pending_options")
        if pending_options and len(pending_options) == 1:
            return _play_response(handler_input, pending_options[0], f"Wonderful! Here's {say(pending_options[0])}.")
        if pending_options:
            speech = f"Happy to! Which one would you like: {_list_options(pending_options)}? You can just say the first one."
            return handler_input.response_builder.speak(speech).ask(speech).response

        suggested_name = session_attr.get("suggested_station_name")

        if not suggested_name:
            speech = "I like the enthusiasm! Which station shall I play for you?"
            return handler_input.response_builder.speak(speech).ask(speech).response

        matched_station, options = find_station(fetch_stations(), suggested_name)
        matched_station = matched_station or next(iter(options), None)
        if not matched_station:
            speech = f"Oh, I'm sorry, {suggested_name} isn't available just now. What would you like instead?"
            return handler_input.response_builder.speak(speech).ask(speech).response

        speech = f"Great choice! Here's {say(matched_station)}."
        return _play_response(handler_input, matched_station, speech)

class NoIntentHandler(AbstractRequestHandler):
    def can_handle(self, handler_input):
        return is_intent_name("AMAZON.NoIntent")(handler_input)

    def handle(self, handler_input):
        handler_input.attributes_manager.session_attributes["pending_options"] = None
        speech = "No problem at all! What are you in the mood for? Name a station or a language, or say surprise me and I'll pick one for you."
        return handler_input.response_builder.speak(speech).ask(speech).response

class PauseIntentHandler(AbstractRequestHandler):
    def can_handle(self, handler_input):
        return is_intent_name("AMAZON.PauseIntent")(handler_input)

    def handle(self, handler_input):
        speech = "Okay, taking a little break. Say resume whenever you're ready."
        return handler_input.response_builder.speak(speech).add_directive(StopDirective()).response

class ResumeIntentHandler(AbstractRequestHandler):
    def can_handle(self, handler_input):
        return is_intent_name("AMAZON.ResumeIntent")(handler_input)

    def handle(self, handler_input):
        station = _paused_station(handler_input)
        if not station:
            speech = "There's nothing on pause just now. Shall we start something new? Which station would you like?"
            return handler_input.response_builder.speak(speech).ask(speech).response

        state = playing_state(handler_input)
        return _play_response(handler_input, station, f"Welcome back! Let's carry on with {say(station)}.",
                              language=state.get("l"), history=state.get("h", []), introduce=False)

class HelpIntentHandler(AbstractRequestHandler):
    def can_handle(self, handler_input):
        return is_intent_name("AMAZON.HelpIntent")(handler_input)

    def handle(self, handler_input):
        speech = (
            "I'm happy to help! I'm Tarang, your radio companion, with thousands of live stations. "
            "Just name one, like, play Vividh Bharati. Or pick a language, like, play Tamil radio. "
            "Can't decide? Say surprise me, and I'll choose for you. "
            "While you're listening, say next to try another station, previous to go back, "
            "or ask me what's playing. "
            "So, what shall we listen to?"
        )
        return (
            handler_input.response_builder
                .speak(speech)
                .ask("Name any station or language, or say surprise me.")
                .response
        )

class CancelOrStopIntentHandler(AbstractRequestHandler):
    FAREWELLS = [
        "Goodbye! It was lovely listening with you.",
        "Thanks for tuning in. Come back soon, I'll keep the radio warm!",
        "Bye for now! Have a wonderful day.",
        "See you next time! Take care.",
    ]

    def can_handle(self, handler_input):
        return (is_intent_name("AMAZON.CancelIntent")(handler_input) or
                is_intent_name("AMAZON.StopIntent")(handler_input))

    def handle(self, handler_input):
        speech = random.choice(self.FAREWELLS)
        return (handler_input.response_builder
                .speak(speech)
                .add_directive(StopDirective())
                .response)

class FallbackIntentHandler(AbstractRequestHandler):
    def can_handle(self, handler_input):
        return is_intent_name("AMAZON.FallbackIntent")(handler_input)

    def handle(self, handler_input):
        speech = "Oops, I didn't quite get that. You can name a station, ask for a language like Hindi radio, or say surprise me. What would you like?"
        return handler_input.response_builder.speak(speech).ask(speech).response

class SessionEndedRequestHandler(AbstractRequestHandler):
    def can_handle(self, handler_input):
        return is_request_type("SessionEndedRequest")(handler_input)

    def handle(self, handler_input):
        return handler_input.response_builder.response

class AudioPlayerEventHandler(AbstractRequestHandler):
    """Most AudioPlayer events are informational no-ops. PlaybackFailed is logged, then tried again:
    the same link once when the error looks transient (see _TRANSIENT_ERROR_TYPES), then each of the
    station's other links. Which of these a stream already is travels in its token, so a broken
    station cannot loop. Alexa allows no speech, card or reprompt in a reply to these requests, so
    when every link has failed the reply is empty."""
    def can_handle(self, handler_input):
        # NOT request.type - the ask-sdk-model deserializer maps the JSON "type" field to a
        # Python attribute called object_type (attribute_map = {'object_type': 'type', ...}),
        # so .type raises AttributeError on every real AudioPlayer request.
        return handler_input.request_envelope.request.object_type.startswith("AudioPlayer.")

    def handle(self, handler_input):
        request = handler_input.request_envelope.request
        if request.object_type != "AudioPlayer.PlaybackFailed":
            return handler_input.response_builder.response

        # request.token is the stream that failed; current_playback_state is what plays now.
        token = request.token or getattr(request.current_playback_state, "token", None)
        error = request.error
        logger.error(f"AudioPlayer.PlaybackFailed for token={token!r}: {error}")

        state = read_token(token)
        station = find_by_id(fetch_stations(), state.get("i"))
        if not station:
            return handler_input.response_builder.response

        link, retried = state.get("u", 0), bool(state.get("r"))
        # error.object_type - same "type" JSON field / object_type Python attribute gotcha as above.
        error_type = getattr(error, "object_type", None)
        if not retried and getattr(error_type, "value", error_type) in _TRANSIENT_ERROR_TYPES:
            retried = True
        else:
            link += 1
        if link < len(playable_urls(station)):
            logger.info(f"Trying link {link} of {station['name']!r}")
            handler_input.response_builder.add_directive(_play_directive(
                station, link=link, retried=retried, history=state.get("h", []), language=state.get("l")))
        return handler_input.response_builder.response

class PlaybackControllerHandler(AbstractRequestHandler):
    """The Next, Previous, Play and Pause buttons on a device, remote or screen. Like the audio
    events, these come without a session and Alexa allows no speech in the reply."""
    def can_handle(self, handler_input):
        return handler_input.request_envelope.request.object_type.startswith("PlaybackController.")

    def handle(self, handler_input):
        command = handler_input.request_envelope.request.object_type
        state = playing_state(handler_input)
        station, history, language = None, state.get("h", []), state.get("l")
        if command == "PlaybackController.PauseCommandIssued":
            return handler_input.response_builder.add_directive(StopDirective()).response
        if command == "PlaybackController.NextCommandIssued":
            station, language = _another_station(handler_input)
            history = _history_with_current(handler_input, station) if station else []
        elif command == "PlaybackController.PreviousCommandIssued":
            station, history = _previous_station(handler_input)
            language = None
        elif command == "PlaybackController.PlayCommandIssued":
            station = _paused_station(handler_input)
        if station:
            handler_input.response_builder.add_directive(
                _play_directive(station, history=history, language=language))
        return handler_input.response_builder.response

class SystemExceptionHandler(AbstractRequestHandler):
    """Alexa reporting that it rejected an earlier reply; it accepts no answer, so this only logs."""
    def can_handle(self, handler_input):
        return is_request_type("System.ExceptionEncountered")(handler_input)

    def handle(self, handler_input):
        logger.error(f"System.ExceptionEncountered: {handler_input.request_envelope.request}")
        return handler_input.response_builder.response

class CatchAllExceptionHandler(AbstractExceptionHandler):
    def can_handle(self, handler_input, exception):
        return True

    def handle(self, handler_input, exception):
        logger.error(exception, exc_info=True)
        if handler_input.request_envelope.request.object_type in ("LaunchRequest", "IntentRequest"):
            handler_input.response_builder.speak("Oh no, something went wrong on my side, sorry about that! Please try me again in a moment.")
        return handler_input.response_builder.response

sb = SkillBuilder()
sb.add_request_handler(LaunchRequestHandler())
sb.add_request_handler(PlayStationIntentHandler())
sb.add_request_handler(DiscoverStationIntentHandler())
sb.add_request_handler(PlayLanguageIntentHandler())
sb.add_request_handler(SelectOptionIntentHandler())
sb.add_request_handler(WhatIsPlayingIntentHandler())
sb.add_request_handler(AnotherStationIntentHandler())
sb.add_request_handler(GoBackIntentHandler())
sb.add_request_handler(YesIntentHandler())
sb.add_request_handler(NoIntentHandler())
sb.add_request_handler(PauseIntentHandler())
sb.add_request_handler(ResumeIntentHandler())
sb.add_request_handler(HelpIntentHandler())
sb.add_request_handler(CancelOrStopIntentHandler())
sb.add_request_handler(FallbackIntentHandler())
sb.add_request_handler(SessionEndedRequestHandler())
sb.add_request_handler(AudioPlayerEventHandler())
sb.add_request_handler(PlaybackControllerHandler())
sb.add_request_handler(SystemExceptionHandler())
sb.add_exception_handler(CatchAllExceptionHandler())

lambda_handler = sb.lambda_handler()
