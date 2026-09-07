import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import lambda_function
from lambda_function import (
    find_station, fetch_stations, find_backup_url, find_stream_url, _normalize_spoken_numbers,
    pick_random_station, find_stations_by_language, resolve_selection_index,
)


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


def test_excluded_station_never_matches_exactly():
    excluded_name = next(iter(lambda_function.EXCLUDED_STATIONS))
    stations = [{"name": excluded_name, "stream_url": "https://example.com/dead.mp3"}]
    station, options = find_station(stations, excluded_name)
    assert station is None
    assert options == []


def test_alexa_incompatible_station_never_matches_exactly():
    incompatible_name = next(iter(lambda_function.ALEXA_INCOMPATIBLE_STATIONS))
    stations = [{"name": incompatible_name, "stream_url": "https://example.com/incompatible.mp3"}]
    station, options = find_station(stations, incompatible_name)
    assert station is None
    assert options == []


def test_find_alexa_incompatible_match_exact_case_insensitive():
    incompatible_name = next(iter(lambda_function.ALEXA_INCOMPATIBLE_STATIONS))
    assert lambda_function.find_alexa_incompatible_match(incompatible_name.upper()) == incompatible_name


def test_find_alexa_incompatible_match_no_match():
    assert lambda_function.find_alexa_incompatible_match("Some Other Station") is None


def test_find_alexa_incompatible_match_empty_input():
    assert lambda_function.find_alexa_incompatible_match("") is None
    assert lambda_function.find_alexa_incompatible_match(None) is None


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


def test_find_stations_by_language_excludes_dead_stations(monkeypatch):
    excluded_name = next(iter(lambda_function.EXCLUDED_STATIONS))
    stations = [{"name": excluded_name, "language": "Hindi", "stream_url": "https://example.com/dead.mp3"}]
    assert find_stations_by_language(stations, "Hindi") == []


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


def test_pick_random_station_excludes_dead_stations():
    excluded_name = next(iter(lambda_function.EXCLUDED_STATIONS))
    stations = [
        {"name": excluded_name, "stream_url": "https://example.com/dead.mp3"},
        {"name": "Aapan Radio", "stream_url": "https://example.com/aapan.mp3"},
    ]
    # Only one live station in the list - every pick must land on it, never the dead one.
    for _ in range(20):
        assert pick_random_station(stations)["name"] == "Aapan Radio"


def test_pick_random_station_returns_none_when_nothing_available():
    excluded_name = next(iter(lambda_function.EXCLUDED_STATIONS))
    assert pick_random_station([{"name": excluded_name, "stream_url": "https://example.com/dead.mp3"}]) is None
    assert pick_random_station([]) is None


def test_find_backup_url_present():
    stations = [{"name": "AIR Malayalam", "stream_url": "https://x.example/main.mp3", "backup_url": "https://x.example/backup.mp3"}]
    assert find_backup_url(stations, "AIR Malayalam") == "https://x.example/backup.mp3"


def test_find_backup_url_absent():
    stations = [{"name": "AIR Malayalam", "stream_url": "https://x.example/main.mp3", "backup_url": ""}]
    assert find_backup_url(stations, "AIR Malayalam") is None


def test_find_backup_url_no_matching_station():
    stations = [{"name": "AIR Malayalam", "stream_url": "https://x.example/main.mp3", "backup_url": "https://x.example/backup.mp3"}]
    assert find_backup_url(stations, "Some Other Station") is None


def _build_playback_failed_handler_input(token, extra_stations=None, monkeypatch=None, error_type=None):
    """Real ask-sdk-model objects, not duck-typed fakes - catches API mismatches a hand-rolled
    stub would silently hide. AudioPlayer requests have no session, matching real device behavior."""
    from ask_sdk_core.attributes_manager import AttributesManager
    from ask_sdk_core.handler_input import HandlerInput
    from ask_sdk_model import RequestEnvelope
    from ask_sdk_model.interfaces.audioplayer import PlaybackFailedRequest, AudioPlayerState, Error

    stations = [
        {"name": "AIR Malayalam", "stream_url": "https://x.example/main.mp3", "backup_url": "https://x.example/backup.mp3"},
        {"name": "No Backup Station", "stream_url": "https://x.example/nb.mp3", "backup_url": ""},
    ] + (extra_stations or [])
    if monkeypatch is not None:
        monkeypatch.setattr(lambda_function, "fetch_stations", lambda: stations)

    request = PlaybackFailedRequest(
        current_playback_state=AudioPlayerState(token=token),
        error=Error(message="simulated failure", object_type=error_type),
    )
    envelope = RequestEnvelope(version="1.0", session=None, request=request)
    return HandlerInput(request_envelope=envelope, attributes_manager=AttributesManager(envelope))


def test_playback_failed_retries_via_backup_url(monkeypatch):
    handler_input = _build_playback_failed_handler_input("AIR Malayalam", monkeypatch=monkeypatch)
    response = lambda_function.AudioPlayerEventHandler().handle(handler_input)

    directives = response.directives
    assert directives and len(directives) == 1
    stream = directives[0].audio_item["stream"]
    assert stream["url"] == "https://x.example/backup.mp3"
    assert stream["token"] == "AIR Malayalam::backup"


def test_playback_failed_does_not_retry_a_backup_that_already_failed():
    handler_input = _build_playback_failed_handler_input("AIR Malayalam::backup")
    response = lambda_function.AudioPlayerEventHandler().handle(handler_input)

    assert not response.directives


def test_playback_failed_speaks_and_reprompts_when_backup_also_fails():
    # Regression: this used to fall through to a completely empty response - Alexa has nothing to
    # say for that, so it was silent dead air with no way to recover. The station name in the
    # message must not include the internal "::backup" retry-marker suffix.
    handler_input = _build_playback_failed_handler_input("AIR Malayalam::backup")
    response = lambda_function.AudioPlayerEventHandler().handle(handler_input)

    assert not response.directives
    assert "AIR Malayalam" in response.output_speech.ssml
    assert "::backup" not in response.output_speech.ssml
    assert response.reprompt is not None


def test_playback_failed_no_directive_when_station_has_no_backup(monkeypatch):
    handler_input = _build_playback_failed_handler_input("No Backup Station", monkeypatch=monkeypatch)
    response = lambda_function.AudioPlayerEventHandler().handle(handler_input)

    assert not response.directives


def test_playback_failed_speaks_and_reprompts_when_station_has_no_backup(monkeypatch):
    handler_input = _build_playback_failed_handler_input("No Backup Station", monkeypatch=monkeypatch)
    response = lambda_function.AudioPlayerEventHandler().handle(handler_input)

    assert "No Backup Station" in response.output_speech.ssml
    assert response.reprompt is not None


def test_playback_failed_empty_response_when_token_is_blank(monkeypatch):
    # No current_playback_state.token at all - nothing to name in a message, so this stays the
    # original silent no-op rather than speaking an empty/broken sentence.
    handler_input = _build_playback_failed_handler_input("", monkeypatch=monkeypatch)
    response = lambda_function.AudioPlayerEventHandler().handle(handler_input)

    assert not response.directives
    assert response.output_speech is None


def _build_intent_handler_input(intent_name, session_attributes=None, stations=None, monkeypatch=None, slots=None):
    """Real ask-sdk-model Session/IntentRequest objects, matching the pattern already used above
    for AudioPlayer requests - catches real API mismatches a duck-typed stub would hide."""
    from ask_sdk_core.attributes_manager import AttributesManager
    from ask_sdk_core.handler_input import HandlerInput
    from ask_sdk_model import RequestEnvelope, Session, IntentRequest, Intent

    if monkeypatch is not None:
        monkeypatch.setattr(lambda_function, "fetch_stations", lambda: stations or [])

    session = Session(new=False, session_id="test-session", attributes=dict(session_attributes or {}))
    request = IntentRequest(intent=Intent(name=intent_name, slots=slots))
    envelope = RequestEnvelope(version="1.0", session=session, request=request)
    return HandlerInput(request_envelope=envelope, attributes_manager=AttributesManager(envelope))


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
    stream = directives[0].audio_item["stream"]
    assert stream["url"] == "https://x.example/vb.mp3"
    assert stream["token"] == "Vividh Bharati"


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


# --- find_stream_url ---

def test_find_stream_url_present():
    stations = [{"name": "AIR Malayalam", "stream_url": "https://x.example/main.mp3"}]
    assert find_stream_url(stations, "AIR Malayalam") == "https://x.example/main.mp3"


def test_find_stream_url_no_matching_station():
    stations = [{"name": "AIR Malayalam", "stream_url": "https://x.example/main.mp3"}]
    assert find_stream_url(stations, "Some Other Station") is None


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


# --- AudioPlayer.PlaybackFailed: transient same-URL retry before backup ---

def test_playback_failed_transient_error_retries_same_url_before_backup(monkeypatch):
    handler_input = _build_playback_failed_handler_input(
        "AIR Malayalam", monkeypatch=monkeypatch, error_type="MEDIA_ERROR_SERVICE_UNAVAILABLE"
    )
    response = lambda_function.AudioPlayerEventHandler().handle(handler_input)

    directives = response.directives
    assert directives and len(directives) == 1
    stream = directives[0].audio_item["stream"]
    assert stream["url"] == "https://x.example/main.mp3"  # same URL, not the backup
    assert stream["token"] == "AIR Malayalam::retry"


def test_playback_failed_non_transient_error_skips_retry_goes_straight_to_backup(monkeypatch):
    handler_input = _build_playback_failed_handler_input(
        "AIR Malayalam", monkeypatch=monkeypatch, error_type="MEDIA_ERROR_INVALID_REQUEST"
    )
    response = lambda_function.AudioPlayerEventHandler().handle(handler_input)

    directives = response.directives
    assert directives and len(directives) == 1
    stream = directives[0].audio_item["stream"]
    assert stream["url"] == "https://x.example/backup.mp3"
    assert stream["token"] == "AIR Malayalam::backup"


def test_playback_failed_retry_attempt_failing_falls_to_backup(monkeypatch):
    # The retry itself just failed (token already carries "::retry") - next is the backup_url,
    # not a second same-URL retry (that would let a persistently broken stream loop forever).
    handler_input = _build_playback_failed_handler_input(
        "AIR Malayalam::retry", monkeypatch=monkeypatch, error_type="MEDIA_ERROR_SERVICE_UNAVAILABLE"
    )
    response = lambda_function.AudioPlayerEventHandler().handle(handler_input)

    directives = response.directives
    assert directives and len(directives) == 1
    stream = directives[0].audio_item["stream"]
    assert stream["url"] == "https://x.example/backup.mp3"
    assert stream["token"] == "AIR Malayalam::backup"


def test_playback_failed_retry_attempt_failing_with_no_backup_gives_up(monkeypatch):
    handler_input = _build_playback_failed_handler_input(
        "No Backup Station::retry", monkeypatch=monkeypatch, error_type="MEDIA_ERROR_SERVICE_UNAVAILABLE"
    )
    response = lambda_function.AudioPlayerEventHandler().handle(handler_input)

    assert not response.directives
    assert "No Backup Station" in response.output_speech.ssml
    assert "::retry" not in response.output_speech.ssml


def test_playback_failed_backup_attempt_never_retries_again_even_if_transient(monkeypatch):
    # Strict ordering guarantee: once a backup_url attempt itself fails, that's the end of the
    # line - never a third attempt, regardless of what error type comes back.
    handler_input = _build_playback_failed_handler_input(
        "AIR Malayalam::backup", monkeypatch=monkeypatch, error_type="MEDIA_ERROR_SERVICE_UNAVAILABLE"
    )
    response = lambda_function.AudioPlayerEventHandler().handle(handler_input)

    assert not response.directives
    assert "AIR Malayalam" in response.output_speech.ssml


def test_playback_failed_transient_error_but_station_unknown_falls_through_to_backup_check(monkeypatch):
    # find_stream_url() has nothing to retry with (station isn't in the catalog at all) - must
    # not crash, should fall through to the backup_url check same as any other case.
    handler_input = _build_playback_failed_handler_input(
        "Totally Unknown Station", monkeypatch=monkeypatch, error_type="MEDIA_ERROR_UNKNOWN"
    )
    response = lambda_function.AudioPlayerEventHandler().handle(handler_input)

    assert not response.directives
    assert "Totally Unknown Station" in response.output_speech.ssml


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
    stream = directives[0].audio_item["stream"]
    assert stream["url"] == "https://example.com/b.mp3"
    assert stream["token"] == "Radio Mirchi Mumbai"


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
    stream = directives[0].audio_item["stream"]
    assert stream["url"] == "https://example.com/a.mp3"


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


# --- WhatIsPlayingIntent ---

def test_what_is_playing_intent_speaks_current_station(monkeypatch):
    handler_input = _build_intent_handler_input(
        "WhatIsPlayingIntent",
        session_attributes={"last_station_name": "Vividh Bharati"},
        stations=[],
        monkeypatch=monkeypatch,
    )
    response = lambda_function.WhatIsPlayingIntentHandler().handle(handler_input)

    assert not response.directives
    assert "Vividh Bharati" in response.output_speech.ssml


def test_what_is_playing_intent_with_nothing_playing(monkeypatch):
    handler_input = _build_intent_handler_input(
        "WhatIsPlayingIntent", stations=[], monkeypatch=monkeypatch
    )
    response = lambda_function.WhatIsPlayingIntentHandler().handle(handler_input)

    assert not response.directives


# --- AnotherStationIntent ---

LANGUAGE_POOL_STATIONS = [
    {"name": "Hindi Station A", "language": "Hindi", "stream_url": "https://example.com/a.mp3"},
    {"name": "Hindi Station B", "language": "Hindi", "stream_url": "https://example.com/b.mp3"},
    {"name": "Tamil Station C", "language": "Tamil", "stream_url": "https://example.com/c.mp3"},
]


def test_another_station_intent_prefers_last_language_pool(monkeypatch):
    handler_input = _build_intent_handler_input(
        "AnotherStationIntent",
        session_attributes={"last_station_name": "Hindi Station A", "last_language": "Hindi"},
        stations=LANGUAGE_POOL_STATIONS,
        monkeypatch=monkeypatch,
    )
    response = lambda_function.AnotherStationIntentHandler().handle(handler_input)

    directives = response.directives
    stream = directives[0].audio_item["stream"]
    assert stream["token"] == "Hindi Station B"  # the only other Hindi station, never the current one
    assert handler_input.attributes_manager.session_attributes.get("last_language") == "Hindi"


def test_another_station_intent_falls_back_to_random_without_a_language(monkeypatch):
    handler_input = _build_intent_handler_input(
        "AnotherStationIntent",
        session_attributes={"last_station_name": "Hindi Station A"},
        stations=LANGUAGE_POOL_STATIONS,
        monkeypatch=monkeypatch,
    )
    response = lambda_function.AnotherStationIntentHandler().handle(handler_input)

    directives = response.directives
    stream = directives[0].audio_item["stream"]
    assert stream["token"] != "Hindi Station A"


def test_another_station_intent_falls_back_when_language_pool_exhausted(monkeypatch):
    # last_language is Tamil but there's only the one Tamil station (the current one) - must fall
    # back to the full catalog rather than getting stuck with nothing to offer.
    handler_input = _build_intent_handler_input(
        "AnotherStationIntent",
        session_attributes={"last_station_name": "Tamil Station C", "last_language": "Tamil"},
        stations=LANGUAGE_POOL_STATIONS,
        monkeypatch=monkeypatch,
    )
    response = lambda_function.AnotherStationIntentHandler().handle(handler_input)

    directives = response.directives
    assert directives and len(directives) == 1
    stream = directives[0].audio_item["stream"]
    assert stream["token"] != "Tamil Station C"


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


def test_go_back_intent_plays_previous_station(monkeypatch):
    history = [{"name": "Old Station", "stream_url": "https://example.com/old.mp3"}]
    handler_input = _build_intent_handler_input(
        "GoBackIntent",
        session_attributes={"last_station_name": "Current Station", "last_stream_url": "https://example.com/cur.mp3", "station_history": history},
        stations=[],
        monkeypatch=monkeypatch,
    )
    response = lambda_function.GoBackIntentHandler().handle(handler_input)

    directives = response.directives
    assert directives and len(directives) == 1
    stream = directives[0].audio_item["stream"]
    assert stream["url"] == "https://example.com/old.mp3"
    assert stream["token"] == "Old Station"


def test_amazon_previous_intent_routed_to_go_back_handler():
    assert lambda_function.GoBackIntentHandler().can_handle(
        _build_intent_handler_input("AMAZON.PreviousIntent", stations=[])
    )


# --- _play_response session bookkeeping (history stack, language tracking, pending_options clear) ---

def test_play_response_pushes_previous_station_onto_history(monkeypatch):
    handler_input = _build_intent_handler_input("PlayStationIntent", stations=[], monkeypatch=monkeypatch)

    lambda_function._play_response(handler_input, {"name": "A", "stream_url": "urlA"}, "playing A")
    lambda_function._play_response(handler_input, {"name": "B", "stream_url": "urlB"}, "playing B")

    session_attr = handler_input.attributes_manager.session_attributes
    assert session_attr["last_station_name"] == "B"
    assert session_attr["station_history"] == [{"name": "A", "stream_url": "urlA"}]


def test_play_response_clears_pending_options_and_sets_language(monkeypatch):
    handler_input = _build_intent_handler_input(
        "PlayStationIntent",
        session_attributes={"pending_options": [{"name": "Stale", "stream_url": "x"}]},
        stations=[],
        monkeypatch=monkeypatch,
    )

    lambda_function._play_response(handler_input, {"name": "A", "stream_url": "urlA"}, "playing A", language="Hindi")

    session_attr = handler_input.attributes_manager.session_attributes
    assert session_attr["pending_options"] is None
    assert session_attr["last_language"] == "Hindi"


def test_play_response_clears_language_when_not_passed(monkeypatch):
    handler_input = _build_intent_handler_input(
        "PlayStationIntent",
        session_attributes={"last_language": "Hindi"},
        stations=[],
        monkeypatch=monkeypatch,
    )

    lambda_function._play_response(handler_input, {"name": "A", "stream_url": "urlA"}, "playing A")

    assert handler_input.attributes_manager.session_attributes["last_language"] is None
