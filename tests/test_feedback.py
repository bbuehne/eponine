"""Feedback on documents: an app signs it, the server says what its sender may
do in the project, one session of the project gets it, and its answer goes back."""

from __future__ import annotations

import json
import time
import uuid
from threading import Thread

import pytest
from eponine.feedback import Feedback, MOST_A_DAY, MOST_UNSETTLED
from eponine.signing import fingerprint_of, verifies
from test_server import World, make_key, world  # noqa: F401
from test_signing import SigningDevice, register

ROOT = '/home/barry/river'
REPOSITORY = 'github.com/otter/river'


def connect(world: World, session: str = 's1', root: str = ROOT, repository: str | None = REPOSITORY, who: str = 'session',  # noqa: F811
            machine: str = 'desktop') -> str:
    answer = world.http.post('/v1/targets', headers=world.as_(who), json={
        'tool': 'cc-docket', 'session': session, 'name': 'river', 'cwd': root, 'root': root, 'project': root,
        'machine': machine, 'repository': repository})
    assert answer.status_code == 200, answer.text
    return answer.json()['target']


def reader(world: World, name: str) -> SigningDevice:  # noqa: F811
    """An app of this person's that sends feedback, and nothing else."""
    store = world.http.app.state.store  # type: ignore[attr-defined]
    world.keys[f'{name} app'] = make_key(store, store.person_by_name(name)['id'], 'client', {'feedback'}, f"{name}'s reader")
    device = SigningDevice()
    assert register(world, device, f'{name} app').status_code == 200
    return device


def message(**fields) -> dict:
    return {'for': 'eponine-feedback-1', 'id': str(uuid.uuid4()).upper(), 'kind': 'request', 'text': 'Another day, please.',
            'repository': REPOSITORY, 'owner': 'barry', 'path': 'docs/plan.md', 'branch': 'main', 'commit': '1' * 40,
            'selection': 'on Friday', 'sentAt': 1_800_000_000,
            'anchor': {'quote': 'The dam opens on Friday.', 'length': 24, 'before': '', 'after': '\n', 'startLine': 5, 'endLine': 5},
            **fields}


def send(world: World, device: SigningDevice, name: str, body: dict):  # noqa: F811
    signed = json.dumps(body, ensure_ascii=False)
    return world.http.post('/v1/feedback', headers=world.as_(f'{name} app'), json={'signed': signed, 'signature': device.sign(signed)})


def given(world: World, target: str, who: str = 'session') -> list[dict]:  # noqa: F811
    answer = world.http.get(f'/v1/targets/{target}/responses', params={'wait': 0}, headers=world.as_(who))
    assert answer.status_code == 200, answer.text
    return answer.json()['feedback']


def seen(world: World, target: str, *ids: str) -> list[str]:  # noqa: F811
    return world.http.post(f'/v1/targets/{target}/feedback/seen', headers=world.as_('session'), json={'ids': list(ids)}).json()['seen']


def outcome(world: World, target: str, message_id: str, what: str = 'done', text: str = 'Sunday now.'):  # noqa: F811
    return world.http.post(f'/v1/targets/{target}/feedback/{message_id}/outcome', headers=world.as_('session'),
                           json={'what': what, 'text': text})


def states(world: World, name: str) -> dict[str, str]:  # noqa: F811
    return {one['id']: one['state'] for one in
            world.http.get('/v1/feedback', headers=world.as_(f'{name} app')).json()['messages']}


def share(world: World, **fields) -> int:  # noqa: F811
    answer = world.http.post('/v1/shares', headers=world.as_('phone'),
                             json={'machine': 'desktop', 'root': ROOT, 'person': 'dana', 'canComment': True, **fields})
    assert answer.status_code == 200, answer.text
    return answer.json()['id']


def test_the_owners_request_reaches_a_session_and_its_answer_comes_back(world: World) -> None:  # noqa: F811
    target, device, body = connect(world), reader(world, 'barry'), message()
    assert world.http.get('/v1/feedback/projects', headers=world.as_('barry app')).json() == {
        'projects': [{'repository': REPOSITORY, 'name': 'river', 'owner': 'barry', 'level': 'owner'}]}
    sent = send(world, device, 'barry', body)
    assert sent.status_code == 200, sent.text
    assert sent.json() == {'id': body['id'], 'state': 'waiting', 'level': 'owner', 'what': None, 'text': None, 'at': None}

    [got] = given(world, target)
    assert got['person'] == 'barry' and got['level'] == 'owner' and got['passedOnBy'] is None
    # The session can check it without the server: the very text the device signed.
    assert json.loads(got['signed']) == body and got['signature']['key'] == fingerprint_of(device.public)
    assert verifies(device.public, got['signed'], got['signature']['value'])
    assert given(world, target) == [], 'offered once'
    assert seen(world, target, body['id']) == [body['id']] and states(world, 'barry') == {body['id']: 'delivered'}

    assert outcome(world, target, body['id']).json()['state'] == 'answered'
    [told] = world.http.get('/v1/feedback', headers=world.as_('barry app')).json()['messages']
    assert (told['what'], told['text'], told['at']) == ('done', 'Sunday now.', world.clock.at)
    assert outcome(world, target, body['id'], 'declined').status_code == 409, 'answered once'


def test_the_level_comes_from_the_share_and_never_from_the_message(world: World) -> None:  # noqa: F811
    target, device = connect(world), reader(world, 'dana')
    # Nothing shared: as if there were no such repository.
    nothing, unknown = send(world, device, 'dana', message()), send(world, device, 'dana', message(repository='github.com/otter/none'))
    assert nothing.status_code == unknown.status_code == 404 and nothing.json() == unknown.json()
    for extra in ({'level': 'owner'}, {'person': 'barry'}, {'for': 'answer'}):
        assert send(world, device, 'dana', message(**extra)).status_code == 422

    for fields, level, state in (({'stakeholder': True}, 'reader', 'review'), ({}, 'reader', 'review'),
                                 ({'canAnswer': True}, 'contributor', 'review'),
                                 ({'canAnswer': True, 'straightThrough': True}, 'contributor', 'review'),
                                 ({'canAnswer': True, 'straightThrough': True, 'commentsThrough': True}, 'trusted', 'waiting')):
        made = share(world, **fields)
        sent = send(world, device, 'dana', message()).json()
        assert (sent['level'], sent['state']) == (level, state)
        assert [one['level'] for one in given(world, target)] == ([level] if state == 'waiting' else [])
        world.http.post(f'/v1/shares/{made}/remove', headers=world.as_('phone'))


def test_the_owner_looks_first_at_what_others_send(world: World) -> None:  # noqa: F811
    target, device = connect(world), reader(world, 'dana')
    share(world, canAnswer=True)
    good, bad = message(), message(text='Never mind')
    send(world, device, 'dana', good)
    send(world, device, 'dana', bad)
    waiting = world.http.get('/v1/feedback/review', headers=world.as_('phone')).json()['messages']
    assert [(one['id'], one['person'], one['level'], one['message']['for']) for one in waiting] == \
        [(one['id'], 'dana', 'contributor', 'eponine-feedback-1') for one in (good, bad)]
    # Not theirs to pass on, and a feedback key reviews nothing.
    for who in ('dana', 'dana app', 'barry app', 'session', 'dashboard'):
        if who in world.keys:
            assert world.http.post(f"/v1/feedback/{good['id']}/pass-on", headers=world.as_(who)).status_code in (403, 404)
    assert given(world, target) == []
    assert world.http.post(f"/v1/feedback/{good['id']}/pass-on", headers=world.as_('phone')).json()['state'] == 'waiting'
    assert world.http.post(f"/v1/feedback/{bad['id']}/dismiss", headers=world.as_('phone')).json()['state'] == 'dismissed'
    [got] = given(world, target)
    assert (got['id'], got['level'], got['passedOnBy']) == (good['id'], 'contributor', 'barry')
    assert world.http.post(f"/v1/feedback/{bad['id']}/pass-on", headers=world.as_('phone')).status_code == 409


def test_a_share_taken_away_holds_back_what_was_sent_under_it(world: World) -> None:  # noqa: F811
    device = reader(world, 'dana')
    target = connect(world)
    made = share(world, canAnswer=True, straightThrough=True, commentsThrough=True)
    send(world, device, 'dana', message())
    world.http.post(f'/v1/shares/{made}/remove', headers=world.as_('phone'))
    assert given(world, target) == []


def test_it_stays_within_the_shared_project(world: World) -> None:  # noqa: F811
    """The same repository in another project of the owner's is not shared."""
    device = reader(world, 'dana')
    shared, other = connect(world), connect(world, 's2', '/home/barry/river-secret')
    share(world, canAnswer=True, straightThrough=True, commentsThrough=True)
    send(world, device, 'dana', message())
    assert given(world, other) == [] and len(given(world, shared)) == 1


def test_a_changed_or_borrowed_signature_is_refused(world: World) -> None:  # noqa: F811
    connect(world)
    device, signed = reader(world, 'barry'), json.dumps(message())
    def post(text: str, signature: str) -> int:
        return world.http.post('/v1/feedback', headers=world.as_('barry app'), json={'signed': text, 'signature': signature}).status_code
    assert post(signed.replace('Another day', 'Any old day'), device.sign(signed)) == 400
    assert post(signed, SigningDevice().sign(signed)) == 400
    assert post(signed, device.sign(signed)) == 200


@pytest.mark.parametrize('path', ['/etc/passwd', '../other/plan.md', 'docs/../../plan.md', 'docs//plan.md', './plan.md', '..', '.',
                                  'docs/', '', 'docs\\plan.md', 'plan\n.md', ' ../plan.md', ' .env.md', '\u00a0../x.md',
                                  '\ufeff../x.md', 'docs/\u200b../x.md', 'docs/plan.md '])
def test_a_path_stays_inside_the_repository(world: World, path: str) -> None:  # noqa: F811
    connect(world)
    assert send(world, reader(world, 'barry'), 'barry', message(path=path)).status_code == 422


@pytest.mark.parametrize('path', ['plan.md', '.github/..a/...', 'a b/ü.md'])
def test_an_ordinary_path_is_taken(world: World, path: str) -> None:  # noqa: F811
    connect(world)
    assert send(world, reader(world, 'barry'), 'barry', message(path=path)).status_code == 200


def test_sending_it_twice_is_one_message(world: World) -> None:  # noqa: F811
    target, device, body = connect(world), reader(world, 'barry'), message()
    assert send(world, device, 'barry', body).json() == send(world, device, 'barry', body).json()
    assert send(world, device, 'barry', {**body, 'text': 'Other words'}).status_code == 409
    assert send(world, device, 'barry', {**body, 'id': body['id'].lower(), 'text': 'Other words'}).status_code == 409
    assert len(given(world, target)) == 1


def test_one_session_gets_it_the_one_that_looks_after_the_document_first(world: World) -> None:  # noqa: F811
    device = reader(world, 'barry')
    first, second = connect(world, 's1'), connect(world, 's2')
    assert world.http.put(f'/v1/targets/{second}/documents', headers=world.as_('session'),
                          json={'paths': ['docs/plan.md']}).json() == {'documents': 1}
    body, other = message(), message(path='README.md')
    send(world, device, 'barry', body)
    send(world, device, 'barry', other)
    assert [one['id'] for one in given(world, first)] == [other['id']]
    assert [one['id'] for one in given(world, second)] == [body['id']]
    # It never said it has it: after two minutes the other may.
    world.clock.advance(121)
    assert [one['id'] for one in given(world, first)] == [body['id'], other['id']]
    assert outcome(world, second, body['id']).status_code == 404, 'it is no longer its'


def test_a_session_that_moves_to_another_project_leaves_its_documents_behind(world: World) -> None:  # noqa: F811
    store = world.http.app.state.store  # type: ignore[attr-defined]
    target = connect(world)
    world.http.put(f'/v1/targets/{target}/documents', headers=world.as_('session'), json={'paths': ['docs/plan.md']})
    assert connect(world) == target and json.loads(store.target(target)['documents']) == ['docs/plan.md'], 'the same project'
    for repository in ('github.com/otter/other', None):
        connect(world, repository=REPOSITORY)
        world.http.put(f'/v1/targets/{target}/documents', headers=world.as_('session'), json={'paths': ['docs/plan.md']})
        assert connect(world, root='/work/other', repository=repository) == target
        assert json.loads(store.target(target)['documents']) == []


def test_one_that_ended_before_answering_leaves_it_to_the_next(world: World) -> None:  # noqa: F811
    device, body, first = reader(world, 'barry'), message(), connect(world, 's1')
    send(world, device, 'barry', body)
    given(world, first)
    seen(world, first, body['id'])
    second = connect(world, 's2')
    world.clock.advance(1000)
    assert given(world, second) == [], 'it is with the first, which may take hours'
    world.http.post(f'/v1/targets/{first}/end', headers=world.as_('session'))
    assert [one['id'] for one in given(world, second)] == [body['id']]


def test_one_a_session_had_before_says_so_on_another_computer(world: World) -> None:  # noqa: F811
    device, body = reader(world, 'barry'), message()
    first, second = connect(world, 's1', machine='pc'), connect(world, 's2', machine='mac')
    send(world, device, 'barry', body)
    assert [one['takenBefore'] for one in given(world, first)] == [False]
    # Offered and not taken, nothing was done with it.
    world.clock.advance(121)
    assert [one['takenBefore'] for one in given(world, second)] == [False]
    assert seen(world, second, body['id']) == [body['id']]
    world.http.post(f'/v1/targets/{second}/end', headers=world.as_('session'))
    # It may have been acted on there. Said again each time, also while nobody takes it.
    for _ in range(2):
        assert [one['takenBefore'] for one in given(world, first)] == [True]
        world.clock.advance(121)


def test_what_waits_for_the_owner_wakes_no_session(world: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    connect(world)
    share(world)
    dana, barry = reader(world, 'dana'), reader(world, 'barry')
    woken: list[str] = []
    monkeypatch.setattr(world.http.app.state.hub, 'wake_target', woken.append)  # type: ignore[attr-defined]
    send(world, dana, 'dana', message())
    assert woken == []
    send(world, barry, 'barry', message())
    assert len(woken) == 1


def test_a_reply_goes_to_the_session_that_asked(world: World) -> None:  # noqa: F811
    device, body = reader(world, 'barry'), message()
    asking = connect(world, 's1')
    send(world, device, 'barry', body)
    given(world, asking)
    outcome(world, asking, body['id'], 'question', 'Which day?')
    other = connect(world, 's2')
    answer = message(replyTo=body['id'], kind='note', text='Sunday', anchor=None, selection=None)
    assert send(world, device, 'barry', answer).status_code == 200
    assert given(world, other) == [] and [one['id'] for one in given(world, asking)] == [answer['id']]
    # Only to one's own.
    assert send(world, device, 'barry', message(replyTo=str(uuid.uuid4()))).status_code == 404
    dana = reader(world, 'dana')
    share(world)
    assert send(world, dana, 'dana', message(replyTo=body['id'])).status_code == 404


def test_it_waits_for_a_session_that_takes_feedback(world: World) -> None:  # noqa: F811
    device, first = reader(world, 'barry'), connect(world)
    world.http.post(f'/v1/targets/{first}/end', headers=world.as_('session'))
    send(world, device, 'barry', message())
    assert given(world, connect(world, 'old', repository=None)) == []
    assert len(given(world, connect(world, 'new'))) == 1


def test_it_ends_a_waiting_request(world: World) -> None:  # noqa: F811
    target, device, got = connect(world), reader(world, 'barry'), []
    def wait() -> None:
        got.extend(world.http.get(f'/v1/targets/{target}/responses', params={'wait': 30}, headers=world.as_('session')).json()['feedback'])
    waiting = Thread(target=wait)
    waiting.start()
    time.sleep(0.5)
    send(world, device, 'barry', message())
    waiting.join(timeout=10)
    assert len(got) == 1


def test_it_can_be_taken_back_until_a_session_is_given_it(world: World) -> None:  # noqa: F811
    target, device, first, second = connect(world), reader(world, 'barry'), message(), message()
    def withdraw(body: dict, who: str = 'barry app') -> int:
        return world.http.post(f"/v1/feedback/{body['id']}/withdraw", headers=world.as_(who)).status_code
    send(world, device, 'barry', first)
    reader(world, 'dana')
    assert withdraw(first, 'dana app') == 404 and withdraw(first) == 200
    assert given(world, target) == []
    send(world, device, 'barry', second)
    given(world, target)
    assert withdraw(second) == 409


def test_a_feedback_key_does_nothing_else_and_ends_itself(world: World) -> None:  # noqa: F811
    target = connect(world)
    reader(world, 'barry')
    app = world.as_('barry app')
    for method, path in (('GET', '/v1/targets'), ('GET', '/v1/events'), ('GET', '/v1/keys'), ('GET', '/v1/shares'), ('GET', '/v1/review'),
                         ('GET', '/v1/stakeholder-questions'), ('GET', '/v1/feedback/review'), ('GET', f'/v1/targets/{target}/responses')):
        assert world.http.request(method, path, headers=app).status_code == 403, path
    assert world.http.post(f'/v1/targets/{target}/items/q1/responses', headers=app, json={
        'action': 'answer', 'itemRevision': 1, 'client': 'x', 'choices': ['Spaces']}).status_code == 403
    # And those who see or answer the docket send none.
    assert world.http.get('/v1/feedback', headers=world.as_('phone')).status_code == 403
    [device] = world.http.get('/v1/devices', headers=world.as_('session')).json()['devices']
    assert device['feedbackOnly'] is True
    assert world.http.post('/v1/signout', headers=app).json() == {'ended': True}
    assert world.http.get('/v1/feedback', headers=app).status_code == 401
    # A session's key isn't ended so, and is told that it wasn't.
    assert world.http.post('/v1/signout', headers=world.as_('session')).status_code == 403
    assert world.http.get(f'/v1/targets/{target}/responses', headers=world.as_('session')).status_code == 200


def test_an_app_signs_in_for_feedback_alone(world: World) -> None:  # noqa: F811
    assert world.http.post('/v1/device', json={'label': 'Reader', 'kind': 'client', 'scopes': ['see', 'feedback']}).status_code == 400
    started = world.http.post('/v1/device', json={'label': 'Reader', 'kind': 'client', 'scopes': ['feedback']}).json()
    world.http.post('/v1/device/decide', headers=world.as_('phone'), json={'userCode': started['userCode'], 'approve': True})
    key = world.http.post('/v1/device/token', json={'deviceCode': started['deviceCode']}).json()['key']
    me = world.http.get('/v1/me', headers={'Authorization': f'Bearer {key}'}).json()
    assert me['person'] == 'barry' and me['scopes'] == ['feedback']


def test_another_owners_session_gets_and_answers_nothing(world: World) -> None:  # noqa: F811
    store = world.http.app.state.store  # type: ignore[attr-defined]
    world.keys['dana session'] = make_key(store, store.person_by_name('dana')['id'], 'session', set(), 'Dana')
    device, body, mine = reader(world, 'barry'), message(), connect(world)
    theirs = connect(world, 'x', who='dana session')
    send(world, device, 'barry', body)
    assert given(world, theirs, 'dana session') == []
    given(world, mine)
    assert world.http.post(f"/v1/targets/{theirs}/feedback/{body['id']}/outcome", headers=world.as_('dana session'),
                           json={'what': 'done'}).status_code == 404


def test_what_is_settled_is_deleted_in_time_and_what_waits_is_not(world: World) -> None:  # noqa: F811
    store = world.http.app.state.store  # type: ignore[attr-defined]
    target, device, done, open_ = connect(world), reader(world, 'barry'), message(), message()
    send(world, device, 'barry', done)
    given(world, target)
    outcome(world, target, done['id'])
    send(world, device, 'barry', open_)
    world.clock.advance(31 * 86400)
    assert Feedback(store).purge() == 1
    assert list(states(world, 'barry')) == [open_['id']]


def test_one_person_cannot_pile_up_messages_without_end(world: World) -> None:  # noqa: F811
    store = world.http.app.state.store  # type: ignore[attr-defined]
    connect(world)
    device = reader(world, 'barry')
    send(world, device, 'barry', message())
    for _ in range(MOST_UNSETTLED - 1):
        store._run('INSERT INTO feedback (id, person_id, owner_id, repository, root, path, level, signed, signature, signer, signer_key,'
                   " key_id, state, received_at) SELECT ?, person_id, owner_id, repository, root, path, level, signed, signature, signer,"
                   ' signer_key, key_id, state, 0 FROM feedback LIMIT 1', (str(uuid.uuid4()),))
    assert send(world, device, 'barry', message()).status_code == 429


def test_the_audit_log_names_it_without_its_words(world: World) -> None:  # noqa: F811
    store = world.http.app.state.store  # type: ignore[attr-defined]
    connect(world)
    send(world, reader(world, 'barry'), 'barry', message(text='very private words'))
    rows = [' '.join(str(one) for one in tuple(row)) for row in store._all('SELECT * FROM audit')]
    assert any('feedback.send' in row for row in rows) and not any('private' in row for row in rows)


def test_whose_project_it_is_for_is_the_senders_to_say(world: World) -> None:  # noqa: F811
    """A session's repository is its own word: someone who takes another's name,
    and shares that project, gets nothing that wasn't meant for them."""
    store = world.http.app.state.store  # type: ignore[attr-defined]
    dana = store.person_by_name('dana')['id']
    world.keys['dana session'] = make_key(store, dana, 'session', set(), 'Dana')
    world.keys['dana page'] = make_key(store, dana, 'client', {'see', 'answer'}, 'Dana')
    device = reader(world, 'barry')
    theirs = connect(world, 'x', '/home/dana/river', who='dana session')
    assert world.http.post('/v1/shares', headers=world.as_('dana page'), json={
        'machine': 'desktop', 'root': '/home/dana/river', 'person': 'barry', 'canAnswer': True, 'straightThrough': True,
        'canComment': True, 'commentsThrough': True}).status_code == 200
    # Before the owner has a session of their own, too.
    assert send(world, device, 'barry', message()).status_code == 404
    mine = connect(world)
    listed = world.http.get('/v1/feedback/projects', headers=world.as_('barry app')).json()['projects']
    assert [(one['owner'], one['level']) for one in listed] == [('barry', 'owner'), ('dana', 'trusted')]
    body, other = message(), message(owner='dana')
    send(world, device, 'barry', body)
    send(world, device, 'barry', other)
    assert [one['id'] for one in given(world, mine)] == [body['id']]
    assert [(one['id'], one['level']) for one in given(world, theirs, 'dana session')] == [(other['id'], 'trusted')]
    # A reply stays with the owner of what it answers.
    assert send(world, device, 'barry', message(replyTo=other['id'])).status_code == 404


def test_a_session_that_was_too_slow_learns_that_it_is_anothers(world: World) -> None:  # noqa: F811
    device, body = reader(world, 'barry'), message()
    slow, quick = connect(world, 's1'), connect(world, 's2')
    send(world, device, 'barry', body)
    given(world, slow)
    world.clock.advance(121)
    given(world, quick)
    assert seen(world, slow, body['id']) == []
    assert seen(world, quick, body['id']) == [body['id']]
    assert seen(world, quick, body['id']) == [body['id']], 'asked again, as after a lost reply'


def test_what_may_no_longer_go_straight_waits_for_the_owner_and_holds_up_nothing(world: World) -> None:  # noqa: F811
    dana, barry, target = reader(world, 'dana'), reader(world, 'barry'), connect(world)
    made = share(world, canAnswer=True, straightThrough=True, commentsThrough=True)
    for _ in range(51):
        assert send(world, dana, 'dana', message()).status_code == 200
    share(world, canAnswer=True)
    mine = message()
    send(world, barry, 'barry', mine)
    assert [one['id'] for one in given(world, target)] == [mine['id']]
    assert set(states(world, 'dana').values()) == {'review'}
    assert len(world.http.get('/v1/feedback/review', headers=world.as_('phone')).json()['messages']) == 20
    assert world.http.get('/v1/feedback/review', headers=world.as_('phone')).json()['waiting'] == 51
    world.http.post(f'/v1/shares/{made}/remove', headers=world.as_('phone'))
    first = next(iter(states(world, 'dana')))
    assert world.http.post(f'/v1/feedback/{first}/pass-on', headers=world.as_('phone')).json()['state'] == 'waiting'
    assert [one['id'] for one in given(world, target)] == [first], 'the owner has allowed it'


def test_a_device_signed_out_since_speaks_for_nobody(world: World) -> None:  # noqa: F811
    target, device = connect(world), reader(world, 'barry')
    send(world, device, 'barry', message())
    world.http.post('/v1/signout', headers=world.as_('barry app'))
    assert given(world, target) == []
    assert len(world.http.get('/v1/feedback/review', headers=world.as_('phone')).json()['messages']) == 1


def test_what_nobody_deals_with_ends(world: World) -> None:  # noqa: F811
    store = world.http.app.state.store  # type: ignore[attr-defined]
    connect(world)
    body = message()
    send(world, reader(world, 'barry'), 'barry', body)
    world.clock.advance(91 * 86400)
    Feedback(store).purge()
    assert states(world, 'barry') == {body['id']: 'expired'}
    # An owner for whom one waited is told, and only they.
    share(world)
    send(world, reader(world, 'dana'), 'dana', message())
    world.clock.advance(91 * 86400)
    told: list[int] = []
    Feedback(store, told.append).purge()
    Feedback(store, told.append).purge()
    assert told == [1]


def test_taken_back_it_leaves_no_words_and_still_counts(world: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr('eponine.api.server.RATE_PER_MINUTE', 10000)
    store = world.http.app.state.store  # type: ignore[attr-defined]
    connect(world)
    device, body = reader(world, 'barry'), message()
    for one in [body, *(message() for _ in range(MOST_A_DAY - 1))]:
        assert send(world, device, 'barry', one).status_code == 200
        assert world.http.post(f"/v1/feedback/{one['id']}/withdraw", headers=world.as_('barry app')).status_code == 200
    assert store._one('SELECT SUM(LENGTH(signed)) FROM feedback')[0] == 0
    assert send(world, device, 'barry', message()).status_code == 429
    world.clock.advance(86401)
    assert send(world, device, 'barry', message()).status_code == 200


def test_what_the_owner_passes_on_says_what_its_sender_may_do_now(world: World) -> None:  # noqa: F811
    target, device, body = connect(world), reader(world, 'dana'), message()
    made = share(world, canAnswer=True, straightThrough=True, commentsThrough=True)
    send(world, device, 'dana', body)
    world.http.post(f'/v1/shares/{made}/remove', headers=world.as_('phone'))
    assert given(world, target) == []
    world.http.post(f"/v1/feedback/{body['id']}/pass-on", headers=world.as_('phone'))
    assert [one['level'] for one in given(world, target)] == ['reader']


def test_someone_no_longer_shared_with_does_not_read_the_answer(world: World) -> None:  # noqa: F811
    target, device, body = connect(world), reader(world, 'dana'), message()
    made = share(world, canAnswer=True, straightThrough=True, commentsThrough=True)
    send(world, device, 'dana', body)
    given(world, target)
    world.http.post(f'/v1/shares/{made}/remove', headers=world.as_('phone'))
    assert outcome(world, target, body['id'], text='private').status_code == 200
    [told] = world.http.get('/v1/feedback', headers=world.as_('dana app')).json()['messages']
    # As far as they are told, a session has it. The owner can read the reply, and decide.
    assert (told['state'], told['what'], told['text'], told['at']) == ('delivered', None, None, None)
    [waits] = world.http.get('/v1/feedback/review', headers=world.as_('phone')).json()['messages']
    assert waits['reply']['text'] == 'private' and waits['level'] is None


def switch(world: World, share_id: int, through: bool, who: str = 'phone'):  # noqa: F811
    return world.http.post(f'/v1/shares/{share_id}/comments', headers=world.as_(who), json={'allowed': True, 'through': through})


def test_comments_go_straight_only_once_their_own_switch_is_on(world: World) -> None:  # noqa: F811
    target, device = connect(world), reader(world, 'dana')
    made = share(world, canAnswer=True, straightThrough=True)
    early = message()
    assert send(world, device, 'dana', early).json()['state'] == 'review'
    answer = switch(world, made, True)
    assert answer.status_code == 200 and answer.json()['commentsThrough'] and answer.json()['straightThrough']
    assert given(world, target) == [], 'what waited before still waits for the owner'
    later, last = message(), message()
    assert send(world, device, 'dana', later).json() | {'id': ''} == {
        'id': '', 'state': 'waiting', 'level': 'trusted', 'what': None, 'text': None, 'at': None}
    assert [one['id'] for one in given(world, target)] == [later['id']]
    send(world, device, 'dana', last)
    assert switch(world, made, False).json()['commentsThrough'] is False
    assert given(world, target) == [] and states(world, 'dana')[last['id']] == 'review', 'turned off, it holds for what is on its way'


def test_the_switch_is_the_owners_and_only_for_answers_that_go_straight_through(world: World) -> None:  # noqa: F811
    connect(world)
    for fields in ({'commentsThrough': True}, {'canAnswer': True, 'canComment': True, 'commentsThrough': True},
                   {'canAnswer': True, 'straightThrough': True, 'commentsThrough': True}):
        assert world.http.post('/v1/shares', headers=world.as_('phone'), json={
            'machine': 'desktop', 'root': ROOT, 'person': 'dana', **fields}).status_code == 400
    made = share(world, canAnswer=True)
    assert switch(world, made, True).status_code == 409
    share(world, canAnswer=True, straightThrough=True)
    for who in ('dana', 'session', 'dashboard'):
        if who in world.keys:
            assert switch(world, made, True, who).status_code in (403, 404)
    assert switch(world, made + 100, True).status_code == 404
    assert switch(world, made, True).status_code == 200
    # Answers taken back take the comments with them, and shared again it starts off.
    share(world, canAnswer=True)
    share(world, canAnswer=True, straightThrough=True)
    [one] = world.http.get('/v1/shares', headers=world.as_('phone')).json()['given']
    assert one['straightThrough'] and not one['commentsThrough']


def test_of_two_shares_only_the_one_with_the_switch_lets_comments_through(world: World) -> None:  # noqa: F811
    connect(world)
    store = world.http.app.state.store  # type: ignore[attr-defined]
    reader(world, 'dana')
    barry, dana = store.person_by_name('barry')['id'], store.person_by_name('dana')['id']
    share(world, canAnswer=True, straightThrough=True)
    other = store.add_share(barry, '', '', person_id=dana, everything=True, can_comment=True)
    feedback = Feedback(store)
    [target] = store.targets_of(barry)
    assert feedback.level_in(target, dana) == 'contributor'
    store.add_share(barry, '', '', person_id=dana, everything=True, can_answer=True, straight_through=True, can_comment=True, comments_through=True)
    assert feedback.level_in(target, dana) == 'trusted'
    store.remove_share(other, barry)
    assert feedback.level_in(target, dana) == 'contributor'


def test_the_owner_sees_what_it_answers_and_what_its_sender_may_do_now(world: World) -> None:  # noqa: F811
    target, device = connect(world), reader(world, 'dana')
    made = share(world, canAnswer=True, straightThrough=True, commentsThrough=True)
    first = message(kind='suggestion')
    send(world, device, 'dana', first)
    assert seen(world, target, *[one['id'] for one in given(world, target)]) == [first['id']]
    outcome(world, target, first['id'], 'question', 'Which Sunday?')
    switch(world, made, False)
    send(world, device, 'dana', message(text='The first one.', replyTo=first['id']))

    def waits() -> dict:
        [one] = world.http.get('/v1/feedback/review', headers=world.as_('phone')).json()['messages']
        return one

    assert waits()['follows'] == {'text': first['text'], 'what': 'question', 'reply': 'Which Sunday?'}
    assert (waits()['project'], waits()['level']) == ('river', 'contributor')
    world.http.post(f'/v1/shares/{made}/remove', headers=world.as_('phone'))
    assert waits()['level'] is None


def test_open_pages_are_told_when_something_else_waits(world: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    target, device = connect(world), reader(world, 'dana')
    told: list[tuple] = []
    hub = world.http.app.state.hub  # type: ignore[attr-defined]
    publish = hub.publish
    monkeypatch.setattr(hub, 'publish', lambda who, event, data: (told.append((who, data['waiting'])) if event == 'feedback' else None,
                                                                  publish(who, event, data)))
    made = share(world, canAnswer=True, straightThrough=True)
    bodies = [message() for _ in range(3)]
    for body in bodies:
        send(world, device, 'dana', body)
    world.http.post(f"/v1/feedback/{bodies[0]['id']}/pass-on", headers=world.as_('phone'))
    world.http.post(f"/v1/feedback/{bodies[1]['id']}/dismiss", headers=world.as_('phone'))
    world.http.post(f"/v1/feedback/{bodies[2]['id']}/withdraw", headers=world.as_('dana app'))
    assert told == [(1, n) for n in (1, 2, 3, 2, 1, 0)]
    given(world, target)
    switch(world, made, True)
    send(world, device, 'dana', message())
    switch(world, made, False)
    told.clear()
    given(world, target)
    assert told == [(1, 1)], 'held back after all'


@pytest.mark.parametrize('how', ['switch', 'share', 'device'])
def test_what_was_offered_and_not_taken_is_looked_at_again_when_it_is(world: World, how: str) -> None:  # noqa: F811
    """A session may say it has a message long after it was offered: what was let through then may not be now."""
    target = connect(world)
    made = share(world, canAnswer=True, straightThrough=True, commentsThrough=True)
    device, taken, late = reader(world, 'dana'), message(), message()
    send(world, device, 'dana', taken)
    send(world, device, 'dana', late)
    assert len(given(world, target)) == 2 and seen(world, target, taken['id']) == [taken['id']]
    store = world.http.app.state.store  # type: ignore[attr-defined]
    if how == 'switch':
        switch(world, made, False)
    elif how == 'share':
        store.remove_share(made, store.person_by_name('barry')['id'])
    else:
        store._run('UPDATE keys SET revoked_at = ? WHERE id = ?', (store.now(), Feedback(store).message(late['id'])['key_id']))
    assert seen(world, target, late['id']) == []
    assert Feedback(store).message(late['id'])['state'] == 'review'
    # What the session has, it keeps; and the owner can still let the other through.
    assert seen(world, target, taken['id']) == [taken['id']]
    world.http.post(f"/v1/feedback/{late['id']}/pass-on", headers=world.as_('phone'))
    [got] = given(world, target)
    assert got['passedOnBy'] == 'barry' and seen(world, target, late['id']) == [late['id']]


def allow(world: World, share_id: int, allowed: bool, through: bool = False):  # noqa: F811
    return world.http.post(f'/v1/shares/{share_id}/comments', headers=world.as_('phone'), json={'allowed': allowed, 'through': through})


@pytest.mark.parametrize('fields', [{}, {'stakeholder': True}, {'canAnswer': True, 'straightThrough': True}, {'everything': True, 'machine': None, 'root': None}])
def test_only_those_the_owner_switches_on_may_send_any(world: World, fields: dict) -> None:  # noqa: F811
    connect(world)
    device = reader(world, 'dana')
    projects = lambda: world.http.get('/v1/feedback/projects', headers=world.as_('dana app')).json()['projects']  # noqa: E731
    answer = world.http.post('/v1/shares', headers=world.as_('phone'), json={'machine': 'desktop', 'root': ROOT, 'person': 'dana', **fields})
    assert answer.status_code == 200 and answer.json()['canComment'] is False
    # Nor do they learn which repository it is: as if there were none.
    refused, unknown = send(world, device, 'dana', message()), send(world, device, 'dana', message(repository='github.com/otter/none'))
    assert refused.status_code == unknown.status_code == 404 and refused.json() == unknown.json() and projects() == []
    made = answer.json()['id']
    on = allow(world, made, True).json()
    assert on['canComment'] is True and on['commentsThrough'] is False
    assert send(world, device, 'dana', message()).json()['state'] == 'review' and len(projects()) == 1
    # Shared again by something that says nothing of comments, it stays.
    again = world.http.post('/v1/shares', headers=world.as_('phone'), json={'machine': 'desktop', 'root': ROOT, 'person': 'dana', **fields})
    assert again.json()['id'] == made and again.json()['canComment'] is True
    assert allow(world, made, False).json()['canComment'] is False
    assert send(world, device, 'dana', message()).status_code == 404 and projects() == []


def test_switched_off_nothing_more_goes_to_a_session_by_itself(world: World) -> None:  # noqa: F811
    target, device = connect(world), reader(world, 'dana')
    made = share(world, canAnswer=True, straightThrough=True, commentsThrough=True)
    body = message()
    send(world, device, 'dana', body)
    off = allow(world, made, False, through=True).json()
    assert (off['canComment'], off['commentsThrough']) == (False, False)
    assert given(world, target) == []
    # What they sent while they could is the owner's to read, or not.
    [waits] = world.http.get('/v1/feedback/review', headers=world.as_('phone')).json()['messages']
    assert waits['id'] == body['id'] and waits['level'] is None
    assert allow(world, made, True).json()['commentsThrough'] is False, 'the second switch does not come back with the first'


def test_a_team_is_not_switched_on(world: World) -> None:  # noqa: F811
    connect(world)
    store = world.http.app.state.store  # type: ignore[attr-defined]
    barry, dana = store.person_by_name('barry')['id'], store.person_by_name('dana')['id']
    device, team = reader(world, 'dana'), store.add_team('lighting')
    for person in (barry, dana):
        store.set_member(team, person, is_admin=False)
    body = {'machine': 'desktop', 'root': ROOT, 'team': team, 'canAnswer': True, 'straightThrough': True}
    assert world.http.post('/v1/shares', headers=world.as_('phone'), json={**body, 'canComment': True}).status_code == 400
    made = world.http.post('/v1/shares', headers=world.as_('phone'), json=body).json()['id']
    assert allow(world, made, True).status_code == 409 and send(world, device, 'dana', message()).status_code == 404
    # What only the team's share gives adds nothing to what a person was switched on with.
    share(world)
    assert send(world, device, 'dana', message()).json()['level'] == 'reader'


def review(world: World) -> dict:  # noqa: F811
    return world.http.get('/v1/feedback/review', headers=world.as_('phone')).json()


def reply(world: World, message_id: str, is_sent: bool, who: str = 'phone'):  # noqa: F811
    return world.http.post(f'/v1/feedback/{message_id}/reply', headers=world.as_(who), json={'send': is_sent})


@pytest.mark.parametrize('is_sent', [True, False])
def test_a_reply_to_someone_whose_comments_wait_does_too(world: World, is_sent: bool) -> None:  # noqa: F811
    target, device, body = connect(world), reader(world, 'dana'), message()
    share(world, canAnswer=True, straightThrough=True)
    send(world, device, 'dana', body)
    world.http.post(f"/v1/feedback/{body['id']}/pass-on", headers=world.as_('phone'))
    assert reply(world, body['id'], True).status_code == 409, 'there is none yet'
    given(world, target)
    seen(world, target, body['id'])
    told = outcome(world, target, body['id'], 'question', 'Is it for Acme?').json()
    assert (told['held'], told['state'], told['text']) == (True, 'delivered', None)
    assert outcome(world, target, body['id']).status_code == 409, 'answered once'

    def theirs() -> tuple:
        [one] = world.http.get('/v1/feedback', headers=world.as_('dana app')).json()['messages']
        return one['state'], one['what'], one['text']

    assert theirs() == ('delivered', None, None)
    waiting = review(world)
    assert waiting['waiting'] == 1 and waiting['messages'][0]['reply'] | {'at': 0} == {'what': 'question', 'text': 'Is it for Acme?', 'at': 0}
    for who in ('dana', 'dana app', 'session'):
        if who in world.keys:
            assert reply(world, body['id'], True, who).status_code in (403, 404)
    assert world.http.post(f"/v1/feedback/{body['id']}/dismiss", headers=world.as_('phone')).status_code == 409, 'that is for a comment'
    # The session's end offers it to no other: it was answered.
    world.http.post(f'/v1/targets/{target}/end', headers=world.as_('session'))
    assert given(world, connect(world, 's2')) == []
    assert reply(world, body['id'], is_sent).status_code == 200
    assert theirs() == (('answered', 'question', 'Is it for Acme?') if is_sent else ('dismissed', None, None))
    assert review(world) == {'messages': [], 'waiting': 0} and reply(world, body['id'], True).status_code == 409


def test_a_reply_goes_at_once_to_the_owner_and_where_comments_go_straight_through(world: World) -> None:  # noqa: F811
    target = connect(world)
    made = share(world, canAnswer=True, straightThrough=True, commentsThrough=True)
    for name in ('barry', 'dana'):
        body = message()
        send(world, reader(world, name), name, body)
        given(world, target)
        assert outcome(world, target, body['id']).json() | {'at': 0, 'level': ''} == {
            'id': body['id'], 'state': 'answered', 'level': '', 'what': 'done', 'text': 'Sunday now.', 'at': 0, 'held': False}
    # Switched off while the session works on it: as it is when it answers.
    last = message()
    send(world, reader(world, 'dana'), 'dana', last)
    given(world, target)
    seen(world, target, last['id'])
    switch(world, made, False)
    assert outcome(world, target, last['id']).json()['held'] is True


def test_what_began_to_wait_last_is_shown_last(world: World) -> None:  # noqa: F811
    """A reply to an old comment must not push one out that the owner is looking at."""
    target, device = connect(world), reader(world, 'dana')
    share(world)
    first, second = message(), message()
    send(world, device, 'dana', first)
    world.http.post(f"/v1/feedback/{first['id']}/pass-on", headers=world.as_('phone'))
    given(world, target)
    world.clock.advance(1)
    send(world, device, 'dana', second)
    world.clock.advance(1)
    outcome(world, target, first['id'])
    assert [one['id'] for one in review(world)['messages']] == [second['id'], first['id']]


def test_a_reply_waits_its_own_90_days_and_its_words_go_with_it(world: World) -> None:  # noqa: F811
    store = world.http.app.state.store  # type: ignore[attr-defined]
    connect(world)
    share(world)
    body = message()
    send(world, reader(world, 'dana'), 'dana', body)
    world.clock.advance(89 * 86400)
    target = connect(world)
    world.http.post(f"/v1/feedback/{body['id']}/pass-on", headers=world.as_('phone'))
    given(world, target)
    assert outcome(world, target, body['id'], 'question', 'Which day?').json()['held']
    told: list[int] = []
    world.clock.advance(89 * 86400)
    Feedback(store, told.append).purge()
    assert review(world)['waiting'] == 1 and told == [], 'the comment is older, its reply is not'
    world.clock.advance(2 * 86400)
    Feedback(store, told.append).purge()
    row = Feedback(store).message(body['id'])
    assert row is not None and (row['state'], row['what'], row['reply']) == ('expired', None, None)
    assert review(world)['waiting'] == 0 and len(told) == 1
    assert states(world, 'dana') == {body['id']: 'expired'}


def test_only_done_needs_no_words(world: World) -> None:  # noqa: F811
    target, device = connect(world), reader(world, 'barry')
    for what, status in (('declined', 422), ('question', 422), ('done', 200)):
        body = message()
        send(world, device, 'barry', body)
        given(world, target)
        assert outcome(world, target, body['id'], what, ' ').status_code == status, what
