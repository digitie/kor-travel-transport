"""한 달에 휴게소당 한 번, Common의 실제 응답 파서부터 추천 저장까지 확인한다."""

import json
import unicodedata
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from kortravelcommon.ai_search import ChoiceMatch
from sqlalchemy import select

from app.db.session import create_engine_and_session_factory
from app.models import Base, RestAreaMenuPick
from app.services import rest_area_menu_recommendations as jobs
from app.services.rest_area_menu_store import MenuCandidate

KEY = "fixture-only-openai-key"
NOW = datetime(2026, 12, 31, 15, 5, tzinfo=UTC)
AREAS = [
    MenuCandidate("000001", "함양(대전)휴게소", "통영대전선", "up", ("국밥", "비빔밥")),
    MenuCandidate("000002", "함양(통영)휴게소", "통영대전선", "down", ("우동",)),
]


@pytest.fixture
async def sessions(tmp_path, monkeypatch):
    async def reject_network(*args, **kwargs):
        pytest.fail("실제 검색 요청 금지")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", reject_network)
    engine, factory = create_engine_and_session_factory(f"sqlite+aiosqlite:///{tmp_path / 'picks.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[RestAreaMenuPick.__table__])

    async def areas(session):
        return AREAS

    monkeypatch.setattr(jobs, "list_candidates", areas)
    monkeypatch.setattr(jobs, "now_utc", lambda: NOW)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.mark.parametrize("paired", [True, False])
async def test_monthly_search_to_json_without_network(sessions, monkeypatch, paired):
    official = '명품 먹거리 "대야식당" 소고기무국'
    areas = [replace(AREAS[0], menus=(official, "비빔밥")), AREAS[1]]
    if not paired:
        areas = [replace(a, route_name=None) for a in areas]
    picks = [
        {"name": "비빔밥", "matched": True},
        {"name": "수제 호두과자", "matched": False},
        {"name": official, "matched": True},
    ]

    async def candidates(session):
        return areas

    monkeypatch.setattr(jobs, "list_candidates", candidates)
    calls = []

    async def respond(self, request):
        body = json.loads(request.content)
        calls.append(body)
        assert request.url.host == "api.openai.com"
        assert "ex.co.kr" in body["tools"][0]["filters"]["allowed_domains"]
        assert body["service_tier"] == "flex"
        assert body["model"] == "gpt-6-luna" and body["reasoning"]["effort"] == "medium"
        assert request.url.path == "/v1/responses"
        assert body["max_tool_calls"] == 3
        if paired:
            assert sessions.kw["bind"].sync_engine.pool.checkedout() == 0
        fields = body["text"]["format"]["schema"]["properties"]
        selected = {code: picks if code == "000001" else [] for code in fields}
        return httpx.Response(200, json={"status": "completed", "output": [
            {"type": "web_search_call", "status": "completed", "action": {
                "type": "search", "sources": [{"type": "url", "url": "https://www.ex.co.kr/menu"}],
            }},
            {"type": "message", "status": "completed", "role": "assistant", "content": [
                {"type": "output_text", "text": json.dumps(selected)},
            ]},
        ]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    counts = await jobs._refresh(sessions, KEY)
    assert counts == dict(total=2, updated=1, empty=1, skipped=0, failed=0, pending=0)
    assert (await jobs._refresh(sessions, KEY))["skipped"] == 2
    assert len(calls) == (1 if paired else 2)
    calls.sort(key=lambda body: "통영)휴게소" in body["input"])
    for index, area in enumerate(areas):
        body = calls[0 if paired else index]
        fields = body["text"]["format"]["schema"]["properties"]
        field = fields[area.std_rest_code]
        assert field["maxItems"] == 3
        assert set(field["items"]["required"]) == {"name", "matched"}
        requested = areas if paired else [area]
        prompt = jobs._prompt(requested)
        assert body["input"].startswith(prompt)
        assert "도로공사 공식 메뉴" in prompt and "matched를 false" in prompt
        assert ("총 두 번" if paired else "한 번 검색") in prompt
        assert json.loads(prompt.splitlines()[-1])[area.std_rest_code] == {
            "휴게소": area.name, "노선": area.route_name, "방향": ("상행", "하행")[index],
        }
        assert json.loads(body["input"].splitlines()[-1]) == {a.std_rest_code: list(a.menus) for a in requested}
    async with sessions.begin() as session:
        rows = (await session.scalars(select(RestAreaMenuPick).order_by(RestAreaMenuPick.std_rest_code))).all()
        assert [r.menus for r in rows] == [picks, []]
        assert all(r.completed_month == date(2027, 1, 1) for r in rows)

    monkeypatch.setattr(jobs, "now_utc", lambda: NOW + timedelta(days=31))
    assert (await jobs._refresh(sessions, KEY))["updated"] == 1
    assert len(calls) == (2 if paired else 4)


@pytest.mark.parametrize("invalid", [
    {"000001": (ChoiceMatch("우동", True),), "000002": ()},
    {"000001": (ChoiceMatch("우동", False),), "000002": ()},
    {"000001": (ChoiceMatch("없는 메뉴", True),), "000002": ()},
    {"000001": (), "000003": ()},
])
async def test_invalid_direction_or_group_releases_both_claims_without_retry(sessions, monkeypatch, invalid):
    calls = []

    async def wrong(**kwargs):
        calls.append(kwargs["groups"])
        return invalid

    monkeypatch.setattr(jobs, "search_choice_matches", wrong)
    assert (await jobs._refresh(sessions, KEY))["failed"] == 2
    assert calls == [{a.std_rest_code: a.menus for a in AREAS}]
    async with sessions.begin() as session:
        for area in AREAS:
            row = await session.get(RestAreaMenuPick, area.std_rest_code)
            assert row.completed_month is row.claim_month is None
            assert row.menus == []


async def test_single_search_rejects_a_menu_from_the_completed_direction(sessions, monkeypatch):
    month = date(2027, 1, 1)
    earlier = NOW - timedelta(minutes=1)
    async with sessions.begin() as session:
        assert await jobs.claim(session, "000002", month, earlier)
        assert await jobs.finish(session, "000002", month, earlier, ("우동",))

    async def wrong(*, groups, **kwargs):
        assert groups == {"000001": AREAS[0].menus}
        return {"000001": (ChoiceMatch(unicodedata.normalize("NFD", "우동"), False),)}

    monkeypatch.setattr(jobs, "search_choice_matches", wrong)
    counts = await jobs._refresh(sessions, KEY)
    assert counts["failed"] == counts["skipped"] == 1


async def test_unmatched_only_is_a_completed_result_and_survives_next_month_failure(sessions, monkeypatch):
    async def lookup(**kwargs):
        return {"000001": (ChoiceMatch("군밤", False),), "000002": ()}

    monkeypatch.setattr(jobs, "search_choice_matches", lookup)
    assert await jobs._refresh(sessions, KEY) == dict(total=2, updated=1, empty=1, skipped=0, failed=0, pending=0)
    assert (await jobs._refresh(sessions, KEY))["skipped"] == 2

    async def failed(**kwargs):
        raise jobs.SearchError("검색 실패")

    monkeypatch.setattr(jobs, "search_choice_matches", failed)
    monkeypatch.setattr(jobs, "now_utc", lambda: NOW + timedelta(days=31))
    assert (await jobs._refresh(sessions, KEY))["failed"] == 2
    async with sessions.begin() as session:
        row = await session.get(RestAreaMenuPick, "000001")
        assert row.menus == [{"name": "군밤", "matched": False}]
        assert row.completed_month == date(2027, 1, 1) and row.claim_month is None


async def test_repeated_provider_outage_stops_billing_and_can_resume(sessions, monkeypatch):
    async def many(session):
        return [MenuCandidate(str(i), "휴게소", None, None, ("국밥",)) for i in range(5)]

    calls = []

    async def fail(**kwargs):
        calls.append(kwargs)
        raise jobs.SearchError("실패")

    monkeypatch.setattr(jobs, "list_candidates", many)
    monkeypatch.setattr(jobs, "search_choice_matches", fail)
    counts = await jobs._refresh(sessions, KEY)
    assert counts["failed"] == len(calls) == 3 and counts["pending"] == 2

    async def recover(**kwargs):
        return {code: (ChoiceMatch("국밥", True),) for code in kwargs["groups"]}

    monkeypatch.setattr(jobs, "search_choice_matches", recover)
    monkeypatch.setattr(jobs, "now_utc", lambda: NOW + timedelta(minutes=1))
    assert (await jobs._refresh(sessions, KEY))["updated"] == 5


async def test_search_has_no_open_transactions_and_bounded_concurrency(sessions, monkeypatch):
    import asyncio

    async def many(session):
        return [MenuCandidate(str(i), "휴게소", None, None, ("비빔밥",)) for i in range(6)]

    barrier = asyncio.Barrier(3)
    active = peak = 0

    async def lookup(**kwargs):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        await asyncio.wait_for(barrier.wait(), timeout=5)
        assert sessions.kw["bind"].sync_engine.pool.checkedout() == 0
        await asyncio.wait_for(barrier.wait(), timeout=5)
        active -= 1
        return {code: (ChoiceMatch("비빔밥", True),) for code in kwargs["groups"]}

    monkeypatch.setattr(jobs, "list_candidates", many)
    monkeypatch.setattr(jobs, "search_choice_matches", lookup)
    assert (await jobs._refresh(sessions, KEY))["updated"] == 6
    assert peak == 3


async def test_claim_without_completion_is_pending_and_not_billed(sessions, monkeypatch):
    async with sessions.begin() as session:
        assert await jobs.claim(session, AREAS[0].std_rest_code, date(2027, 1, 1), NOW - timedelta(minutes=1))

    async def only_second(**kwargs):
        assert kwargs["groups"] == {"000002": AREAS[1].menus}
        return {"000002": ()}

    monkeypatch.setattr(jobs, "search_choice_matches", only_second)
    counts = await jobs._refresh(sessions, KEY)
    assert counts["pending"] == counts["empty"] == 1
    assert counts["failed"] == counts["skipped"] == 0


async def test_late_success_in_second_batch_does_not_reset_circuit_breaker(sessions, monkeypatch):
    async def many(session):
        return [MenuCandidate(str(i), "휴게소", None, None, (str(i),)) for i in range(9)]

    async def lookup(**kwargs):
        (code,) = kwargs["groups"]
        if code in {"1", "2", "3"}:
            raise jobs.SearchError("실패")
        return {code: (ChoiceMatch(code, True),)}

    monkeypatch.setattr(jobs, "list_candidates", many)
    monkeypatch.setattr(jobs, "search_choice_matches", lookup)
    counts = await jobs._refresh(sessions, KEY)
    assert counts["pending"] == counts["failed"] == counts["updated"] == 3


@pytest.mark.parametrize("changes", [
    {"name": "함양(대전)휴게소"}, {"name": "함양휴게소"}, {"name": "함양( )휴게소"},
    *[{"name": f"함양({d})휴게소"} for d in ("양 방향", "미상 방향", "상하행선", "상", "하", "대 전 방 향")],
    {"name": "함양(대전 방향)휴게소"}, {"name": "함양(양방향)휴게소"}, {"name": "함양(하행)휴게소"},
    {"name": "함양(통영)(다른목적지)휴게소"}, {"name": "산청(통영)휴게소"},
    {"direction": None}, {"direction": "up"}, {"route_name": "다른노선"}, {"route_name": " "},
    {"std_rest_code": "00002"}, {"std_rest_code": "000001"},
])
def test_uncertain_pairs_are_searched_separately(changes):
    first, second = AREAS[0], replace(AREAS[1], **changes)
    assert jobs._search_batches([first, second]) == [[first], [second]]


def test_only_unambiguous_pairs_within_both_combined_limits():
    first, second = AREAS
    third = replace(second, std_rest_code="000003")
    assert jobs._search_batches([first, second, third]) == [[first], [second], [third]]
    other = replace(third, route_name="별도노선")
    assert jobs._search_batches([first, other, second]) == [[first, second], [other]]
    menus = tuple(f"메뉴{i:013d}" for i in range(250))
    a, b = (replace(area, menus=menus) for area in AREAS)
    assert jobs._search_batches([a, b]) == [[a, b]]
    for names in [(*menus[:-1], menus[-1] + "면"), tuple(str(i) for i in range(251))]:
        extra = replace(b, menus=names)
        assert jobs._search_batches([a, extra]) == [[a], [extra]]


async def test_completed_direction_leaves_only_the_other_single_search(sessions, monkeypatch):
    month = date(2027, 1, 1)
    earlier = NOW - timedelta(minutes=1)
    async with sessions.begin() as session:
        assert await jobs.claim(session, "000002", month, earlier)
        assert await jobs.finish(session, "000002", month, earlier, ("우동",))

    async def remaining(**kwargs):
        assert kwargs["groups"] == {"000001": AREAS[0].menus}
        assert kwargs["prompt"] == jobs._prompt([AREAS[0]])
        return {code: (ChoiceMatch("국밥", True),) for code in kwargs["groups"]}

    monkeypatch.setattr(jobs, "search_choice_matches", remaining)
    assert await jobs._refresh(sessions, KEY) == dict(total=2, updated=1, empty=0, skipped=1, failed=0, pending=0)


@pytest.mark.parametrize("failures", [{0, 1, 2}, {0, 1}])
async def test_three_failed_requests_not_three_failed_areas_stop_billing(sessions, monkeypatch, failures):
    import asyncio

    async def pairs(session):
        return [replace(a, route_name=f"노선{i}", std_rest_code=f"{2 * i + j:06d}")
                for i in range(4) for j, a in enumerate(AREAS)]

    calls = []
    barrier = asyncio.Barrier(3)

    async def search(*, groups, **kwargs):
        pair = int(min(groups)) // 2
        calls.append(pair)
        if pair < 3:
            await asyncio.wait_for(barrier.wait(), timeout=5)
            assert sessions.kw["bind"].sync_engine.pool.checkedout() == 0
            await asyncio.wait_for(barrier.wait(), timeout=5)
        if pair in failures:
            raise jobs.SearchError("검색 실패")
        return {code: (ChoiceMatch(menus[0], True),) for code, menus in groups.items()}

    monkeypatch.setattr(jobs, "list_candidates", pairs)
    monkeypatch.setattr(jobs, "search_choice_matches", search)
    counts = await jobs._refresh(sessions, KEY)
    if len(failures) == 3:
        assert sorted(calls) == [0, 1, 2]
        assert counts == dict(total=8, updated=0, empty=0, skipped=0, failed=6, pending=2)
    else:
        assert sorted(calls) == [0, 1, 2, 3]
        assert counts == dict(total=8, updated=4, empty=0, skipped=0, failed=4, pending=0)


async def test_group_failure_keeps_last_month_without_single_retries(sessions, monkeypatch):
    month = date(2026, 12, 1)
    earlier = NOW - timedelta(days=1)
    async with sessions.begin() as session:
        for area in AREAS:
            assert await jobs.claim(session, area.std_rest_code, month, earlier)
            assert await jobs.finish(session, area.std_rest_code, month, earlier, area.menus)

    calls = []

    async def outage(self, request):
        calls.append(request)
        return httpx.Response(429)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", outage)
    assert await jobs._refresh(sessions, KEY) == dict(total=2, updated=0, empty=0, skipped=0, failed=2, pending=0)
    assert len(calls) == 1
    async with sessions.begin() as session:
        for area in AREAS:
            row = await session.get(RestAreaMenuPick, area.std_rest_code)
            assert row.completed_month == month and row.claim_month is None
            assert row.menus == list(area.menus)
