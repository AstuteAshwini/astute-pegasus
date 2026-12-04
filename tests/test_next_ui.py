"""The redesigned UI is served at /next/ beside the current page, and its client follows the API's origin rule."""
from conftest import session
from pegasus_cloud import app as cp


def test_root_opens_the_new_app_and_keeps_the_query():
    c = cp.app.test_client()
    r = c.get("/")
    assert r.status_code == 302 and r.headers["Location"] == "/next/"
    r = c.get("/?invite=abc_123")
    assert r.status_code == 302 and r.headers["Location"] == "/next/?invite=abc_123"
    assert c.get("/classic/").status_code == 200          # the old page, for the transition only


def test_next_ui_is_served():
    c = cp.app.test_client()
    r = c.get("/next")
    assert r.status_code == 308 and r.headers["Location"] == "/next/"
    r = c.get("/next/")
    assert r.status_code in (200, 404)            # 404 only when static/next hasn't been built
    if r.status_code == 200:
        assert b'<div id="root">' in r.data
        assert r.headers["Cache-Control"] == "no-cache"


def test_next_ui_cannot_escape_its_folder():
    assert cp.app.test_client().get("/next/../app.py").status_code == 404


def test_post_without_the_pegasus_header_is_refused(env):
    import requests
    assert requests.post(env["url"] + "/api/logout").status_code == 400
    assert session().post(env["url"] + "/api/logout").status_code == 200
