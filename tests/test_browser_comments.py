"""Comments on documents that wait for a project's owner, on the docket page:
read, passed on or dismissed there; and the switch that lets them through."""

import json
import os
import uuid
from pathlib import Path

import httpx2
import pytest

pytest.importorskip('playwright')
from playwright.sync_api import expect  # noqa: E402

from test_browser import Live, live, PASSWORD, question, sign_in  # noqa: E402, F401
from test_signing import SigningDevice  # noqa: E402

REPOSITORY = 'github.com/otter/river'
PHONE = {'width': 390, 'height': 844}


class Writer:
    """Dana's reading app."""

    def __init__(self, live: Live, **share) -> None:  # noqa: F811
        self.live, self.device = live, SigningDevice()
        self.dana = live.store.add_person('dana')
        live.store.set_password(self.dana, PASSWORD + ' 2')
        with httpx2.Client(base_url=live.url, headers=live.as_session()) as http:
            self.target = http.post('/v1/targets', json={
                'tool': 'cc-docket', 'session': 's1', 'name': 'bookshelf', 'cwd': '/home/barry/river', 'root': '/home/barry/river',
                'project': '/home/barry/river', 'machine': 'desk', 'repository': REPOSITORY}).json()['target']
        self.share = live.store.add_share(1, 'desk', '/home/barry/river', person_id=self.dana, can_answer=True, straight_through=True,
                                          **{'can_comment': True, **share})
        live.store.add_key(self.dana, "dana's reader", 'client', {'feedback'}, 'dkc_dana')
        with self.http() as http:
            http.put('/v1/signing-key', json={'publicKey': self.device.public}).raise_for_status()

    def http(self) -> httpx2.Client:
        return httpx2.Client(base_url=self.live.url, headers={'Authorization': 'Bearer dkc_dana'})

    def write(self, text: str, **fields) -> str:
        body = {'for': 'eponine-feedback-1', 'id': str(uuid.uuid4()), 'kind': 'suggestion', 'text': text, 'repository': REPOSITORY,
                'owner': 'barry', 'path': 'docs/plan.md', 'branch': 'main', 'commit': '1' * 40, 'selection': 'on Friday', 'sentAt': 1_800_000_000,
                'anchor': {'quote': 'The dam opens on Friday.', 'length': 24, 'before': '', 'after': '\n', 'startLine': 5, 'endLine': 5}, **fields}
        signed = json.dumps(body, ensure_ascii=False)
        with self.http() as http:
            http.post('/v1/feedback', json={'signed': signed, 'signature': self.device.sign(signed)}).raise_for_status()
        return body['id']

    def ask(self) -> None:
        """Something for the owner to answer, so that the project is listed."""
        with httpx2.Client(base_url=self.live.url, headers=self.live.as_session()) as http:
            http.put(f'/v1/targets/{self.target}/items', json={'items': [question()]}).raise_for_status()

    def withdraw(self, message_id: str) -> None:
        with self.http() as http:
            http.post(f'/v1/feedback/{message_id}/withdraw').raise_for_status()

    def told(self) -> list[dict]:
        with httpx2.Client(base_url=self.live.url, headers=self.live.as_session()) as http:
            return http.get(f'/v1/targets/{self.target}/responses', params={'wait': 0}).json()['feedback']


def answer(writer: Writer, message_id: str, what: str, text: str) -> None:
    with httpx2.Client(base_url=writer.live.url, headers=writer.live.as_session()) as http:
        http.post(f'/v1/targets/{writer.target}/feedback/seen', json={'ids': [message_id]}).raise_for_status()
        http.post(f'/v1/targets/{writer.target}/feedback/{message_id}/outcome', json={'what': what, 'text': text}).raise_for_status()


def card(page, words: str):
    return page.locator('.comment', has_text=words)


def look(page, name: str) -> None:
    """A picture to look at, where one is asked for."""
    if os.environ.get('SHOTS'):
        page.screenshot(path=str(Path(os.environ['SHOTS']) / f'{name}.png'), full_page=True)


def test_the_owner_reads_them_and_passes_on_or_dismisses_each(page, live: Live) -> None:  # noqa: F811
    writer = Writer(live)
    good = writer.write('Another day, please.')
    writer.write('Call it a weir.', selection=None)
    sign_in(page, live)
    page.get_by_role('button', name='Look at 2 comments on documents').click()
    first = card(page, 'Another day, please.')
    for words in ('Suggestion by dana', 'can answer', 'docs/plan.md, line 5, on branch main', 'on Friday', 'The dam opens on Friday.'):
        expect(first).to_contain_text(words)
    look(page, 'comments-desk')
    first.get_by_role('button', name='Pass on to Claude').click()
    # Both stay where they are: the next one doesn't move up under the press.
    expect(first.get_by_role('status')).to_have_text('Passed on.')
    expect(page.locator('.comment')).to_have_count(2)
    [told] = writer.told()
    assert (told['id'], told['level'], told['passedOnBy']) == (good, 'contributor', 'barry')
    card(page, 'Call it a weir.').get_by_role('button', name='Dismiss').click()
    expect(card(page, 'Call it a weir.').get_by_role('status')).to_have_text('Dismissed.')
    assert writer.told() == []
    page.keyboard.press('Escape')
    expect(page.locator('#comments')).to_be_hidden()
    expect(page.locator('#comments-view')).to_be_hidden()


def test_they_come_and_go_while_the_page_is_open(page, live: Live) -> None:  # noqa: F811
    writer = Writer(live)
    sign_in(page, live)
    page.locator('#link', has_text='Live').wait_for(state='attached')
    expect(page.locator('#comments-view')).to_be_hidden()
    first = writer.write('Another day, please.')
    page.locator('#comments-view').get_by_role('button', name='Comments').click()
    writer.write('Call it a weir.')
    expect(page.locator('.comment')).to_have_count(2)
    writer.withdraw(first)
    expect(card(page, 'Another day, please.').get_by_role('status')).to_have_text('It no longer waits for you.')
    expect(card(page, 'Another day, please.').get_by_role('button')).to_have_count(0)
    expect(page.locator('#comments-view .count')).to_have_text('1')
    # Decided elsewhere at the same moment: nothing is passed on twice.
    page.route('**/pass-on', lambda route: route.fulfill(status=409, json={'detail': 'this message no longer waits for you'}))
    card(page, 'Call it a weir.').get_by_role('button', name='Pass on to Claude').click()
    expect(card(page, 'Call it a weir.').get_by_role('status')).to_have_text('It no longer waited for you.')


def test_the_oldest_are_shown_and_the_next_follow(page, live: Live, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr('eponine.feedback.SHOWN_AT_ONCE', 2)
    writer = Writer(live)
    for n in range(4):
        writer.write(f'Number {n}.')
    sign_in(page, live)
    page.get_by_role('button', name='Look at 4 comments on documents').click()
    expect(page.locator('.comment')).to_have_count(2)
    expect(page.get_by_text('2 more wait, and come here as you decide on these.')).to_be_visible()
    card(page, 'Number 0.').get_by_role('button', name='Dismiss').click()
    expect(page.locator('.comment')).to_have_count(3)
    expect(page.get_by_text('1 more waits, and comes here as you decide on these.')).to_be_visible()
    expect(page.locator('#comments-view .count')).to_have_text('3')


def test_claudes_reply_waits_until_the_owner_sends_it(page, live: Live) -> None:  # noqa: F811
    writer = Writer(live)
    first, second = writer.write('Another day, please.'), writer.write('Call it a weir.')
    sign_in(page, live)
    page.get_by_role('button', name='Look at 2 comments on documents').click()
    for words in ('Another day, please.', 'Call it a weir.'):
        card(page, words).get_by_role('button', name='Pass on to Claude').click()
        expect(card(page, words).get_by_role('status')).to_have_text('Passed on.')
    assert {one['id'] for one in writer.told()} == {first, second}
    for one, what, text in ((first, 'question', 'Is it for\u200b Acme?'), (second, 'done', '')):
        answer(writer, one, what, text)
    # A card of its own, below the comment that was passed on.
    asks = card(page, 'Claude asks dana')
    for words in ('They wrote', 'Another day, please.', 'Is it for'):
        expect(asks).to_contain_text(words)
    expect(asks.locator('.hidden-letter')).to_have_text(['U+200B'])
    expect(page.locator('.comment')).to_have_count(4)
    look(page, 'comments-replies')
    asks.get_by_role('button', name='Don\'t send').click()
    expect(asks.get_by_role('status')).to_have_text('Not sent.')
    done = card(page, 'Claude\'s reply to dana')
    expect(done).to_contain_text('Claude says that it is done, and no more.')
    done.get_by_role('button', name='Send the reply').click()
    expect(done.get_by_role('status')).to_have_text('Sent.')
    with writer.http() as http:
        told = {one['id']: (one['state'], one['what']) for one in http.get('/v1/feedback').json()['messages']}
    assert told == {first: ('dismissed', None), second: ('answered', 'done')}


def test_nothing_in_one_is_hidden_from_the_owner_or_run(page, live: Live) -> None:  # noqa: F811
    writer = Writer(live)
    tags = ''.join(chr(0xE0000 + ord(letter)) for letter in 'rm')
    writer.write('<img src=x onerror="document.title=1"> Fine\u200b by me' + tags + '\n' * 500 + '\u3000' * 900 + 'the end 👩\u200d🚀',
                 branch='ma\u00adin')
    sign_in(page, live)
    page.get_by_role('button', name='Look at 1 comment on documents').click()
    words = page.locator('.comment-words')
    expect(words).to_contain_text('<img src=x onerror="document.title=1"> Fine')
    expect(words.locator('.hidden-letter')).to_have_text(['U+200B', 'U+E0072 and 1 more'])
    expect(words).to_contain_text('the end 👩\u200d🚀')
    expect(page.locator('.comment bdi .hidden-letter')).to_have_text(['U+00AD'])
    box = words.bounding_box()
    assert box is not None and box['height'] < 300
    assert page.locator('.comment img').count() == 0 and page.title().startswith('Docket')
    look(page, 'comments-hidden')


def test_on_a_phone(page, live: Live) -> None:  # noqa: F811
    writer = Writer(live)
    writer.write('Another day, please.')
    page.set_viewport_size(PHONE)
    sign_in(page, live)
    look(page, 'phone-empty')
    page.get_by_role('button', name='Look at 1 comment on documents').click()
    look(page, 'phone-comments')
    card(page, 'Another day').get_by_role('button', name='Pass on to Claude').click()
    expect(page.get_by_text('Passed on.')).to_be_visible()
    page.get_by_role('button', name='Done').click()
    page.get_by_role('heading', name='Nothing waits for you.').wait_for()
    expect(page.locator('#to-comments')).to_be_hidden()
    writer.write('And a weir.')
    page.get_by_role('button', name='See all').click()
    page.locator('#comments-view').get_by_role('button', name='Comments').wait_for()
    look(page, 'phone-all')


def test_the_switches_on_a_share(page, live: Live) -> None:  # noqa: F811
    writer = Writer(live, can_comment=False)
    writer.ask()
    sign_in(page, live)
    page.locator('.project-chip', has_text='river').click()
    page.locator('#about-project').get_by_role('button').click()
    may = page.get_by_label('dana may send comments on documents')
    through = page.get_by_label('Comments from dana go straight to Claude')
    expect(may).not_to_be_checked()
    expect(through).to_be_hidden()
    with page.expect_response('**/comments'):
        may.check()
    expect(through).to_be_visible()
    expect(through).not_to_be_checked()
    look(page, 'sharing')
    with page.expect_response('**/comments'):
        through.check()
    expect(through).to_be_enabled()
    writer.write('Another day, please.')
    assert [one['level'] for one in writer.told()] == ['trusted']
    # Off, it takes the second with it.
    with page.expect_response('**/comments'):
        may.uncheck()
    expect(through).to_be_hidden()
    share = live.store.share(writer.share)
    assert share is not None and not share['can_comment'] and not share['comments_through']
    # Refused, the box says how it stands.
    page.route('**/comments', lambda route: route.fulfill(status=409, json={'detail': 'not now'}))
    may.click()
    page.get_by_text('not now').wait_for()
    expect(may).not_to_be_checked()
    page.unroute('**/comments')
    # Made anew with the form, each is off unless chosen.
    for choose in (False, True):
        page.get_by_label('Person', exact=True).fill('dana')
        page.get_by_label('Can answer').check()
        page.get_by_label('Answers go straight to Claude').check()
        if choose:
            page.get_by_label('Can send comments on documents').check()
            page.get_by_label('Comments go straight to Claude too').check()
        with page.expect_response('**/v1/shares'):
            page.get_by_role('button', name='Share', exact=True).click()
        # Drawn anew once it is shared: before that, what is typed next would be lost.
        expect(page.get_by_label('Person', exact=True)).to_have_value('')
        expect(may).to_be_checked(checked=choose)
        expect(through).to_be_checked(checked=choose)


def test_someone_whose_answers_wait_has_no_second_switch(page, live: Live) -> None:  # noqa: F811
    writer = Writer(live)
    live.store.add_share(1, 'desk', '/home/barry/river', person_id=writer.dana, can_answer=True)
    writer.ask()
    sign_in(page, live)
    page.locator('.project-chip', has_text='river').click()
    page.locator('#about-project').get_by_role('button').click()
    page.get_by_text('answers, with your OK').wait_for()
    expect(page.get_by_label('dana may send comments on documents')).to_be_checked()
    expect(page.get_by_label('Comments from dana go straight to Claude')).to_be_hidden()


def test_words_cannot_be_pushed_out_of_sight_or_carried_unseen(page, live: Live) -> None:  # noqa: F811
    writer = Writer(live)
    writer.write('Typo.' + '\n\u200c' * 900 + '\nLook here' + '\n\u200c' * 900 + '\nThanks!')
    writer.write('x\ufe01y\ufe02x\u200cy, \u2764\ufe0f, \u0645\u06cc\u200c\u0631\u0648\u062f')
    sign_in(page, live)
    page.get_by_role('button', name='Look at 2 comments on documents').click()
    words = card(page, 'Look here').locator('.comment-words')
    expect(words.locator('.hidden-letter')).to_have_text(['U+200C and 899 more', 'U+200C and 899 more'])
    box = words.bounding_box()
    assert box is not None and box['height'] < 250
    expect(page.locator('.comment').nth(1).locator('.hidden-letter')).to_have_text(['U+FE01', 'U+FE02', 'U+200C'])
    look(page, 'comments-pushed')


def test_losing_the_connection_moves_nothing_that_is_being_read(page, live: Live) -> None:  # noqa: F811
    writer = Writer(live)
    for n in range(4):
        writer.write(f'Number {n}.')
    page.set_viewport_size({'width': 1280, 'height': 900})
    sign_in(page, live)
    expect(page.locator('#link')).to_have_text('Live')
    page.get_by_role('button', name='comments on documents').click()
    last = card(page, 'Number 3.').get_by_role('button', name='Pass on to Claude')
    last.wait_for()
    # Not to the very end: there the browser has no room to scroll further.
    page.evaluate("async () => { scrollTo(0, 600); await new Promise(done => setTimeout(done, 300)); }")
    before, rail = last.bounding_box(), "document.querySelector('#rail').getBoundingClientRect().y + scrollY"
    high = page.evaluate(rail)
    # As live.js says it: words that take one more line in the corner, and then one less.
    for kind, words, moves in (('down', 'Reconnecting in 30 s', True), ('live', 'Live', False)):
        page.evaluate("async ([kind, words]) => { (await import('/docket/shared/header.js')).showLink(kind, words);"
                      " await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))); }", [kind, words])
        assert (page.evaluate(rail) > high) == moves, 'the line is there, or not'
        assert last.bounding_box() == before


def test_what_its_sender_takes_back_moves_no_button(page, live: Live) -> None:  # noqa: F811
    writer = Writer(live)
    ids = [writer.write(f'Number {n}.') for n in range(4)]
    for size in ({'width': 1280, 'height': 900}, PHONE):
        page.set_viewport_size(size)
        if size != PHONE:
            sign_in(page, live)
            page.get_by_role('button', name='comments on documents').click()
        last = card(page, 'Number 3.').get_by_role('button', name='Pass on to Claude')
        last.click(trial=True)  # Once it stands still, as after the page was resized.
        before = last.bounding_box()
        writer.withdraw(ids.pop(0))
        expect(page.get_by_text('It no longer waits for you.')).to_have_count(3 - len(ids) + 1)
        assert last.bounding_box() == before or size == PHONE and abs(last.bounding_box()['y'] - before['y']) < 1


def test_a_reply_shows_what_it_follows_and_when_it_was_written(page, live: Live) -> None:  # noqa: F811
    writer = Writer(live)
    first = writer.write('Another day, please.')
    live.store._run("UPDATE feedback SET state = 'answered', what = 'done', reply = 'Sunday now.' WHERE id = ?", (first,))
    writer.write('Yes, go ahead.', replyTo=first, sentAt=1_700_000_000)
    sign_in(page, live)
    page.get_by_role('button', name='Look at 1 comment on documents').click()
    for words in ('It follows an earlier comment of theirs', 'Another day, please.', 'to which Claude said', 'Sunday now.', 'written Nov'):
        expect(card(page, 'Yes, go ahead.')).to_contain_text(words)
