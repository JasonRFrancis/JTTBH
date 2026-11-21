"""
Unit tests: trip planner
========================
Why this matters:

* The calendar must show whole Sunday-first weeks that include every trip day.
  If it dropped a day, nobody could add events on it.
* An event that starts outside the trip would be saved but never shown, so it
  must be rejected. An event that ends before it starts is a typo to catch.
* Preference strength is a 0-10 scale. Anything a hand-crafted POST sends has
  to be clamped, or the comparison table means nothing.
* "Asheville, North Carolina" must pick the North Carolina match, not whatever
  the geocoder ranks first. Otherwise weather and map links are for the wrong place.
* Weather requests outside Open-Meteo's served range return an error, so the
  window is clamped (and skipped entirely when the trip is too far out).

Pure functions only; no database or network.

Run: pytest test/test_trip.py -v
"""

from datetime import date, datetime

from app.routes.trip import (
    calendar_weeks,
    forecast_window,
    parse_event_form,
    parse_response_form,
    parse_weather,
    pick_place,
)

TRIP = {'start': date(2026, 11, 25), 'end': date(2026, 11, 29)}  # Wed..Sun


def test_weeks_are_sunday_first_and_cover_every_trip_day():
    weeks = calendar_weeks(TRIP['start'], TRIP['end'])
    assert weeks[0][0] == date(2026, 11, 22)              # Sunday before
    assert weeks[-1][-1] == date(2026, 12, 5)             # Sun the 29th starts week 2
    days = [d for w in weeks for d in w]
    assert all(d in days for d in (date(2026, 11, 25), date(2026, 11, 29)))
    assert all(len(w) == 7 for w in weeks)


def test_event_must_start_inside_trip_and_not_end_before_start():
    ok, err = parse_event_form({'title': 'Hike', 'start': '2026-11-26T09:00',
                                'end': '2026-11-26T11:00', 'location': ''}, TRIP)
    assert err is None and ok['start'] == datetime(2026, 11, 26, 9) and ok['location'] is None
    _, err = parse_event_form({'title': 'Early', 'start': '2026-11-24T09:00',
                               'end': '2026-11-24T10:00'}, TRIP)
    assert err
    _, err = parse_event_form({'title': 'Backwards', 'start': '2026-11-26T09:00',
                               'end': '2026-11-26T08:00'}, TRIP)
    assert err
    _, err = parse_event_form({'title': '  ', 'start': '2026-11-26T09:00',
                               'end': '2026-11-26T10:00'}, TRIP)
    assert err


def test_strength_is_clamped_and_attendance_is_yes_no_or_undecided():
    assert parse_response_form({'strength': '42', 'attending': '1'}) == \
        {'attending': 1, 'strength': 10, 'preference': None}
    assert parse_response_form({'strength': '-3', 'attending': '0'})['strength'] == 0
    assert parse_response_form({'strength': 'abc'})['strength'] == 0
    assert parse_response_form({'attending': 'maybe'})['attending'] is None


def test_place_qualifier_picks_matching_region():
    results = [{'name': 'Asheville', 'admin1': 'Ohio', 'country': 'United States'},
               {'name': 'Asheville', 'admin1': 'North Carolina', 'country': 'United States'}]
    assert pick_place(results, ' North Carolina')['admin1'] == 'North Carolina'
    assert pick_place(results, '')['admin1'] == 'Ohio'          # no qualifier: top result
    assert pick_place(results, 'Atlantis')['admin1'] == 'Ohio'  # no match: top result
    assert pick_place([], 'x') is None


def test_forecast_window_clamps_or_skips():
    today = date(2026, 11, 21)
    assert forecast_window(TRIP['start'], TRIP['end'], today) == (TRIP['start'], TRIP['end'])
    assert forecast_window(date(2026, 12, 20), date(2026, 12, 30), today) is None
    assert forecast_window(date(2026, 11, 30), date(2026, 12, 30), today) == \
        (date(2026, 11, 30), date(2026, 12, 6))


def test_parse_weather_groups_hours_under_their_day():
    data = {
        'daily': {'time': ['2026-11-25'], 'weather_code': [61], 'temperature_2m_max': [55.0],
                  'temperature_2m_min': [40.0], 'precipitation_probability_max': [80]},
        'hourly': {'time': ['2026-11-25T09:00', '2026-11-26T00:00'], 'temperature_2m': [45.0, 41.0],
                   'weather_code': [0, 3], 'precipitation_probability': [10, 20]},
    }
    day = parse_weather(data)[date(2026, 11, 25)]
    assert day['label'] == 'Light rain' and day['hi'] == 55.0
    assert [h['temp'] for h in day['hours']] == [45.0]   # the 26th's hour is not attached


def test_linkify_links_urls_but_never_passes_html_through():
    # Descriptions come from token-link visitors: markup must be escaped, URLs clickable.
    from app.routes.trip import linkify
    out = str(linkify('Cabin: https://airbnb.com/rooms/1?a=1&b=2. <script>x</script>\nSee (https://x.com)'))
    assert '<a href="https://airbnb.com/rooms/1?a=1&amp;b=2" target="_blank" rel="noopener">' in out
    assert 'rooms/1?a=1&amp;b=2</a>. ' in out          # trailing period not part of the link
    assert '<script>' not in out and '&lt;script&gt;' in out
    assert '<br>' in out and '(<a href="https://x.com"' in out and '</a>)' in out
    assert '<a' not in str(linkify('javascript:alert(1)'))
    assert str(linkify(None)) == ''
