"""Performance changes: query cache, rewritten home queries, map/trend patches."""
import json
import sqlite3
import threading

import pandas as pd
import pytest

from exetat_dashboard.queries import helpers
from exetat_dashboard.queries.overview import get_top_students_by_option
from exetat_dashboard.queries.province import get_student_percentage_distribution


# ---------------------------------------------------------------------------
# Query cache
# ---------------------------------------------------------------------------

def test_identical_reads_hit_cache_and_filters_are_part_of_the_key(db):
    _, statements = db
    first = get_student_percentage_distribution(2023)
    count = len(statements)
    again = get_student_percentage_distribution(2023)
    assert len(statements) == count  # served from cache, no SQL
    assert first.equals(again)
    get_student_percentage_distribution(2023, 'Math')  # different filter
    get_student_percentage_distribution(2022)          # different year
    assert len(statements) == count + 2


def test_cached_frames_are_copies(db):
    df = helpers._read_sql('SELECT id FROM options ORDER BY id')
    df['mutated'] = 1
    assert 'mutated' not in helpers._read_sql('SELECT id FROM options ORDER BY id').columns


def test_failures_are_not_cached(db, monkeypatch):
    path, statements = db
    working = helpers.get_connection
    monkeypatch.setattr(helpers, 'get_connection', lambda: (_ for _ in ()).throw(RuntimeError('offline')))
    assert helpers._read_sql('SELECT COUNT(*) AS n FROM options', default='empty') == 'empty'
    monkeypatch.setattr(helpers, 'get_connection', working)
    assert helpers._read_sql('SELECT COUNT(*) AS n FROM options')['n'].iloc[0] == 2


def test_cache_is_bounded_and_expires(monkeypatch):
    cache = helpers._QueryCache(max_entries=2, ttl=60)
    loads = []
    load = lambda key: cache.get_or_load(key, lambda: loads.append(key) or pd.DataFrame({'k': [key]}))
    for key in ['a', 'b', 'c', 'a']:
        load(key)
    assert loads == ['a', 'b', 'c', 'a']  # 'a' was evicted by the size bound
    clock = [1000.0]
    monkeypatch.setattr(helpers.time, 'monotonic', lambda: clock[0])
    cache = helpers._QueryCache(max_entries=10, ttl=60)
    loads.clear()
    load('x'); clock[0] += 30; load('x'); clock[0] += 61; load('x')
    assert loads == ['x', 'x']  # reused within TTL, reloaded after it


def test_concurrent_cold_reads_run_one_query():
    cache = helpers._QueryCache(max_entries=10, ttl=60)
    calls, gate = [], threading.Event()

    def slow_load():
        calls.append(1)
        gate.wait(2)
        return pd.DataFrame({'v': [1]})

    threads = [threading.Thread(target=cache.get_or_load, args=('k', slow_load)) for _ in range(5)]
    for t in threads:
        t.start()
    gate.set()
    for t in threads:
        t.join()
    assert len(calls) == 1


def test_unhashable_params_bypass_cache():
    assert helpers._cache_key('q', [['nested']]) is None
    assert helpers._cache_key('q', (1, 'a')) == ('q', (1, 'a'))


# ---------------------------------------------------------------------------
# Rewritten SQL keeps the same results
# ---------------------------------------------------------------------------

def test_top_student_ties_resolve_by_name_then_id(db):
    con = sqlite3.connect(db[0])
    con.executemany('INSERT INTO students VALUES (?,?)', [(50, 'Zed'), (51, 'Abel'), (52, 'Abel')])
    # Three-way tie at the national Math maximum (100 already held by student 5).
    con.executemany('INSERT INTO exam_results VALUES (?,?,?,?)', [(50, 50, 1, 100), (51, 52, 3, 100), (52, 51, 4, 100)])
    con.commit(); con.close()
    leaders = get_top_students_by_option(2023, raise_on_error=True).set_index('option_name')
    # 'Abel' sorts before 'Foreign Leader'/'Zed'; of the two Abels, id 51 wins.
    assert leaders.loc['Math', 'top_student_current'] == 'Abel'
    assert leaders.loc['Math', 'top_percentage_current'] == 100
    assert leaders.loc['Math', 'top_percentage_previous'] == 100
    assert leaders.loc['Math', 'pts_change'] == 0
    assert leaders.loc['Commerce', 'top_student_current'] == 'Alice'
    assert leaders.loc['Commerce', 'top_percentage_current'] == 85
    assert pd.isna(leaders.loc['Commerce', 'top_percentage_previous'])
    assert leaders.index.tolist() == ['Math', 'Commerce']  # ordered by percentage desc
    only_math = get_top_students_by_option(2023, 'Math', raise_on_error=True)
    assert only_math['option_name'].tolist() == ['Math']
    # Out-of-range percentages (110, NULL) never become a leader.
    assert get_top_students_by_option(2023, raise_on_error=True)['top_percentage_current'].max() <= 100


def test_distribution_still_excludes_digit_named_students(db):
    before = get_student_percentage_distribution(2023).set_index('bucket_label')['student_count']
    con = sqlite3.connect(db[0])
    con.executemany('INSERT INTO students VALUES (?,?)', [(60, '123 PLACEHOLDER'), (61, '9'), (62, 'Ok 2 Name')])
    con.executemany('INSERT INTO exam_results VALUES (?,?,?,?)', [(60, 60, 1, 95), (61, 61, 1, 72), (62, 62, 1, 95)])
    con.commit(); con.close()
    helpers.clear_query_cache()
    after = get_student_percentage_distribution(2023).set_index('bucket_label')['student_count']
    assert after['90%+'] == before['90%+'] + 1   # only 'Ok 2 Name' counts
    assert after['70-79%'] == before['70-79%']   # digit-named '9' excluded
    assert after.index.tolist() == ['50-59%', '60-69%', '70-79%', '80-89%', '90%+']


# ---------------------------------------------------------------------------
# Map and trend callbacks
# ---------------------------------------------------------------------------

def _entry(app, output_fragment):
    return next((key, entry) for key, entry in app.callback_map.items() if output_fragment in key)


def _post(app, payload):
    response = app.server.test_client().post('/_dash-update-component', json=payload)
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()['response'], len(response.get_data())


def test_map_geometry_is_simplified_cached_and_complete():
    from exetat_dashboard.figures.map import get_map_geojson, load_geojson
    from shapely.geometry import shape
    full, display = load_geojson(), get_map_geojson()
    assert get_map_geojson() is display  # loaded once per process
    assert [f['properties'] for f in display['features']] == [f['properties'] for f in full['features']]
    assert len(json.dumps(display)) < 400_000 < len(json.dumps(full))
    for a, b in zip(full['features'], display['features']):
        original, simplified = shape(a['geometry']), shape(b['geometry'])
        assert simplified.is_valid
        assert abs(simplified.area - original.area) / original.area < 0.005


def test_map_callbacks_patch_without_geojson(app, db):
    records = [
        {'province': 'ALPHA', 'success_rate': 0.5, 'schools': 2, 'participants': 100, 'delta_vs_prev_year': None},
        {'province': 'Haut-Uele', 'success_rate': 0.25, 'schools': 1, 'participants': 40, 'delta_vs_prev_year': -2.0},
    ]
    key, _ = next((k, e) for k, e in app.callback_map.items()
                  if k.startswith('province-map.figure') and '@' not in k)
    response, size = _post(app, {
        'output': key, 'outputs': {'id': 'province-map', 'property': 'figure'},
        'inputs': [{'id': 'province-stats-store', 'property': 'data', 'value': records}],
        'state': [{'id': 'province-dropdown', 'property': 'value', 'value': 'Haut-Uele'}],
        'changedPropIds': ['province-stats-store.data'],
    })
    text = json.dumps(response)
    assert 'geojson' not in text and size < 5_000
    assert '"HAUT UELE"' in text and '"Haut-Uele"' in text and '50.0' in text
    assert text.count('2.4') == 1  # only the selected province is emphasized

    key, _ = next((k, e) for k, e in app.callback_map.items()
                  if k.startswith('province-map.figure@'))
    response, size = _post(app, {
        'output': key, 'outputs': {'id': 'province-map', 'property': 'figure'},
        'inputs': [{'id': 'province-dropdown', 'property': 'value', 'value': 'ALPHA'}],
        'state': [{'id': 'province-stats-store', 'property': 'data', 'value': records}],
        'changedPropIds': ['province-dropdown.value'],
    })
    text = json.dumps(response)
    assert 'geojson' not in text and 'locations' not in text and size < 2_000
    assert '[2.4, 0.8]' in text.replace('2.4,0.8', '2.4, 0.8')


def test_home_layout_ships_geometry_once(app):
    import dash
    home = next(page for page in dash.page_registry.values() if page['path'] == '/')
    layout = home['layout']() if callable(home['layout']) else home['layout']
    size = len(json.dumps(layout, cls=__import__('plotly').utils.PlotlyJSONEncoder))
    assert size < 600_000  # was ~2.7 MB per map update before simplification


def test_trend_query_ignores_province_and_highlight_moves_in_place(app, db):
    trend_keys = [k for k in app.callback_map if 'trend-cards-container' in k]
    assert len(trend_keys) == 1
    inputs = {i['id'] for i in app.callback_map[trend_keys[0]]['inputs']}
    assert inputs == {'option-dropdown'}  # province is State only: no re-query
    for entry in app.callback_map.values():
        assert 'apply-filters-btn' not in {i['id'] for i in entry['inputs']}

    key, _ = _entry(app, 'province-trend-card')
    provinces = ['ALPHA', 'BETA', 'GAMMA']
    classes = ['province-trend-card province-trend-card--selected', 'province-trend-card', 'province-trend-card']
    card = lambda p, prop: {'id': {'type': 'province-trend-card', 'province': p}, 'property': prop}
    graph = lambda p: {'id': {'type': 'province-trend-graph', 'province': p}, 'property': 'figure'}
    _, statements = db
    before = len(statements)
    response, size = _post(app, {
        'output': key,
        'outputs': [[card(p, 'className') for p in provinces], [card(p, 'style') for p in provinces],
                    [graph(p) for p in provinces]],
        'inputs': [{'id': 'province-dropdown', 'property': 'value', 'value': 'BETA'}],
        'state': [[dict(card(p, 'className'), value=c) for p, c in zip(provinces, classes)]],
        'changedPropIds': ['province-dropdown.value'],
    })
    assert len(statements) == before  # no SQL for a highlight change
    changed = {json.loads(k)['province'] for k in response}
    assert changed == {'ALPHA', 'BETA'}  # GAMMA untouched
    beta = response[json.dumps({'province': 'BETA', 'type': 'province-trend-card'}, separators=(',', ':'))]
    assert beta['className'].endswith('--selected') and beta['style'] == {'order': -1}
    assert size < 3_000


def test_trend_cards_have_ids_and_css_pinning():
    from exetat_dashboard.figures.trend import build_trend_cards
    df = pd.DataFrame({'province': ['B', 'B', 'A', 'A'], 'year': [2022, 2023, 2022, 2023],
                       'success_rate': [0.2, 0.3, 0.4, 0.5]})
    grid = build_trend_cards(df, highlight_province='B')
    cards = grid.children
    assert [c.id['province'] for c in cards] == ['A', 'B']  # stable DOM order
    assert cards[1].style == {'order': -1} and 'selected' in cards[1].className
    assert cards[0].style == {} and 'selected' not in cards[0].className
