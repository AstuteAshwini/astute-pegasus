"""Sign in with Google: only people with a Pegasus account get in, Google's answer is checked, and password sign-in
can be kept for admins only."""
import time
from urllib.parse import parse_qs, unquote, urlparse

import pytest

from conftest import ADMIN, session
from pegasus_cloud import app as cp


@pytest.fixture()
def google(env, monkeypatch):
    monkeypatch.setattr(cp, "GOOGLE_CLIENT_ID", "cid.apps.googleusercontent.com")
    monkeypatch.setattr(cp, "GOOGLE_CLIENT_SECRET", "s3cret")
    monkeypatch.setattr(cp, "GOOGLE_DOMAIN", "beastute.com")
    answer = {}

    def exchange(code, verifier):
        assert code == "good-code" and len(verifier) > 40
        return dict(answer)
    monkeypatch.setattr(cp, "google_exchange", exchange)
    return answer


def start(env, next_=None):
    s = session()
    r = s.get(env["url"] + "/api/sso/google/start", params={"next": next_} if next_ else None, allow_redirects=False)
    assert r.status_code == 302
    q = parse_qs(urlparse(r.headers["Location"]).query)
    assert q["client_id"] == ["cid.apps.googleusercontent.com"] and q["hd"] == ["beastute.com"]
    assert q["redirect_uri"][0].endswith("/api/sso/google/callback") and q["code_challenge_method"] == ["S256"]
    return s, q["state"][0], q["nonce"][0]


def claims(nonce, **kw):
    c = {"iss": "https://accounts.google.com", "aud": "cid.apps.googleusercontent.com", "exp": time.time() + 300,
         "nonce": nonce, "email": ADMIN["email"].upper(), "email_verified": True, "hd": "beastute.com"}
    c.update(kw)
    return c


def finish(env, s, state, code="good-code"):
    r = s.get(env["url"] + "/api/sso/google/callback", params={"state": state, "code": code}, allow_redirects=False)
    assert r.status_code == 302
    return unquote(r.headers["Location"])


def test_a_known_person_signs_in(env, google):
    s, state, nonce = start(env)
    google.update(claims(nonce))
    assert finish(env, s, state) == "/next/"
    me = s.get(env["url"] + "/api/session").json()
    assert me["auth"] and me["user"]["email"] == ADMIN["email"] and me["google"]
    ev = cp.connect().execute("SELECT event FROM audit ORDER BY id DESC LIMIT 1").fetchone()["event"]
    assert ev == "signed_in_with_google"


@pytest.mark.parametrize("bad,expect", [
    ({"email": "stranger@beastute.com"}, "doesn't have a Pegasus account"),
    ({"hd": "gmail.com"}, "Use your beastute.com Google account"),
    ({"aud": "someone-else"}, "audience"),
    ({"email_verified": False}, "unverified email"),
    ({"exp": time.time() - 10}, "expiry"),
])
def test_refused(env, google, bad, expect):
    s, state, nonce = start(env)
    google.update(claims(nonce, **bad))
    where = finish(env, s, state)
    assert where.startswith("/next/?sso_error=") and expect in where
    assert not s.get(env["url"] + "/api/session").json()["auth"]


def test_state_and_nonce_must_match(env, google):
    s, state, nonce = start(env)
    google.update(claims(nonce))
    assert "didn't match" in finish(env, s, "forged-state")
    s, state, nonce = start(env)
    google.update(claims("another-nonce"))
    assert "nonce" in finish(env, s, state)
    # a callback without the cookie from the start (e.g. a link someone was sent) goes nowhere
    assert "took too long" in finish(env, session(), state)


def test_password_signin_for_admins_only(env, google, monkeypatch):
    monkeypatch.setattr(cp, "PASSWORD_SIGNIN", "admins")
    a = env["admin"]
    r = a.post(env["url"] + "/api/users", json={"email": "g.operator@beastute.com", "name": "Op", "role": "operator"})
    assert r.ok, r.text
    pw = r.json()["temporary_password"]
    r = session().post(env["url"] + "/api/login", json={"email": "g.operator@beastute.com", "password": pw})
    assert r.status_code == 403 and "Google" in r.json()["error"]
    r = session().post(env["url"] + "/api/login", json={"email": ADMIN["email"], "password": ADMIN["password"]})
    assert r.ok                                                  # the admin still has a way in
    # the operator signs in with Google; the temporary password stops working
    s, state, nonce = start(env)
    google.update(claims(nonce, email="g.operator@beastute.com"))
    assert finish(env, s, state) == "/next/"
    assert s.get(env["url"] + "/api/clients").ok
    monkeypatch.setattr(cp, "PASSWORD_SIGNIN", "everyone")
    r = session().post(env["url"] + "/api/login", json={"email": "g.operator@beastute.com", "password": pw})
    assert r.status_code == 401


# ---- the real token exchange, against a stand-in for Google's token endpoint
@pytest.fixture()
def google_endpoint(env, monkeypatch):
    """Google's token endpoint, faked over HTTP: hands back an ID token carrying whatever claims the test sets."""
    import base64
    import json
    import threading
    from werkzeug.serving import make_server
    from werkzeug.wrappers import Request, Response
    monkeypatch.setattr(cp, "GOOGLE_CLIENT_ID", "cid.apps.googleusercontent.com")
    monkeypatch.setattr(cp, "GOOGLE_CLIENT_SECRET", "s3cret")
    monkeypatch.setattr(cp, "GOOGLE_DOMAIN", "beastute.com")
    answer, seen = {}, []

    @Request.application
    def token(req):
        seen.append(req.form.to_dict())
        if req.form.get("code") != "good-code":
            return Response('{"error": "invalid_grant"}', 400, content_type="application/json")
        body = base64.urlsafe_b64encode(json.dumps(answer).encode()).rstrip(b"=").decode()
        return Response(json.dumps({"id_token": f"eyJhbGciOiJSUzI1NiJ9.{body}.sig", "access_token": "x"}),
                        content_type="application/json")
    srv = make_server("127.0.0.1", 0, token)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(cp, "GOOGLE_TOKEN_URL", f"http://127.0.0.1:{srv.server_port}/token")
    yield answer, seen
    srv.shutdown()


def test_google_token_endpoint_success_lands_in_new_app(env, google_endpoint):
    answer, seen = google_endpoint
    s, state, nonce = start(env)
    answer.update(claims(nonce))
    assert finish(env, s, state) == "/next/"
    assert seen[-1]["grant_type"] == "authorization_code" and seen[-1]["client_secret"] == "s3cret"
    assert seen[-1]["redirect_uri"].endswith("/api/sso/google/callback") and len(seen[-1]["code_verifier"]) > 40
    assert s.get(env["url"] + "/api/session").json()["auth"]


@pytest.mark.parametrize("bad,expect", [
    ({"hd": "gmail.com", "email": "someone@gmail.com"}, "Use your beastute.com Google account."),
    ({"email": "nobody@beastute.com"}, "nobody@beastute.com doesn't have a Pegasus account."),
])
def test_google_token_endpoint_refusals(env, google_endpoint, bad, expect):
    answer, _ = google_endpoint
    s, state, nonce = start(env)
    answer.update(claims(nonce, **bad))
    where = finish(env, s, state)
    assert where.startswith("/next/?sso_error=") and expect in where
    assert not s.get(env["url"] + "/api/session").json()["auth"]


def test_google_refusing_the_code(env, google_endpoint):
    s, state, nonce = start(env)
    where = finish(env, s, state, code="stale")
    assert where.startswith("/next/?sso_error=") and "Google refused the sign-in (400)" in where


def test_old_app_can_ask_to_come_back_to_itself(env, google):
    s, state, nonce = start(env, next_="/")
    google.update(claims(nonce))
    assert finish(env, s, state) == "/"
    s, state, nonce = start(env, next_="/")
    google.update(claims(nonce, hd="gmail.com"))
    assert finish(env, s, state).startswith("/?sso_error=Use your")
    # anything else is ignored: no open redirect
    for evil in ("https://evil.example/", "//evil.example/", "/api/clients", "/next/../x"):
        s, state, nonce = start(env, next_=evil)
        google.update(claims(nonce))
        assert finish(env, s, state) == "/next/"


def test_session_says_how_password_signin_works(env, monkeypatch):
    assert session().get(env["url"] + "/api/session").json()["password_signin"] == "everyone"
    monkeypatch.setattr(cp, "GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setattr(cp, "GOOGLE_CLIENT_SECRET", "s")
    monkeypatch.setattr(cp, "PASSWORD_SIGNIN", "admins")
    me = session().get(env["url"] + "/api/session").json()
    assert me["google"] is True and me["password_signin"] == "admins" and not me["auth"]
    monkeypatch.setattr(cp, "PASSWORD_SIGNIN", "everyone")
    assert session().get(env["url"] + "/api/session").json()["password_signin"] == "everyone"
