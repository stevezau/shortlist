"""The ChatGPT routes: the owner's browser only, and no pasted address in an answer."""

from __future__ import annotations

CODE = "code-secret-one"


def test_an_api_token_is_refused(client):
    response = client.get("/api/chatgpt", headers={"Authorization": "Bearer shl_anything"})

    assert response.status_code == 403


def test_signed_out_by_default(client):
    assert client.get("/api/chatgpt").json() == {
        "status": "signed_out",
        "email": "",
        "model": "",
        "background": False,
    }


def test_a_badly_formed_paste_is_not_repeated(client):
    response = client.post("/api/chatgpt/sign-in/finish", json={"adress": f"http://127.0.0.1/?code={CODE}"})

    assert response.status_code == 422
    assert CODE not in response.text


def test_background_use_needs_a_sign_in_first(client):
    assert client.put("/api/chatgpt", json={"background": True}).status_code == 409


def test_the_settings_page_cannot_give_consent(client):
    response = client.put("/api/settings", json={"values": {"chatgpt.consent": {"background": True}}})

    assert response.status_code == 422
