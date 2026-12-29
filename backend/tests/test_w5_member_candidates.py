"""W5: `GET /{project_id}/member-candidates` — who a project may still add.

A Project Manager may add members (`POST /{project_id}/members`) but may not list
accounts (`GET /api/v1/platform/administration/users` is admin-only), so until this read
existed a manager had nobody to pick from. The read is therefore gated **exactly** like
`member.add`: the same `write_user` area dependency, the same project authority, and the
same generic 404 for everyone else — a read that answered where the write refuses would
be an authority leak, and one that answered less would be useless to the screen.

Every assertion below is written against the **write** wherever it can be: `can_manage`
is asserted by driving `POST /members` with `kind="manager"` for each candidate, and
"every candidate can be added" by driving the add for each one. Synthetic data only;
runs on SQLite and PostgreSQL 17 through the existing `db_engine` fixture.
"""

import pytest
from sqlalchemy import select

from backend.app.models import DeliveryProjectMember, User
from backend.app.platform.ids import MAX_PLATFORM_OFFSET
from backend.tests.conftest import PASSWORD_HASH
from backend.tests._w4_helpers import (
    PREFIX,
    add_member,
    data_of,
    env,  # noqa: F401 — fixture
    envelope,
    headers,
    make_project,
    user_id,
)

#: The whole field set a candidate may expose: exactly four keys, asserted as an
#: equality so a future field added to `MemberCandidate` has to be justified here rather
#: than leaking quietly — `users` also carries `password_hash`, `active`,
#: `must_change_password` and `role`. `account_role` was deliberately *removed*: the
#: account tier is a directory fact reserved to `admin`, and `can_manage` already answers
#: the only question about it a project manager may ask.
CANDIDATE_FIELDS = {"user_id", "username", "display_name", "can_manage"}

#: Seeded by `_w4_helpers.seed_accounts`, ordered by `display_name` then `id` — which is
#: the order this read promises. `inactive` is absent from every expectation on purpose.
ALL_ACTIVE = ["admin", "admin2", "manager", "manager2", "viewer", "viewer2"]


def fetch(client, settings, project_id, *, actor="admin", **query):
    return client.get(
        f"{PREFIX}/{project_id}/member-candidates",
        params=query,
        headers=headers(settings, actor),
    )


def listed(client, settings, project_id, *, actor="admin", **query):
    return data_of(fetch(client, settings, project_id, actor=actor, **query), 200)


def usernames(payload):
    return [item["username"] for item in payload["items"]]


def new_user(db, username, display_name, *, role="viewer", active=True):
    db.add(
        User(
            username=username,
            display_name=display_name,
            role=role,
            active=active,
            password_hash=PASSWORD_HASH,
        )
    )
    db.commit()


# --------------------------------------------------------------------------- #
# 1. Who may read it at all — identical to `member.add`.
# --------------------------------------------------------------------------- #


def test_an_admin_lists_every_active_non_member_account(env):
    client, db, settings = env
    project = make_project(client, settings)

    payload = listed(client, settings, project["id"])

    # The creator holds a `kind='manager'` row from `POST /projects`, so they are a
    # member and never their own candidate.
    assert usernames(payload) == ["admin2", "manager", "manager2", "viewer", "viewer2"]
    assert payload["total"] == 5
    assert all(set(item) == CANDIDATE_FIELDS for item in payload["items"])


def test_an_assigned_project_manager_lists_candidates(env):
    """The reason the route exists: a PM can add members but cannot list users."""
    client, db, settings = env
    project = make_project(client, settings)
    add_member(client, settings, project["id"], user_id(db, "manager"), kind="manager")

    payload = listed(client, settings, project["id"], actor="manager")

    assert usernames(payload) == ["admin2", "manager2", "viewer", "viewer2"]
    assert payload["total"] == 4


@pytest.mark.parametrize(
    "actor,membership",
    [
        ("viewer", "member"),  # member authority: may read the project, not add to it
        ("viewer2", None),  # non-member viewer
        ("manager2", None),  # a manager with no membership on this project
        ("manager", "member"),  # a manager holding only `kind='member'`
    ],
)
def test_everyone_without_project_write_authority_gets_the_generic_404(env, actor, membership):
    client, db, settings = env
    project = make_project(client, settings)
    if membership is not None:
        add_member(client, settings, project["id"], user_id(db, actor), kind=membership)

    body = envelope(fetch(client, settings, project["id"], actor=actor), 404)

    assert body["error"]["message"] == "Not found"
    assert body["error"]["details"] == {}


def test_an_unknown_project_is_the_same_generic_404(env):
    client, db, settings = env
    make_project(client, settings)

    body = envelope(fetch(client, settings, 987654, actor="admin"), 404)

    assert body["error"] == {"code": "HTTP_ERROR", "message": "Not found", "details": {}}


def test_the_read_refuses_exactly_where_the_add_refuses(env):
    """The pairing, asserted directly: for each actor the read's status and the write's
    status agree, so no caller can be offered a candidate list they cannot act on."""
    client, db, settings = env
    project = make_project(client, settings)
    add_member(client, settings, project["id"], user_id(db, "viewer"), kind="member")
    add_member(client, settings, project["id"], user_id(db, "manager"), kind="member")
    target = user_id(db, "viewer2")

    for index, actor in enumerate(("admin", "viewer", "manager", "manager2")):
        read = fetch(client, settings, project["id"], actor=actor)
        write = client.post(
            f"{PREFIX}/{project['id']}/members",
            json={"user_id": target, "kind": "member"},
            headers=headers(settings, actor, key=f"pairing-{index}"),
        )
        allowed = write.status_code == 201
        assert (read.status_code == 200) == allowed, (actor, read.status_code, write.status_code)
        if not allowed:
            assert read.status_code == 404 and write.status_code == 404, actor


# --------------------------------------------------------------------------- #
# 2. Which accounts are candidates.
# --------------------------------------------------------------------------- #


def test_inactive_accounts_are_never_candidates(env):
    """`add_member` answers the generic 404 for an inactive account, so offering one
    would be offering a refusal."""
    client, db, settings = env
    project = make_project(client, settings)

    payload = listed(client, settings, project["id"])

    assert "inactive" not in usernames(payload)
    refused = client.post(
        f"{PREFIX}/{project['id']}/members",
        json={"user_id": user_id(db, "inactive"), "kind": "member"},
        headers=headers(settings, "admin", key="inactive-add"),
    )
    envelope(refused, 404)


def test_an_existing_member_drops_out_of_the_list(env):
    client, db, settings = env
    project = make_project(client, settings)
    before = listed(client, settings, project["id"])
    assert "viewer" in usernames(before)

    add_member(client, settings, project["id"], user_id(db, "viewer"), kind="member")

    after = listed(client, settings, project["id"])
    assert "viewer" not in usernames(after)
    assert after["total"] == before["total"] - 1


def test_membership_on_another_project_does_not_exclude(env):
    """The exclusion is per project: the row must be on *this* project."""
    client, db, settings = env
    first = make_project(client, settings, slug="first")
    second = make_project(client, settings, slug="second")
    add_member(client, settings, first["id"], user_id(db, "viewer"), kind="member")

    assert "viewer" not in usernames(listed(client, settings, first["id"]))
    assert "viewer" in usernames(listed(client, settings, second["id"]))


def test_a_stale_manager_kind_row_still_excludes_its_holder(env):
    """Exclusion is by *row*, not by authority: a `viewer` holding a `kind='manager'`
    row has only member authority, but `add_member` would still answer `ALREADY_MEMBER`,
    so the candidate list must not offer them. The API refuses to create such a row
    (422 `MEMBER_ROLE_NOT_ELIGIBLE`), so it is inserted directly."""
    client, db, settings = env
    project = make_project(client, settings)
    target = user_id(db, "viewer")
    db.add(
        DeliveryProjectMember(
            project_id=project["id"],
            user_id=target,
            kind="manager",
            added_by_user_id=user_id(db, "admin"),
            version=1,
        )
    )
    db.commit()

    assert "viewer" not in usernames(listed(client, settings, project["id"]))
    refused = client.post(
        f"{PREFIX}/{project['id']}/members",
        json={"user_id": target, "kind": "member"},
        headers=headers(settings, "admin", key="stale-add"),
    )
    envelope(refused, 409, code="ALREADY_MEMBER")


# --------------------------------------------------------------------------- #
# 3. `can_manage` ≡ what `POST /members` accepts.
# --------------------------------------------------------------------------- #


def test_can_manage_matches_what_the_add_accepts_for_every_candidate(env):
    client, db, settings = env
    project = make_project(client, settings)
    candidates = listed(client, settings, project["id"])["items"]
    assert len(candidates) == 5

    checked = 0
    for candidate in candidates:
        response = client.post(
            f"{PREFIX}/{project['id']}/members",
            json={"user_id": candidate["user_id"], "kind": "manager"},
            headers=headers(settings, "admin", key=f"manager-{candidate['user_id']}"),
        )
        assert (response.status_code == 201) == candidate["can_manage"], candidate
        if not candidate["can_manage"]:
            envelope(response, 422, code="MEMBER_ROLE_NOT_ELIGIBLE")
        checked += 1

    # Both answers really occurred: admin/manager accounts may manage, viewers may not.
    assert checked == 5
    assert {c["can_manage"] for c in candidates} == {True, False}
    assert {c["username"] for c in candidates if c["can_manage"]} == {"admin2", "manager", "manager2"}


def test_the_account_tier_is_not_exposed(env):
    """`account_role` is absent on purpose. A project manager cannot read the account
    directory (`GET /api/v1/platform/administration/users` is admin-only), so this read
    publishes who an account *is* and whether the add would accept it as a manager —
    never the tier that decision came from."""
    client, db, settings = env
    project = make_project(client, settings)

    items = listed(client, settings, project["id"])["items"]

    assert items, "no candidates to inspect"
    for item in items:
        assert set(item) == CANDIDATE_FIELDS == {"user_id", "username", "display_name", "can_manage"}
    # The tier still decides `can_manage`; it is just not published alongside it.
    by_name = {c["username"]: c for c in items}
    assert by_name["manager"]["can_manage"] is True
    assert by_name["admin2"]["can_manage"] is True
    assert by_name["viewer"]["can_manage"] is False


def test_every_returned_candidate_can_be_added(env):
    client, db, settings = env
    project = make_project(client, settings)
    candidates = listed(client, settings, project["id"])["items"]

    for candidate in candidates:
        added = add_member(
            client, settings, project["id"], candidate["user_id"], key=f"add-{candidate['user_id']}"
        )
        assert added["user_id"] == candidate["user_id"]
        assert added["username"] == candidate["username"]
        assert added["display_name"] == candidate["display_name"]

    # And the list is empty once every candidate has been taken.
    assert listed(client, settings, project["id"]) == {"items": [], "total": 0}


# --------------------------------------------------------------------------- #
# 4. `q`, literally.
# --------------------------------------------------------------------------- #


def test_q_matches_username_and_display_name_case_insensitively(env):
    client, db, settings = env
    project = make_project(client, settings)

    assert usernames(listed(client, settings, project["id"], q="VIEWER")) == ["viewer", "viewer2"]
    assert usernames(listed(client, settings, project["id"], q="manager")) == ["manager", "manager2"]
    assert usernames(listed(client, settings, project["id"], q="MaNaGeR2")) == ["manager2"]
    assert listed(client, settings, project["id"], q="nobody-at-all") == {"items": [], "total": 0}


def test_q_folds_non_ascii_case_on_every_engine(env):
    """Case folding is `str.casefold()` in the route, not the database's `lower()`, so
    the answer is the same on every engine and locale. The engine's own folding is not:
    SQLite's built-in `lower()` is ASCII-only, and PostgreSQL 17 in the `C` locale folds
    nothing above ASCII either, so an `ILIKE` implementation misses both arms below —
    which is what this used to assert as "the engine's own".

    No dialect branch on purpose: the assertion is unconditional, and the suite runs on
    both engines through `db_engine`.
    """
    client, db, settings = env
    new_user(db, "elodie", "Élodie Dupont")
    new_user(db, "goeran", "Göran Ström")
    project = make_project(client, settings)
    pid = project["id"]

    # ASCII, in either direction.
    assert usernames(listed(client, settings, pid, q="ELODIE")) == ["elodie"]
    assert usernames(listed(client, settings, pid, q="DUPONT")) == ["elodie"]
    # The non-ASCII character in its own case …
    assert usernames(listed(client, settings, pid, q="Élodie")) == ["elodie"]
    # … and folded, which is the finding this test replaces.
    assert usernames(listed(client, settings, pid, q="élodie")) == ["elodie"]
    assert usernames(listed(client, settings, pid, q="ÉLODIE DUPONT")) == ["elodie"]
    # Folding runs on the stored side too: an upper-case name found by a lower-case `q`.
    assert usernames(listed(client, settings, pid, q="göran")) == ["goeran"]
    assert usernames(listed(client, settings, pid, q="STRÖM")) == ["goeran"]
    # And it is still a filter, not a pass-through.
    assert listed(client, settings, pid, q="Ström Dupont") == {"items": [], "total": 0}


def test_a_non_ascii_q_totals_and_pages_the_matches(env):
    """`total` counts the folded matches and the page is a slice of exactly those, in the
    same `display_name` then `id` order — so a non-ASCII search box pages like any other.
    """
    client, db, settings = env
    # Three match `q="ström"` once folded, one does not; `display_name` orders them.
    new_user(db, "anna", "Anna Ström")
    new_user(db, "bo", "Bo STRÖM")
    new_user(db, "cleo", "Cleo Strömberg")
    new_user(db, "dag", "Dag Stromberg")  # no umlaut: a decoy, not a match
    project = make_project(client, settings)
    pid = project["id"]

    everyone = listed(client, settings, pid, q="ström")
    assert usernames(everyone) == ["anna", "bo", "cleo"]
    assert everyone["total"] == 3
    # The decoy is a real candidate, so its absence is the matching and nothing else.
    assert "dag" in usernames(listed(client, settings, pid, q="Strom"))

    pages = []
    for offset in (0, 2):
        page = listed(client, settings, pid, q="STRÖM", limit=2, offset=offset)
        assert page["total"] == 3  # the count is before pagination, on every page
        pages.extend(usernames(page))

    assert pages == usernames(everyone)
    assert listed(client, settings, pid, q="ström", limit=2, offset=3)["items"] == []


def test_q_is_a_substring_not_a_prefix(env):
    client, db, settings = env
    new_user(db, "carol", "Carol Vieweron")
    project = make_project(client, settings)

    assert "carol" in usernames(listed(client, settings, project["id"], q="iewer"))


@pytest.mark.parametrize("blank", ["", "   ", "\t"])
def test_a_blank_q_filters_nothing(env, blank):
    client, db, settings = env
    project = make_project(client, settings)

    payload = listed(client, settings, project["id"], q=blank)

    assert usernames(payload) == ["admin2", "manager", "manager2", "viewer", "viewer2"]
    assert payload["total"] == 5


def test_a_percent_in_q_is_a_literal_percent(env):
    """As a `LIKE` pattern, `%Holder` would match the decoy; as a Python substring it is
    four ordinary characters with nothing to escape."""
    client, db, settings = env
    new_user(db, "pct", "Pct %Holder")
    new_user(db, "decoy", "ZHolder Plain")
    project = make_project(client, settings)

    payload = listed(client, settings, project["id"], q="%Holder")

    assert usernames(payload) == ["pct"]
    assert payload["total"] == 1
    # The decoy is a real candidate, so its absence is the escaping and nothing else.
    assert "decoy" in usernames(listed(client, settings, project["id"], q="Holder"))


def test_an_underscore_in_q_is_a_literal_underscore(env):
    """As a `LIKE` pattern, `Und_er` would match `Under` too — `_` is its
    single-character wildcard. Matched literally, only the real underscore qualifies."""
    client, db, settings = env
    new_user(db, "scored", "Und_er Score")
    new_user(db, "plain", "Under Score")
    project = make_project(client, settings)

    payload = listed(client, settings, project["id"], q="Und_er")

    assert usernames(payload) == ["scored"]
    assert payload["total"] == 1
    assert set(usernames(listed(client, settings, project["id"], q="er Score"))) == {"scored", "plain"}


def test_a_backslash_in_q_is_a_literal_backslash(env):
    """A backslash is a pattern's escape character, so as `LIKE` this `q` would end in an
    orphan escape — an error on PostgreSQL. Matched literally, it is just a character."""
    client, db, settings = env
    new_user(db, "slash", "Back\\slash Name")
    new_user(db, "noslash", "Backslash Name")
    project = make_project(client, settings)

    payload = listed(client, settings, project["id"], q="k\\s")

    assert usernames(payload) == ["slash"]
    assert payload["total"] == 1


def test_q_narrows_the_total_as_well_as_the_page(env):
    client, db, settings = env
    project = make_project(client, settings)

    payload = listed(client, settings, project["id"], q="viewer", limit=1)

    assert len(payload["items"]) == 1
    assert payload["total"] == 2


# --------------------------------------------------------------------------- #
# 5. Pagination, ordering and bounds.
# --------------------------------------------------------------------------- #


def test_the_order_is_display_name_then_id(env):
    """Two accounts share a `display_name`, so the tiebreak is observable — without it
    the page boundary below would not be deterministic on either engine."""
    client, db, settings = env
    new_user(db, "dup_b", "Same Name")
    new_user(db, "dup_a", "Same Name")
    project = make_project(client, settings)

    names = usernames(listed(client, settings, project["id"]))

    # `dup_b` was inserted first, so it holds the lower id and comes first despite the
    # later username — the tiebreak is the id, not the username.
    assert names == ["admin2", "manager", "manager2", "dup_b", "dup_a", "viewer", "viewer2"]


def test_pagination_pages_the_same_ordered_list(env):
    client, db, settings = env
    project = make_project(client, settings)
    everyone = usernames(listed(client, settings, project["id"]))
    assert len(everyone) == 5

    pages = []
    for offset in (0, 2, 4):
        page = listed(client, settings, project["id"], limit=2, offset=offset)
        assert page["total"] == 5  # the count is before pagination, on every page
        pages.extend(usernames(page))

    assert pages == everyone
    assert listed(client, settings, project["id"], limit=2, offset=5)["items"] == []


@pytest.mark.parametrize(
    "query",
    [
        {"limit": 0},
        {"limit": 101},
        {"limit": -1},
        {"offset": -1},
        {"offset": MAX_PLATFORM_OFFSET + 1},
        {"q": "x" * 161},
    ],
)
def test_out_of_range_query_parameters_are_422(env, query):
    client, db, settings = env
    project = make_project(client, settings)

    body = envelope(fetch(client, settings, project["id"], **query), 422, code="VALIDATION_ERROR")

    # The *published* 422 is `ValidationErrorEnvelope`, which is what this body is —
    # never FastAPI's default `{"detail": [...]}`, a shape this app does not emit.
    assert set(body) == {"data", "meta", "error"}
    assert "detail" not in body

    errors = body["error"]["details"]["errors"]
    assert errors
    # No echo of the submitted value: a 161-character `q` must not come back in the body.
    assert all(set(item) == {"type", "loc", "msg"} for item in errors)


@pytest.mark.parametrize("query", [{"limit": 1}, {"limit": 100}, {"offset": MAX_PLATFORM_OFFSET}, {"q": "x" * 160}])
def test_the_edges_of_every_bound_are_accepted(env, query):
    client, db, settings = env
    project = make_project(client, settings)

    listed(client, settings, project["id"], **query)


def test_the_read_writes_nothing(env):
    client, db, settings = env
    project = make_project(client, settings)
    rows = lambda: db.execute(  # noqa: E731 — one expression, read twice
        select(DeliveryProjectMember.user_id, DeliveryProjectMember.kind, DeliveryProjectMember.version)
        .where(DeliveryProjectMember.project_id == project["id"])
        .order_by(DeliveryProjectMember.id)
    ).all()
    before = rows()
    assert before, "the creator's manager row must exist for this to mean anything"

    listed(client, settings, project["id"], q="viewer")

    db.rollback()
    assert rows() == before
