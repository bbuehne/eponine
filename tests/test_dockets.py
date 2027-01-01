"""One session that may look at other projects' dockets: only the one its owner
chose, only the projects they ticked, and only to look."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

from eponine.store import Store
from test_changes import decision
from test_migrations import before_watcher, shape
from test_schema import checker
from test_server import World, make_key, outcome, poll, question, respond, send_queue, world  # noqa: F401

NOTHING = {'mark': None, 'projects': []}


def connect(world: World, name: str, who: str = 'session', session: str = '', machine: str = 'desktop') -> str:  # noqa: F811
    root = f'C:\\work\\{name}'
    answer = world.http.post('/v1/targets', headers=world.as_(who), json={
        'tool': 'cc-docket', 'session': session or f'session-{name}', 'name': name, 'cwd': root, 'root': root,
        'repoRoot': root, 'machine': machine, 'actions': ['change', 'decline']})
    assert answer.status_code == 200, answer.text
    return answer.json()['target']


def project(name: str, machine: str = 'desktop') -> dict:
    return {'machine': machine, 'root': f'C:\\work\\{name}'}


def let(world: World, target: str, *names: str, who: str = 'phone'):  # noqa: F811
    return world.http.put('/v1/watcher', headers=world.as_(who), json={'session': target, 'projects': [project(one) for one in names]})


def look(world: World, target: str, who: str = 'session') -> dict:  # noqa: F811
    answer = world.http.get(f'/v1/targets/{target}/dockets', headers=world.as_(who))
    assert answer.status_code == 200, answer.text
    assert [error.message for error in checker('Dockets').iter_errors(answer.json())] == []
    return answer.json()


def read(world: World, target: str, mark: str | None = None, wait: float = 0) -> dict:  # noqa: F811
    params = {'wait': wait} if mark is None else {'wait': wait, 'dockets': mark}
    answer = world.http.get(f'/v1/targets/{target}/responses', params=params, headers=world.as_('session'))
    assert answer.status_code == 200, answer.text
    return answer.json()


def woken_by(world: World, target: str, act, mark: str | None, wait: float = 5) -> tuple[dict, float]:  # noqa: F811
    """What a read that is already open answers once something happens, and how long it took."""
    found: list[dict] = []
    reading = threading.Thread(target=lambda: found.append(read(world, target, mark, wait)))
    reading.start()
    time.sleep(0.4)
    began = time.monotonic()
    act()
    reading.join()
    return found[0], time.monotonic() - began


def test_a_session_nobody_chose_sees_nothing_and_learns_nothing(world: World) -> None:  # noqa: F811
    lead, shelf = connect(world, 'lead'), connect(world, 'shelf')
    send_queue(world, shelf, question())
    assert look(world, lead) == NOTHING and read(world, lead)['dockets'] is None
    assert let(world, lead, 'shelf').status_code == 200
    assert look(world, shelf) == NOTHING, 'being looked at lets nobody look back'


def test_the_chosen_one_sees_what_waits_and_what_was_decided_in_the_ticked_projects(world: World) -> None:  # noqa: F811
    lead, shelf, other = connect(world, 'lead'), connect(world, 'shelf'), connect(world, 'other')
    asked = question()
    asked['content']['files'] = {'bundle': 'b' * 32, 'items': [{'label': 'Cover 1', 'digest': 'd' * 64, 'size': 1}]}
    world.http.put(f'/v1/targets/{shelf}/items', headers=world.as_('session'),
                   json={'items': [asked], 'decided': [decision('q9')]}).raise_for_status()
    send_queue(world, other, question('q2', 'A secret of another project'))
    chosen = let(world, lead, 'shelf').json()
    assert chosen['session']['id'] == lead and [one['name'] for one in chosen['projects']] == ['shelf']
    seen = look(world, lead)
    [only] = seen['projects']
    [session] = only['sessions']
    assert (only['name'], session['id']) == ('shelf', shelf)
    assert [(one['id'], one['revision'], one['answer'], one['content']['files']) for one in session['items']] == [('q1', 1, None, ['Cover 1'])]
    assert [(one['id'], one['content']['answer']['choices']) for one in session['decided']] == [('q9', ['Tabs'])]
    assert 'secret' not in json.dumps(seen) and 'other' not in json.dumps(seen) and 'b' * 32 not in json.dumps(seen)
    # An answer on its way shows as that, without what was said or who signed.
    assert respond(world, shelf).status_code == 200
    assert look(world, lead)['projects'][0]['sessions'][0]['items'][0]['answer'] == 'pending'


def test_it_can_only_look(world: World) -> None:  # noqa: F811
    lead, shelf = connect(world, 'lead'), connect(world, 'shelf')
    send_queue(world, shelf, question())
    let(world, lead, 'shelf')
    assert respond(world, shelf, who='session').status_code == 403
    assert let(world, lead, 'shelf', who='session').status_code == 403
    assert world.http.get('/v1/watcher', headers=world.as_('session')).status_code == 403
    assert let(world, lead, who='dashboard').status_code == 403


def test_only_what_is_yours_can_be_chosen(world: World) -> None:  # noqa: F811
    store: Store = world.http.app.state.store  # type: ignore[attr-defined]
    world.keys['hers'] = make_key(store, 2, 'session', set(), 'hers')
    lead, hers = connect(world, 'lead'), connect(world, 'hers', who='hers')
    send = world.http.put(f'/v1/targets/{hers}/items', headers=world.as_('hers'), json={'items': [question()]})
    assert send.status_code == 200
    # Shared with you is still not yours to hand on.
    world.http.post('/v1/shares', headers=world.as_('dana'), json={**project('hers'), 'person': 'barry', 'canAnswer': True}).raise_for_status()
    assert let(world, hers, 'lead').status_code == 404
    assert let(world, lead, 'hers').status_code == 404
    assert let(world, lead, 'nowhere').status_code == 404
    assert world.http.get('/v1/watcher', headers=world.as_('phone')).json() == {'session': None, 'projects': []}
    # Nor does her session in a folder of the same name show among yours.
    connect(world, 'shelf'), connect(world, 'shelf', who='hers')
    let(world, lead, 'shelf')
    assert len(look(world, lead)['projects'][0]['sessions']) == 1


def test_taking_it_back_ends_it_at_the_next_look_and_keeps_the_projects(world: World) -> None:  # noqa: F811
    lead, shelf, second = connect(world, 'lead'), connect(world, 'shelf'), connect(world, 'second')
    send_queue(world, shelf, question())
    let(world, lead, 'shelf')
    mark = look(world, lead)['mark']
    after, took = woken_by(world, lead, lambda: world.http.delete('/v1/watcher', headers=world.as_('phone')), mark)
    assert after['dockets'] is None and took < 2, 'told at once'
    assert look(world, lead) == NOTHING
    left = world.http.get('/v1/watcher', headers=world.as_('phone')).json()
    assert left['session'] is None and [one['name'] for one in left['projects']] == ['shelf']
    # Given to another, the first has nothing.
    let(world, lead, 'shelf'), let(world, second, 'shelf')
    assert look(world, lead) == NOTHING and look(world, second)['projects'][0]['sessions'][0]['id'] == shelf


def test_a_session_that_ended_can_keep_its_place_and_cannot_be_given_it(world: World) -> None:  # noqa: F811
    lead, shelf = connect(world, 'lead'), connect(world, 'shelf')
    let(world, lead, 'shelf')
    for one in (lead, shelf):
        world.http.post(f'/v1/targets/{one}/end', headers=world.as_('session')).raise_for_status()
    assert let(world, lead, 'shelf').json()['session']['endedAt'] is not None
    assert let(world, shelf, 'shelf').status_code == 409
    assert connect(world, 'lead') == lead
    assert look(world, lead)['projects'][0]['sessions'] == [], 'one that ended has nothing waiting'


def test_one_long_gone_is_still_named_can_be_ended_and_has_its_place_back_if_resumed(world: World) -> None:  # noqa: F811
    lead, shelf = connect(world, 'lead'), connect(world, 'shelf')
    let(world, lead, 'shelf')
    world.http.post(f'/v1/targets/{lead}/end', headers=world.as_('session')).raise_for_status()
    store: Store = world.http.app.state.store  # type: ignore[attr-defined]
    world.clock.advance(400 * 86400)
    store.purge()
    assert store.target(lead) is None
    told = world.http.get('/v1/watcher', headers=world.as_('phone')).json()['session']
    assert (told['id'], told['name'], told['isKnown'], told['endedAt']) == (lead, 'lead', False, None)
    connect(world, 'shelf')
    assert let(world, lead, 'shelf').status_code == 200, 'its projects can still be changed'
    assert connect(world, 'lead') == lead and look(world, lead)['mark'] is not None
    assert world.http.delete('/v1/watcher', headers=world.as_('phone')).json()['session'] is None
    assert look(world, lead) == NOTHING


def test_one_that_may_not_look_yet_hears_at_once_when_it_may(world: World) -> None:  # noqa: F811
    lead, _ = connect(world, 'lead'), connect(world, 'shelf')
    for _ in range(2):  # Also when it was given before, and taken back.
        after, took = woken_by(world, lead, lambda: let(world, lead, 'shelf'), '')
        assert after['dockets'] == look(world, lead)['mark'] is not None and took < 2
        world.http.delete('/v1/watcher', headers=world.as_('phone')).raise_for_status()
    began = time.monotonic()
    answer = read(world, lead, '', wait=1)
    assert answer['dockets'] is None and 'dockets' in answer and time.monotonic() - began > 0.8, 'no reason to hurry'


def test_a_session_that_moves_is_seen_where_it_is(world: World) -> None:  # noqa: F811
    lead, shelf = connect(world, 'lead'), connect(world, 'shelf')
    send_queue(world, shelf, question())
    let(world, lead, 'shelf')
    assert connect(world, 'elsewhere', session='session-shelf') == shelf
    assert look(world, lead)['projects'][0]['sessions'] == []
    assert let(world, lead, 'shelf', 'elsewhere').status_code == 200, 'a project ticked before can stay, with nothing in it'
    assert [len(one['sessions']) for one in look(world, lead)['projects']] == [1, 0]


def test_the_mark_changes_with_what_can_be_seen_and_nothing_else(world: World) -> None:  # noqa: F811
    lead, shelf, other = connect(world, 'lead'), connect(world, 'shelf'), connect(world, 'other')
    let(world, lead, 'shelf')
    mark = look(world, lead)['mark']
    assert read(world, lead)['dockets'] == mark
    send_queue(world, other, question())
    world.clock.advance(60)
    poll(world, shelf)
    assert look(world, lead)['mark'] == mark, 'neither another project nor being seen again counts'
    marks = [mark]
    send_queue(world, shelf, question())
    marks.append(look(world, lead)['mark'])
    send_queue(world, shelf, question(title='Tabs or spaces, then?'))
    marks.append(look(world, lead)['mark'])
    assert respond(world, shelf, revision=2).status_code == 200
    marks.append(look(world, lead)['mark'])
    [given] = poll(world, shelf)
    outcome(world, shelf, given['id'], True)
    send_queue(world, shelf)
    marks.append(look(world, lead)['mark'])
    assert len(set(marks[:-1])) == 4 and marks[-1] == mark, 'nothing waits again, as at first'


def test_a_read_held_open_ends_when_it_changes_but_only_for_a_client_that_knows_of_it(world: World) -> None:  # noqa: F811
    lead, shelf, other = connect(world, 'lead'), connect(world, 'shelf'), connect(world, 'other')
    let(world, lead, 'shelf')
    mark = look(world, lead)['mark']
    began = time.monotonic()
    assert read(world, lead, '', wait=5)['dockets'] == mark and time.monotonic() - began < 2, 'it knew none'
    after, took = woken_by(world, lead, lambda: send_queue(world, shelf, question()), mark)
    assert after['dockets'] != mark and took < 2
    mark = after['dockets']
    after, took = woken_by(world, lead, lambda: send_queue(world, other, question()), mark, wait=1.5)
    assert after['dockets'] == mark and took > 0.8, 'not woken by what it may not see'
    after, took = woken_by(world, lead, lambda: send_queue(world, shelf), None, wait=1.5)
    assert took > 0.8, 'one that never heard of this is left in peace'
    # An answer of its own still reaches it, as ever.
    send_queue(world, lead, question())
    after, took = woken_by(world, lead, lambda: respond(world, lead), look(world, lead)['mark'])
    assert len(after['responses']) == 1 and took < 2


def test_a_database_from_before_gains_the_permission_with_nobody_in_it(tmp_path: Path) -> None:
    path = tmp_path / 'e.sqlite3'
    store = Store(path)
    owner = store.add_person('sam')
    store.close()
    whole = shape(path)
    with closing(sqlite3.connect(path)) as db:
        before_watcher(db)
        db.execute('PRAGMA user_version = 7')
    store = Store(path)
    assert store.watcher_of(owner) is None and store.watched_by(owner) == []
    store.close()
    assert shape(path) == whole
