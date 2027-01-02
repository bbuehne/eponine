"""Feedback on a project's documents: from a reader's app to one session of the
project, and what became of it back to the reader. See ../feedback.py."""

# No `from __future__ import annotations` here: FastAPI reads these functions'
# parameter types at run time, and several name things local to `add`.
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import ValidationError

from ..feedback import Feedback, MOST_A_DAY, MOST_UNSETTLED, status_of
from ..models import (
    DocumentsIn, DocumentsTaken, FeedbackIn, FeedbackMessage, FeedbackOutcomeIn, FeedbackOutcomeTaken, FeedbackProjects,
    FeedbackReplyIn, FeedbackReview,
    FeedbackSeen, FeedbackSeenIn, FeedbackStatus, FeedbackStatuses,
)
from ..signing import verifies
from ..store import Key
from .server import Server


def add(app: FastAPI, server: Server) -> None:
    store = server.store
    feedback = Feedback(store, server.comments_changed)
    as_target = server.as_target
    feeding = server.feeding
    managing = server.managing

    def wake(owner_id: int, repository: str) -> None:
        for target in store.targets_of(owner_id):
            if target['ended_at'] is None and target['repository'] == repository:
                server.hub.wake_target(target['id'])

    def view(message_id: str) -> dict[str, Any]:
        row = feedback.message(message_id)
        if row is None:
            raise HTTPException(404, 'no such message')
        return status_of(row)

    @app.get('/v1/feedback/projects', response_model=FeedbackProjects)
    def list_projects(key: Annotated[Key, Depends(feeding)]) -> dict[str, Any]:
        return {'projects': [{name: one[name] for name in ('repository', 'name', 'owner', 'level')}
                             for one in feedback.projects_of(key.person_id)]}

    @app.post('/v1/feedback', response_model=FeedbackStatus)
    def send(body: FeedbackIn, key: Annotated[Key, Depends(feeding)]) -> dict[str, Any]:
        """Takes one message. Only what is signed counts, and it is kept and
        relayed as it came, so a session can check it again."""
        signer = store.signing_key(key.id)
        if signer is None:
            raise HTTPException(400, 'register this device\'s signing key first (PUT /v1/signing-key)')
        if not verifies(signer['public_key'], body.signed, body.signature):
            raise HTTPException(400, 'the signature is not this device\'s over that text')
        try:
            message = FeedbackMessage.model_validate_json(body.signed)
        except ValidationError as error:
            first = error.errors(include_input=False, include_url=False)[0]
            where = '.'.join(str(one) for one in first['loc'])
            raise HTTPException(422, f'the signed message is not as it should be: {where}: {first["msg"]}') from None
        project = next((one for one in feedback.projects_of(key.person_id) if one['repository'] == message.repository
                        and one['owner'] == message.owner), None)
        known = feedback.message(message.id)
        if known is not None:
            # Sent twice, as after a lost reply. Someone else's id says no more than that it is taken.
            if known['person_id'] == key.person_id and known['signed'] == body.signed:
                return status_of(known)
            raise HTTPException(409, 'this id was used for another message')
        if project is None:
            raise HTTPException(404, 'no project you may send comments on has that repository and owner')
        if message.replyTo is not None:
            earlier = feedback.message(message.replyTo)
            if earlier is None or earlier['person_id'] != key.person_id or earlier['repository'] != message.repository \
                    or earlier['owner_id'] != project['owner_id']:
                raise HTTPException(404, 'no such message of yours to reply to')
        if feedback.unsettled_of(key.person_id) >= MOST_UNSETTLED or feedback.sent_today(key.person_id) >= MOST_A_DAY:
            raise HTTPException(429, 'too many messages wait already, or were sent today')
        if not feedback.add(key, message.model_dump(by_alias=True), body.signed, body.signature, project):
            raise HTTPException(409, 'this id was used for another message')
        status = view(message.id)
        if status['state'] == 'waiting':  # Else it waits for the owner, and no session has anything to read.
            wake(project['owner_id'], project['repository'])
        return status

    @app.get('/v1/feedback', response_model=FeedbackStatuses)
    def list_sent(key: Annotated[Key, Depends(feeding)]) -> dict[str, Any]:
        return {'messages': [status_of(row) for row in feedback.sent_by(key.person_id)]}

    @app.post('/v1/feedback/{message_id}/withdraw', response_model=FeedbackStatus)
    def withdraw(message_id: str, key: Annotated[Key, Depends(feeding)]) -> dict[str, Any]:
        row = feedback.message(message_id)
        if row is None or row['person_id'] != key.person_id:
            raise HTTPException(404, 'no such message')
        if not feedback.withdraw(message_id, key.person_id):
            raise HTTPException(409, 'a session has it already, or it is settled')
        return view(message_id)

    # -- the owner's ---------------------------------------------------------------------

    @app.get('/v1/feedback/review', response_model=FeedbackReview)
    def review(key: Annotated[Key, Depends(managing)]) -> dict[str, Any]:
        levels: dict[tuple[int, str], str | None] = {}

        def shown(row: Any) -> dict[str, Any]:
            message = FeedbackMessage.model_validate_json(row['signed'])
            whose = (row['person_id'], row['repository'])
            if whose not in levels:
                levels[whose] = feedback.level_now(row)
            earlier = None if message.replyTo is None else feedback.message(message.replyTo)
            follows = None
            if earlier is not None and earlier['person_id'] == row['person_id'] and earlier['owner_id'] == row['owner_id']:
                # Taken back, its words are gone.
                text = FeedbackMessage.model_validate_json(earlier['signed']).text if earlier['signed'] else ''
                follows = {'text': text, 'what': earlier['what'], 'reply': earlier['reply']}
            return {'id': row['id'], 'person': row['person_name'], 'level': levels[whose],
                    'project': server.project_name_of(row['root']), 'follows': follows,
                    'reply': {'what': row['what'], 'text': row['reply'], 'at': row['replied_at']} if row['state'] == 'held' else None,
                    'receivedAt': row['received_at'], 'message': message}

        return {'messages': [shown(row) for row in feedback.to_review(key.person_id)], 'waiting': feedback.waiting_for(key.person_id)}

    def owned(message_id: str, key: Key) -> Any:
        row = feedback.message(message_id)
        if row is None or row['owner_id'] != key.person_id:
            raise HTTPException(404, 'no such message')
        return row

    @app.post('/v1/feedback/{message_id}/pass-on', response_model=FeedbackStatus)
    def pass_on(message_id: str, key: Annotated[Key, Depends(managing)]) -> dict[str, Any]:
        row = owned(message_id, key)
        if not feedback.pass_on(message_id, key.person_id):
            raise HTTPException(409, 'this message no longer waits for you')
        wake(row['owner_id'], row['repository'])
        return view(message_id)

    @app.post('/v1/feedback/{message_id}/dismiss', response_model=FeedbackStatus)
    def dismiss(message_id: str, key: Annotated[Key, Depends(managing)]) -> dict[str, Any]:
        owned(message_id, key)
        if not feedback.dismiss(message_id, key.person_id):
            raise HTTPException(409, 'this message no longer waits for you')
        return view(message_id)

    @app.post('/v1/feedback/{message_id}/reply', response_model=FeedbackStatus)
    def decide_reply(message_id: str, body: FeedbackReplyIn, key: Annotated[Key, Depends(managing)]) -> dict[str, Any]:
        """A session's reply that waits for the owner: sent to who wrote the message, or not."""
        owned(message_id, key)
        if not (feedback.send_reply if body.send else feedback.withhold_reply)(message_id, key.person_id):
            raise HTTPException(409, 'no reply to this message waits for you')
        return view(message_id)

    # -- a session's ---------------------------------------------------------------------

    @app.put('/v1/targets/{target_id}/documents', response_model=DocumentsTaken)
    def set_documents(target_id: str, body: DocumentsIn, key: Annotated[Key, Depends(as_target)]) -> dict[str, Any]:
        server.owned_target(target_id, key)
        feedback.set_documents(target_id, body.paths)
        return {'documents': len(set(body.paths))}

    @app.post('/v1/targets/{target_id}/feedback/seen', response_model=FeedbackSeen)
    def seen(target_id: str, body: FeedbackSeenIn, key: Annotated[Key, Depends(as_target)]) -> dict[str, Any]:
        """A session takes these messages: they are offered to no other while it
        runs. It asks before it tells Claude, so that two are never told."""
        return {'seen': feedback.seen(server.owned_target(target_id, key), body.ids)}

    @app.post('/v1/targets/{target_id}/feedback/{message_id}/outcome', response_model=FeedbackOutcomeTaken)
    def outcome(target_id: str, message_id: str, body: FeedbackOutcomeIn,
                key: Annotated[Key, Depends(as_target)]) -> dict[str, Any]:
        target = server.owned_target(target_id, key)
        row = feedback.message(message_id)
        if row is None or row['owner_id'] != key.person_id or row['given_to'] != target_id:
            raise HTTPException(404, 'this session was given no such message')
        if not feedback.answer(message_id, target, body.what, body.text.strip()):
            raise HTTPException(409, 'this message was answered already')
        now = feedback.message(message_id)
        return {**view(message_id), 'held': now is not None and now['state'] == 'held'}
