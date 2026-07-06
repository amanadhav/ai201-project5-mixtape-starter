"""
tests/test_notifications.py — Mixtape

Regression tests for notification creation on interactions.

test_rating_a_friends_song_notifies_the_sharer is a regression test for Issue #4
("notified on playlist-add but not on rating"). Against the buggy code — where
rate_song() persisted the Rating but never called create_notification() — this test
fails because the sharer receives zero notifications.
"""

import pytest
from app import create_app, db
from models import User, Song, Notification
from services.notification_service import rate_song, get_notifications


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    with app.app_context():
        db.create_all()
        yield app
        db.drop_all()


@pytest.fixture
def seed(app):
    """A song shared by `sharer`, plus a separate `rater` user."""
    with app.app_context():
        sharer = User(username="sharer", email="sharer@example.com")
        rater = User(username="rater", email="rater@example.com")
        db.session.add_all([sharer, rater])
        db.session.flush()

        song = Song(title="Test Track", artist="Tester", shared_by=sharer.id)
        db.session.add(song)
        db.session.commit()
        yield {"sharer": sharer, "rater": rater, "song": song}


def test_rating_a_friends_song_notifies_the_sharer(app, seed):
    """
    Regression test for Issue #4: when a user rates someone else's song, the
    original sharer should receive a 'song_rated' notification.
    Fails against the buggy code (no notification was ever created).
    """
    with app.app_context():
        sharer_id = seed["sharer"].id
        rater_id = seed["rater"].id
        song_id = seed["song"].id

        assert get_notifications(sharer_id) == []

        rate_song(rater_id, song_id, 5)

        notifs = get_notifications(sharer_id)
        assert len(notifs) == 1
        assert notifs[0]["type"] == "song_rated"


def test_rating_your_own_song_does_not_notify(app, seed):
    """A user rating their own shared song should not notify themselves."""
    with app.app_context():
        sharer_id = seed["sharer"].id
        song_id = seed["song"].id

        rate_song(sharer_id, song_id, 4)

        assert get_notifications(sharer_id) == []


def test_updating_a_rating_does_not_re_notify(app, seed):
    """Editing an existing rating's score should not create a duplicate notification."""
    with app.app_context():
        sharer_id = seed["sharer"].id
        rater_id = seed["rater"].id
        song_id = seed["song"].id

        rate_song(rater_id, song_id, 3)
        rate_song(rater_id, song_id, 5)  # update, not a new rating

        assert len(get_notifications(sharer_id)) == 1
