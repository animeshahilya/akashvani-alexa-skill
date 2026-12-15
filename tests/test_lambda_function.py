import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import lambda_function
from lambda_function import (
    find_station, fetch_stations, find_unplayable_match, make_token, match_key, playable_urls, read_token, say,
    spoken_name, _normalize_spoken_numbers, pick_next_station, pick_random_station, find_stations_by_language, resolve_selection_index,
)


def _context(token, activity="PLAYING"):
    from ask_sdk_model import Context
    from ask_sdk_model.interfaces.audioplayer import AudioPlayerState, PlayerActivity
    return Context(audio_player=AudioPlayerState(token=token, player_activity=PlayerActivity(activity)))


def _build_intent_handler_input(intent_name, session_attributes=None, stations=None, monkeypatch=None, slots=None, token=None, activity="PLAYING"):
    """Real ask-sdk-model objects - catches API mismatches a duck-typed stub would hide. [token] is
    the station this skill last played, as a real device reports it with every request."""
    from ask_sdk_core.attributes_manager import AttributesManager
    from ask_sdk_core.handler_input import HandlerInput
    from ask_sdk_model import RequestEnvelope, Session, IntentRequest, Intent

    if monkeypatch is not None:
        monkeypatch.setattr(lambda_function, "fetch_stations", lambda: stations or [])

    session = Session(new=False, session_id="test-session", attributes=dict(session_attributes or {}))
    request = IntentRequest(intent=Intent(name=intent_name, slots=slots))
    envelope = RequestEnvelope(version="1.0", session=session, request=request, context=_context(token, activity) if token else None)
    return HandlerInput(request_envelope=envelope, attributes_manager=AttributesManager(envelope))


STATIONS = [
    {"name": "Mirchi FM", "stream_url": "https://example.com/mirchi.mp3"},
    {"name": "Radio Mirchi Delhi", "stream_url": "https://example.com/mirchidelhi.mp3"},
    {"name": "AIR Vividh Bharati", "stream_url": "https://example.com/vb.mp3"},
    {"name": "Fairfax Radio", "stream_url": "https://example.com/fairfax.mp3"},
    {"name": "24 FM", "stream_url": "https://example.com/24fm.mp3"},
    {"name": "Aapan Radio", "stream_url": "https://example.com/aapan.mp3"},
]


def test_exact_match_case_insensitive():
    station, options = find_station(STATIONS, "mirchi fm")
    assert station["name"] == "Mirchi FM"
    assert options == []


def test_exact_match_preferred_over_partial():
    station, options = find_station(STATIONS, "Mirchi FM")
    assert station["name"] == "Mirchi FM"
    assert options == []


def test_whole_word_match_fallback():
    station, options = find_station(STATIONS, "Vividh Bharati")
    assert station["name"] == "AIR Vividh Bharati"
    assert options == []


def test_short_query_does_not_match_as_raw_substring():
    # Regression: the old substring-based matcher would match "air" against "Fairfax Radio"
    # (character substring), which has nothing to do with AIR. Whole-word matching must not.
    station, options = find_station(STATIONS, "air")
    assert station is None or station["name"] != "Fairfax Radio"


def test_ambiguous_whole_word_matches_return_as_options():
    stations = [
        {"name": "Radio Mirchi Delhi", "stream_url": "https://example.com/a.mp3"},
        {"name": "Radio Mirchi Mumbai", "stream_url": "https://example.com/b.mp3"},
    ]
    station, options = find_station(stations, "Radio Mirchi")
    assert station is None
    assert len(options) == 2


def test_fuzzy_typo_returns_as_option_not_auto_selected():
    station, options = find_station(STATIONS, "Apan Radio")  # missing an "a"
    assert station is None
    assert any(o["name"] == "Aapan Radio" for o in options)


def test_spoken_number_normalization_matches_digit_station_name():
    station, options = find_station(STATIONS, "twenty four fm")
    assert station["name"] == "24 FM"
    assert options == []


def test_normalize_spoken_numbers_compound():
    assert _normalize_spoken_numbers("twenty four fm") == "24 fm"
    assert _normalize_spoken_numbers("nine") == "9"
    assert _normalize_spoken_numbers("mirchi fm") == "mirchi fm"


def test_no_match_returns_none_and_no_options():
    station, options = find_station(STATIONS, "Completely Made Up Station Xyz")
    assert station is None
    assert options == []


def test_empty_requested_name_does_not_match_everything():
    # Regression: "" is a substring of every string in Python, so the old partial-match
    # loop would have silently matched the first station in the list for an empty request.
    assert find_station(STATIONS, "") == (None, [])
    assert find_station(STATIONS, "   ") == (None, [])


def test_none_requested_name():
    assert find_station(STATIONS, None) == (None, [])


def test_empty_station_list():
    assert find_station([], "Mirchi FM") == (None, [])


def test_alexa_incompatible_station_never_matches_exactly():
    incompatible_name = next(iter(lambda_function.ALEXA_INCOMPATIBLE_STATIONS))
    stations = [{"name": incompatible_name, "stream_url": "https://example.com/incompatible.mp3"}]
    station, options = find_station(stations, incompatible_name)
    assert station is None
    assert options == []


LANGUAGE_STATIONS = [
    {"name": "Radio Mirchi Hindi", "language": "Hindi", "stream_url": "https://example.com/rmh.mp3"},
    {"name": "Rajasthani Mix", "language": "Rajasthani, Hindi", "stream_url": "https://example.com/rm.mp3"},
    {"name": "Tamil FM", "language": "Tamil", "stream_url": "https://example.com/tfm.mp3"},
    {"name": "US English Talk", "language": "American English", "stream_url": "https://example.com/uset.mp3"},
    {"name": "No Language Listed", "language": "", "stream_url": "https://example.com/nll.mp3"},
]


def test_find_stations_by_language_whole_token_match():
    matches = find_stations_by_language(LANGUAGE_STATIONS, "Hindi")
    names = {s["name"] for s in matches}
    assert names == {"Radio Mirchi Hindi", "Rajasthani Mix"}


def test_find_stations_by_language_is_case_insensitive():
    matches = find_stations_by_language(LANGUAGE_STATIONS, "tamil")
    assert [s["name"] for s in matches] == ["Tamil FM"]


def test_find_stations_by_language_does_not_match_as_a_substring():
    # "English" must not match "American English" - that's a different, specific station a plain
    # "in" check would have wrongly returned for a bare "play english radio" request.
    matches = find_stations_by_language(LANGUAGE_STATIONS, "English")
    assert matches == []


def test_find_stations_by_language_no_match():
    assert find_stations_by_language(LANGUAGE_STATIONS, "Bengali") == []


def test_find_stations_by_language_empty_input():
    assert find_stations_by_language(LANGUAGE_STATIONS, "") == []
    assert find_stations_by_language(LANGUAGE_STATIONS, None) == []


def test_fetch_stations_caches_and_skips_refetch(monkeypatch):
    lambda_function._stations_cache["data"] = None
    lambda_function._stations_cache["fetched_at"] = 0.0

    call_count = {"n": 0}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'[{"name": "Test Station", "stream_url": "https://example.com/x.mp3"}]'

    def fake_urlopen(req, timeout=5):
        call_count["n"] += 1
        return FakeResponse()

    monkeypatch.setattr(lambda_function.urllib.request, "urlopen", fake_urlopen)

    first = fetch_stations()
    second = fetch_stations()

    assert call_count["n"] == 1, "second call within the TTL window should use the cache, not refetch"
    assert first == second
    assert first[0]["name"] == "Test Station"


def test_fetch_stations_retries_then_serves_stale_cache_on_total_failure(monkeypatch):
    lambda_function._stations_cache["data"] = [{"name": "Stale Station", "stream_url": "https://example.com/stale.mp3"}]
    lambda_function._stations_cache["fetched_at"] = 0.0  # force past TTL

    def always_fails(req, timeout=5):
        raise TimeoutError("simulated network failure")

    monkeypatch.setattr(lambda_function.urllib.request, "urlopen", always_fails)

    result = fetch_stations()

    assert result == [{"name": "Stale Station", "stream_url": "https://example.com/stale.mp3"}]


def test_play_station_intent_gives_clear_message_for_alexa_incompatible_station(monkeypatch):
    from ask_sdk_model import Slot

    incompatible_name = next(iter(lambda_function.ALEXA_INCOMPATIBLE_STATIONS))
    handler_input = _build_intent_handler_input(
        "PlayStationIntent",
        stations=[],
        monkeypatch=monkeypatch,
        slots={"station_name": Slot(name="station_name", value=incompatible_name)},
    )
    response = lambda_function.PlayStationIntentHandler().handle(handler_input)

    assert not response.directives
    assert incompatible_name in response.output_speech.ssml
    assert "Tarang app" in response.output_speech.ssml


def test_yes_intent_plays_the_suggested_station(monkeypatch):
    stations = [{"name": "Vividh Bharati", "stream_url": "https://x.example/vb.mp3"}]
    handler_input = _build_intent_handler_input(
        "AMAZON.YesIntent",
        session_attributes={"suggested_station_name": "Vividh Bharati"},
        stations=stations,
        monkeypatch=monkeypatch,
    )
    response = lambda_function.YesIntentHandler().handle(handler_input)

    directives = response.directives
    assert directives and len(directives) == 1
    stream = directives[0].audio_item.stream
    assert stream.url == "https://x.example/vb.mp3"
    assert read_token(stream.token)["n"] == "Vividh Bharati"


def test_yes_intent_with_no_prior_suggestion_asks_which_station(monkeypatch):
    handler_input = _build_intent_handler_input("AMAZON.YesIntent", monkeypatch=monkeypatch)
    response = lambda_function.YesIntentHandler().handle(handler_input)

    assert not response.directives


def test_yes_intent_when_suggested_station_no_longer_available(monkeypatch):
    handler_input = _build_intent_handler_input(
        "AMAZON.YesIntent",
        session_attributes={"suggested_station_name": "Vividh Bharati"},
        stations=[],  # suggested station vanished from the catalog before "yes" was said
        monkeypatch=monkeypatch,
    )
    response = lambda_function.YesIntentHandler().handle(handler_input)

    assert not response.directives


# --- fetch_stations retry/backoff tuning ---

def test_fetch_stations_retries_then_succeeds_on_a_later_attempt(monkeypatch):
    lambda_function._stations_cache["data"] = None
    lambda_function._stations_cache["fetched_at"] = 0.0

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'[{"name": "Recovered Station", "stream_url": "https://example.com/r.mp3"}]'

    call_count = {"n": 0}

    def flaky_urlopen(req, timeout=5):
        call_count["n"] += 1
        if call_count["n"] < 2:
            raise TimeoutError("simulated transient blip")
        return FakeResponse()

    monkeypatch.setattr(lambda_function.urllib.request, "urlopen", flaky_urlopen)

    result = fetch_stations()

    assert call_count["n"] == 2, "should recover on a later attempt instead of giving up after one failure"
    assert result[0]["name"] == "Recovered Station"


def test_fetch_stations_total_attempts_stay_bounded(monkeypatch):
    # Regression guard: however many attempts _FETCH_ATTEMPT_TIMEOUTS grows to, this loop must
    # never retry forever - a voice interaction has a hard, short total time budget.
    lambda_function._stations_cache["data"] = None
    lambda_function._stations_cache["fetched_at"] = 0.0

    call_count = {"n": 0}

    def always_fails(req, timeout=5):
        call_count["n"] += 1
        raise TimeoutError("simulated network failure")

    monkeypatch.setattr(lambda_function.urllib.request, "urlopen", always_fails)

    fetch_stations()

    assert call_count["n"] == len(lambda_function._FETCH_ATTEMPT_TIMEOUTS)


# --- resolve_selection_index ---

def test_resolve_selection_index_from_number_slot():
    from ask_sdk_model import Slot
    assert resolve_selection_index(None, Slot(name="number", value="2")) == 1


def test_resolve_selection_index_from_ordinal_word():
    from ask_sdk_model import Slot
    assert resolve_selection_index(Slot(name="ordinal", value="first"), None) == 0
    assert resolve_selection_index(Slot(name="ordinal", value="Second"), None) == 1
    assert resolve_selection_index(Slot(name="ordinal", value="third"), None) == 2


def test_resolve_selection_index_from_ordinal_digit_suffix():
    from ask_sdk_model import Slot
    assert resolve_selection_index(Slot(name="ordinal", value="1st"), None) == 0
    assert resolve_selection_index(Slot(name="ordinal", value="2nd"), None) == 1


def test_resolve_selection_index_number_slot_preferred_over_ordinal():
    from ask_sdk_model import Slot
    assert resolve_selection_index(Slot(name="ordinal", value="first"), Slot(name="number", value="3")) == 2


def test_resolve_selection_index_unrecognized_value_returns_none():
    from ask_sdk_model import Slot
    assert resolve_selection_index(Slot(name="ordinal", value="banana"), None) is None
    assert resolve_selection_index(None, Slot(name="number", value="not a number")) is None


def test_resolve_selection_index_no_slots_returns_none():
    assert resolve_selection_index(None, None) is None


# --- PlayStationIntent stores pending_options for SelectOptionIntent to resolve ---

def test_play_station_intent_stores_pending_options_on_ambiguous_match(monkeypatch):
    from ask_sdk_model import Slot

    stations = [
        {"name": "Radio Mirchi Delhi", "stream_url": "https://example.com/a.mp3"},
        {"name": "Radio Mirchi Mumbai", "stream_url": "https://example.com/b.mp3"},
    ]
    handler_input = _build_intent_handler_input(
        "PlayStationIntent",
        stations=stations,
        monkeypatch=monkeypatch,
        slots={"station_name": Slot(name="station_name", value="Radio Mirchi")},
    )
    response = lambda_function.PlayStationIntentHandler().handle(handler_input)

    assert not response.directives
    pending = handler_input.attributes_manager.session_attributes.get("pending_options")
    assert pending == [
        {"name": "Radio Mirchi Delhi", "stream_url": "https://example.com/a.mp3"},
        {"name": "Radio Mirchi Mumbai", "stream_url": "https://example.com/b.mp3"},
    ]


# --- SelectOptionIntent ---

def test_select_option_intent_plays_ordinal_choice(monkeypatch):
    from ask_sdk_model import Slot

    pending = [
        {"name": "Radio Mirchi Delhi", "stream_url": "https://example.com/a.mp3"},
        {"name": "Radio Mirchi Mumbai", "stream_url": "https://example.com/b.mp3"},
    ]
    handler_input = _build_intent_handler_input(
        "SelectOptionIntent",
        session_attributes={"pending_options": pending},
        stations=[],
        monkeypatch=monkeypatch,
        slots={"ordinal": Slot(name="ordinal", value="second"), "number": None},
    )
    response = lambda_function.SelectOptionIntentHandler().handle(handler_input)

    directives = response.directives
    assert directives and len(directives) == 1
    stream = directives[0].audio_item.stream
    assert stream.url == "https://example.com/b.mp3"
    assert read_token(stream.token)["n"] == "Radio Mirchi Mumbai"


def test_select_option_intent_plays_number_choice(monkeypatch):
    from ask_sdk_model import Slot

    pending = [
        {"name": "Radio Mirchi Delhi", "stream_url": "https://example.com/a.mp3"},
        {"name": "Radio Mirchi Mumbai", "stream_url": "https://example.com/b.mp3"},
    ]
    handler_input = _build_intent_handler_input(
        "SelectOptionIntent",
        session_attributes={"pending_options": pending},
        stations=[],
        monkeypatch=monkeypatch,
        slots={"number": Slot(name="number", value="1")},
    )
    response = lambda_function.SelectOptionIntentHandler().handle(handler_input)

    directives = response.directives
    stream = directives[0].audio_item.stream
    assert stream.url == "https://example.com/a.mp3"


def test_select_option_intent_with_no_pending_options_asks_which_station(monkeypatch):
    handler_input = _build_intent_handler_input(
        "SelectOptionIntent", stations=[], monkeypatch=monkeypatch, slots={}
    )
    response = lambda_function.SelectOptionIntentHandler().handle(handler_input)

    assert not response.directives


def test_select_option_intent_out_of_range_index_asks_again(monkeypatch):
    from ask_sdk_model import Slot

    pending = [{"name": "Radio Mirchi Delhi", "stream_url": "https://example.com/a.mp3"}]
    handler_input = _build_intent_handler_input(
        "SelectOptionIntent",
        session_attributes={"pending_options": pending},
        stations=[],
        monkeypatch=monkeypatch,
        slots={"number": Slot(name="number", value="5")},
    )
    response = lambda_function.SelectOptionIntentHandler().handle(handler_input)

    assert not response.directives


# --- AnotherStationIntent ---

LANGUAGE_POOL_STATIONS = [
    {"name": "Hindi Station A", "language": "Hindi", "stream_url": "https://example.com/a.mp3"},
    {"name": "Hindi Station B", "language": "Hindi", "stream_url": "https://example.com/b.mp3"},
    {"name": "Tamil Station C", "language": "Tamil", "stream_url": "https://example.com/c.mp3"},
]


def test_another_station_intent_with_no_stations_available(monkeypatch):
    handler_input = _build_intent_handler_input(
        "AnotherStationIntent", stations=[], monkeypatch=monkeypatch
    )
    response = lambda_function.AnotherStationIntentHandler().handle(handler_input)

    assert not response.directives


def test_amazon_next_intent_routed_to_another_station_handler():
    assert lambda_function.AnotherStationIntentHandler().can_handle(
        _build_intent_handler_input("AMAZON.NextIntent", stations=[])
    )


# --- GoBackIntent ---

def test_go_back_intent_with_no_history_asks_which_station(monkeypatch):
    handler_input = _build_intent_handler_input(
        "GoBackIntent", stations=[], monkeypatch=monkeypatch
    )
    response = lambda_function.GoBackIntentHandler().handle(handler_input)

    assert not response.directives


def test_amazon_previous_intent_routed_to_go_back_handler():
    assert lambda_function.GoBackIntentHandler().can_handle(
        _build_intent_handler_input("AMAZON.PreviousIntent", stations=[])
    )


# --- which station a name means ---

def _station(name, country="India", url="https://x.example/a.mp3", **fields):
    return {"name": name, "country": country, "stream_url": url, "stationuuid": f"id-{name}-{country}", **fields}


def test_indian_station_wins_over_a_foreign_one_of_the_same_name():
    stations = [_station("Radio City", "Nepal", votes=4), _station("Radio City")]
    assert find_station(stations, "radio city") == (stations[1], [])


def test_foreign_namesakes_are_offered_with_their_country():
    stations = [_station("Red FM", "Nepal"), _station("Red FM", "Canada"), _station("RED FM 93.7")]
    station, options = find_station(stations, "red fm")
    assert station is None
    assert [say(o) for o in options] == ["RED FM 93.7", "Red FM from Nepal", "Red FM from Canada"]


def test_single_foreign_station_plays_by_its_full_name():
    stations = [_station("Radio Kantipur", "Nepal"), _station("Radio Kantipur Hindi Gaane")]
    assert find_station(stations, "Radio Kantipur")[0] is stations[0]


def test_network_name_means_its_main_station():
    stations = [_station("Vividh Bharati Bhopal"), _station("Vividh Bharti Online"), _station("FM Gold Chennai"), _station("FM Gold Delhi")]
    for spoken in ("Vividh Bharati", "vividh bharti", "AIR Vividh Bharati", "all india radio vividh bharati"):
        assert find_station(stations, spoken)[0] is stations[1]
    assert find_station(stations, "air fm gold")[0] is stations[3]


def test_network_and_city_offers_the_networks_stations_there():
    stations = [_station("Delhi FM"), _station("FM Gold Delhi", source="akashvani"), _station("VBS Delhi", source="akashvani")]
    station, options = find_station(stations, "all india radio delhi")
    assert station is None and {o["name"] for o in options} == {"FM Gold Delhi", "VBS Delhi"}


def test_match_key_spellings():
    assert match_key("ninety two point seven big f. m.") == match_key("92.7 BIG FM")
    assert match_key("one hundred and four point eight") == match_key("104.8")
    assert match_key("Akash Vani Pune") == match_key("All India Radio Pune") == match_key("AIR Pune")
    assert match_key(None) == ""


def test_spoken_name_keeps_vowel_signs_and_separates_words():
    tamil = "\u0ba4\u0bae\u0bbf\u0bb4\u0bcd"
    assert spoken_name(tamil) == tamil
    assert spoken_name("Win 94.6 FM-Mumbai (India)") == "Win 94 6 FM Mumbai India"
    assert spoken_name("Children\u2019s Radio") == "Childrens Radio"


def test_spoken_names_are_safe_in_ssml():
    assert say(_station("R&B Radio")) == "R&amp;B Radio"


# --- links an Echo can play ---

def test_playable_urls_are_https_with_odd_ports_last():
    station = {"stream_url": "http://a/1", "backup_url": "https://b.example:8443/2", "backup_urls": ["https://b.example:8443/2", "https://c.example/3"]}
    assert playable_urls(station) == ["https://c.example/3", "https://b.example:8443/2"]


def test_station_without_a_secure_link_is_never_picked_but_is_explained(monkeypatch):
    from ask_sdk_model import Slot
    stations = [_station("Radio Masti", url="http://x.example/a.mp3")]
    assert pick_random_station(stations) is None
    assert find_unplayable_match(stations, "radio masti") == "Radio Masti"
    assert find_unplayable_match(stations, "masti") is None
    assert find_unplayable_match(stations, "masti", whole_name=False) == "Radio Masti"
    assert find_unplayable_match(stations, "") is None
    handler_input = _build_intent_handler_input("PlayStationIntent", stations=stations, monkeypatch=monkeypatch,
                                                slots={"station_name": Slot(name="station_name", value="radio masti")})
    response = lambda_function.PlayStationIntentHandler().handle(handler_input)
    assert not response.directives and "Tarang app" in response.output_speech.ssml


def test_station_is_found_by_the_name_alexa_resolved(monkeypatch):
    from ask_sdk_model import Slot
    from ask_sdk_model.slu.entityresolution import Resolution, Resolutions, Value, ValueWrapper
    resolved = Resolutions(resolutions_per_authority=[Resolution(values=[ValueWrapper(value=Value(name="Aapan Radio"))])])
    handler_input = _build_intent_handler_input("PlayStationIntent", stations=STATIONS, monkeypatch=monkeypatch,
                                                slots={"station_name": Slot(name="station_name", value="up on", resolutions=resolved)})
    response = lambda_function.PlayStationIntentHandler().handle(handler_input)
    assert response.directives[0].audio_item.stream.url == "https://example.com/aapan.mp3"


# --- every request starts a new session: the state is in the token ---

A, B, C = (_station(n, url=f"https://x.example/{n}.mp3", language=l) for n, l in (("Alpha", "Hindi"), ("Beta", "Hindi"), ("Gamma", "Tamil")))
ABC = [A, B, C]


def _stream(response):
    assert len(response.directives) == 1
    stream = response.directives[0].audio_item.stream
    return stream.url, read_token(stream.token)


def test_token_round_trip_and_length():
    long_name = _station("x" * 500)
    token = make_token(long_name, history=["h" * 36] * 9, language="Rajasthani", link=2, retried=True)
    state = read_token(token)
    assert (state["i"], len(state["h"]), state["l"], state["u"], state["r"]) == (long_name["stationuuid"], 5, "Rajasthani", 2, 1)
    assert len(make_token(_station("x" * 140), history=["h" * 36] * 9, language="Rajasthani")) < 1024
    assert read_token("Radio Mirchi::backup") == read_token("24") == read_token(None) == {}


def test_whats_playing_in_a_new_session(monkeypatch):
    for activity, words in (("PLAYING", "listening to Alpha"), ("STOPPED", "last station was Alpha")):
        handler_input = _build_intent_handler_input("WhatIsPlayingIntent", token=make_token(A), activity=activity)
        assert words in lambda_function.WhatIsPlayingIntentHandler().handle(handler_input).output_speech.ssml
    nothing = lambda_function.WhatIsPlayingIntentHandler().handle(_build_intent_handler_input("WhatIsPlayingIntent"))
    assert "not playing anything" in nothing.output_speech.ssml


def test_resume_in_a_new_session_keeps_the_history(monkeypatch):
    handler_input = _build_intent_handler_input("AMAZON.ResumeIntent", stations=ABC, monkeypatch=monkeypatch,
                                                token=make_token(B, history=[A["stationuuid"]]), activity="STOPPED")
    url, state = _stream(lambda_function.ResumeIntentHandler().handle(handler_input))
    assert url == B["stream_url"] and state["h"] == [A["stationuuid"]]


def test_go_back_walks_the_history_across_sessions(monkeypatch):
    token = make_token(C, history=[A["stationuuid"], B["stationuuid"], "gone-from-catalog"])
    for expected in (B, A):
        handler_input = _build_intent_handler_input("GoBackIntent", stations=ABC, monkeypatch=monkeypatch, token=token)
        response = lambda_function.GoBackIntentHandler().handle(handler_input)
        assert _stream(response)[0] == expected["stream_url"]
        token = response.directives[0].audio_item.stream.token
    handler_input = _build_intent_handler_input("GoBackIntent", stations=ABC, monkeypatch=monkeypatch, token=token)
    assert not lambda_function.GoBackIntentHandler().handle(handler_input).directives


def test_playing_a_station_puts_the_current_one_in_the_history(monkeypatch):
    handler_input = _build_intent_handler_input("PlayStationIntent", session_attributes={"pending_options": [A]}, token=make_token(A))
    _, state = _stream(lambda_function._play_response(handler_input, B, "x"))
    assert state["h"] == [A["stationuuid"]]
    assert handler_input.attributes_manager.session_attributes["pending_options"] is None
    _, state = _stream(lambda_function._play_response(_build_intent_handler_input("PlayStationIntent", token=make_token(A)), A, "x"))
    assert "h" not in state


def test_another_station_stays_in_the_language_while_it_can(monkeypatch):
    def another(token, stations=ABC):
        handler_input = _build_intent_handler_input("AnotherStationIntent", stations=stations, monkeypatch=monkeypatch, token=token)
        return _stream(lambda_function.AnotherStationIntentHandler().handle(handler_input))
    for _ in range(20):
        url, state = another(make_token(A, language="Hindi"))
        assert url == B["stream_url"] and state["l"] == "Hindi"
        url, state = another(make_token(C, language="Tamil"))  # the only Tamil one is playing
        assert url != C["stream_url"] and "l" not in state
        assert another(make_token(A))[0] != A["stream_url"]


def _radio(name, language, country="India"):
    return {"name": name, "stationuuid": name, "language": language, "country": country,
            "stream_url": f"https://example.com/{name}"}


def test_next_picks_indian_stations_in_the_language_then_goes_wider():
    playing, indian = _radio("playing", "Urdu"), _radio("indian", "Urdu/Hindi")
    abroad, other = _radio("abroad", "Urdu", "Pakistan"), _radio("other", "Tamil")
    foreign = _radio("foreign", "English", "Canada")

    def names(stations, recent=()):
        return {pick_next_station(stations, "Urdu", "playing", recent)["name"] for _ in range(60)}
    everything = [playing, indian, abroad, other, foreign]
    assert names(everything) == {"indian"}
    assert names(everything + [_radio("unknown", "Urdu", "")]) == {"indian"}
    assert names(everything, recent=["indian"]) == {"abroad"}
    assert names(everything, recent=["indian", "abroad"]) == {"indian", "abroad"}
    assert names([playing, other, foreign]) == {"other"}
    assert names([playing, foreign]) == {"foreign"}
    assert names([playing]) == {"playing"}


def test_next_follows_the_playing_stations_first_language_without_drifting(monkeypatch):
    both, hindi, english = _radio("both", "Hindi/English"), _radio("hindi", "Hindi"), _radio("english", "English")
    for intent in ("AnotherStationIntent", "AMAZON.NextIntent"):
        for _ in range(20):
            handler_input = _build_intent_handler_input(intent, stations=[both, hindi, english], monkeypatch=monkeypatch, token=make_token(both))
            url, state = _stream(lambda_function.AnotherStationIntentHandler().handle(handler_input))
            assert url == hindi["stream_url"] and state["l"] == "Hindi"


def test_next_from_a_station_with_no_language_is_still_indian(monkeypatch):
    playing, indian, foreign = _radio("playing", ""), _radio("indian", "Tamil"), _radio("foreign", "", "Canada")
    for _ in range(20):
        handler_input = _build_intent_handler_input("AnotherStationIntent", stations=[playing, indian, foreign], monkeypatch=monkeypatch, token=make_token(playing))
        assert _stream(lambda_function.AnotherStationIntentHandler().handle(handler_input))[0] == indian["stream_url"]


def test_yes_plays_the_one_station_offered(monkeypatch):
    handler_input = _build_intent_handler_input("AMAZON.YesIntent", session_attributes={"pending_options": [B], "suggested_station_name": "Alpha"},
                                                stations=ABC, monkeypatch=monkeypatch)
    assert _stream(lambda_function.YesIntentHandler().handle(handler_input))[0] == B["stream_url"]


# --- requests that may not be answered with speech ---

MULTI = _station("Multi", url="https://x.example/1.mp3", backup_url="https://x.example/2.mp3", backup_urls=["https://x.example/2.mp3", "https://x.example/3.mp3"])


def _device_request(monkeypatch, request, token=None, stations=(MULTI, A, B)):
    from ask_sdk_core.attributes_manager import AttributesManager
    from ask_sdk_core.handler_input import HandlerInput
    from ask_sdk_model import RequestEnvelope
    monkeypatch.setattr(lambda_function, "fetch_stations", lambda: list(stations))
    envelope = RequestEnvelope(version="1.0", session=None, request=request, context=_context(token) if token else None)
    handler_input = HandlerInput(request_envelope=envelope, attributes_manager=AttributesManager(envelope))
    handlers = (lambda_function.AudioPlayerEventHandler(), lambda_function.PlaybackControllerHandler(), lambda_function.SystemExceptionHandler())
    response = next(h for h in handlers if h.can_handle(handler_input)).handle(handler_input)
    assert response.output_speech is None and response.reprompt is None and response.card is None
    return response


def _fail(monkeypatch, token, error_type):
    from ask_sdk_model.interfaces.audioplayer import AudioPlayerState, Error, ErrorType, PlaybackFailedRequest
    # A device reports the failed stream in request.token; the other token may be an earlier station.
    request = PlaybackFailedRequest(token=token, error=Error(message="simulated", object_type=ErrorType(error_type)),
                                    current_playback_state=AudioPlayerState(token=make_token(A)))
    return _device_request(monkeypatch, request)


def test_playback_failed_tries_every_link_once_then_gives_up(monkeypatch):
    token, urls = make_token(MULTI, history=["h1"], language="Hindi"), []
    while (response := _fail(monkeypatch, token, "MEDIA_ERROR_INVALID_REQUEST")).directives:
        urls.append(_stream(response)[0])
        token = response.directives[0].audio_item.stream.token
        assert len(urls) < 5
    assert urls == ["https://x.example/2.mp3", "https://x.example/3.mp3"]
    assert read_token(token)["h"] == ["h1"] and read_token(token)["l"] == "Hindi"


def test_playback_failed_retries_a_transient_error_once(monkeypatch):
    token, urls = make_token(MULTI), []
    while (response := _fail(monkeypatch, token, "MEDIA_ERROR_SERVICE_UNAVAILABLE")).directives:
        urls.append(_stream(response)[0][-5:])
        token = response.directives[0].audio_item.stream.token
        assert len(urls) < 6
    assert urls == ["1.mp3", "2.mp3", "3.mp3"]


def test_playback_failed_with_an_unreadable_token_stays_silent(monkeypatch):
    assert not _fail(monkeypatch, "Old Station::backup", "MEDIA_ERROR_UNKNOWN").directives


def test_device_buttons(monkeypatch):
    from ask_sdk_model.interfaces.playbackcontroller import (
        NextCommandIssuedRequest, PauseCommandIssuedRequest, PlayCommandIssuedRequest, PreviousCommandIssuedRequest)
    token = make_token(B, history=[A["stationuuid"]])
    url, state = _stream(_device_request(monkeypatch, NextCommandIssuedRequest(), token))
    assert url != B["stream_url"] and state["h"] == [A["stationuuid"], B["stationuuid"]]
    assert _stream(_device_request(monkeypatch, PreviousCommandIssuedRequest(), token))[0] == A["stream_url"]
    assert _stream(_device_request(monkeypatch, PlayCommandIssuedRequest(), token))[0] == B["stream_url"]
    assert _device_request(monkeypatch, PauseCommandIssuedRequest(), token).directives[0].object_type == "AudioPlayer.Stop"
    assert not _device_request(monkeypatch, PreviousCommandIssuedRequest(), make_token(A)).directives


def test_system_exception_gets_an_empty_answer(monkeypatch):
    from ask_sdk_model.interfaces.system import ExceptionEncounteredRequest
    assert not _device_request(monkeypatch, ExceptionEncounteredRequest()).directives


def test_play_directive_is_sent_in_alexas_field_names():
    from ask_sdk_core.serialize import DefaultSerializer
    sent = DefaultSerializer().serialize(lambda_function._play_directive(A))
    assert sent["playBehavior"] == "REPLACE_ALL"
    assert set(sent["audioItem"]["stream"]) >= {"token", "url", "offsetInMilliseconds"}


# --- what it says ---

def _full(**extra):
    return dict({"name": "Alpha", "stationuuid": "a", "country": "India", "stream_url": "https://example.com/a"}, **extra)


def test_about_uses_only_facts_fit_to_be_spoken():
    about = lambda_function.about
    assert about(_full(language="Hindi", tags="Music", state="Rajasthan")) == "It's a Hindi music station from Rajasthan."
    assert about(_full(language="English/Tamil/Hindi", state="Tamil N\u0101du")) == "It's an English and Tamil station from Tamil Nadu."
    assert about(_full(language="Urdu")) == "It's an Urdu station."
    assert about(_full(language="Pewhits", tags="General", state="NATIONAL")) == ""
    assert about(_full(language="Urdu", state="Punjab", country="Pakistan")) == "It's an Urdu station."


def test_about_names_no_other_languages_once_one_was_said():
    station = _full(language="Haryanvi/Punjabi/Hindi", state="Haryana")
    assert lambda_function.about(station, "Some Hindi radio! Here's Alpha.") == "It's a station from Haryana."


def test_about_does_not_repeat_what_was_just_said():
    station = _full(language="Hindi", tags="Devotional", state="Delhi")
    assert lambda_function.about(station, "Here's Hindi Devotional Delhi.") == ""
    assert lambda_function.about(station, "Some Hindi radio! Here's Alpha.") == "It's a devotional station from Delhi."


def _launch(token=None, locale="en-IN", hour_utc=13):
    from datetime import datetime, timezone
    from ask_sdk_model import LaunchRequest
    handler_input = _build_intent_handler_input("X", token=token)
    handler_input.request_envelope.request = LaunchRequest(locale=locale, timestamp=datetime(2026, 12, 15, hour_utc, tzinfo=timezone.utc))
    return handler_input, lambda_function.LaunchRequestHandler().handle(handler_input)


def test_greeting_follows_the_time_in_india():
    for hour, hello in ((2, "Good morning"), (8, "Good afternoon"), (13, "Good evening"), (20, "Hello there")):
        assert hello in _launch(hour_utc=hour)[1].output_speech.ssml
    assert "Hello there" in _launch(locale="en-US")[1].output_speech.ssml


def test_a_returning_listener_is_offered_the_last_station_and_yes_plays_it(monkeypatch):
    monkeypatch.setattr(lambda_function, "fetch_stations", lambda: ABC)
    handler_input, response = _launch(token=make_token(B))
    assert B["name"] in response.output_speech.ssml and B["name"] in response.reprompt.output_speech.ssml
    yes = _build_intent_handler_input("AMAZON.YesIntent", session_attributes=handler_input.attributes_manager.session_attributes,
                                      stations=ABC, monkeypatch=monkeypatch)
    assert _stream(lambda_function.YesIntentHandler().handle(yes))[0] == B["stream_url"]


def test_a_last_station_no_longer_listed_gets_the_usual_greeting(monkeypatch):
    monkeypatch.setattr(lambda_function, "fetch_stations", lambda: [])
    handler_input, response = _launch(token=make_token(B))
    assert any(name in response.output_speech.ssml for name in lambda_function.LaunchRequestHandler.FEATURED_STATIONS)


def test_going_back_and_resuming_do_not_introduce_the_station_again(monkeypatch):
    station = _full(language="Hindi", state="Delhi")
    for intent, handler, token in (
        ("AMAZON.PreviousIntent", lambda_function.GoBackIntentHandler(), make_token(B, history=["a"])),
        ("AMAZON.ResumeIntent", lambda_function.ResumeIntentHandler(), make_token(station)),
    ):
        handler_input = _build_intent_handler_input(intent, stations=[station, B], monkeypatch=monkeypatch, token=token)
        assert "Delhi" not in handler.handle(handler_input).output_speech.ssml
