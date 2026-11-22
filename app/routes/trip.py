"""
JTTBH Trip Routes
=================
Plan a trip with other people.  The owner sets up a trip (dates, location,
title, description, participants).  Each participant gets a secret link that
skips login.  On that page they add events to a weekly calendar, say whether
they're going, and give a preference with a 0-10 strength.

Owner (login + PERM_TRIP):
GET  /<username>/trip/                                         list trips + create form
POST /<username>/trip/create/post
GET  /<username>/trip/edit/<tripID>                            edit trip, participant links, events
POST /<username>/trip/update/post/<tripID>
POST /<username>/trip/participant/create/post/<tripID>
POST /<username>/trip/participant/delete/post/<tripID>/<participantID>
POST /<username>/trip/event/delete/post/<tripID>/<eventID>

Participant (no login; the token is the credential):
GET  /<username>/trip/go/<token>                               greeting + calendar
POST /<username>/trip/go/<token>/event/create/post
POST /<username>/trip/go/<token>/event/update/post/<eventID>   creator only
POST /<username>/trip/go/<token>/event/delete/post/<eventID>   creator only
POST /<username>/trip/go/<token>/response/update/post/<eventID>

Location is stored as resolved name + latitude/longitude + IANA timezone
(geocoded with Open-Meteo, no API key).  Lat/lng gives Google Maps links and
the weather forecast (Open-Meteo, ~16 days ahead).  Event times are local to
the trip's timezone and stored as naive DATETIMEs.

Storage: trip, trip_event, trip_response are insert-only (latest row wins;
title NULL = deleted).  trip_participant is direct INSERT/DELETE.
"""

import re
import secrets
import time
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta

import requests
from markupsafe import Markup, escape
from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from app.services.database import db_manager
from app.services.decorators import (
    PERM_TRIP,
    login_required,
    permission_required_read,
    permission_required_write,
)
from app.services.timezone_utils import today_for_tz

trip_bp = Blueprint('trip', __name__)

GEOCODE_URL = 'https://geocoding-api.open-meteo.com/v1/search'
FORECAST_URL = 'https://api.open-meteo.com/v1/forecast'

# WMO weather codes -> (icon, label)
_WMO = {
    0: ('☀️', 'Clear'), 1: ('🌤️', 'Mostly clear'), 2: ('⛅', 'Partly cloudy'),
    3: ('☁️', 'Overcast'), 45: ('🌫️', 'Fog'), 48: ('🌫️', 'Freezing fog'),
    51: ('🌦️', 'Light drizzle'), 53: ('🌦️', 'Drizzle'), 55: ('🌦️', 'Heavy drizzle'),
    56: ('🌧️', 'Freezing drizzle'), 57: ('🌧️', 'Freezing drizzle'),
    61: ('🌧️', 'Light rain'), 63: ('🌧️', 'Rain'), 65: ('🌧️', 'Heavy rain'),
    66: ('🌧️', 'Freezing rain'), 67: ('🌧️', 'Freezing rain'),
    71: ('🌨️', 'Light snow'), 73: ('🌨️', 'Snow'), 75: ('🌨️', 'Heavy snow'), 77: ('🌨️', 'Snow grains'),
    80: ('🌦️', 'Showers'), 81: ('🌦️', 'Showers'), 82: ('⛈️', 'Violent showers'),
    85: ('🌨️', 'Snow showers'), 86: ('🌨️', 'Snow showers'),
    95: ('⛈️', 'Thunderstorm'), 96: ('⛈️', 'Thunderstorm, hail'), 99: ('⛈️', 'Thunderstorm, hail'),
}


# ---------------------------------------------------------------------------
# Pure helpers (tested in test/test_trip.py)
# ---------------------------------------------------------------------------

def calendar_weeks(start: date, end: date) -> list[list[date]]:
    """Sunday-first weeks covering start..end inclusive."""
    day = start - timedelta(days=(start.weekday() + 1) % 7)
    weeks = []
    while day <= end:
        weeks.append([day + timedelta(days=i) for i in range(7)])
        day += timedelta(days=7)
    return weeks


def pick_place(results: list[dict], qualifier: str) -> dict | None:
    """First geocoder result whose region/country words contain every qualifier word."""
    words = set(re.findall(r'\w+', qualifier.lower()))
    for r in results:
        hay = ' '.join(str(r.get(k) or '') for k in ('admin1', 'admin2', 'country', 'country_code'))
        if words <= set(re.findall(r'\w+', hay.lower())):
            return r
    return results[0] if results else None


def forecast_window(start: date, end: date, today: date) -> tuple[date, date] | None:
    """Clamp the trip to the range Open-Meteo's forecast endpoint serves."""
    s, e = max(start, today - timedelta(days=90)), min(end, today + timedelta(days=15))
    return (s, e) if s <= e else None


def parse_weather(data: dict) -> dict[date, dict]:
    """Open-Meteo forecast JSON -> {date: {icon, label, hi, lo, rain, hours: [...]}}."""
    days = {}
    d = data['daily']
    for i, iso in enumerate(d['time']):
        icon, label = _WMO.get(d['weather_code'][i], ('', ''))
        days[date.fromisoformat(iso)] = {
            'icon': icon, 'label': label,
            'hi': d['temperature_2m_max'][i], 'lo': d['temperature_2m_min'][i],
            'rain': d['precipitation_probability_max'][i], 'hours': [],
        }
    h = data.get('hourly') or {}
    for i, iso in enumerate(h.get('time', [])):
        ts = datetime.fromisoformat(iso)
        if ts.date() in days and h['temperature_2m'][i] is not None:
            icon, label = _WMO.get(h['weather_code'][i], ('', ''))
            days[ts.date()]['hours'].append({
                'time': ts, 'icon': icon, 'label': label,
                'temp': h['temperature_2m'][i], 'rain': h['precipitation_probability'][i],
            })
    return days


def parse_event_form(form, trip: dict) -> tuple[dict | None, str | None]:
    """Validate an event form against the trip's dates. Returns (values, error)."""
    title = form.get('title', '').strip()
    if not title:
        return None, 'Event title is required.'
    try:
        start = datetime.fromisoformat(form.get('start', ''))
        end = datetime.fromisoformat(form.get('end', ''))
    except ValueError:
        return None, 'Start and end times are required.'
    if end < start:
        return None, 'Event ends before it starts.'
    if not trip['start'] <= start.date() <= trip['end']:
        return None, f'Event must start between {trip["start"]} and {trip["end"]}.'
    return {
        'title': title[:255], 'start': start, 'end': end,
        'description': form.get('description', '').strip() or None,
        'location': form.get('location', '').strip()[:255] or None,
    }, None


URL_RE = re.compile(r'https?://[^\s<>"\']+')


@trip_bp.app_template_filter('linkify')
def linkify(text: str | None) -> Markup:
    """Escape text, turn bare http(s) URLs into links, keep line breaks.

    Used instead of the site `markdown` filter because participant text comes
    from token-link visitors, and `markdown` passes raw HTML through.
    """
    text = (text or '').replace('\r\n', '\n')
    out, pos = [], 0
    for m in URL_RE.finditer(text):
        url = m.group().rstrip('.,;:!?')       # trailing punctuation ends the sentence
        if url.endswith(')') and '(' not in url:
            url = url[:-1]                     # "(see https://x.com)"
        out += [escape(text[pos:m.start()]),
                Markup('<a href="{0}" target="_blank" rel="noopener">{0}</a>').format(url)]
        pos = m.start() + len(url)
    out.append(escape(text[pos:]))
    return Markup('<br>\n').join(Markup('').join(out).split('\n'))


def parse_response_form(form) -> dict:
    try:
        strength = min(10, max(0, int(form.get('strength', 0))))
    except ValueError:
        strength = 0
    return {
        'attending': {'1': 1, '0': 0}.get(form.get('attending')),
        'strength': strength,
        'preference': form.get('preference', '').strip() or None,
    }


# ---------------------------------------------------------------------------
# External services
# ---------------------------------------------------------------------------

def geocode(query: str) -> dict | None:
    """'Asheville, North Carolina' -> {location_name, latitude, longitude, timezone} or None."""
    name, _, qualifier = query.partition(',')
    r = requests.get(GEOCODE_URL, params={'name': name.strip(), 'count': 10}, timeout=10)
    r.raise_for_status()
    place = pick_place(r.json().get('results') or [], qualifier)
    if not place:
        return None
    return {
        'location_name': ', '.join(p for p in (place['name'], place.get('admin1'), place.get('country')) if p),
        'latitude': place['latitude'], 'longitude': place['longitude'],
        'timezone': place.get('timezone') or 'UTC',
    }


# ponytail: per-process dict with 30-min TTL; fine for a handful of viewers.
_weather_cache: dict = {}


def get_weather(trip: dict) -> dict[date, dict]:
    """Daily + hourly forecast for the trip days the API covers; {} if none or on failure."""
    window = forecast_window(trip['start'], trip['end'], today_for_tz(trip['timezone']))
    if not window:
        return {}
    key = (trip['latitude'], trip['longitude'], trip['timezone'], window)
    hit = _weather_cache.get(key)
    if hit and time.time() - hit[0] < 1800:
        return hit[1]
    try:
        r = requests.get(FORECAST_URL, timeout=10, params={
            'latitude': trip['latitude'], 'longitude': trip['longitude'],
            'timezone': trip['timezone'], 'temperature_unit': 'fahrenheit',
            'start_date': window[0].isoformat(), 'end_date': window[1].isoformat(),
            'daily': 'weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max',
            'hourly': 'temperature_2m,weather_code,precipitation_probability',
        })
        r.raise_for_status()
        data = parse_weather(r.json())
    except (requests.RequestException, ValueError, KeyError, TypeError):
        current_app.logger.warning('Trip weather fetch failed for %s', trip['tripID'], exc_info=True)
        return {}
    _weather_cache[key] = (time.time(), data)
    return data


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

_TRIP_SQL = """
    SELECT t.tripID, t.userID, t.title, t.description, t.start, t.end,
           t.location_name, t.latitude, t.longitude, t.timezone
    FROM trip t
    WHERE t.userID = %s
      AND t.id = (SELECT MAX(t2.id) FROM trip t2 WHERE t2.tripID = t.tripID)
      AND t.title IS NOT NULL
"""


def _user_id_for(username: str) -> str:
    row = db_manager.execute_one('SELECT userID FROM `user` WHERE username = %s', (username,))
    if not row:
        abort(404)
    return row['userID']


def _trip(trip_id: str, user_id: str) -> dict:
    row = db_manager.execute_one(_TRIP_SQL + ' AND t.tripID = %s', (user_id, trip_id))
    if not row:
        abort(404)
    return row


def _save_trip(trip_id: str, user_id: str, v: dict) -> None:
    db_manager.execute_insert(
        'INSERT INTO trip (tripID, userID, title, description, start, end, location_name, '
        'latitude, longitude, timezone, created, created_by) '
        'VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)',
        (trip_id, user_id, v['title'], v['description'], v['start'], v['end'], v['location_name'],
         v['latitude'], v['longitude'], v['timezone'], datetime.now(), session['user_id']))


def _participants(trip_id: str) -> list[dict]:
    return db_manager.execute_query(
        'SELECT participantID, name, token FROM trip_participant WHERE tripID = %s ORDER BY id',
        (trip_id,))


def _add_participants(trip_id: str, text: str) -> int:
    names = [n.strip()[:100] for n in text.splitlines() if n.strip()]
    for name in names:
        db_manager.execute_insert(
            'INSERT INTO trip_participant (participantID, tripID, name, token, created) '
            'VALUES (%s, %s, %s, %s, %s)',
            (str(uuid.uuid4()), trip_id, name, secrets.token_urlsafe(16), datetime.now()))
    return len(names)


def _events(trip_id: str) -> list[dict]:
    return db_manager.execute_query(
        """
        SELECT e.eventID, e.participantID, e.start, e.end, e.title, e.description, e.location,
               p.name AS creator
        FROM trip_event e
        LEFT JOIN trip_participant p ON p.participantID = e.participantID
        WHERE e.tripID = %s
          AND e.id = (SELECT MAX(e2.id) FROM trip_event e2 WHERE e2.eventID = e.eventID)
          AND e.title IS NOT NULL
        ORDER BY e.start, e.end, e.id
        """, (trip_id,))


def _event(trip_id: str, event_id: str) -> dict:
    for e in _events(trip_id):
        if e['eventID'] == event_id:
            return e
    abort(404)


def _save_event(event_id: str, trip_id: str, creator_id: str, v: dict | None, by: str) -> None:
    """Insert a new version of an event; v=None writes the delete sentinel."""
    v = v or {'title': None, 'description': None, 'location': None,
              'start': datetime.now(), 'end': datetime.now()}
    db_manager.execute_insert(
        'INSERT INTO trip_event (eventID, tripID, participantID, start, end, title, description, '
        'location, created, created_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)',
        (event_id, trip_id, creator_id, v['start'], v['end'], v['title'], v['description'],
         v['location'], datetime.now(), by))


def _responses(trip_id: str) -> list[dict]:
    """Latest response per (event, participant), strongest preference first."""
    return db_manager.execute_query(
        """
        SELECT r.eventID, r.participantID, r.attending, r.strength, r.preference, p.name
        FROM trip_response r
        JOIN trip_participant p ON p.participantID = r.participantID
        WHERE p.tripID = %s
          AND r.id = (SELECT MAX(r2.id) FROM trip_response r2
                      WHERE r2.eventID = r.eventID AND r2.participantID = r.participantID)
        ORDER BY r.strength DESC, p.name
        """, (trip_id,))


def _guest(username: str, token: str) -> tuple[dict, dict]:
    """Resolve a participant link to (participant, trip) or 404."""
    me = db_manager.execute_one(
        'SELECT participantID, tripID, name FROM trip_participant WHERE token = %s', (token,))
    if not me:
        abort(404)
    return me, _trip(me['tripID'], _user_id_for(username))


def _trip_form(current: dict | None) -> tuple[dict | None, str | None]:
    """Validate the owner's trip form; re-geocode only when the location text changed."""
    f = request.form
    title = f.get('title', '').strip()
    if not title:
        return None, 'Title is required.'
    try:
        start, end = date.fromisoformat(f.get('start', '')), date.fromisoformat(f.get('end', ''))
    except ValueError:
        return None, 'Start and end dates are required.'
    if end < start:
        return None, 'End date is before start date.'
    v = {'title': title[:255], 'description': f.get('description', '').strip() or None,
         'start': start, 'end': end}
    location = f.get('location', '').strip()
    if current and location == current['location_name']:
        v.update({k: current[k] for k in ('location_name', 'latitude', 'longitude', 'timezone')})
        return v, None
    if not location:
        return None, 'Location is required.'
    try:
        place = geocode(location)
    except (requests.RequestException, ValueError) as e:
        return None, f'Location lookup failed: {e}'
    if not place:
        return None, f'Could not find "{location}". Try just the city name, or "City, Country".'
    v.update(place)
    return v, None


# ---------------------------------------------------------------------------
# Owner views
# ---------------------------------------------------------------------------

@trip_bp.route('/')
@login_required
@permission_required_read(PERM_TRIP)
def index(username: str):
    trips = db_manager.execute_query(_TRIP_SQL + ' ORDER BY t.start DESC', (_user_id_for(username),))
    return render_template('trip_index.html', username=username, trips=trips)


@trip_bp.route('/create/post', methods=['POST'])
@login_required
@permission_required_read(PERM_TRIP)
@permission_required_write(PERM_TRIP)
def create(username: str):
    v, error = _trip_form(None)
    if error:
        flash(error, 'error')
        return redirect(url_for('trip.index', username=username))
    trip_id = str(uuid.uuid4())
    _save_trip(trip_id, _user_id_for(username), v)
    n = _add_participants(trip_id, request.form.get('participants', ''))
    flash(f'Trip created with {n} participant link(s). Location: {v["location_name"]}.', 'success')
    return redirect(url_for('trip.edit', username=username, trip_id=trip_id))


@trip_bp.route('/edit/<trip_id>')
@login_required
@permission_required_read(PERM_TRIP)
def edit(username: str, trip_id: str):
    trip = _trip(trip_id, _user_id_for(username))
    return render_template('trip_edit.html', username=username, trip=trip,
                           participants=_participants(trip_id), events=_events(trip_id))


@trip_bp.route('/update/post/<trip_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_TRIP)
@permission_required_write(PERM_TRIP)
def update(username: str, trip_id: str):
    user_id = _user_id_for(username)
    v, error = _trip_form(_trip(trip_id, user_id))
    if error:
        flash(error, 'error')
    else:
        _save_trip(trip_id, user_id, v)
        flash(f'Trip saved. Location: {v["location_name"]}.', 'success')
    return redirect(url_for('trip.edit', username=username, trip_id=trip_id))


@trip_bp.route('/participant/create/post/<trip_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_TRIP)
@permission_required_write(PERM_TRIP)
def participant_create(username: str, trip_id: str):
    _trip(trip_id, _user_id_for(username))
    n = _add_participants(trip_id, request.form.get('participants', ''))
    flash(f'Added {n} participant link(s).', 'success' if n else 'warning')
    return redirect(url_for('trip.edit', username=username, trip_id=trip_id))


@trip_bp.route('/participant/delete/post/<trip_id>/<participant_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_TRIP)
@permission_required_write(PERM_TRIP)
def participant_delete(username: str, trip_id: str, participant_id: str):
    _trip(trip_id, _user_id_for(username))
    n = db_manager.execute_update(
        'DELETE FROM trip_participant WHERE tripID = %s AND participantID = %s',
        (trip_id, participant_id))
    flash('Participant removed; their link no longer works.' if n else 'Participant not found.',
          'success' if n else 'error')
    return redirect(url_for('trip.edit', username=username, trip_id=trip_id))


@trip_bp.route('/event/delete/post/<trip_id>/<event_id>', methods=['POST'])
@login_required
@permission_required_read(PERM_TRIP)
@permission_required_write(PERM_TRIP)
def event_delete(username: str, trip_id: str, event_id: str):
    user_id = _user_id_for(username)
    _trip(trip_id, user_id)
    e = _event(trip_id, event_id)
    _save_event(event_id, trip_id, e['participantID'], None, user_id)
    flash(f'Deleted "{e["title"]}".', 'success')
    return redirect(url_for('trip.edit', username=username, trip_id=trip_id))


# ---------------------------------------------------------------------------
# Participant views (token instead of login)
# ---------------------------------------------------------------------------

def _back(username: str, token: str, event: str | None = None,
          anchor: str = 'events', add: str | None = None):
    """Back to the page, keeping the day filter the form was posted from."""
    return redirect(url_for('trip.view', username=username, token=token,
                            day=request.form.get('day') or None, event=event, add=add,
                            _anchor=anchor))


def _arg_date(name: str) -> date | None:
    try:
        return date.fromisoformat(request.args.get(name, ''))
    except ValueError:
        return None


@trip_bp.route('/go/<token>')
def view(username: str, token: str):
    me, trip = _guest(username, token)
    events, weather = _events(trip['tripID']), get_weather(trip)

    responses = defaultdict(list)
    for r in _responses(trip['tripID']):
        responses[r['eventID']].append(r)
    by_day = defaultdict(list)
    for e in events:
        e['responses'] = responses[e['eventID']]
        e['mine'] = next((r for r in e['responses'] if r['participantID'] == me['participantID']), None)
        e['others'] = [r for r in e['responses'] if r['participantID'] != me['participantID']]
        e['going'] = sum(1 for r in e['responses'] if r['attending'] == 1)
        by_day[e['start'].date()].append(e)  # ponytail: multi-day events show on their start day only

    weeks = [[{'date': d, 'in_trip': trip['start'] <= d <= trip['end'],
               'events': by_day.get(d, []), 'weather': weather.get(d)} for d in week]
             for week in calendar_weeks(trip['start'], trip['end'])]

    # ?day= and ?event= filter the list below the calendar; ?add= opens the add-event form.
    sel_day, sel_event, add_day = _arg_date('day'), request.args.get('event'), _arg_date('add')
    if add_day and not trip['start'] <= add_day <= trip['end']:
        add_day = None
    listed = [e for e in events
              if (not sel_event or e['eventID'] == sel_event)
              and (not sel_day or e['start'].date() == sel_day)]
    return render_template('trip_view.html', username=username, token=token, me=me, trip=trip,
                           weeks=weeks, has_weather=bool(weather), add_day=add_day,
                           sel_day=sel_day, sel_event=sel_event, listed=listed)


@trip_bp.route('/go/<token>/event/create/post', methods=['POST'])
def event_create(username: str, token: str):
    me, trip = _guest(username, token)
    v, error = parse_event_form(request.form, trip)
    if error:
        flash(error, 'error')
        return _back(username, token, add=request.form.get('add'), anchor='add-event')
    event_id = str(uuid.uuid4())
    _save_event(event_id, trip['tripID'], me['participantID'], v, me['participantID'])
    flash(f'Added "{v["title"]}".', 'success')
    return _back(username, token, event=event_id)


def _own_event(me: dict, trip: dict, event_id: str) -> dict:
    e = _event(trip['tripID'], event_id)
    if e['participantID'] != me['participantID']:
        abort(403)
    return e


@trip_bp.route('/go/<token>/event/update/post/<event_id>', methods=['POST'])
def event_update(username: str, token: str, event_id: str):
    me, trip = _guest(username, token)
    _own_event(me, trip, event_id)
    v, error = parse_event_form(request.form, trip)
    if error:
        flash(error, 'error')
    else:
        _save_event(event_id, trip['tripID'], me['participantID'], v, me['participantID'])
        flash(f'Updated "{v["title"]}".', 'success')
    return _back(username, token, event=request.form.get('event') or None, anchor=f'event-{event_id}')


@trip_bp.route('/go/<token>/event/delete/post/<event_id>', methods=['POST'])
def event_delete_own(username: str, token: str, event_id: str):
    me, trip = _guest(username, token)
    e = _own_event(me, trip, event_id)
    _save_event(event_id, trip['tripID'], me['participantID'], None, me['participantID'])
    flash(f'Deleted "{e["title"]}".', 'success')
    return _back(username, token)


@trip_bp.route('/go/<token>/response/update/post/<event_id>', methods=['POST'])
def response_update(username: str, token: str, event_id: str):
    me, trip = _guest(username, token)
    e = _event(trip['tripID'], event_id)
    v = parse_response_form(request.form)
    db_manager.execute_insert(
        'INSERT INTO trip_response (eventID, participantID, attending, strength, preference, created) '
        'VALUES (%s, %s, %s, %s, %s, %s)',
        (event_id, me['participantID'], v['attending'], v['strength'], v['preference'], datetime.now()))
    flash(f'Saved your preference for "{e["title"]}".', 'success')
    return _back(username, token, event=request.form.get('event') or None, anchor=f'event-{event_id}')
