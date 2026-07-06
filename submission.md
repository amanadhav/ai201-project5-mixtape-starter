# Project 5: Mixtape Bug Hunt — Submission

## AI Usage

I used Kiro (an AI coding assistant) throughout, primarily for **navigation and
verification** rather than for generating fixes. Specific uses:

1. **Codebase orientation.** I had the AI read the `services/` and `routes/` files
   and summarize each module's responsibility and the route→service call chains.
   This produced the codebase map faster than reading cold, and I confirmed each
   claim by reading the files myself (e.g., checking that `add_to_playlist` really
   does call `create_notification` while `rate_song` does not).

2. **Tracing Issue #3 (search duplicates).** This was the most valuable
   collaboration. I initially expected the `outerjoin(song_tags)` to duplicate
   multi-tag songs, but the live endpoint returned no duplicates. Rather than
   trusting the surface behavior, I used the AI to help design a discriminating
   experiment: run the query both ways — the legacy `db.session.query(...).all()`
   the code uses, versus the SQLAlchemy 2.0 `select(...).scalars().all()` style.
   That showed the 3-tag song returning once vs three times, revealing that the
   duplication is real but currently masked by the legacy `Query` API's
   identity-map deduplication. I verified this empirically before writing a word of
   the RCA.

3. **Clarifying `datetime.weekday()` for Issue #1.** Once I'd narrowed the streak
   bug to the `today.weekday() != 6` guard, I confirmed the exact semantics
   (Monday = 0, Sunday = 6) and reasoned through why that made Sundays reset. I
   validated the diagnosis by running the function with real Saturday/Sunday/Monday
   datetimes rather than taking the explanation on faith.

**Where I had to course-correct the AI / verify myself:**
- The AI's first instinct for Issue #3 was to "add `.distinct()`." I read the query
  and realized the `song_tags` join is entirely unnecessary (the filter never uses
  it and tags load via the relationship), so I **removed the join** instead — a
  fix at the root cause rather than a mask over it. I confirmed the fix holds under
  *both* query APIs.
- For Issue #4, an AI suggestion would notify on every score change; I judged that
  to be notification spam and restricted it to genuinely new ratings, mirroring
  `add_to_playlist`'s existing "only if not already present" guard.
- Every reproduction and side-effect check in this document was run against the
  actual seeded database or the test suite; I did not rely on the AI's description
  of behavior without executing it.

## Milestone 1: Codebase Map

Mixtape is a Flask REST API for a social music app. It follows a clean three-layer
architecture: **routes** (HTTP parsing/formatting) → **services** (business logic) →
**models** (SQLAlchemy ORM / persistence). All business logic lives in `services/`;
that is also where all five bugs live.

### Main files and their roles

| File | Responsibility |
|------|----------------|
| `app.py` | Flask application factory (`create_app`). Configures the SQLite DB, initializes the shared `db` (SQLAlchemy) object, registers the four blueprints under their URL prefixes (`/songs`, `/playlists`, `/users`, `/feed`), and calls `db.create_all()`. |
| `models.py` | Defines all data entities and three association tables. Each model has a `to_dict()` used for JSON responses. |
| `routes/songs.py` | Endpoints for song search (`GET /songs/search`), song detail (`GET /songs/<id>`), rating (`POST /songs/<id>/rate`), and recording a listen (`POST /songs/<id>/listen`). |
| `routes/playlists.py` | Create a playlist, get its metadata, get its songs (`GET /playlists/<id>/songs`), and add a song (`POST /playlists/<id>/songs`). |
| `routes/users.py` | User profile, streak (`GET /users/<id>/streak`), notifications list, and mark-as-read. |
| `routes/feed.py` | "Friends Listening Now" (`GET /feed/<id>/listening-now`) and the general activity feed. |
| `services/streak_service.py` | Records listening events and updates the consecutive-day listening streak. |
| `services/feed_service.py` | Builds the "friends listening now" feed (recent, deduped by friend) and the activity feed. |
| `services/search_service.py` | Song search by title/artist, joined to tags. |
| `services/notification_service.py` | Creates/retrieves notifications; also owns `add_to_playlist` and `rate_song` (the interaction actions that should notify a song's sharer). |
| `services/playlist_service.py` | Playlist creation and ordered song retrieval. |
| `seed_data.py` | Drops and recreates the DB with 5 users (with friendships), 13 songs (0/1/3-tag variants), 3 playlists, listening events (recent + old), streaks, and one sample playlist-add notification. |

### Data model (`models.py`)

Six models plus three association tables:

- **User** — has `listening_streak`, `last_listened_at`, and a self-referential
  many-to-many `friends` relationship via the `friendships` table.
- **Song** — shared by a user (`shared_by`), has `ratings`, `listening_events`,
  and many-to-many `tags` via `song_tags`.
- **Tag**, **Rating** (unique per user+song), **ListeningEvent**, **Playlist**,
  **Notification**.
- Association tables: `friendships` (symmetric, stored bidirectionally),
  `song_tags`, and `playlist_entries`. `playlist_entries` is a join table with an
  extra **`position`** column — songs in a playlist have an explicit ordering, not
  just insertion order.

### Data flow trace — user rates a song

1. `POST /songs/<song_id>/rate` with JSON `{user_id, score}` hits `rate()` in
   `routes/songs.py`, which parses the body and calls
   `notification_service.rate_song(user_id, song_id, score)`.
2. `rate_song()` validates the score (1–5), loads the `Song` and rating `User`,
   then either updates an existing `Rating` (unique per user+song) or creates a
   new one, and commits.
3. It returns the `Rating`, which the route serializes with `to_dict()` and
   returns as `201`.

> Compare this to the *working* notification path: `add_to_playlist()` in the same
> service, after appending the song, calls `create_notification(...)` to notify
> `song.shared_by`. `rate_song()` has no equivalent call — this is the architectural
> root cause of Issue #4.

### Data flow trace — friends listening now

1. `GET /feed/<user_id>/listening-now` → `feed.listening_now()` →
   `feed_service.get_friends_listening_now(user_id)`.
2. The service computes a `cutoff = now - RECENT_THRESHOLD`, collects the user's
   `friend_ids`, and queries `ListeningEvent`s from those friends newer than the
   cutoff, ordered most-recent-first.
3. It walks the events, keeping only the first (most recent) event per friend, and
   returns `{friend, song, listened_at}` dicts.

### Patterns I noticed

- **Thin routes, fat services.** Every route does only input parsing and JSON
  formatting, then delegates to exactly one service function. All logic and DB
  access is in `services/`. Bugs are therefore traced route → service.
- **`to_dict()` everywhere.** Every model owns its serialization; routes never
  build dicts by hand.
- **UTC-aware timestamps** via `datetime.now(timezone.utc)`. The streak code even
  defensively re-attaches `tzinfo` when reading `last_listened_at` back from SQLite
  (which stores naive datetimes).
- **`db.session.get(Model, id)`** is the standard single-row lookup; list queries
  use `db.session.query(...)`.

---

## Issue triage (all five read)

| # | Title | Service | Reproduces as-is? | Root cause (short) |
|---|-------|---------|-------------------|--------------------|
| 1 | Streak keeps resetting | `streak_service.py` | Yes (on Sundays) | `update_listening_streak` guards the increment with `today.weekday() != 6`, so a listen on Sunday resets the streak to 1 instead of incrementing. |
| 2 | Listening Now shows people from yesterday | `feed_service.py` | Yes | `RECENT_THRESHOLD = 24 hours` — far too wide for "now", so events up to a day old appear. |
| 3 | Same song shows up twice in search | `search_service.py` | **Latent** | The `outerjoin(song_tags)` fans out one row per tag. Currently masked because the legacy `Query.all()` API dedupes entities by identity; switching to the 2.0 `select().scalars().all()` style exposes triplicate rows for 3-tag songs. Verified empirically. |
| 4 | Notified on playlist-add but not on rating | `notification_service.py` | Yes | `rate_song()` never calls `create_notification()`, unlike `add_to_playlist()`. Architectural omission, not a typo. |
| 5 | Last song in a playlist never shows | `playlist_service.py` | Yes | `get_playlist_songs` returns `songs[:-1]`, slicing off the final song. |

**Plan:** The three I'll fix first are the ones with the clearest user impact and
unambiguous reproduction — **#5 (last song)**, **#4 (rating notifications)**, and
**#1 (streak Sunday reset)**. As stretch, I'll also fix **#2 (feed threshold)** and
**#3 (search duplicates)**, since I've already confirmed the root cause of #3 with a
direct `select()` reproduction.

### AI tool disclosure
I used Kiro (AI assistant) to help read and trace the service/route call chains and
to empirically confirm the Issue #3 reproduction (comparing legacy `Query.all()` vs
`select().scalars().all()` behavior). All root-cause conclusions were verified by
reading the code and running the app/DB directly.

---

## Milestone 3: Root Cause Analysis Entries

### Issue #5 — The last song in a playlist never shows up

**How I reproduced it.** Seed data gives every playlist 7 songs. I called the
service directly against "Late Night Vibes" (`get_playlist_songs('7bc4be87-...')`)
and it returned only 6 songs — `['Midnight Drive', 'Still Waters', 'First Light',
'Block Party', 'Late Night Session', 'Golden Hour']`. "Free Throws" at position 7
was missing. Same behavior on every playlist: exactly the highest-position song is
absent. (This is the endpoint `GET /playlists/<id>/songs`.)

**How I found the root cause.** Traced route → service: `routes/playlists.py`
`get_songs()` delegates straight to `playlist_service.get_playlist_songs()`. The
query itself is correct — it joins `playlist_entries`, filters by playlist, and
orders ascending by `position`. The bug was in the very last line: the return
statement sliced the ordered list with `songs[:-1]`. The docstring even claims
"This function returns all songs in the playlist," which contradicted the slice —
that mismatch is what made me certain this was the cause, not just a suspect.

**The root cause.** `return [song.to_dict() for song in songs[:-1]]`. The `[:-1]`
slice drops the last element of the list. Because the list is ordered ascending by
`position`, "the last element" is always the highest-position (most recently
ordered) song, so it was silently truncated from every response.

**My fix and side-effect check.** Changed `songs[:-1]` to `songs`, returning the
full ordered list. Verified all three playlists now return 7/7 songs in correct
position order, and that the final song is present (`Lagos to London` for "Study
Mode"). Checked the empty-playlist path — `[]` iterates safely, same as before.
Re-ran the full test suite: all playlist tests pass; no other code references this
function's truncation behavior.

**Commit:** `fix: return all playlist songs instead of dropping the last position`

### Issue #4 — Notified when a friend adds my song to a playlist, but not when they rate it

**How I reproduced it.** "Crown Heights Anthem" is shared by *simone*. I called
`rate_song(nova_id, song_id, 5)` and then `get_notifications(simone_id)`. Simone's
notification count stayed at 0 after nova rated her song. For contrast I confirmed
the playlist path works: the seed data ships one `song_added_to_playlist`
notification, and `add_to_playlist()` creates one on each new add.

**How I found the root cause.** The hint said this was architectural, not a typo,
so I compared the two interaction handlers in `notification_service.py`
side-by-side. `add_to_playlist()` ends with an explicit `create_notification(...)`
call guarded by `if song.shared_by != added_by_user_id`. `rate_song()` had the
same shape (load song, load actor, mutate, commit) but simply stopped after
`db.session.commit()` and returned — there was no `create_notification` call at
all. That structural gap between two otherwise-parallel functions was the moment I
was certain.

**The root cause.** `rate_song()` persisted the `Rating` but never generated a
notification for the song's original sharer. The notification feature was only ever
wired into `add_to_playlist()`; the rating path was missing the entire notify step.
It was an omission of behavior, not an incorrect line.

**My fix and side-effect check.** After the commit, I added a `create_notification`
call of type `song_rated` addressed to `song.shared_by`, mirroring
`add_to_playlist()`. I added two guards: skip when the rater is the sharer
(`song.shared_by != user_id`), and only notify on a genuinely *new* rating
(`is_new_rating`) so editing a score doesn't spam the sharer — this mirrors
`add_to_playlist`'s "only if not already present" guard. Verified: a new cross-user
rating creates exactly one notification with a correct body; re-rating (score
update) and self-rating create none; the returned `Rating` and the update path are
unchanged. Existing tests still pass (the only failure is the unrelated Issue #1).

**Commit:** `fix: notify song sharer when their song is rated`

### Issue #1 — My listening streak keeps resetting

**How I reproduced it.** This bug is conditional on the day of week. I called
`update_listening_streak` with a controlled Saturday datetime, then a Sunday
datetime one day later. Saturday set the streak to 1 (expected); Sunday reset it
back to 1 instead of incrementing to 2. As a control, Friday→Saturday correctly
produced 2. The repo's own `tests/test_streaks.py::test_streak_increments_on_sunday`
also fails against the original code, confirming the report.

**How I found the root cause.** Traced `POST /songs/<id>/listen` → `streak_service.
record_listening_event` → `update_listening_streak`. The date math (`today`,
`last_date`, `days_since_last`) all looked correct. The branch that decides whether
to increment was the only place day-of-week appeared:
`elif days_since_last == 1 and today.weekday() != 6:`. I checked what
`datetime.weekday()` returns — Monday is 0 and **Sunday is 6** — which made the
extra `!= 6` condition immediately suspicious, since there is no rule that streaks
shouldn't count on Sundays.

**The root cause.** The increment branch required both that exactly one calendar day
had passed *and* that today was not Sunday (`today.weekday() != 6`). Python's
`datetime.weekday()` returns 6 for Sunday, so any listen on a Sunday failed that
guard, fell through to the `else`, and reset the streak to 1 — even when the user
had listened the day before. A user listening every day would see their streak
wiped every Sunday. The `!= 6` clause had no legitimate purpose; it was the entire
bug.

**My fix and side-effect check.** Removed the `and today.weekday() != 6` clause so
the branch is simply `elif days_since_last == 1:`. Verified both sides of the
boundary: Saturday→Sunday→Monday now yields 3; a skipped day (Mon→Wed) still resets
to 1; two listens on the same day stay at 1; and the first-ever listen still starts
at 1. The previously-failing `test_streak_increments_on_sunday` now passes and the
full suite is green (13 passed).

**Commit:** `fix: remove Sunday guard so streak increments on consecutive days`

### Issue #2 — Friends Listening Now shows people from yesterday (stretch)

**How I reproduced it.** The feed dedupes to each friend's *most recent* listen, so
with fresh seed data all friends showed sub-30-minute events and the bug hid. To
surface it I put a friend (darius) into the exact reported state: I deleted his
recent events and gave him a single listen 20 hours ago, then called
`get_friends_listening_now(nova_id)`. Darius still appeared in the "now" feed at
"20.0 hours ago" — i.e. a person from yesterday.

**How I found the root cause.** Traced `GET /feed/<id>/listening-now` →
`feed_service.get_friends_listening_now`. The dedup loop and ordering were fine; the
only thing that decides "recent" is `cutoff = now - RECENT_THRESHOLD` combined with
the `ListeningEvent.listened_at >= cutoff` filter. I jumped to the module constant
and saw `RECENT_THRESHOLD = timedelta(hours=24)`. Comparing that against the seed
data's own comments ("recent = within the past 30 minutes", "older = 1–14 days ago")
confirmed the window was an order of magnitude too wide for a live "listening now"
view.

**The root cause.** `RECENT_THRESHOLD` was set to 24 hours. The query admits every
event with `listened_at >= now - 24h`, so any friend active at any point in the last
day qualifies as "listening now." A listen from 20 hours ago (yesterday) passes the
filter, which is exactly the reported symptom.

**My fix and side-effect check.** Changed `RECENT_THRESHOLD` to
`timedelta(minutes=30)`, matching the "now" semantics the seed data assumes. After
the fix, the 20-hours-ago friend disappears from listening-now while sub-30-minute
friends remain. Critically, I checked `get_activity_feed()` in the same module: its
docstring says it is deliberately *not* recency-filtered, and indeed it builds its
own query with no reference to `RECENT_THRESHOLD` — so the older events (including
darius') still appear there. The two feeds have independent windows, so narrowing
the "now" threshold did not affect the activity feed.

**Commit:** `fix: narrow listening-now window from 24h to 30m`

### Issue #3 — The same song keeps showing up twice in search (stretch)

**How I reproduced it.** This one is conditional on how the query is materialized.
Searching "collective" (which matches a 1-tag song and a 3-tag song) returned 2 rows
via the live endpoint, and "e" returned 12 with no duplicates — so it did *not*
reproduce through the normal path. I dug into why: the service uses the legacy
`db.session.query(Song)...all()` API, which deduplicates entities by identity. To
prove the underlying defect was real, I ran the equivalent SQLAlchemy 2.0
`select(Song).outerjoin(song_tags...)` and materialized it with
`.scalars().all()` — the 3-tag song "Harlem Renaissance" came back **three times**.
So the duplication is a genuine latent bug, currently masked only by the specific
API in use.

**How I found the root cause.** Traced `GET /songs/search` →
`search_service.search_songs`. Read the query: it does
`.outerjoin(song_tags, Song.id == song_tags.c.song_id)` and then filters on
`title`/`artist`. I asked: what is that join *for*? The `filter` never references
`song_tags`, and `Song.to_dict()` already pulls tags through the `Song.tags`
relationship (`lazy="subquery"`). The join contributes nothing to the result set
except extra rows — one per matching `song_tags` row. That's a classic join fan-out:
a song with N tags produces N identical rows.

**The root cause.** The `outerjoin(song_tags)` multiplies result rows by each song's
tag count. Songs with 2+ tags therefore appear multiple times. It's invisible today
only because the legacy `Query` result-collection deduplicates entities by primary
key; the moment the code is migrated to the 2.0 `select()/scalars()` style (or if a
`.distinct()` assumption is removed), every multi-tag song duplicates. The condition
that triggers it is "the song has more than one tag" — which is exactly why the seed
data includes dedicated 3-tag songs.

**My fix and side-effect check.** Removed the `outerjoin(song_tags)` entirely (and
the now-unused `Tag`/`song_tags` imports), since the join served no purpose. The
filter still matches on title/artist and tags are still returned via the
relationship. Verified: "collective" → 2 songs, "e" → 12 with zero duplicates, and
"Crown Heights Anthem" still reports its 3 tags. I re-ran the *robustness* check that
originally exposed the bug — an equivalent `select().scalars().all()` — and it now
returns 2 rows instead of 4, confirming the fix holds regardless of query API rather
than merely re-masking it. Full suite: 13 passed.

**Commit:** `fix: drop song_tags join that duplicated multi-tag songs in search`

---

## Regression Test (stretch)

`tests/test_notifications.py::test_rating_a_friends_song_notifies_the_sharer` is a
regression test for **Issue #4**. It seeds a song shared by one user, has a second
user rate it, and asserts the sharer receives exactly one `song_rated` notification.

**Why it would have caught the bug:** against the original code — where `rate_song()`
persisted the `Rating` but never called `create_notification()` — the sharer's
notification list stays empty, so `assert len(notifs) == 1` fails with `0 == 1`. I
verified this directly by checking out the pre-fix version of
`services/notification_service.py` (commit `cefff7d`) and running the test: it failed
as expected, then passed again once the fixed version was restored. The file also
adds `test_rating_your_own_song_does_not_notify` and
`test_updating_a_rating_does_not_re_notify` to lock in the guard behavior.

The repo also already ships regression coverage that exercises two other fixes:
`tests/test_playlists.py::test_playlist_returns_all_songs` (Issue #5) and
`tests/test_streaks.py::test_streak_increments_on_sunday` (Issue #1) both fail
against the buggy code and pass after the fixes.

---

## Commit History (`git log --oneline`, bugfix/mixtape)

```
0e294f1 test: add regression test for song-rated notification (Issue #4)
b142a67 fix: drop song_tags join that duplicated multi-tag songs in search
65bf38d fix: narrow listening-now window from 24h to 30m
1990309 fix: remove Sunday guard so streak increments on consecutive days
134bf90 fix: notify song sharer when their song is rated
cefff7d fix: return all playlist songs instead of dropping the last position
```

One commit per bug fix (all five bugs), plus one commit for the regression test.
Full test suite: **16 passed**.
