import uuid
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select

from app.database import SessionLocal
from app.models import Message, PushOutbox

from .conftest import bearer, open_conversation, send

ANA, BETO, CARLA = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def pending_pushes() -> list[PushOutbox]:
    with SessionLocal() as db:
        return list(db.scalars(select(PushOutbox)))


def test_auth_is_required(client):
    assert client.get("/conversations").status_code == 401
    assert client.post("/conversations", json={"recipientId": str(BETO)}).status_code == 401


def test_identity_down_fails_closed(client, fake_identity):
    fake_identity.unavailable = True
    assert client.get("/conversations", headers=bearer(ANA)).status_code == 503


def test_opening_twice_returns_the_same_conversation_from_both_sides(client):
    assert open_conversation(client, ANA, BETO) == open_conversation(client, BETO, ANA)


def test_cannot_message_yourself(client):
    response = client.post("/conversations", json={"recipientId": str(ANA)}, headers=bearer(ANA))
    assert response.status_code == 422


def test_ca1_blocks_opening_and_sending(client, fake_permissions):
    conversation_id = open_conversation(client, ANA, BETO)
    fake_permissions.allowed = False

    opened = client.post("/conversations", json={"recipientId": str(BETO)}, headers=bearer(ANA))
    assert opened.status_code == 403
    assert send(client, ANA, conversation_id).status_code == 403


def test_revalidates_on_every_send_but_history_stays_readable(client, fake_permissions):
    conversation_id = open_conversation(client, ANA, BETO)
    assert send(client, ANA, conversation_id, "antes").status_code == 201

    fake_permissions.allowed = False
    assert send(client, ANA, conversation_id, "después").status_code == 403

    history = client.get(f"/conversations/{conversation_id}/messages", headers=bearer(ANA))
    assert [m["text"] for m in history.json()["items"]] == ["antes"]


def test_unverifiable_permissions_reject_the_send(client, fake_permissions):
    conversation_id = open_conversation(client, ANA, BETO)
    fake_permissions.unavailable = True
    assert send(client, ANA, conversation_id).status_code == 503
    assert pending_pushes() == []


def test_foreign_and_missing_conversations_are_the_same_404(client):
    conversation_id = open_conversation(client, ANA, BETO)
    for path_id in (conversation_id, str(uuid.uuid4())):
        assert send(client, CARLA, path_id).status_code == 404
        read = client.get(f"/conversations/{path_id}/messages", headers=bearer(CARLA))
        assert read.status_code == 404
        marked = client.post(
            f"/conversations/{path_id}/read", json={"lastReadSeq": 1}, headers=bearer(CARLA)
        )
        assert marked.status_code == 404


def test_retry_with_same_client_id_does_not_duplicate_or_push_again(client):
    conversation_id = open_conversation(client, ANA, BETO)
    client_id = uuid.uuid4()

    first = send(client, ANA, conversation_id, "hola", client_id)
    retry = send(client, ANA, conversation_id, "hola", client_id)

    assert (first.status_code, retry.status_code) == (201, 200)
    assert first.json()["id"] == retry.json()["id"]
    assert len(pending_pushes()) == 1


def test_concurrent_sends_get_consecutive_seq_with_no_duplicates(client):
    conversation_id = open_conversation(client, ANA, BETO)
    client_id = uuid.uuid4()
    client_ids = [client_id, client_id, *[uuid.uuid4() for _ in range(18)]]

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(
            pool.map(lambda cid: send(client, ANA, conversation_id, "x", cid), client_ids)
        )

    assert all(r.status_code in (200, 201) for r in responses)
    with SessionLocal() as db:
        sequences = sorted(
            db.scalars(
                select(Message.seq).where(Message.conversation_id == uuid.UUID(conversation_id))
            )
        )
    assert sequences == list(range(1, 20))


def test_ca4_loads_latest_50_and_paginates_older(client):
    conversation_id = open_conversation(client, ANA, BETO)
    for number in range(1, 56):
        assert send(client, ANA, conversation_id, f"m{number}").status_code == 201
    url = f"/conversations/{conversation_id}/messages"

    latest = client.get(url, headers=bearer(BETO)).json()
    assert [m["seq"] for m in latest["items"]] == list(range(6, 56))
    assert latest["hasMore"] is True

    older = client.get(url, params={"before": 6}, headers=bearer(BETO)).json()
    assert [m["seq"] for m in older["items"]] == [1, 2, 3, 4, 5]
    assert older["hasMore"] is False

    assert client.get(url, params={"limit": 51}, headers=bearer(BETO)).status_code == 422
    both = client.get(url, params={"before": 6, "after": 1}, headers=bearer(BETO))
    assert both.status_code == 422


def test_after_recovers_what_was_missed_in_ascending_order(client):
    conversation_id = open_conversation(client, ANA, BETO)
    for number in range(1, 6):
        send(client, ANA, conversation_id, f"m{number}")
    url = f"/conversations/{conversation_id}/messages"

    page = client.get(url, params={"after": 2, "limit": 2}, headers=bearer(BETO)).json()
    assert [m["seq"] for m in page["items"]] == [3, 4]
    assert page["hasMore"] is True


def test_conversation_list_has_preview_and_unread_counts(client):
    with_beto = open_conversation(client, ANA, BETO)
    with_carla = open_conversation(client, ANA, CARLA)
    open_conversation(client, ANA, uuid.uuid4())  # Sin mensajes: no aparece.
    send(client, BETO, with_beto, "uno")
    send(client, BETO, with_beto, "dos")
    send(client, ANA, with_beto, "mía")
    send(client, CARLA, with_carla, "última")

    items = client.get("/conversations", headers=bearer(ANA)).json()["items"]

    assert [item["id"] for item in items] == [with_carla, with_beto]
    assert items[0]["otherUserId"] == str(CARLA)
    assert items[0]["lastMessage"]["text"] == "última"
    assert items[0]["unreadCount"] == 1
    # Los mensajes propios no cuentan como no leídos.
    assert items[1]["unreadCount"] == 2

    beto_side = client.get("/conversations", headers=bearer(BETO)).json()["items"]
    assert beto_side[0]["unreadCount"] == 1


def test_mark_read_only_moves_forward_and_is_capped(client):
    conversation_id = open_conversation(client, ANA, BETO)
    for _ in range(3):
        send(client, BETO, conversation_id)

    def mark(seq):
        response = client.post(
            f"/conversations/{conversation_id}/read",
            json={"lastReadSeq": seq},
            headers=bearer(ANA),
        )
        assert response.status_code == 204
        return client.get("/conversations", headers=bearer(ANA)).json()["items"][0]

    assert mark(2)["unreadCount"] == 1
    assert mark(1)["lastReadSeq"] == 2
    capped = mark(999)
    assert capped["lastReadSeq"] == 3
    assert capped["unreadCount"] == 0
    # El tope evita que un mensaje futuro nazca como leído.
    send(client, BETO, conversation_id)
    assert client.get("/conversations", headers=bearer(ANA)).json()["items"][0]["unreadCount"] == 1


def test_conversation_list_pagination(client):
    created = []
    for _ in range(3):
        other = uuid.uuid4()
        conversation_id = open_conversation(client, ANA, other)
        send(client, other, conversation_id)
        created.append(conversation_id)

    first = client.get("/conversations", params={"limit": 2}, headers=bearer(ANA)).json()
    assert [item["id"] for item in first["items"]] == [created[2], created[1]]
    second = client.get(
        "/conversations", params={"limit": 2, "cursor": first["nextCursor"]}, headers=bearer(ANA)
    ).json()
    assert [item["id"] for item in second["items"]] == [created[0]]
    assert second["nextCursor"] is None

    bad = client.get("/conversations", params={"cursor": "***"}, headers=bearer(ANA))
    assert bad.status_code == 422


def test_account_deletion_removes_their_messages_and_is_idempotent(client):
    key = {"X-Internal-Api-Key": "test-internal-key"}
    conversation_id = open_conversation(client, ANA, BETO)
    only_ana = open_conversation(client, ANA, CARLA)
    send(client, ANA, conversation_id, "de ana")
    send(client, BETO, conversation_id, "de beto")
    send(client, ANA, only_ana, "de ana a carla")

    assert client.post(f"/internal/users/{ANA}/deleted").status_code == 401
    deleted = client.post(f"/internal/users/{ANA}/deleted", headers=key)

    assert deleted.status_code == 200
    assert deleted.json() == {"deletedMessages": 2, "deletedConversations": 1}
    # Conserva lo del otro; la conversación que quedó vacía desaparece.
    items = client.get("/conversations", headers=bearer(BETO)).json()["items"]
    assert items[0]["lastMessage"]["text"] == "de beto"
    assert client.get("/conversations", headers=bearer(CARLA)).json()["items"] == []
    assert all(p.actor_id != ANA and p.recipient_id != ANA for p in pending_pushes())

    again = client.post(f"/internal/users/{ANA}/deleted", headers=key)
    assert again.json() == {"deletedMessages": 0, "deletedConversations": 0}


def test_conversations_include_the_other_user_resolved_in_one_batch(client, fake_profiles):
    with_beto = open_conversation(client, ANA, BETO)
    with_carla = open_conversation(client, ANA, CARLA)
    send(client, BETO, with_beto, "hola")
    send(client, CARLA, with_carla, "hola")
    fake_profiles.calls.clear()

    items = client.get("/conversations", headers=bearer(ANA)).json()["items"]

    assert {item["otherUser"]["id"] for item in items} == {str(BETO), str(CARLA)}
    assert items[0]["otherUser"]["username"] == f"@u{CARLA.hex[:8]}"
    # Una sola llamada a identity por página, no una por conversación.
    assert len(fake_profiles.calls) == 1


def test_opening_returns_the_other_user(client):
    response = client.post("/conversations", json={"recipientId": str(BETO)}, headers=bearer(ANA))

    assert response.json()["otherUser"]["id"] == str(BETO)


def test_a_suspended_or_deleted_account_comes_as_null(client, fake_profiles):
    conversation = open_conversation(client, ANA, BETO)
    send(client, BETO, conversation, "hola")
    fake_profiles.missing.add(BETO)

    item = client.get("/conversations", headers=bearer(ANA)).json()["items"][0]

    assert item["otherUserId"] == str(BETO)
    assert item["otherUser"] is None


def test_identity_down_for_profiles_returns_503(client, fake_profiles):
    conversation = open_conversation(client, ANA, BETO)
    send(client, BETO, conversation, "hola")
    fake_profiles.unavailable = True

    assert client.get("/conversations", headers=bearer(ANA)).status_code == 503
    assert (
        client.post(
            "/conversations", json={"recipientId": str(CARLA)}, headers=bearer(ANA)
        ).status_code
        == 503
    )
