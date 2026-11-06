import uuid

from app.hub import (
    CLOSE_REPLACED,
    CLOSE_TRY_AGAIN_LATER,
    CloseRequest,
    Connection,
    ConnectionHub,
)

USER = uuid.uuid4()


def test_publish_reaches_every_connection_of_the_user_only():
    hub = ConnectionHub()
    first, second, other = Connection(USER), Connection(USER), Connection(uuid.uuid4())
    for connection in (first, second, other):
        hub.add(connection)

    hub.publish(USER, {"type": "message.created"})

    assert first.queue.get_nowait() == {"type": "message.created"}
    assert second.queue.get_nowait() == {"type": "message.created"}
    assert other.queue.empty()


def test_is_connected_follows_add_and_remove():
    hub = ConnectionHub()
    connection = Connection(USER)
    assert not hub.is_connected(USER)
    hub.add(connection)
    assert hub.is_connected(USER)
    hub.remove(connection)
    assert not hub.is_connected(USER)
    hub.remove(connection)  # Idempotente: lo llama siempre el finally del socket.


def test_connection_over_the_limit_closes_the_oldest():
    hub = ConnectionHub(max_connections_per_user=2)
    oldest, middle, newest = Connection(USER), Connection(USER), Connection(USER)
    for connection in (oldest, middle, newest):
        hub.add(connection)

    assert oldest.queue.get_nowait() == CloseRequest(CLOSE_REPLACED)
    assert middle.queue.empty()
    assert newest.queue.empty()
    hub.publish(USER, {"n": 1})
    assert oldest.queue.empty()
    assert middle.queue.get_nowait() == {"n": 1}


def test_slow_client_is_closed_and_stops_counting_as_connected():
    hub = ConnectionHub()
    slow = Connection(USER, queue_size=1)
    hub.add(slow)

    hub.publish(USER, {"n": 1})
    assert hub.is_connected(USER)
    hub.publish(USER, {"n": 2})

    # Sin conexión registrada, el próximo mensaje genera push en vez de perderse el aviso.
    assert not hub.is_connected(USER)
    assert slow.queue.get_nowait() == CloseRequest(CLOSE_TRY_AGAIN_LATER)
    assert slow.queue.empty()


def test_closing_connection_accepts_nothing_more():
    connection = Connection(USER)
    connection.request_close(1000)
    connection.request_close(1001)
    assert not connection.offer({"n": 1})
    assert connection.queue.get_nowait() == CloseRequest(1000)
    assert connection.queue.empty()


def test_close_all_closes_every_user():
    hub = ConnectionHub()
    first, second = Connection(USER), Connection(uuid.uuid4())
    hub.add(first)
    hub.add(second)
    hub.close_all(1012)
    assert first.queue.get_nowait() == CloseRequest(1012)
    assert second.queue.get_nowait() == CloseRequest(1012)
    assert not hub.is_connected(USER)
