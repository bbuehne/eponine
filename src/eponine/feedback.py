"""Feedback on documents, as the database keeps it.

Someone reads a document of a project in an app of their own, and sends what
they think of a passage. Who they are, and what they may do in that project,
is looked up here from its owner and shares: never taken from the message. Only
the owner, and the people the owner switched on one by one, may send any.

It goes to one session of the project. What comes from the owner goes at once,
and so does what comes from someone whose share says so: a switch of its own,
off until the owner turns it on. The rest waits for the owner, who passes it
on or doesn't. So does what the session replies to them: it may hold what the
owner wouldn't tell, and the session's word that it doesn't is no safeguard."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable
from typing import Any

from .store import Key, project_name, project_of, same_project, Store

#: From the most trusted to the least.
LEVELS = ('owner', 'trusted', 'contributor', 'reader')
#: Levels whose words reach a session without the owner looking first.
STRAIGHT = ('owner', 'trusted')
#: What is not over yet.
UNSETTLED = ('review', 'waiting', 'delivered', 'held')
#: What waits for the owner: a message, or the reply to one.
OWNERS = ('review', 'held')
#: A session not heard from for this long is not counted on: its request for
#: responses is renewed at least every 90 seconds.
SILENT_AFTER = 180.0
#: The most messages one person can have unsettled at a time.
MOST_UNSETTLED = 300
#: The most messages one person can send in a day, those taken back included:
#: each is kept for as long as its project keeps what is settled.
MOST_A_DAY = 300
#: The most messages a session gets at a time.
AT_ONCE = 50
#: The most an owner is shown at a time. They can be long, and hundreds can wait.
SHOWN_AT_ONCE = 20
#: What no session or owner has dealt with after this many days is over.
EXPIRES_AFTER_DAYS = 90


class Feedback:
    def __init__(self, store: Store, waits_differently: Callable[[int], None] = lambda owner_id: None) -> None:
        """`waits_differently` is called with an owner's id when something
        more, or less, waits for them."""
        self.store = store
        self.waits_differently = waits_differently

    # -- who may send what, where ------------------------------------------------------

    def level_in(self, target: sqlite3.Row, person_id: int) -> str | None:
        """What a person may do with feedback in a session's project; None if
        they may send none. Only shares count whose owner lets that person
        send comments; of several, the most generous."""
        if target['person_id'] == person_id:
            return 'owner'
        root = project_of(target)
        levels = ['trusted' if share['comments_through'] else 'contributor' if share['can_answer'] else 'reader'
                  for share in self.store.shares_reaching(person_id, stakeholder=None)
                  if share['can_comment'] and share['owner_id'] == target['person_id']
                  and (share['everything'] or share['machine'] == target['machine'] and same_project(share['root'], root))]
        return min(levels, key=LEVELS.index, default=None)

    def projects_of(self, person_id: int) -> list[dict[str, Any]]:
        """The repositories this person can send feedback on, each once for
        every owner it can go to. A session names its repository itself, and
        nobody checks that it may: so which owner is meant is for the sender to
        say, and never guessed here."""
        owners = {person_id} | {share['owner_id'] for share in self.store.shares_reaching(person_id, stakeholder=None)}
        best: dict[tuple[str, int], dict[str, Any]] = {}
        for owner in owners:
            for target in self.store.targets_of(owner):
                level = None if target['repository'] is None else self.level_in(target, person_id)
                if level is None:
                    continue
                known = best.get((target['repository'], owner))
                if known is None or LEVELS.index(level) < LEVELS.index(known['level']):
                    root = project_of(target)
                    best[target['repository'], owner] = {
                        'repository': target['repository'], 'name': project_name(root), 'level': level,
                        'owner': self.store.person(owner)['name'],  # type: ignore[index]
                        'owner_id': owner, 'root': root}
        return sorted(best.values(), key=lambda one: (str(one['name']).casefold(), str(one['owner']).casefold()))

    # -- a message's way ---------------------------------------------------------------

    def message(self, message_id: str) -> sqlite3.Row | None:
        return self.store._one('SELECT f.*, p.name AS person_name FROM feedback f JOIN people p ON p.id = f.person_id'
                               ' WHERE f.id = ?', (message_id,))

    def sent_today(self, person_id: int) -> int:
        row = self.store._one('SELECT COUNT(*) FROM feedback WHERE person_id = ? AND received_at > ?',
                              (person_id, self.store.now() - 86400))
        return 0 if row is None else int(row[0])

    def unsettled_of(self, person_id: int) -> int:
        row = self.store._one(f'SELECT COUNT(*) FROM feedback WHERE person_id = ? AND state IN ({marks(UNSETTLED)})',
                              (person_id, *UNSETTLED))
        return 0 if row is None else int(row[0])

    def add(self, key: Key, body: dict[str, Any], signed: str, signature: str, project: dict[str, Any]) -> bool:
        """Keeps a new message. False when its id is taken."""
        signer = self.store.signing_key(key.id)
        assert signer is not None
        first = None if body.get('replyTo') is None else self.message(body['replyTo'])
        state = 'waiting' if project['level'] in STRAIGHT else 'review'
        added = self.store._run(
            'INSERT INTO feedback (id, person_id, owner_id, repository, root, path, level, signed, signature, signer,'
            ' signer_key, key_id, state, received_at, waits_since, asked_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)'
            ' ON CONFLICT (id) DO NOTHING',
            (body['id'], key.person_id, project['owner_id'], project['repository'], project['root'], body['path'],
             project['level'], signed, signature, signer['fingerprint'], signer['public_key'], key.id, state, self.store.now(),
             self.store.now() if state == 'review' else None, None if first is None else first['given_to'])).rowcount > 0
        if added:
            # Which, by whom and where: never the words.
            self.store.audit('feedback.send', person_id=key.person_id, key_id=key.id,
                             detail={'message': body['id'], 'repository': project['repository'], 'level': project['level']})
            if state == 'review':
                self.waits_differently(project['owner_id'])
        return added

    def sent_by(self, person_id: int) -> list[sqlite3.Row]:
        return self.store._all('SELECT * FROM feedback WHERE person_id = ? ORDER BY received_at DESC LIMIT 500', (person_id,))

    def to_review(self, owner_id: int) -> list[sqlite3.Row]:
        """Those that have waited for an owner the longest: the next ones follow
        as these are dealt with, and none comes in before one that is shown."""
        return self.store._all("SELECT f.*, p.name AS person_name FROM feedback f JOIN people p ON p.id = f.person_id"
                               f" WHERE f.owner_id = ? AND f.state IN ({marks(OWNERS)}) ORDER BY f.waits_since, f.rowid LIMIT ?",
                               (owner_id, *OWNERS, SHOWN_AT_ONCE))

    def waiting_for(self, owner_id: int) -> int:
        row = self.store._one(f'SELECT COUNT(*) FROM feedback WHERE owner_id = ? AND state IN ({marks(OWNERS)})', (owner_id, *OWNERS))
        return 0 if row is None else int(row[0])

    def _move(self, message_id: str, by: int, to: str, only_from: Iterable[str], action: str, **also: Any) -> bool:
        """One state to another, in one step: of two at once, one wins."""
        before = tuple(only_from)
        row = self.message(message_id)
        columns = ''.join(f', {name} = ?' for name in also)
        moved = self.store._run(f'UPDATE feedback SET state = ?{columns} WHERE id = ? AND state IN ({marks(before)})',
                                (to, *also.values(), message_id, *before)).rowcount > 0
        if moved:
            self.store.audit(action, person_id=by, detail={'message': message_id})
            if row is not None:
                self.waits_differently(row['owner_id'])
        return moved

    def withdraw(self, message_id: str, by: int) -> bool:
        """Only while no session has it, and none is being given it. Its words
        are gone at once."""
        row = self.message(message_id)
        gone = self.store._run(
            "UPDATE feedback SET state = 'withdrawn', signed = '', signature = '', settled_at = ? WHERE id = ? AND person_id = ?"
            " AND (state = 'review' OR state = 'waiting' AND offered_at IS NULL)",
            (self.store.now(), message_id, by)).rowcount > 0
        if gone and row is not None:
            self.waits_differently(row['owner_id'])
        return gone

    def pass_on(self, message_id: str, by: int) -> bool:
        return self._move(message_id, by, 'waiting', ('review',), 'feedback.pass_on', passed_by=by)

    def dismiss(self, message_id: str, by: int) -> bool:
        return self._move(message_id, by, 'dismissed', ('review',), 'feedback.dismiss', settled_at=self.store.now())

    def send_reply(self, message_id: str, by: int) -> bool:
        now = self.store.now()
        return self._move(message_id, by, 'answered', ('held',), 'feedback.send_reply', replied_at=now, settled_at=now)

    def withhold_reply(self, message_id: str, by: int) -> bool:
        return self._move(message_id, by, 'dismissed', ('held',), 'feedback.withhold_reply', what=None, reply=None,
                          settled_at=self.store.now())

    # -- a session's side --------------------------------------------------------------

    def set_documents(self, target_id: str, paths: Iterable[str]) -> None:
        self.store._run('UPDATE targets SET documents = ? WHERE id = ?', (json.dumps(sorted(set(paths))), target_id))

    def take(self, target: sqlite3.Row, reoffer_after: float) -> list[dict[str, Any]]:
        """What this session is to have now. Each message goes to one: the one
        that asked, for an answer to its question; else one that looks after
        the document; else whichever asks first. One that doesn't say it has a
        message, or ended before it answered, leaves it to another, which is
        told that one had it: it may have done what was asked."""
        if target['repository'] is None:
            return []
        now = self.store.now()
        rows = self.store._all(
            "SELECT f.*, p.name AS person_name FROM feedback f JOIN people p ON p.id = f.person_id"
            " LEFT JOIN targets g ON g.id = f.given_to"
            " WHERE f.owner_id = ? AND f.repository = ?"
            " AND (f.state = 'waiting' AND (f.offered_at IS NULL OR f.offered_at < ?)"
            "  OR f.state = 'delivered' AND (g.id IS NULL OR g.ended_at IS NOT NULL))"
            ' ORDER BY f.received_at',
            (target['person_id'], target['repository'], now - reoffer_after))
        if not rows:
            return []
        others = [one for one in self.store.targets_of(target['person_id'])
                  if one['id'] != target['id'] and one['repository'] == target['repository']
                  and one['ended_at'] is None and one['last_seen'] > now - SILENT_AFTER]
        given: list[dict[str, Any]] = []
        levels: dict[int, str | None] = {}
        for row in rows:
            if len(given) == AT_ONCE:
                break
            # Looked up again: a share may have been taken away meanwhile, or a lost phone signed out.
            if row['person_id'] not in levels:
                levels[row['person_id']] = self.level_now(row)
            # What the owner passed on, they have allowed, whatever its sender may do now.
            level = levels[row['person_id']] or 'reader'
            if row['passed_by'] is None:
                if levels[row['person_id']] not in STRAIGHT or not self.store.key_works(row['key_id']):
                    self._hold_back(row)
                    continue
                level = self.level_in(target, row['person_id'])
                if level not in STRAIGHT:
                    continue  # Shared with them in another folder than this session's.
            if any(self._suits(one, row) > self._suits(target, row) and one['id'] != row['given_to'] for one in others):
                continue  # Theirs, unless they were given it and didn't take it.
            # Only as it was when looked at: of two sessions that ask at once, or
            # a session and a sender who takes it back, one wins.
            if self.store._run("UPDATE feedback SET state = 'waiting', given_to = ?, offered_at = ?"
                               ' WHERE id = ? AND state = ? AND given_to IS ? AND offered_at IS ?',
                               (target['id'], now, row['id'], row['state'], row['given_to'], row['offered_at'])).rowcount == 0:
                continue
            passed_by = None if row['passed_by'] is None else self.store.person(row['passed_by'])
            given.append({'id': row['id'], 'signed': row['signed'], 'signature': {'key': row['signer'], 'value': row['signature']},
                          'signerKey': row['signer_key'], 'person': row['person_name'], 'level': level,
                          'passedOnBy': None if passed_by is None else passed_by['name'], 'takenBefore': bool(row['was_taken']),
                          'receivedAt': row['received_at']})
        return given

    def level_now(self, row: sqlite3.Row) -> str | None:
        """What a message's sender may do today in the project it is for."""
        return next((one['level'] for one in self.projects_of(row['person_id'])
                     if one['owner_id'] == row['owner_id'] and one['repository'] == row['repository']), None)

    def _hold_back(self, row: sqlite3.Row) -> None:
        """For the owner to look at after all: as it was when looked at, or not."""
        if self.store._run("UPDATE feedback SET state = 'review', given_to = NULL, offered_at = NULL, waits_since = ?"
                           ' WHERE id = ? AND state = ? AND given_to IS ? AND offered_at IS ?',
                           (self.store.now(), row['id'], row['state'], row['given_to'], row['offered_at'])).rowcount:
            self.waits_differently(row['owner_id'])

    @staticmethod
    def _suits(target: sqlite3.Row, row: sqlite3.Row) -> int:
        if target['id'] == row['asked_by']:
            return 2
        return int(row['path'] in json.loads(target['documents']))

    def seen(self, target: sqlite3.Row, message_ids: Iterable[str]) -> list[str]:
        """The session takes these. Answers which of them are its: one offered to
        another meanwhile is not, nor one whose sender may no longer write
        straight to it. However long ago it was offered, this is when it counts."""
        taken = []
        for one in dict.fromkeys(message_ids):
            row = self.message(one)
            if row is None or row['given_to'] != target['id'] or row['state'] not in ('waiting', 'delivered'):
                continue
            if row['state'] == 'waiting' and row['passed_by'] is None and (
                    self.level_in(target, row['person_id']) not in STRAIGHT or not self.store.key_works(row['key_id'])):
                self._hold_back(row)
                continue
            if self.store._run("UPDATE feedback SET state = 'delivered', was_taken = 1 WHERE id = ? AND given_to = ?"
                               " AND state IN ('waiting', 'delivered')",
                               (one, target['id'])).rowcount > 0:
                taken.append(row['id'])
        return taken

    def answer(self, message_id: str, target: sqlite3.Row, what: str, text: str) -> bool:
        """What the session made of it: once. False for a message given to
        another. Its sender reads it at once only where their comments go
        straight through, now and in this session's project. Else the owner
        reads it first, also once it is no longer shared with them."""
        row = self.message(message_id)
        if row is None:
            return False
        now = self.store.now()
        is_held = self.level_in(target, row['person_id']) not in STRAIGHT
        answered = self.store._run(
            'UPDATE feedback SET state = ?, what = ?, reply = ?, replied_at = ?, settled_at = ?, waits_since = ?'
            " WHERE id = ? AND given_to = ? AND state IN ('waiting', 'delivered')",
            ('held' if is_held else 'answered', what, text, now, None if is_held else now, now if is_held else None,
             message_id, target['id'])).rowcount > 0
        if answered and is_held:
            self.waits_differently(row['owner_id'])
        return answered

    def purge(self) -> int:
        """Ends what nobody dealt with, and deletes what was settled longer ago
        than its project keeps."""
        now = self.store.now()
        # A reply has its own 90 days from when it began to wait for the owner.
        # One that never was sent goes with it: nobody reads it any more.
        is_over = f"state IN ({marks(UNSETTLED)}) AND CASE state WHEN 'held' THEN waits_since ELSE received_at END < ?"
        over = (*UNSETTLED, now - EXPIRES_AFTER_DAYS * 86400)
        waited = self.store._all(f"SELECT DISTINCT owner_id FROM feedback WHERE state IN ('review', 'held') AND {is_over}", over)
        self.store._run(f"UPDATE feedback SET state = 'expired', what = NULL, reply = NULL, settled_at = ? WHERE {is_over}", (now, *over))
        for row in waited:
            self.waits_differently(row['owner_id'])
        return sum(self.store._run('DELETE FROM feedback WHERE id = ? AND settled_at < ?',
                                   (row['id'], now - self.store.retention_for(row['owner_id'], row['root']) * 86400)).rowcount
                   for row in self.store._all('SELECT id, owner_id, root FROM feedback WHERE settled_at IS NOT NULL'))


def marks(values: Iterable[Any]) -> str:
    return ', '.join('?' for _ in values)


def status_of(row: sqlite3.Row) -> dict[str, Any]:
    """A message as its sender sees it: nothing of a reply that isn't theirs to read yet."""
    is_answered = row['state'] == 'answered'
    return {'id': row['id'], 'state': 'delivered' if row['state'] == 'held' else row['state'], 'level': row['level'],
            'what': row['what'] if is_answered else None, 'text': row['reply'] if is_answered else None,
            'at': row['replied_at'] if is_answered else None}
