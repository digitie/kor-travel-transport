"""최근 도로공사 메뉴 중 국내 웹에서 추천 근거를 찾은 이름만 매월 갱신한다."""

import asyncio
import json

from kortravelcommon.ai_search import SearchError, search_choices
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
        "방향": {"up": "상행", "down": "하행"}.get(area.direction or ""),
    }
    return (
        "다음 휴게소에서 추천할 음식을 찾아라. 동일 이름의 다른 노선, 반대편 휴게소, 주변 식당은 제외하라. "
        "괄호 안 목적지까지 구분하고 휴게소명과 노선·방향, 대표 음식·맛집·추천 메뉴를 조합해 "
        "가능한 한 여러 국내 사이트를 한국어로 검색하라. 도로공사와 관광 자료, 지역 기사와 최근 방문 후기를 "
        "교차 확인하라. 단순 판매 목록만으로 추천하지 마라. 해당 지점의 현행 메뉴 후보에서만 선택하라. "
        "설명, 가격, 순위 숫자, 링크는 쓰지 마라.\n"
        + json.dumps(location, ensure_ascii=False)
    )


async def _refresh(sessions: async_sessionmaker[AsyncSession], api_key: str) -> dict[str, int]:
    month = to_seoul(now_utc()).date().replace(day=1)
    async with sessions.begin() as session:
        areas = await list_candidates(session)
    if not areas:
        raise RuntimeError("추천에 사용할 휴게소 메뉴 수집 결과가 없습니다.")

    counts = {"total": len(areas), "updated": 0, "empty": 0, "skipped": 0, "failed": 0, "pending": 0}

    async def process(area: MenuCandidate) -> str:
        ensure_collection_owner_active()
        claimed_at = now_utc()
        async with sessions.begin() as session:
            owned = await claim(session, area.std_rest_code, month, claimed_at)
            if not owned:
                row = await session.get(RestAreaMenuPick, area.std_rest_code)
                if row and row.completed_month and row.completed_month >= month:
                    return "skipped"
                return "pending"
        ensure_collection_owner_active()
        # 외부 응답 대기 중에는 DB 연결을 점유하지 않는다.
        try:
            names = await search_choices(
                api_key=api_key, prompt=_prompt(area), choices=area.menus, allowed_domains=_DOMAINS,
            )
        except SearchError:
            names = None
        ensure_collection_owner_active()
        async with sessions.begin() as session:
            saved = await finish(session, area.std_rest_code, month, claimed_at, names)
        if not saved or names is None:
            return "failed"
        return "updated" if names else "empty"

    # 전국 순차 호출은 실행 상한(4시간)을 넘길 수 있다. 동시에 최대 3곳만 검색한다.
    # 완료한 곳을 건너뛴 경우에도 실제 검색이 연속 세 번 실패하면 다음 묶음을 시작하지 않는다.
    consecutive_errors = 0
    for start in range(0, len(areas), 3):
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(process(area)) for area in areas[start:start + 3]]
        stop = False
        for task in tasks:
            result = task.result()
            counts[result] += 1
            if result not in ("skipped", "pending"):
                consecutive_errors = consecutive_errors + 1 if result == "failed" else 0
                stop |= consecutive_errors >= 3
        if stop:
            counts["pending"] += len(areas) - start - len(tasks)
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
