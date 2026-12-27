"""Signing in through an OpenID Connect provider: the round trip, and every
way a return should fail to sign anyone in."""

from __future__ import annotations

import base64
import hashlib
import time
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from eponine import main
from eponine.app import create_app
from eponine.oidc import STATE_LIFETIME, OidcProvider, OidcUnavailable

ISSUER = 'https://idp.example.com'
CLIENT = 'docket-client'
PROVIDER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeProvider:
    """The provider's side: its discovery document, and its token endpoint,
    which hands back an ID token made as `token_claims` says."""

    def __init__(self) -> None:
        self.issuer = ISSUER
        self.token_claims: dict[str, Any] = {}
        self.signing_key: Any = PROVIDER_KEY
        self.posted: dict[str, str] = {}
        self.nonce = ''

    def fetch(self, url: str, form: dict[str, str] | None = None) -> dict[str, Any]:
        if url.endswith('/.well-known/openid-configuration'):
            return {'issuer': self.issuer, 'authorization_endpoint': f'{ISSUER}/authorize',
                    'token_endpoint': f'{ISSUER}/token', 'jwks_uri': f'{ISSUER}/keys',
                    'id_token_signing_alg_values_supported': ['RS256']}
        assert url == f'{ISSUER}/token' and form is not None
        self.posted = form
        now = int(time.time())
        claims = {'iss': ISSUER, 'aud': CLIENT, 'sub': 'u1', 'email': 'Barry@Example.com', 'email_verified': True,
                  'nonce': self.nonce, 'iat': now, 'exp': now + 300, **self.token_claims}
        claims = {name: value for name, value in claims.items() if value is not None}
        return {'id_token': jwt.encode(claims, self.signing_key, algorithm='RS256'), 'token_type': 'Bearer'}


@pytest.fixture
def setup(tmp_path) -> Iterator[tuple[TestClient, FakeProvider, OidcProvider]]:
    fake = FakeProvider()
    clock = {'at': time.time()}
    provider = OidcProvider(ISSUER, CLIENT, 'secret', name='Example ID', fetch=fake.fetch,
                            keys=lambda token: PROVIDER_KEY.public_key(), now=lambda: clock['at'])
    provider.clock = clock  # type: ignore[attr-defined]
    app = create_app(tmp_path / 'docket.sqlite3', oidc=provider)
    store = app.state.store
    store.set_email(store.add_person('barry'), 'barry@example.com')
    with TestClient(app, base_url='https://docket.example.com') as http:
        yield http, fake, provider


def leave_for_provider(http: TestClient, fake: FakeProvider, asked: dict[str, str] | None = None) -> dict[str, str]:
    answer = http.get('/v1/signin/oidc', params=asked or {}, follow_redirects=False)
    assert answer.status_code == 302
    where = urlsplit(answer.headers['location'])
    assert f'{where.scheme}://{where.netloc}{where.path}' == f'{ISSUER}/authorize'
    query = {name: values[0] for name, values in parse_qs(where.query).items()}
    fake.nonce = query['nonce']
    return query


def come_back(http: TestClient, state: str, code: str = 'the-code'):
    return http.get('/v1/signin/oidc/callback', params={'state': state, 'code': code}, follow_redirects=False)


def test_the_round_trip_signs_the_browser_in(setup) -> None:
    http, fake, _ = setup
    assert http.get('/v1/signin/methods').json() == {'password': True, 'access': False, 'oidc': 'Example ID'}
    query = leave_for_provider(http, fake)
    assert query['redirect_uri'] == 'https://docket.example.com/v1/signin/oidc/callback'
    assert query['client_id'] == CLIENT and query['scope'] == 'openid email' and query['code_challenge_method'] == 'S256'

    back = come_back(http, query['state'])
    assert back.status_code == 303 and back.headers['location'] == '/docket'
    # The code went back with the verifier whose hash the provider was shown.
    verifier = fake.posted['code_verifier']
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    assert challenge == query['code_challenge'] and fake.posted['code'] == 'the-code'
    me = http.get('/v1/me').json()
    assert me['person'] == 'barry' and me['label'] == 'A browser'


@pytest.mark.parametrize(('why', 'claims', 'key'), [
    ('another nonce', {'nonce': 'not-the-one-sent'}, PROVIDER_KEY),
    ('for another client', {'aud': 'someone-else'}, PROVIDER_KEY),
    ('from another issuer', {'iss': 'https://evil.example.com'}, PROVIDER_KEY),
    ('an email not verified', {'email_verified': False}, PROVIDER_KEY),
    ('no email', {'email': None}, PROVIDER_KEY),
    ('expired', {'exp': int(time.time()) - 3600, 'iat': int(time.time()) - 7200}, PROVIDER_KEY),
    ('signed by another key', {}, OTHER_KEY),
])
def test_a_token_that_fails_any_check_signs_nobody_in(setup, why: str, claims: dict, key: Any) -> None:
    http, fake, _ = setup
    query = leave_for_provider(http, fake)
    fake.token_claims, fake.signing_key = claims, key
    back = come_back(http, query['state'])
    assert back.headers['location'] == '/docket?signin=failed', why
    assert 'set-cookie' not in back.headers, why


def test_a_state_works_once_and_only_for_a_while(setup) -> None:
    http, fake, provider = setup
    assert come_back(http, 'made-up-state').headers['location'] == '/docket?signin=failed'
    query = leave_for_provider(http, fake)
    assert come_back(http, query['state']).headers['location'] == '/docket'
    assert come_back(http, query['state']).headers['location'] == '/docket?signin=failed', 'used once'

    late = leave_for_provider(http, fake)
    provider.clock['at'] += STATE_LIFETIME + 1  # type: ignore[attr-defined]
    assert come_back(http, late['state']).headers['location'] == '/docket?signin=failed'


@pytest.mark.parametrize(('asked', 'lands'), [
    ({'to': 'connect', 'code': 'BCDF-GHJK'}, '/docket/connect?code=BCDF-GHJK'),
    ({'to': 'connect'}, '/docket/connect'),
    ({'to': 'keys', 'code': 'BCDF-GHJK'}, '/docket/keys'),
    # A link to one project, one vote or one item.
    ({'project': 'desk|C:/work/a shop&co'}, '/docket?project=desk%7CC%3A%2Fwork%2Fa+shop%26co'),
    ({'vote': '849797a0/q9'}, '/docket?vote=849797a0%2Fq9'),
    ({'about': 's12'}, '/docket#s12'),
    ({'project': 'desk|/shop', 'about': 'i/849797a0/q9'}, '/docket?project=desk%7C%2Fshop#i/849797a0/q9'),
    ({'vote': '../../v1/me', 'about': 'x\r\nSet-Cookie: a=b'}, '/docket'),
    ({'project': 'x' * 3000}, '/docket'),
    ({'to': 'keys', 'about': 's12', 'project': 'desk|/shop'}, '/docket/keys'),
    # Never anywhere else, nor with anything but a code.
    ({'to': 'https://evil.example.com'}, '/docket'),
    ({'to': '//evil.example.com', 'code': 'BCDF-GHJK'}, '/docket'),
    ({'to': 'connect', 'code': 'x&signin=failed#y'}, '/docket/connect'),
    ({'to': 'connect', 'code': 'B' * 200}, '/docket/connect'),
])
def test_it_comes_back_to_the_page_it_left_from(setup, asked: dict[str, str], lands: str) -> None:
    http, fake, _ = setup
    query = leave_for_provider(http, fake, asked)
    assert query['redirect_uri'] == 'https://docket.example.com/v1/signin/oidc/callback', 'the one registered there'
    back = come_back(http, query['state'])
    assert back.headers['location'] == lands and http.get('/v1/me').json()['person'] == 'barry'


def test_a_sign_in_that_fails_keeps_the_code_too(setup) -> None:
    http, fake, provider = setup
    asked = {'to': 'connect', 'code': 'BCDF-GHJK'}
    query = leave_for_provider(http, fake, asked)
    fake.token_claims = {'email': 'stranger@example.com'}
    assert come_back(http, query['state']).headers['location'] == '/docket/connect?code=BCDF-GHJK&signin=unknown-email'

    # The reason goes before the part that names the item, which only the page reads.
    query = leave_for_provider(http, fake, {'project': 'desk|/shop', 'about': 's12'})
    assert come_back(http, query['state']).headers['location'] \
        == '/docket?project=desk%7C%2Fshop&signin=unknown-email#s12'

    # Someone else's browser is not told where this one was going.
    query = leave_for_provider(http, fake, asked)
    http.cookies.clear()
    assert come_back(http, query['state']).headers['location'] == '/docket?signin=failed'

    query = leave_for_provider(http, fake, asked)

    def unreachable(url: str, form: dict[str, str] | None = None) -> dict[str, Any]:
        raise OidcUnavailable('no route to host')

    provider._discovery, provider.fetch = None, unreachable
    where = '/docket/connect?code=BCDF-GHJK&signin=provider-unavailable'
    assert come_back(http, query['state']).headers['location'] == where
    assert http.get('/v1/signin/oidc', params=asked, follow_redirects=False).headers['location'] == where


def test_someone_with_no_account_here_is_told_so(setup) -> None:
    http, fake, _ = setup
    query = leave_for_provider(http, fake)
    fake.token_claims = {'email': 'stranger@example.com'}
    back = come_back(http, query['state'])
    assert back.headers['location'] == '/docket?signin=unknown-email' and 'set-cookie' not in back.headers


def test_a_provider_that_names_another_issuer_is_not_used(setup) -> None:
    http, fake, provider = setup
    fake.issuer = 'https://evil.example.com'
    provider._discovery = None
    assert http.get('/v1/signin/oidc', follow_redirects=False).headers['location'] == '/docket?signin=provider-unavailable'


@pytest.mark.parametrize('when', ['leaving', 'coming back'])
def test_a_provider_that_cannot_be_reached_is_said_so(setup, when: str) -> None:
    http, fake, provider = setup
    query = leave_for_provider(http, fake) if when == 'coming back' else {}

    def unreachable(url: str, form: dict[str, str] | None = None) -> dict[str, Any]:
        raise OidcUnavailable('no route to host')

    provider._discovery = None
    provider.fetch = unreachable
    answer = (come_back(http, query['state']) if when == 'coming back'
              else http.get('/v1/signin/oidc', follow_redirects=False))
    assert answer.headers['location'] == '/docket?signin=provider-unavailable'
    assert 'set-cookie' not in answer.headers


def test_without_a_provider_there_is_no_such_sign_in(tmp_path) -> None:
    with TestClient(create_app(tmp_path / 'db.sqlite3')) as http:
        assert http.get('/v1/signin/methods').json()['oidc'] is None
        assert http.get('/v1/signin/oidc', follow_redirects=False).status_code == 404


def test_serve_wants_the_secret_from_the_environment(tmp_path, capsys, monkeypatch) -> None:
    monkeypatch.setattr('uvicorn.run', lambda *args, **kwargs: pytest.fail('should not start'))
    for name in ('EPONINE_OIDC_ISSUER', 'EPONINE_OIDC_CLIENT_ID', 'EPONINE_OIDC_SECRET', 'EPONINE_ACCESS_TEAM',
                 'EPONINE_ACCESS_AUD'):
        monkeypatch.delenv(name, raising=False)
    db = str(tmp_path / 'db.sqlite3')
    assert main(['--db', db, 'serve', '--port', '0', '--oidc-issuer', ISSUER, '--oidc-client-id', CLIENT]) == 1
    assert 'EPONINE_OIDC_SECRET' in capsys.readouterr().err
    monkeypatch.setenv('EPONINE_OIDC_SECRET', 's')
    assert main(['--db', db, 'serve', '--port', '0', '--oidc-issuer', 'http://idp.example.com',
                 '--oidc-client-id', CLIENT]) == 1
    assert 'https://' in capsys.readouterr().err
