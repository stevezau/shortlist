"""The email's image and the preview of its design, through the API."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from shortlist.server.auth import SESSION_COOKIE, session_serializer
from shortlist.server.db.models import Event
from shortlist.server.services.rows.poster_service import MAX_UPLOAD_BYTES


def picture(size: tuple[int, int] = (1400, 300), mode: str = "RGB") -> bytes:
    out = io.BytesIO()
    Image.new(mode, size).save(out, "PNG")
    return out.getvalue()


def upload(client, raw: bytes):
    return client.post("/api/email/image", files={"file": ("logo.png", raw, "image/png")})


def image_events(client) -> list[dict]:
    with client.app.state.sessions() as session:
        return [event.message for event in session.query(Event).filter_by(scope="email.image").order_by(Event.id)]


def test_an_image_is_kept_served_replaced_and_removed(client):
    assert client.get("/api/email").json()["image_version"] is None
    assert client.get("/api/email/image").status_code == 404

    first = upload(client, picture())

    assert first.status_code == 200, first.text
    version = first.json()["image_version"]
    assert client.get("/api/email").json()["image_version"] == version
    served = client.get("/api/email/image")
    assert served.headers["content-type"] == "image/jpeg"
    assert Image.open(io.BytesIO(served.content)).size == (1120, 240)
    assert [path.name for path in (client.app.state.config_dir / "email").iterdir()] == ["image"]

    assert upload(client, picture((300, 100), "RGBA")).status_code == 200
    assert client.get("/api/email/image").headers["content-type"] == "image/png"

    assert client.delete("/api/email/image").json() == {"ok": True, "image_version": None}
    assert client.get("/api/email/image").status_code == 404
    assert client.delete("/api/email/image").status_code == 200
    assert [(event["action"], event["actor"]["via"]) for event in image_events(client)] == [
        ("upload", "browser"),
        ("upload", "browser"),
        ("remove", "browser"),
    ]


@pytest.mark.parametrize(
    ("raw", "status", "words"),
    [
        (b"not a picture", 422, "that file isn't an image we can read"),
        (b"", 422, "no file was uploaded"),
        (b"x" * (MAX_UPLOAD_BYTES + 1), 413, "The image is over 8 MB. Use a smaller one."),
    ],
)
def test_an_upload_that_is_not_a_picture_or_is_too_big_is_refused_and_keeps_the_old_image(client, raw, status, words):
    upload(client, picture((100, 30)))
    kept = client.get("/api/email/image").content

    refused = upload(client, raw)

    assert (refused.status_code, refused.json()["detail"]) == (status, words)
    assert client.get("/api/email/image").content == kept
    assert len(image_events(client)) == 1


def test_an_upload_that_says_it_is_too_big_is_refused_before_it_is_read(client):
    files = {"file": ("logo.png", picture((10, 10)), "image/png")}
    request = client.build_request("POST", "/api/email/image", files=files)
    request.headers["content-length"] = str(MAX_UPLOAD_BYTES + 5000)

    assert client.send(request).status_code == 413


@pytest.mark.parametrize("who", ["nobody", "somebody else"])
def test_only_the_owner_reads_or_changes_the_image(client, who):
    upload(client, picture((100, 30)))
    client.cookies.delete(SESSION_COOKIE)
    if who == "somebody else":
        cookie = session_serializer(client.app.state.session_secret).dumps({"account_id": 999, "username": "intruder"})
        client.cookies.set(SESSION_COOKIE, cookie)
    refused = 401 if who == "nobody" else 403

    assert client.get("/api/email/image").status_code == refused
    assert upload(client, picture((100, 30))).status_code == refused
    assert client.delete("/api/email/image").status_code == refused
    assert (client.app.state.config_dir / "email" / "image").is_file()


def test_the_preview_is_the_email_itself_in_the_design_chosen_and_not_saved(client):
    upload(client, picture((100, 30)))
    person = client.get("/api/users").json()[0]["id"]
    version = client.get("/api/email").json()["image_version"]

    def preview(**chosen):
        return client.post("/api/email/preview", json={"user_id": person, **chosen})

    saved = preview().json()["html"]
    assert saved.startswith("<!doctype html>") and "background:#ffffff" in saved
    assert f'<img src="/api/email/image?v={version}"' in saved
    dark = preview(
        style="dark", button_color="#d92b40", image_position="left", heading="Hi {user}", closing="Bye"
    ).json()
    assert 'content="dark"' in dark["html"] and "background:#d92b40;color:#ffffff" in dark["html"]
    name = client.get("/api/users").json()[0]["display_name"]
    assert (dark["heading"], dark["closing"]) == (f"Hi {name}", "Bye")
    assert '<td align="left"' in dark["html"] and f">Hi {name}</h1>" in dark["html"] and ">Bye</p>" in dark["html"]
    assert preview(media="movie").status_code == 200
    chosen = preview(request_button_color="#4f46e5", imdb_links=False, subject="{user}, look").json()
    assert "background:#4f46e5;color:#ffffff" in chosen["html"] and chosen["more"] == ""
    assert chosen["subject"] == f"{name}, look" and f"<title>{name}, look</title>" in chosen["html"]
    assert chosen["standard_ready_text"] == "Press play any time." and "IMDb" not in chosen["html"]
    assert '<a href="#"' in saved and "More on IMDb</a>" in saved
    assert "Picked for you" in saved and "Picked for you" not in preview(standard_words=False).json()["html"]
    assert preview(ready_text="x" * 601).status_code == 422
    assert preview(request_button_color="blue").status_code == preview(imdb_links="x").status_code == 422
    for refused in (
        {"media": "film"},
        {"style": "neon"},
        {"button_color": "red"},
        {"image_position": "top"},
        {"heading": "x" * 151},
    ):
        assert preview(**refused).status_code == 422


@pytest.mark.parametrize(
    ("key", "good", "bad"),
    [
        ("email.style", "dark", "neon"),
        ("email.request_button_color", "#4f46e5", "indigo"),
        ("email.imdb_links", False, "no"),
        ("email.standard_words", False, "no"),
        ("email.ready_text", "Enjoy\nthese", "x" * 601),
        ("email.media", "show", "tv"),
        ("email.button_color", "#D92B40", "#d92b4"),
        ("email.image_position", "center", "centre"),
        ("email.heading", "{user}, look", "two\nlines"),
        ("email.closing", "Bye\nfor now", "x" * 1501),
    ],
)
def test_the_design_is_saved_with_the_other_settings(client, key, good, bad):
    assert client.put("/api/settings", json={"values": {key: good}}).json()[key] == good
    assert client.put("/api/settings", json={"values": {key: bad}}).status_code == 422
