"""Settings area (plan 14.13): profile and photo, time zone and notification choices,
sessions (one device or everywhere, at once), who my meetings are shared with, the
download of my data, feedback to admins, and the admin's read-only provider view.
Synthetic data only."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from smriti_backend.access.models import AccessLevel, ConversationAccess
from smriti_backend.audit.models import AuditLog
from smriti_backend.auth.models import Role
from smriti_backend.conversations.models import TranscriptSegment
from smriti_backend.notifications.models import Notification
from smriti_backend.summaries.models import Summary, SummaryItem, SummaryItemKind

from .conftest import PASSWORD, MakeActor
from .test_organizations import tiny_png
from .test_search import meeting

pytestmark = pytest.mark.integration


def test_profile_name_and_photo(client: TestClient, make_actor: MakeActor) -> None:
    asha = make_actor("asha")
    saved = client.put(
        "/me/profile", json={"display_name": "  Asha   Verma "}, headers=asha.headers
    )
    assert saved.status_code == 200 and saved.json() == {
        "display_name": "Asha Verma",
        "has_photo": False,
        "photo_version": None,
    }
    assert client.get("/auth/me", headers=asha.headers).json()["display_name"] == "Asha Verma"
    assert (
        client.put("/me/profile", json={"display_name": "   "}, headers=asha.headers).status_code
        == 422
    )

    assert client.get("/me/photo", headers=asha.headers).status_code == 404
    up = client.put("/me/photo", files={"file": ("me.png", tiny_png())}, headers=asha.headers)
    assert up.status_code == 200 and up.json()["has_photo"] is True
    got = client.get("/me/photo", headers=asha.headers)
    assert got.status_code == 200 and got.headers["content-type"] == "image/png"
    svg = b"<svg xmlns='http://www.w3.org/2000/svg'></svg>"
    assert (
        client.put("/me/photo", files={"file": ("x.svg", svg)}, headers=asha.headers).status_code
        == 415
    )
    big = b"\x89PNG\r\n\x1a\n" + b"0" * (300 * 1024)
    assert (
        client.put("/me/photo", files={"file": ("x.png", big)}, headers=asha.headers).status_code
        == 413
    )
    assert client.delete("/me/photo", headers=asha.headers).status_code == 204
    assert client.get("/me/photo", headers=asha.headers).status_code == 404


# What the web app uploads after cropping (14.16): a 512x512 JPEG under 240 KB; and
# what a person might send without it (synthetic files: the formats' own first bytes).
JPEG_512 = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x11" * (180 * 1024)
WEBP = b"RIFF\x00\x10\x00\x00WEBPVP8 " + b"\x22" * 2048
HEIC = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x33" * 2048
PHONE_JPEG = b"\xff\xd8\xff\xe1" + b"\x44" * (4 * 1024 * 1024)


@pytest.mark.parametrize("method", ["PUT", "POST"])  # POST: apps loaded before r0036 (14.17)
@pytest.mark.parametrize(
    ("name", "data", "status", "message"),
    [
        ("photo.jpg", JPEG_512, 200, None),
        ("photo.webp", WEBP, 200, None),
        ("tiny.png", None, 200, None),
        ("IMG_0001.jpg", PHONE_JPEG, 413, "Photo too large"),
        ("IMG_0002.HEIC", HEIC, 415, "HEIC photos are converted before upload"),
        ("notes.pdf", b"%PDF-1.7" + b"0" * 100, 415, "Unsupported format"),
    ],
)
def test_photo_types_and_plain_messages(
    client: TestClient,
    make_actor: MakeActor,
    name: str,
    data: bytes | None,
    status: int,
    message: str | None,
    method: str,
) -> None:
    asha = make_actor("asha")
    body = tiny_png() if data is None else data
    # The browser's type is ignored: only the content decides.
    files = {"file": (name, body, "image/jpeg")}
    r = client.request(method, "/me/photo", files=files, headers=asha.headers)
    assert r.status_code == status, r.text
    if status == 200:
        assert r.json()["photo_version"]
        assert client.get("/auth/me", headers=asha.headers).json()["has_photo"] is True
    if message:
        assert message in r.json()["detail"]
        assert client.get("/auth/me", headers=asha.headers).json()["has_photo"] is False


def test_a_new_photo_has_a_new_version_so_no_screen_shows_the_old_one(
    client: TestClient, make_actor: MakeActor
) -> None:
    asha = make_actor("asha")
    first = client.put("/me/photo", files={"file": ("a.jpg", JPEG_512)}, headers=asha.headers)
    v1 = first.json()["photo_version"]
    assert v1 and client.get("/auth/me", headers=asha.headers).json()["photo_version"] == v1
    second = client.put("/me/photo", files={"file": ("b.webp", WEBP)}, headers=asha.headers)
    v2 = second.json()["photo_version"]
    assert v2 and v2 != v1
    got = client.get(f"/me/photo?v={v2}", headers=asha.headers)
    assert got.status_code == 200 and got.headers["content-type"] == "image/webp"
    assert got.content == WEBP
    assert client.delete("/me/photo", headers=asha.headers).status_code == 204
    me = client.get("/auth/me", headers=asha.headers).json()
    assert (me["has_photo"], me["photo_version"]) == (False, None)


def test_time_zone_and_muted_notifications(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    asha = make_actor("asha")
    prefs = client.get("/me/preferences", headers=asha.headers).json()
    assert prefs["time_zone"] is None and prefs["default_time_zone"] == "Asia/Kolkata"
    kinds = {k["kind"] for k in prefs["notification_kinds"]}
    assert "assignment_changed" in kinds and "break_glass_started" not in kinds

    bad = client.put("/me/preferences", json={"time_zone": "Mars/Base"}, headers=asha.headers)
    assert bad.status_code == 422
    unsafe = client.put(
        "/me/preferences",
        json={"muted_notifications": ["break_glass_started"]},
        headers=asha.headers,
    )
    assert unsafe.status_code == 422  # safety notices can never be turned off
    ok = client.put(
        "/me/preferences",
        json={"time_zone": "Europe/London", "muted_notifications": ["dependency_update"]},
        headers=asha.headers,
    )
    assert ok.status_code == 200
    assert ok.json()["time_zone"] == "Europe/London"
    assert ok.json()["muted_notifications"] == ["dependency_update"]

    with sessions.begin() as db:
        db.add(Notification(user_id=asha.id, kind="dependency_update", payload={}))
        db.add(Notification(user_id=asha.id, kind="break_glass_started", payload={}))
    shown = client.get("/notifications", headers=asha.headers).json()
    assert [n["kind"] for n in shown] == ["break_glass_started"]
    assert client.get("/me/counts", headers=asha.headers).json()["inbox"] == 1

    cleared = client.put("/me/preferences", json={"time_zone": None}, headers=asha.headers)
    assert cleared.json()["time_zone"] is None


def login(client: TestClient, username: str, agent: str) -> dict:
    r = client.post(
        "/auth/login",
        json={"username": username, "password": PASSWORD},
        headers={"User-Agent": agent},
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_sessions_list_and_sign_out_at_once(client: TestClient, make_actor: MakeActor) -> None:
    make_actor("asha")
    phone = login(client, "asha", "Phone browser")
    laptop = login(client, "asha", "Laptop browser")
    phone_h = {"Authorization": f"Bearer {phone['access_token']}"}
    laptop_h = {"Authorization": f"Bearer {laptop['access_token']}"}

    listed = client.get("/me/sessions", headers=laptop_h).json()
    devices = {s["device"]: s for s in listed}
    assert {"Phone browser", "Laptop browser"} <= set(devices)
    assert devices["Laptop browser"]["current"] and not devices["Phone browser"]["current"]

    # A refresh keeps the session (same id, same device).
    refreshed = client.post("/auth/refresh", json={"refresh_token": phone["refresh_token"]}).json()
    phone_h = {"Authorization": f"Bearer {refreshed['access_token']}"}
    again = {s["device"]: s for s in client.get("/me/sessions", headers=phone_h).json()}
    assert again["Phone browser"]["id"] == devices["Phone browser"]["id"]
    assert again["Phone browser"]["current"]

    # Signing the phone out ends it at once, not when its access token expires.
    out = client.post(f"/me/sessions/{devices['Phone browser']['id']}/sign-out", headers=laptop_h)
    assert out.status_code == 204
    assert client.get("/auth/me", headers=phone_h).status_code == 401
    assert (
        client.post("/auth/refresh", json={"refresh_token": refreshed["refresh_token"]}).status_code
        == 401
    )
    assert client.get("/auth/me", headers=laptop_h).status_code == 200
    assert client.post(f"/me/sessions/{uuid.uuid4()}/sign-out", headers=laptop_h).status_code == 404

    # Everywhere: this session too.
    assert client.post("/me/sessions/sign-out-all", headers=laptop_h).status_code == 204
    assert client.get("/auth/me", headers=laptop_h).status_code == 401


def test_someone_elses_session_cannot_be_signed_out(
    client: TestClient, make_actor: MakeActor
) -> None:
    make_actor("asha")
    bob = make_actor("bob")
    asha = login(client, "asha", "Asha browser")
    asha_h = {"Authorization": f"Bearer {asha['access_token']}"}
    [mine] = [s for s in client.get("/me/sessions", headers=asha_h).json() if s["current"]]
    assert (
        client.post(f"/me/sessions/{mine['id']}/sign-out", headers=bob.headers).status_code == 404
    )
    assert client.get("/auth/me", headers=asha_h).status_code == 200


def test_shares_list_only_my_meetings(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    asha, bob, carol = make_actor("asha"), make_actor("bob"), make_actor("carol")
    mine = meeting(sessions, asha, "Launch sync", 1, [("Speaker 1", "We launch in March.")])
    theirs = meeting(sessions, bob, "Bob sync", 2, [("Speaker 1", "Budget review.")])
    meeting(sessions, asha, "Private", 3, [("Speaker 1", "Notes.")])
    with sessions.begin() as db:
        db.add(ConversationAccess(conversation_id=mine, user_id=bob.id, level=AccessLevel.EDITOR))
        db.add(
            ConversationAccess(conversation_id=theirs, user_id=asha.id, level=AccessLevel.VIEWER)
        )
        db.add(
            ConversationAccess(conversation_id=theirs, user_id=carol.id, level=AccessLevel.VIEWER)
        )
    shares = client.get("/me/shares", headers=asha.headers).json()
    assert [(s["title"], [(w["name"], w["level"]) for w in s["shared_with"]]) for s in shares] == [
        ("Launch sync", [("bob", "editor")])
    ]


def test_download_my_data_is_redacted_scoped_and_audited(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    asha, bob = make_actor("asha"), make_actor("bob")
    mine = meeting(
        sessions,
        asha,
        "Launch sync",
        1,
        [("Speaker 1", "We launch in March."), ("Speaker 2", "Call me on 9876543210.")],
    )
    meeting(sessions, bob, "Bob only", 2, [("Speaker 1", "Bob's plan.")])
    with sessions.begin() as db:
        segs = db.scalars(
            select(TranscriptSegment).where(TranscriptSegment.conversation_id == mine)
        ).all()
        summary = Summary(
            conversation_id=mine,
            transcript_id=segs[0].transcript_id,
            model="m",
            prompt_version="p",
            raw_output_key="k",
        )
        db.add(summary)
        db.flush()
        db.add(
            SummaryItem(
                summary_id=summary.id,
                conversation_id=mine,
                kind=SummaryItemKind.DECISION,
                position=0,
                text="Launch in March.",
                verdict="supported",
            )
        )
        db.add(
            SummaryItem(
                summary_id=summary.id,
                conversation_id=mine,
                kind=SummaryItemKind.POINT,
                position=1,
                text="An unsupported claim.",
                verdict="unsupported",
            )
        )

    r = client.get("/me/export", headers=asha.headers)
    assert r.status_code == 200
    assert r.headers["content-disposition"].startswith('attachment; filename="smriti-my-data-')
    body = r.json()
    assert [m["title"] for m in body["meetings"]] == ["Launch sync"]
    lines = [line["text"] for line in body["meetings"][0]["transcript"]]
    assert lines[0] == "We launch in March."
    assert "9876543210" not in r.text  # the redacted view
    assert [i["text"] for i in body["meetings"][0]["summary"]] == ["Launch in March."]
    assert "Bob" not in r.text
    with sessions() as db:
        entry = db.scalars(select(AuditLog).where(AuditLog.resource_type == "my_data")).one()
        assert entry.action == "export" and entry.details["meetings"] == 1
        assert "March" not in str(entry.details)


def test_feedback_reaches_my_admins_only(
    client: TestClient, make_actor: MakeActor, sessions: sessionmaker[Session]
) -> None:
    asha = make_actor("asha")
    admin = make_actor("root", Role.ADMIN)
    r = client.post(
        "/feedback",
        json={"message": "The tabs are great.", "page": "/settings"},
        headers=asha.headers,
    )
    assert r.status_code == 202 and r.json() == {"admins": 1}
    [n] = client.get("/notifications", headers=admin.headers).json()
    assert n["kind"] == "feedback" and n["payload"]["message"] == "The tabs are great."
    assert client.get("/notifications", headers=asha.headers).json() == []
    assert client.post("/feedback", json={"message": "x"}, headers=asha.headers).status_code == 422


def test_admin_provider_view_is_read_only_and_for_admins(
    client: TestClient, make_actor: MakeActor
) -> None:
    asha = make_actor("asha")
    admin = make_actor("root", Role.ADMIN)
    assert client.get("/admin/settings/providers", headers=asha.headers).status_code == 403
    rows = client.get("/admin/settings/providers", headers=admin.headers).json()
    envs = {r["env"] for r in rows}
    assert {"ASR_PROVIDERS", "SPEAKER_MATCH_THRESHOLD", "LLM_MODEL"} <= envs
    text = str(rows).lower()
    assert "secret" not in text and "token" not in text and "http" not in text
    about = client.get("/about", headers=asha.headers).json()
    assert about["version"] and "environment" in about
    assert about["web_build"] is None  # no web build in tests (Vite serves it in development)
