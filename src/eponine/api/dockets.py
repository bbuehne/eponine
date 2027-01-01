"""One session that may look at other projects' dockets, such as one that
coordinates the rest: its owner chooses it, and the projects. It reads what
waits there and what was decided; there is no call by which it could answer."""

# No `from __future__ import annotations` here: FastAPI reads these functions'
# parameter types at run time, and several name things local to `add`.
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException

from ..models import Dockets, Watcher, WatcherIn
from ..store import Key, project_of, same_project
from .server import Server


def add(app: FastAPI, server: Server) -> None:
    store = server.store
    managing = server.managing

    def chosen(person_id: int) -> dict[str, Any]:
        watcher = store.watcher(person_id)
        target = None if watcher is None else store.target(watcher['id'])
        session = target or watcher
        return {
            'session': None if session is None else {
                **{name: session[name] for name in ('id', 'name', 'root', 'machine')},
                'endedAt': None if target is None else target['ended_at'], 'isKnown': target is not None},
            'projects': [{'name': server.project_name_of(row['root']), 'machine': row['machine'], 'root': row['root']}
                         for row in store.watched_by(person_id)]}

    def choose(key: Key, session: Any, projects: list[tuple[str, str]]) -> dict[str, Any]:
        before = store.watcher_of(key.person_id)
        store.set_watcher(key, session, projects)
        for one in {before, store.watcher_of(key.person_id)} - {None}:
            server.wake_watcher(one)
        return chosen(key.person_id)

    @app.get('/v1/watcher', response_model=Watcher)
    def watcher(key: Annotated[Key, Depends(managing)]) -> dict[str, Any]:
        return chosen(key.person_id)

    @app.put('/v1/watcher', response_model=Watcher)
    def set_watcher(body: WatcherIn, key: Annotated[Key, Depends(managing)]) -> dict[str, Any]:
        session = store.watcher(key.person_id)
        if session is None or session['id'] != body.session or store.target(body.session) is not None:
            # Chosen anew, or still known: as it is now.
            is_chosen = session is not None and session['id'] == body.session
            session = server.owned_target(body.session, key)
            if session['ended_at'] is not None and not is_chosen:
                raise HTTPException(409, 'that session has ended: choose one that is running')
        # Only what is theirs: a project of one of their sessions, or one
        # chosen before whose sessions are gone. Each once, as first stored.
        mine = [(row['machine'], row['root']) for row in store.watched_by(key.person_id)]
        mine += [(one['machine'], project_of(one)) for one in store.targets_of(key.person_id)]
        projects: list[tuple[str, str]] = []
        for asked in body.projects:
            known = next((one for one in mine if one[0] == asked.machine and same_project(one[1], asked.root)), None)
            if known is None:
                raise HTTPException(404, 'no project of yours with that root on that machine')
            if known not in projects:
                projects.append(known)
        return choose(key, session, projects)

    @app.delete('/v1/watcher', response_model=Watcher)
    def remove_watcher(key: Annotated[Key, Depends(managing)]) -> dict[str, Any]:
        """Nobody may look any more. The projects stay chosen, for the next."""
        return choose(key, None, [(row['machine'], row['root']) for row in store.watched_by(key.person_id)])

    @app.get('/v1/targets/{target_id}/dockets', response_model=Dockets)
    def dockets(target_id: str, key: Annotated[Key, Depends(server.as_target)]) -> dict[str, Any]:
        """What this session may see of other projects' dockets. One that may
        see none is told only that."""
        return server.dockets_for(server.owned_target(target_id, key))
