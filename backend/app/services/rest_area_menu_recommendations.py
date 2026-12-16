"""최근 도로공사 메뉴 중 국내 웹에서 추천 근거를 찾은 이름만 매월 갱신한다."""

import asyncio
import json
import re

from kortravelcommon.ai_search import SearchError, search_choice_groups, search_choices
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.time_utils import now_utc, to_seoul
from app.dagster.recovery import ensure_collection_owner_active
from app.db.session import create_engine_and_session_factory
from app.models import RestAreaMenuPick
from app.services.rest_area_menu_store import MenuCandidate, claim, finish, list_candidates

# 공사·관광·정책 자료, 지역 보도, 휴게소 전문 사이트, 지도와 방문 후기를 함께 찾는다.
# 공용 검색은 하위 도메인도 허용하며 도구가 참조한 주소를 별도로 검증한다.
_DOMAINS = (
    "ex.co.kr", "exfood.co.kr", "data.go.kr", "korea.kr", "visitkorea.or.kr", "knto.or.kr",
    "roadpick.kr", "koreahighwayfood.com", "rest.mustarddata.com", "car.kbizin.com", "jadeye.net",
    "naver.com", "daum.net", "kakao.com", "tistory.com", "brunch.co.kr", "diningcode.com",
    "siksinhot.com", "polle.com", "clien.net", "bobaedream.co.kr", "yna.co.kr", "newsis.com",
    "hankyung.com", "mk.co.kr", "hani.co.kr", "joongang.co.kr", "donga.com", "chosun.com",
    "kbs.co.kr", "imbc.com", "sbs.co.kr", "kado.net", "kwnews.co.kr", "kyeongin.com", "kyeonggi.com",
    "daejonilbo.com", "joongdo.co.kr", "cctoday.co.kr", "ccdailynews.com", "jbnews.com",
    "jjan.kr", "kjdaily.com", "kwangju.co.kr", "imaeil.com", "yeongnam.com", "knnews.co.kr",
    "kookje.co.kr", "busan.com", "ulsanpress.net",
)


def _prompt(area: MenuCandidate) -> str:
    location = {
        "휴게소": area.name,
        "노선": area.route_name,
        "현행 메뉴": area.menus,
        "방향": {"up": "상행", "down": "하행"}.get(area.direction or ""),
    }
    return (
        "다음 휴게소에서 추천할 음식을 찾아라. 동일 이름의 다른 노선, 반대편 휴게소, 주변 식당은 제외하라. "
        "괄호 안 목적지까지 구분하고 휴게소명과 노선·방향, 대표 음식·맛집·추천 메뉴를 조합해 "
        "가능한 한 여러 국내 사이트를 한국어로 검색하라. 도로공사와 관광 자료, 지역 기사와 최근 방문 후기를 "
        "교차 확인하라. 단순 판매 목록만으로 추천하지 마라. 해당 지점의 현행 메뉴 후보에서만 선택하라. "
        "검색은 간결한 한국어 키워드로 지점당 한 번만 실행하라. 여러 출처의 검색 결과를 읽고 바로 답하라. "
        "페이지 열기, 추가 검색은 금지한다. "
        "설명, 가격, 순위 숫자, 링크는 쓰지 마라.\n"
        + json.dumps(location, ensure_ascii=False)
    )


def _search_batches(areas: list[MenuCandidate]) -> list[list[MenuCandidate]]:
    """같은 노선과 이름에서 서로 반대 방향인 두 지점만 묶고 첫 등장 순서를 유지한다."""
    by_name: dict[tuple[str, str], list[int]] = {}
    batches = [[area] for area in areas]
    for index, area in enumerate(areas):
        route = (area.route_name or "").strip()
        base = re.sub(r"\s*\([^()]*\)\s*", "", area.name.strip())
        by_name.setdefault((route, base), []).append(index)

    for (route, base), indices in by_name.items():
        if route in {"", "-", "미상", "미확인"} or base in {"", "휴게소"} or len(indices) != 2:
            continue
        first, second = indices
        pair = [areas[first], areas[second]]
        if {a.direction for a in pair} != {"up", "down"}:
            continue
        codes = {a.std_rest_code for a in pair}
        if len(codes) != 2 or not all(re.fullmatch(r"[0-9]{6}", code) for code in codes):
            continue
        targets = {_destination(a.name) for a in pair}
        if None in targets or len(targets) != 2:
            continue
        # 양쪽에 같은 메뉴가 있어도 각각의 응답 스키마에 들어가므로 두 번 센다.
        menus = pair[0].menus + pair[1].menus
        if len(menus) <= 500 and sum(map(len, menus)) <= 7500:
            batches[first] = pair
            batches[second] = []
    return [batch for batch in batches if batch]


def _destination(name: str) -> str | None:
    match = re.fullmatch(r"[^()]+\(([^()]+)\)\s*(?:휴게소)?", name.strip())
    if not match:
        return None
    target = "".join(match[1].split()).removesuffix("방향")
    if target in {"상", "하", "양", "상하", "상하행", "상하행선", "상행", "하행", "상행선", "하행선", "공통", "미상"}:
        return None
    return target if target.isalnum() else None


def _group_prompt(areas: list[MenuCandidate]) -> str:
    locations = {
        a.std_rest_code: {
            "휴게소": a.name, "노선": a.route_name, "방향": "상행" if a.direction == "up" else "하행",
            "현행 메뉴": a.menus,
        }
        for a in areas
    }
    return (
        "두 휴게소의 추천 음식을 국내 사이트에서 한국어로 검색하라. 코드별로 명칭·노선·괄호 안 목적지와 "
        "상하행을 구분하고 도로공사·관광 자료, 지역 기사와 최근 방문 후기를 교차 확인하라. "
        "반대편 지점, 다른 노선, 주변 식당의 근거를 섞지 마라. 단순 판매 목록만으로 추천하지 마라. "
        "각 코드의 값에는 해당 코드의 후보 메뉴명만 원문 그대로 배열로 반환하고 근거가 부족하면 비워라. "
        "각 방향을 별개 검색어로 한 번씩, 총 두 번 검색하라. 검색어는 '휴게소명 목적지방향 맛집 대표메뉴'처럼 "
        "자연스럽게 쓰고, 국내 여러 사이트에서 해당 방향의 인기 음식과 대표 음식을 확인하라. "
        "별칭이나 띄어쓰기가 달라도 같은 음식으로 확인되면 판매 메뉴의 정확한 이름을 사용하라. "
        "두 번의 검색 후 페이지 열기나 추가 검색 없이 바로 답하라. 설명, 가격, 링크는 쓰지 마라.\n"
        + json.dumps(locations, ensure_ascii=False)
    )


async def _refresh(sessions: async_sessionmaker[AsyncSession], api_key: str) -> dict[str, int]:
    month = to_seoul(now_utc()).date().replace(day=1)
    async with sessions.begin() as session:
        areas = await list_candidates(session)
    if not areas:
        raise RuntimeError("추천에 사용할 휴게소 메뉴 수집 결과가 없습니다.")

    counts = {"total": len(areas), "updated": 0, "empty": 0, "skipped": 0, "failed": 0, "pending": 0}

    async def process(batch: list[MenuCandidate]) -> list[str]:
        ensure_collection_owner_active()
        claimed_at = now_utc()
        owned = []
        results = []
        async with sessions.begin() as session:
            for area in batch:
                if await claim(session, area.std_rest_code, month, claimed_at):
                    owned.append(area)
                else:
                    row = await session.get(RestAreaMenuPick, area.std_rest_code)
                    completed = row and row.completed_month and row.completed_month >= month
                    results.append("skipped" if completed else "pending")
        if not owned:
            return results

        # 선점한 지점만 검색한다. 응답 대기 중에는 연결을 반환하고 실패 시 단독으로 재요청하지 않는다.
        ensure_collection_owner_active()
        try:
            if len(owned) == 1:
                area = owned[0]
                names = await search_choices(
                    api_key=api_key, prompt=_prompt(area), choices=area.menus, allowed_domains=_DOMAINS,
                )
                selections = {area.std_rest_code: names}
            else:
                selections = await search_choice_groups(
                    api_key=api_key, prompt=_group_prompt(owned),
                    groups={a.std_rest_code: a.menus for a in owned}, allowed_domains=_DOMAINS,
                )
        except SearchError:
            selections = {}
        ensure_collection_owner_active()
        async with sessions.begin() as session:
            for area in owned:
                names = selections.get(area.std_rest_code)
                saved = await finish(session, area.std_rest_code, month, claimed_at, names)
                if not saved or names is None:
                    results.append("failed")
                else:
                    results.append("updated" if names else "empty")
        return results

    # 동시 실행과 연속 실패는 요청 단위, 집계는 휴게소 단위다. 미호출은 실패 연속성을 바꾸지 않는다.
    batches = _search_batches(areas)
    consecutive_errors = 0
    for start in range(0, len(batches), 3):
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(process(batch)) for batch in batches[start:start + 3]]
        stop = False
        for task in tasks:
            results = task.result()
            for result in results:
                counts[result] += 1
            if "failed" in results:
                consecutive_errors += 1
                stop |= consecutive_errors >= 3
            elif "updated" in results or "empty" in results:
                consecutive_errors = 0
        if stop:
            counts["pending"] += sum(len(batch) for batch in batches[start + len(tasks):])
            break
    return counts


async def _run(api_key: str) -> dict[str, int]:
    engine, sessions = create_engine_and_session_factory(get_settings().database_url, collector=True)
    try:
        return await _refresh(sessions, api_key)
    finally:
        await engine.dispose()


def refresh_menu_recommendations(*, api_key: str) -> dict[str, int]:
    return asyncio.run(_run(api_key))
