"""Choosing, on the docket page, the session that may look at other dockets."""

import httpx2
import pytest

pytest.importorskip('playwright')
from playwright.sync_api import expect  # noqa: E402

from test_browser import Live, live, question, settings, sign_in  # noqa: E402, F401


def session(live: Live, name: str) -> str:  # noqa: F811
    with httpx2.Client(base_url=live.url, headers=live.as_session()) as http:
        target = http.post('/v1/targets', json={'tool': 'cc-docket', 'session': name, 'name': name, 'cwd': f'/work/{name}',
                                                'root': f'/work/{name}', 'machine': 'm'}).json()['target']
        http.put(f'/v1/targets/{target}/items', json={'items': [question()]}).raise_for_status()
    return target


def sees(live: Live, target: str) -> list[str]:  # noqa: F811
    with httpx2.Client(base_url=live.url, headers=live.as_session()) as http:
        return [one['name'] for one in http.get(f'/v1/targets/{target}/dockets').json()['projects']]


def test_a_session_is_let_look_at_ticked_projects_and_stopped(page, live: Live) -> None:  # noqa: F811
    lead, _, _ = session(live, 'lead'), session(live, 'shelf'), session(live, 'garden')
    sign_in(page, live)
    settings(page)
    box = page.locator('#watching')
    expect(box).to_contain_text('No session may look.')
    box.get_by_role('button', name='Save').click()
    expect(box).to_contain_text('Choose the session first.')
    box.get_by_label('Session that may look').select_option(lead)
    expect(box.locator('option:checked')).to_contain_text('opened in /work/lead')
    for name in ('shelf', 'garden'):
        expect(box.get_by_label(name)).not_to_be_checked()
        box.get_by_label(name).check()
    box.get_by_role('button', name='Save').click()
    expect(box).to_contain_text('Saved.')
    assert sees(live, lead) == ['garden', 'shelf']

    # Each project says so on its own page, and can be taken out there.
    page.locator('.project-chip', has_text='shelf').click()
    page.locator('#about-project').get_by_role('button').click()
    page.get_by_text("Your session lead may look at this project's docket.").wait_for()
    page.get_by_role('button', name='Stop it looking here').click()
    page.get_by_text("Your session lead may look at this project's docket.").wait_for(state='detached')
    assert sees(live, lead) == ['garden']

    settings(page)
    expect(box.get_by_label('garden')).to_be_checked()
    expect(box.get_by_label('shelf')).not_to_be_checked()
    box.get_by_role('button', name='Stop it looking').click()
    expect(box).to_contain_text('No session may look now.')
    expect(box.get_by_label('garden')).to_be_checked()
    assert sees(live, lead) == []
