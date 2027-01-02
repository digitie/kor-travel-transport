"""교통 자료 동기화. 원문과 인증 정보는 저장하지 않는다."""

import argparse
import asyncio
import hashlib
import json
import logging
from collections import defaultdict
from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from typing import get_args

from kortravelcommon.page_progress import check_page_progress
from kric import (
    KricAuthError,
    KricError,
    KricInvalidParameterError,
    KricNetworkError,
    KricRateLimitError,
    KricSchemaDriftError,
    KricServerError,
)
from kric import maritime as maritime_sdk
from kric.maritime import KomsaPagination
from sqlalchemy import select

from app.core.config import get_settings
from app.core.time_utils import SEOUL_TZ, now_utc, serialize_utc
from app.db.session import create_engine_and_session_factory
from app.mobility import Dataset, attach, publish
from app.models import MobilityRecord
from app.services import airport_departure, ferry_specs, supplement_collection
from app.services.mobility_progress import ITEM_FAILURES, CollectionRestart, Progress, pending, reserve_call

#: 단계별로 저장해 이어받는 자료. 주차는 약 1시간, 여객선은 하루 호출 한도 때문에 이틀 이상 걸린다.
RESUMABLE = ("parking-live", "ferry")


def text(value):
    return str(value).strip() if value is not None else ""


def number(value):
    s = text(value)
    return int(s) if s.isdecimal() else None


def coordinate(value, low, high):
    try:
        n = float(value)
        return n if low <= n <= high else None
    except (ValueError, TypeError):
        return None


def parking(row, operations=None):
    live = "prk_center_id" in row
    identifier = text(row.get("prk_center_id" if live else "주차장 관리번호"))
    name = text(row.get("prk_plce_nm" if live else "주차장명"))
    address = text(row.get("prk_plce_adres" if live else "주차장 주소"))
    if not identifier or not name or text(row.get("주차장 폐지일자")):
        return None
    capacity = number(row.get("prk_cmprt_co" if live else "주차장의 총 주차구획 수"))
    return dict(
        provider_id=identifier,
        source="15099883" if live else "15134478",
        name=name,
        address=address or None,
        capacity=capacity,
        # 잔여면은 받지 않는다. 전체 조회가 10분 표시 기한보다 오래 걸려 화면에 나올 수 없다.
        available_spaces=None,
        availability_collected_at=None,
        free_minutes=number((operations or {}).get("opertn_bs_free_time")),
        latitude=coordinate(row.get("prk_plce_entrc_la" if live else "주차장 입구위치 위도"), 32, 40),
        longitude=coordinate(row.get("prk_plce_entrc_lo" if live else "주차장 입구위치 경도"), 124, 132),
    )


PARKING_MAX_PAGES = 9999


async def parking_index(method):
    index = {}
    total = None
    count = 0
    previous = None
    page_no = 1
    while True:
        page = await method(page_no=page_no, num_of_rows=100)
        if total is None:
            total = page.total_count
        if total != page.total_count or page.page_no != page_no:
            raise ValueError("주차장 페이지 변경")
        count += len(page.items)
        keys = [text(item.raw.get("prk_center_id")) for item in page.items]
        fingerprint = json.dumps(keys, ensure_ascii=False)
        has_next = page_no < page.total_pages
        progress = check_page_progress(
            previous, fingerprint, page_number=page_no, max_pages=PARKING_MAX_PAGES, has_next=has_next,
        )
        if progress.repeated:
            # 같은 ID 목록도 응답 건수에는 포함하되 모두 중복이므로 다른 자료와 연결하지 않는다.
            index.update(dict.fromkeys(key for key in keys if key))
        else:
            for key, item in zip(keys, page.items, strict=True):
                if key:
                    index[key] = None if key in index else item.raw
        if not has_next:
            if count != total:
                raise ValueError("주차장 응답 누락")
            return index
        if progress.limit_exceeded:
            raise ValueError("주차장 페이지 한도 초과")
        previous = fingerprint
        page_no += 1


def _parking_failure(error):
    from datagokr.exceptions import ApiErrorResponse, ResponseParseError, TransportError

    if type(error) is TransportError:
        status = error.status_code
        if type(status) is int and 100 <= status <= 599:
            return "http", status, status in (500, 502, 503, 504)
        # 고정 SDK에서 전송 3회 소진에만 쓰는 표식. 다른 상태 없는 요청 오류는 제외한다.
        if status is None and error.args == ("HTTP transport failed after 3 attempts",):
            return "network_exhausted", "-", True
        return "transport_other", "-", False
    if isinstance(error, ApiErrorResponse):
        return "provider_result", "-", False
    if isinstance(error, ResponseParseError):
        return "parse", "-", False
    if isinstance(error, asyncio.CancelledError):
        return "cancelled", "-", False
    return "other", "-", False


#: 단계(시설·운영)마다 추가로 부를 수 있는 횟수. 단계 하나가 약 900쪽이라 일시 오류 한 번에 약 15분치를 버리지 않는다.
PARKING_STAGE_RETRIES = 5
_FACILITY_FIELDS = (
    "prk_center_id", "prk_plce_nm", "prk_plce_adres", "prk_cmprt_co", "prk_plce_entrc_la", "prk_plce_entrc_lo",
)


async def lots(client, live, at, *, check_owner=None, log=None, progress=None):
    if not live:
        return [
            item
            async for row in client.file_data.iter_file_all("datagokr_parking_facilities")
            if (item := parking(row.raw))
        ]
    api = client.parking_info
    log = log if log is not None else logging.getLogger(__name__)
    progress = progress or Progress("parking-live", at)

    async def read(stage, method, names):
        if check_owner is not None:
            check_owner()
        retries = 0

        async def request(*, page_no, num_of_rows):
            nonlocal retries
            attempt = 1
            while True:
                try:
                    page = await method(page_no=page_no, num_of_rows=num_of_rows)
                except (Exception, asyncio.CancelledError) as error:
                    reason, status, transient = _parking_failure(error)
                    retry = transient and retries < PARKING_STAGE_RETRIES
                    log.warning(
                        "datagokr parking-live stage=%s page=%d size=%d attempt=%d reason=%s status=%s retry=%s",
                        stage, page_no, num_of_rows, attempt, reason, status, retry,
                    )
                    if not retry:
                        raise
                else:
                    if attempt > 1:
                        log.info("datagokr parking-live stage=%s page=%d attempt=%d recovered=True", stage, page_no, attempt)
                    return page
                # 페이지 검증과 적재는 재시도하지 않는다. 같은 쪽이 거듭 실패하면 2·4·8초로 늘려 기다린다.
                retries += 1
                attempt += 1
                await asyncio.sleep(2 ** (attempt - 1))
                if check_owner is not None:
                    check_owner()

        # 쓰는 항목만 남긴다. 중복 ID는 None으로 두어 다른 자료와 잇지 않는다.
        index = await parking_index(request)
        if not index:
            raise ValueError("주차장 조회 결과 누락")
        return [[key, row and {name: row.get(name) for name in names}] for key, row in index.items()]

    facilities = await progress.stage("facilities", lambda: read("facilities", api.facilities, _FACILITY_FIELDS))
    operations = dict(await progress.stage(
        "operations", lambda: read("operations", api.operations, ("opertn_bs_free_time",))))
    return [item for key, row in facilities if row and (item := parking(row, operations.get(key)))]


async def shelters(client):
    result = []
    for row in (await client.facility.drowsy_shelters()).items:
        item = row.model_dump(mode="json", exclude={"raw"})
        identity = [row.name, row.route_no, row.direction, row.latitude, row.longitude]
        item["provider_id"] = hashlib.sha256(str(identity).encode()).hexdigest()
        result.append(item)
    return result


def _maritime_fields(item):
    return {
        f.name: getattr(item, f.name)
        for f in fields(item)
        if f.name not in {"raw", "remarks", "cancellation_other_reason", "vessel_number", "operator_name"}
    }


def _clock(value):
    """출항 시각을 네 자리로 맞춘다. 운항상태는 `530`, 운항예보는 `0530`으로 준다(2026-12-24 실측)."""
    digits = text(value)
    return digits.zfill(4) if digits.isdecimal() and len(digits) < 4 else value


async def pages(method, *, allow_initial_denial=False, **kwargs):
    pagination = KomsaPagination()
    rows = []
    for n in range(1, 101):
        try:
            page = await method(page_no=n, num_of_rows=100, pagination=pagination, **kwargs)
        except KricAuthError:
            # 한쪽만 승인된 경우 첫 페이지 거절만 대체한다. 중간에 끊긴 자료로는 교체하지 않는다.
            if n == 1 and allow_initial_denial:
                return []
            raise
        rows.extend(_maritime_fields(x) for x in page)
        if pagination.complete or len(page) < 100:
            return rows
    raise ValueError("항로 페이지 한도 초과")


class StatusPages:
    """읽는 동안 늘어나는 운항상태의 쪽 상태(SDK `KomsaPagination` 대신 넘긴다).

    운항상태는 배의 상태가 바뀔 때마다 행이 늘고 출항 시각 순서로 온다(2026-12-24 실측: 08:08 495행, 22:20 4,625행). 새 행은 이미 읽은
    쪽에도 끼어들어 뒤의 행을 다음 쪽으로 민다. 그래서 총 건수가 느는 것은 받아들이고, 주는 것은 읽지 못한 행이 생기므로 거절한다.
    """

    def __init__(self) -> None:
        self.first: int | None = None
        self.total: int | None = None
        self.pages = 0
        self.complete = False

    @property
    def grown(self) -> int:
        return (self.total or 0) - (self.first or 0)

    def _record(self, page_no: int, limit: int, count: int, total: int | None) -> None:
        if self.complete or page_no != self.pages + 1:
            raise KricInvalidParameterError("KOMSA 페이지 순서 오류")
        if self.pages and (total is None) != (self.total is None) or total is not None and total < (self.total or 0):
            raise KricServerError("KOMSA totalCount 변경 또는 누락")
        if not self.pages:
            self.first = total
        self.total, self.pages = total, page_no
        self.complete = count < limit if total is None else page_no * limit >= total


#: 한 행은 배의 상태가 한 번 바뀐 기록이다. 항차와 바뀐 시각이 같으면 같은 행이다. 승하선 인원과 이름은 나중에 바뀔 수 있어 넣지 않는다.
_STATUS_KEY = (
    "schedule_date", "vessel_code", "departure_time", "licensed_route_code", "operating_route_code", "direction_code",
    "port_code", "operation_status_code", "status_changed_at",
)


def _status_identity(row):
    if text(row.get("status_changed_at")):
        return tuple(text(row.get(k)) for k in _STATUS_KEY)
    # 바뀐 시각이 없으면 서로 다른 기록인지 알 수 없어 승하선 인원을 뺀 모든 값이 같을 때만 같은 행으로 본다.
    return json.dumps({k: v for k, v in row.items() if k not in {"embarked_count", "disembarked_count"}}, sort_keys=True)


async def status_pages(method, *, check_budget, **kwargs):
    """운항상태 전체와 `{읽는 동안 는 행, 다시 나와 뺀 행, 끼어들어 못 받은 행}`.

    읽기 시작할 때 있던 행은 모두 받는다. 새 행이 끼어들면 뒤의 행은 뒤로만 밀려 다음 쪽에서 다시 나올 뿐 건너뛰지 않는다. 다시 나온
    행은 는 만큼까지만 빼고 값은 나중 것을 쓴다. 공급자가 원래 두 번 주는 행은 그대로 둔다. 못 받는 것은 이미 읽은 쪽에 그 뒤 끼어든 행뿐이라 다시 읽지
    않고 수만 남긴다.
    """
    state, rows, seen, repeated = StatusPages(), [], defaultdict(list), 0
    for n in range(1, 101):
        page = [_maritime_fields(x) for x in await method(page_no=n, num_of_rows=100, pagination=state, **kwargs)]
        fresh = []
        for row in page:
            key = _status_identity(row)
            if repeated < state.grown and seen[key]:
                rows[seen[key].pop(0)] = row
                repeated += 1
            else:
                fresh.append((key, row))
        for key, row in fresh:
            seen[key].append(len(rows))
            rows.append(row)
        if state.complete or len(page) < 100:
            break
        if state.total is not None:
            check_budget(n, -(-state.total // 100))
    else:
        raise ValueError("운항상태 페이지 한도 초과")
    missed = max(0, (state.total or 0) - len(rows))
    return rows, {"status_rows_grown": state.grown, "status_rows_repeated": repeated, "status_rows_missed": missed}


_ROUTES = ("licensed", "operating")


def _forecast_identity(row):
    # 같은 원천에서는 코드가 있으면 이름 변경을 무시하고, 없으면 이름을 보존한다.
    identity = []
    for kind in _ROUTES:
        code = text(row.get(f"{kind}_route_code"))
        identity.append((code, "" if code else text(row.get(f"{kind}_route_name"))))
    return tuple(identity)


def _compatible_routes(left, right):
    shared = False
    for kind in _ROUTES:
        a, b = (text(row.get(f"{kind}_route_code")) for row in (left, right))
        if not (a and b):
            a, b = (text(row.get(f"{kind}_route_name")) for row in (left, right))
        if a and b:
            if a != b:
                return False
            shared = True
    # 양쪽 모두 항로 정보가 있으면 실제로 일치하는 차원이 필요하다.
    # 한쪽이 완전히 비었을 때만 기존 선박·출항시각의 일대일 판정을 허용한다.
    return shared or any(not any(code or name for code, name in _forecast_identity(row)) for row in (left, right))


_ROUTE_NAMES = tuple(f"{kind}_route_name" for kind in _ROUTES)
_FORECAST_IDS = ("branch_code", "departure_port_code", "direction_code", "route_category_code")
_FORECAST_FLAGS = (
    "operation_flag", "cancellation_flag", "non_operation_flag", "delay_flag", "review_flag",
)
_STATUS_PAIRS = tuple(
    (f"{kind}_code", f"{kind}_name")
    for kind in ("operation_type", "control_reason", "non_operation_reason", "delay_reason")
)


def forecast_decision(row):
    # 숫자 코드, 사유, 지연·검토 여부 또는 부정 플래그만으로 운항·결항을 추정하지 않는다.
    label = text(row.get("operation_type_name")).replace(" ", "")
    operating = label in {"운항", "정상운항"} or row.get("operation_flag") == "Y"
    cancelled = label in {"결항", "비운항", "운항취소"} or any(
        row.get(field) == "Y" for field in ("cancellation_flag", "non_operation_flag")
    )
    if operating and cancelled:
        raise ValueError("예보 운항 여부가 모순됩니다.")
    if operating or cancelled:
        return operating
    return None


def _record_forecast(feed, row):
    # 같은 원천의 모든 페이지에서 비어 있지 않은 근거를 누적한다. 항로 별칭만 관측한 쌍으로 보존한다.
    evidence, aliases, witnessed = feed.setdefault(_forecast_identity(row), ({}, set(), set()))
    witnessed.update(pair for pair in _STATUS_PAIRS if all(text(row.get(key)) for key in pair))
    for field, raw in row.items():
        if field in _ROUTE_NAMES:
            evidence.setdefault(field, None)
            continue
        value = text(raw)
        if field.endswith("_flag"):
            value = value.upper()
        if field == "departure_time" and value:
            value = value.zfill(4)
        if value and evidence.get(field) and evidence[field] != value:
            raise ValueError("예보 운항 정보가 중복 행에서 다릅니다.")
        if value or field not in evidence:
            evidence[field] = value or None
    forecast_decision(evidence)
    aliases.add(tuple(text(row.get(field)) for field in _ROUTE_NAMES))


def _ordered_variants(group):
    evidence, aliases, witnessed = group
    # 같은 항목의 값 충돌은 이미 거부했다. 모든 페이지를 본 뒤 실제로 함께 나온 쌍인지 확인한다.
    for pair in _STATUS_PAIRS:
        if pair not in witnessed and all(evidence.get(key) for key in pair):
            raise ValueError("예보 운항 코드와 명칭의 대응을 확인할 수 없습니다.")
    return [
        evidence | {field: value or None for field, value in zip(_ROUTE_NAMES, names) if value}
        for names in sorted(aliases, key=lambda names: (names.count(""), names))
    ]


def _merge_status_pairs(merged, preferred, other, *, fill_empty_pairs):
    for code, name in _STATUS_PAIRS:
        selected = preferred
        if not preferred.get(code) and not preferred.get(name):
            if not fill_empty_pairs or not (other.get(code) or other.get(name)):
                continue
            selected = other
        elif not preferred.get(code) or not preferred.get(name):
            # 한쪽만 있으면 그 값이 일치하는 완전한 쌍에서만 보완한다.
            key = code if preferred.get(code) else name
            if other.get(key) == preferred[key] and other.get(code) and other.get(name):
                selected = other
        merged[code], merged[name] = selected.get(code), selected.get(name)


def _merge_forecast_pair(detail, basic):
    primary, fallback = forecast_decision(detail), forecast_decision(basic)
    if primary is not None and fallback is not None and primary != fallback:
        raise ValueError("예보 운항 여부가 모순됩니다.")
    merged = detail.copy()
    for field in _FORECAST_IDS:
        if basic.get(field):
            if detail.get(field) and detail[field] != basic[field]:
                raise ValueError("예보 운항 식별자가 원천별로 다릅니다.")
            merged[field] = basic[field]
    for kind in ("branch", "departure_port"):
        name, code = f"{kind}_name", f"{kind}_code"
        if not basic.get(name):
            continue
        if detail.get(name) and detail[name] != basic[name] and not (detail.get(code) and basic.get(code)):
            raise ValueError("예보 운항 식별 명칭이 원천별로 다릅니다.")
        if not detail.get(name):
            merged[name] = basic[name]
    # 명확한 판정이 있는 원천을 우선하고, 양쪽 모두 판정이 없으면 상세의 빈 항목만 보완한다.
    if primary is None:
        for field in _FORECAST_FLAGS:
            if basic.get(field) and (fallback is not None or not detail.get(field)):
                merged[field] = basic[field]
    if primary is None and fallback is not None:
        _merge_status_pairs(merged, basic, detail, fill_empty_pairs=True)
    else:
        _merge_status_pairs(merged, detail, basic, fill_empty_pairs=primary is None)
    for kind in _ROUTES:
        field = f"{kind}_route_code"
        if not text(detail.get(field)) and text(basic.get(field)):
            merged[field] = basic[field]
    return merged


def _merge_sailing(detail, basic):
    # 같은 날짜·선박·출항시각 안에서 코드로 확정된 쌍을 먼저 제외한다.
    exact = {key for key in detail.keys() & basic.keys() if any(code for code, _ in key)}
    remaining = {key: _ordered_variants(rows) for key, rows in basic.items() if key not in exact}
    used = set()
    result = []
    for left, group in detail.items():
        variants = _ordered_variants(group)
        if left in exact:
            result.append(_merge_forecast_pair(variants[0], _ordered_variants(basic[left])[0]))
            continue
        match = None
        for right, candidates in remaining.items():
            # 별칭 여러 개가 일치해도 같은 코드끼리는 한 쌍이다. 첫 행만 보면 다른 코드의 별칭을 놓친다.
            pair = next(((a, b) for a in variants for b in candidates if _compatible_routes(a, b)), None)
            if pair is None:
                continue
            if match is not None or right in used:
                raise ValueError("예보 항로 대응이 모호합니다.")
            match = pair
            used.add(right)
        if match is None:
            result.append(variants[0])
            continue
        result.append(_merge_forecast_pair(*match))
    result.extend(rows[0] for key, rows in remaining.items() if key not in used)
    return result


async def forecasts(client, target):
    sailings = {}
    for detailed in (True, False):
        batch = await pages(
            client.get_coastal_ferry_forecasts, forecast_date=target, detailed=detailed,
            allow_initial_denial=detailed or bool(sailings),
        )
        for row in batch:
            if row["forecast_date"] != target.strftime("%Y%m%d"):
                raise ValueError("예보 대상일 불일치")
            sailing = (row["vessel_code"], row["departure_time"].zfill(4))
            detail, basic = sailings.setdefault(sailing, ({}, {}))
            _record_forecast(detail if detailed else basic, row)
    return [row for detail, basic in sailings.values() for row in _merge_sailing(detail, basic)]


# SDK는 오류 응답과 페이지·필드 검증 오류 모두 KricServerError로 전달한다.
# 정확히 식별한 일시 오류만 재호출한다. 원문·선박명·인증 URL은 로그에 넣지 않는다.
def _ferry_reason(error):
    if isinstance(error, KricAuthError):
        return "auth"
    if isinstance(error, KricRateLimitError):
        return "quota"
    if isinstance(error, KricInvalidParameterError):
        return "parameter"
    if isinstance(error, KricSchemaDriftError):
        return "schema"
    if type(error) is KricNetworkError:
        return "network"
    if type(error) is not KricServerError:
        return "other"
    message = error.args[0] if len(error.args) == 1 else None
    if not isinstance(message, str):
        return "server_unknown"
    if message in {f"data.go.kr maritime request failed: HTTP {n}" for n in (500, 502, 503, 504)}:
        return "http_transient"
    if message.startswith("data.go.kr maritime request failed: HTTP "):
        return "http_other"
    if message == "data.go.kr maritime API returned an error":
        return "provider_result"
    if message == "data.go.kr maritime response is not JSON":
        return "invalid_json"
    if message.startswith(("KOMSA 페이지", "KOMSA 누적", "KOMSA 전체", "KOMSA totalCount", "KOMSA 응답 pageNo")):
        return "pagination"
    if message == "KRIC KOMSA is missing required fields: nvg_seawy_cd":
        return "missing_operating_code"
    if message.startswith(("KRIC ", "KOMSA 응답 식별자")):
        return "fields"
    if message.startswith(("KOMSA ", "data.go.kr maritime ")):
        return "response"
    return "server_unknown"


def _route_reader(client):
    # 고정 SDK의 공개 항로 메서드는 변환 실패 시 페이지 메타데이터를 반환하지 않는다.
    # 같은 SDK의 요청·페이지 검증·행 변환을 사용하되 분할 전 부모 응답부터 총건수를 고정한다.
    total = None
    echoed_page = False

    async def read_page(*, page_no, num_of_rows, pagination):
        nonlocal total, echoed_page
        params = maritime_sdk._page_params(page_no, num_of_rows)
        payload = await client._komsa_payload("oprt-rt-info-v3", params)
        missing = None
        with maritime_sdk._komsa_page(payload, num_of_rows, page_no, pagination) as rows:
            body = payload.get("response", payload)["body"]
            if "totalCount" not in body:
                raise KricServerError("KOMSA totalCount 변경 또는 누락")
            current = maritime_sdk._total_count(payload)
            if total is not None and current != total:
                raise KricServerError("KOMSA totalCount 변경 또는 누락")
            total = current
            if echoed_page and "pageNo" not in body:
                raise KricServerError("KOMSA 응답 pageNo 누락")
            echoed_page = "pageNo" in body
            try:
                return tuple(maritime_sdk._parse_route(row) for row in rows)
            except KricServerError as error:
                if num_of_rows != 1 or _ferry_reason(error) != "missing_operating_code":
                    raise
                # 단일 결측만 정상적으로 문맥을 종료해 SDK가 실제 행 수와 총건수를 기록하게 한다.
                missing = error
        raise missing

    return read_page


async def _ferry_routes(request, log):
    # 코드 누락은 페이지 전체가 아닌 단일 행에서 재확인한 경우에만 제외한다.
    # 페이지 크기를 바꿔도 원래 범위 밖을 읽지 않게 0 기반 절대 위치로 분할한다.
    pagination = KomsaPagination()
    omitted = 0

    async def block(offset, size):
        nonlocal omitted
        try:
            page = await request(page_no=offset // size + 1, num_of_rows=size, pagination=pagination)
        except KricServerError as error:
            if _ferry_reason(error) != "missing_operating_code":
                raise
        else:
            return [_maritime_fields(item) for item in page], len(page)

        if size == 1:
            omitted += 1
            return [], 1
        width = {100: 25, 25: 5, 5: 1}[size]
        rows = []
        count = 0
        before = omitted
        for start in range(offset, offset + size, width):
            part, scanned = await block(start, width)
            rows.extend(part)
            count += scanned
            if pagination.complete or scanned < width:
                break
        if omitted == before:
            raise ValueError("분할 조회에서 누락 항로를 확인하지 못했습니다.")
        return rows, count

    routes = []
    for offset in range(0, 10_000, 100):
        batch, scanned = await block(offset, 100)
        routes.extend(batch)
        if pagination.complete or scanned < 100:
            if omitted:
                log.warning("KOMSA ferry stage=route reason=missing_operating_code omitted=%d", omitted)
            return routes
    raise ValueError("항로 페이지 한도 초과")


#: 단계마다 추가로 부를 수 있는 횟수. 일시 오류만 다시 부르고, 이 호출도 하루 한도에 든다.
FERRY_STAGE_RETRIES = 3
#: 운항상태의 배 수가 운항예보의 이 비율보다 적으면 여객선 자료를 게시하지 않는다. 운항상태에는 그 시각까지 출항한 배만 나오는 것으로
#: 보인다(2026-12-24 실측: 05:31 2척, 05:41 3척. 전날 예보는 147척). 이른 시각이나 자정 뒤에 받은 일부로 그달 자료를 확정하지 않는다.
FERRY_MIN_SHARE = 0.8
#: 예보의 마지막 배가 떠나기 전에는 운항상태를 받지 않는다. 배 수만으로는 오후 편이 빠진 것을 모른다. 아주 늦은 배가 있어도 이 시각부터는 받는다.
FERRY_LATEST_START = "2200"
#: 단계별 KOMSA API. 하루 호출 수를 이 이름으로 센다. 상태는 `ferry`와 `specs`가 함께 쓴다.
FERRY_OPERATIONS = {
    "status": "komsa/ferry-route-info-v4",
    "route": "komsa/oprt-rt-info-v3",
    "schedule": "komsa/oprt-schd-info-v2",
    "specs": "komsa/psnshpspec-v3",
}


def _ferry_reader(dataset, check_owner, log, reserve, *, day=None, daily_limit=None, report=None):
    """KOMSA 단계 하나를 끝까지 읽는 함수. 호출 수를 세고 일시 오류만 단계마다 정한 횟수까지 다시 부른다.

    `day`는 회차의 기준일(KST)이다. 부르는 날이 그보다 뒤면 지난 날짜를 묻는 것으로 본다.
    """
    retries = dict.fromkeys(FERRY_OPERATIONS, 0)

    async def read(stage, method, *, ordinal=0, **params):
        calls = spent = 0
        seen = set()

        async def request(**kwargs):
            nonlocal calls, spent
            page_no = kwargs["page_no"]
            while True:
                if calls >= 100:
                    log.warning("KOMSA %s stage=%s reason=request_limit", dataset, stage)
                    raise ValueError("항로 페이지 한도 초과")
                calls += 1
                spent = await reserve(FERRY_OPERATIONS[stage]) or 0
                try:
                    page = await method(**kwargs)
                    break
                except KricError as error:
                    reason = _ferry_reason(error)
                    retry = (
                        retries[stage] < FERRY_STAGE_RETRIES and calls < 100
                        and reason in {"network", "http_transient"}
                    )
                    log.warning(
                        "KOMSA %s stage=%s reason=%s page=%d size=%d vessel_index=%d retry=%s",
                        dataset, stage, reason, page_no, kwargs["num_of_rows"], ordinal, retry,
                    )
                    if not retry:
                        raise
                # 실패한 요청은 SDK 페이지 상태를 전진시키지 않는다.
                retries[stage] += 1
                await asyncio.sleep(2)
                if check_owner is not None:
                    check_owner()
            if len(page) == 100:
                data = json.dumps([_maritime_fields(x) for x in page], sort_keys=True)
                fingerprint = hashlib.sha256(data.encode()).digest()
                if fingerprint in seen:
                    log.warning("KOMSA %s stage=%s reason=repeated_page page=%d", dataset, stage, page_no)
                    raise ValueError("여객선 페이지 중복")
                seen.add(fingerprint)
            return page

        def check_budget(done, needed):
            """남은 쪽을 다 읽을 호출이 오늘 남아 있지 않으면 한도를 채우기 전에 멈춘다. 일부만 받은 날은 어차피 게시하지 못한다."""
            if dataset != "ferry" or not daily_limit or spent + needed - done + FERRY_STAGE_RETRIES <= daily_limit:
                return
            if report is not None:
                report.update(reason="call_limit", status_pages_needed=needed, status_calls_today=spent,
                              daily_call_limit=daily_limit)
            log.warning("KOMSA %s stage=%s reason=call_limit pages=%d calls=%d limit=%d", dataset, stage, needed, spent,
                        daily_limit)
            raise CollectionRestart(stage, done, needed)

        if stage == "route":
            return await _ferry_routes(request, log)
        if stage == "status":
            result, counts = await status_pages(request, check_budget=check_budget, **params)
            if counts["status_rows_grown"]:
                log.info("KOMSA %s stage=status grown=%d repeated=%d missed=%d", dataset, *counts.values())
                if report is not None:
                    report.update(counts)
        else:
            result = await pages(request, **params)
        if not result and stage == "schedule" and day and now_utc().astimezone(SEOUL_TZ).date() > day:
            # 다음 날 이어받거나 실행 중에 자정을 넘겼다. 공급자가 지난 날짜의 스케줄을 주지 않으면 이 선박의 스케줄만 비운다.
            log.warning("KOMSA %s stage=schedule reason=past_day_empty vessel_index=%d", dataset, ordinal)
            return []
        # 제원은 예보에서도 배를 알 수 있어, 이른 시각의 빈 운항상태로 멈추지 않는다.
        if not result and dataset != "specs":
            log.warning("KOMSA %s stage=%s reason=empty vessel_index=%d", dataset, stage, ordinal)
            raise ValueError("여객선 조회 결과 누락")
        return result

    return read


async def _ferry_statuses(client, read, day, dataset, log):
    batch = await read("status", client.get_coastal_ferry_statuses, schedule_date=day)
    if any(not text(row.get("vessel_name")) or not text(row.get("vessel_code"))
           or row.get("schedule_date") != day.strftime("%Y%m%d") for row in batch):
        log.warning("KOMSA %s stage=status reason=identity", dataset)
        raise ValueError("여객선 운항상태 식별 정보 불일치")
    return batch


def _vessels(rows) -> dict[str, set[str]]:
    vessels = {}
    for row in rows:
        vessels.setdefault(text(row["vessel_name"]), set()).add(text(row["vessel_code"]))
    return vessels


@dataclass
class Forecast:
    """저장된 운항예보. 배(이름 → 코드), 마지막 출항 시각(`HHMM`), 수집 시각. 예보가 없으면 비어 있다."""

    vessels: dict[str, set[str]]
    last_departure: str
    collected_at: datetime | None

    @property
    def count(self) -> int:
        return len(set().union(*self.vessels.values()))


async def _saved_forecast(factory) -> Forecast:
    async with factory() as session:
        saved = (await session.execute(select(MobilityRecord.payload, MobilityRecord.collected_at).where(
            MobilityRecord.dataset == "forecast"))).all()
    named = [row for row, _ in saved if text(row.get("vessel_name")) and text(row.get("vessel_code"))]
    return Forecast(
        _vessels(named), max((text(_clock(row.get("departure_time"))) for row in named), default=""),
        max((serialize_utc(at) for _, at in saved), default=None))


async def _whole_day(fetch, forecast: Forecast, day, log, report):
    """운항상태가 하루 전체일 때만 준다. 저장하기 전에 거절해 다음 실행이 새로 받게 한다."""
    if not forecast.count:
        log.warning("KOMSA ferry stage=status reason=no_forecast")
        raise ValueError("운항예보가 없어 여객선 수를 확인하지 못했습니다.")
    report["forecast_collected_at"] = forecast.collected_at.isoformat()

    def reject(reason, found):
        report["reason"] = reason
        log.warning("KOMSA ferry stage=status reason=%s vessels=%d forecast=%d", reason, found, forecast.count)
        raise CollectionRestart("status", found, forecast.count)

    now = now_utc().astimezone(SEOUL_TZ)
    if now.date() == day and now.strftime("%H%M") <= min(forecast.last_departure, FERRY_LATEST_START):
        reject("too_early", 0)
    rows = await fetch()
    found = len({text(row["vessel_code"]) for row in rows})
    if found < forecast.count * FERRY_MIN_SHARE:
        reject("too_few", found)
    return rows


async def _ferry_snapshot(client, day, check_owner, log, *, progress, reserve, daily_limit, report, forecast):
    dataset, target = "ferry", day.strftime("%Y%m%d")
    read = _ferry_reader(dataset, check_owner, log, reserve, day=day, daily_limit=daily_limit, report=report)

    async def statuses():
        batch = await _ferry_statuses(client, read, day, dataset, log)
        for row in batch:
            row["departure_time"] = _clock(row.get("departure_time"))
        return batch

    rows = await progress.stage(
        "status", statuses if forecast is None else lambda: _whole_day(statuses, forecast, day, log, report))
    vessels = _vessels(rows)

    routes = await progress.stage("route", lambda: read("route", _route_reader(client)))
    keys = ["licensed_route_code", "operating_route_code"]
    attach(rows, routes, keys, "route")
    unmatched = sum(row["route"] is None for row in rows)
    if unmatched:
        log.warning("KOMSA ferry stage=route reason=unmatched status_rows=%d", unmatched)

    # 하루에 못 받는 만큼은 지난 날짜로 묻게 되므로 비어도 받아들인다. 재시도와 건너뛴 선박도 하루 한도에 들어 그만큼 더 밀릴 수 있다.
    allowed = max(0, len(vessels) - daily_limit) + FERRY_STAGE_RETRIES + ITEM_FAILURES

    def past_empty():
        return sum(not saved for saved in progress.stages.get("schedule", {}).values())

    async def schedule(ordinal, name):
        batch = await read(
            "schedule", client.get_coastal_ferry_schedules, ordinal=ordinal,
            schedule_date=day, vessel_name=name,
        )
        # 선박명 검색은 부분 일치할 수 있다. 다른 선박의 행으로 이번 조회를 채우지 않는다.
        if not batch:
            if past_empty() + 1 > allowed:
                log.warning("KOMSA %s stage=schedule reason=past_day_unavailable empty=%d allowed=%d", dataset,
                            past_empty() + 1, allowed)
                raise CollectionRestart("schedule", 0, len(vessels))
            return []
        matched = [row for row in batch if row.get("vessel_code") in vessels[name]]
        if (any(row.get("schedule_date") != target for row in batch)
                or {row["vessel_code"] for row in matched} != vessels[name]):
            log.warning("KOMSA %s stage=schedule reason=identity vessel_index=%d", dataset, ordinal)
            raise ValueError("여객선 스케줄 식별 정보 불일치")
        for row in matched:
            row["departure_time"] = _clock(row.get("departure_time"))
        return matched

    schedules = await progress.each(
        "schedule", sorted(vessels), schedule, quota=KricRateLimitError, skip=(KricServerError, ValueError))
    report["past_schedule_empty"] = past_empty()
    attach(rows, schedules, [*keys, "vessel_code", "schedule_date", "departure_time"], "schedule")
    return rows


async def _unlimited(operation):
    """호출 수를 세지 않는 미리보기와 단위 시험용."""


async def maritime(
    client, dataset, day, vessel, *, forecast_today=False, check_owner=None, maritime_log=None,
    progress=None, reserve=_unlimited, daily_limit=100, report=None, forecast=None,
):
    """`forecast`는 하루 전체를 받았는지 비교할 예보다. 게시하지 않는 단독 호출은 주지 않아도 된다."""
    if dataset == "forecast":
        # 07시 정기 수집은 전날 발표한 당일 운항분, 수동 CLI는 기존 익일 조회다.
        return await forecasts(client, day if forecast_today else day + timedelta(days=1))
    if dataset not in ("specs", "ferry"):
        raise ValueError("지원하지 않는 해양 자료")
    if dataset == "specs":
        async def counted(**kwargs):
            await reserve(FERRY_OPERATIONS["specs"])
            return await client.get_coastal_ferry_specs(**kwargs)

        return await pages(counted, vessel_name=vessel)
    return await _ferry_snapshot(
        client, day, check_owner, maritime_log or logging.getLogger(__name__),
        progress=progress or Progress(dataset, now_utc()), reserve=reserve, daily_limit=daily_limit,
        report={} if report is None else report, forecast=forecast,
    )


async def _refresh_specs(factory, key, at, *, check_owner, log, daily_limit, per_day, report) -> int:
    """오늘 차례인 배의 제원을 받아 배마다 저장하고, 받은 배의 수를 준다."""
    from kric import DataGoKrMaritimeClient

    log = log or logging.getLogger(__name__)
    forecast = await _saved_forecast(factory)
    async with DataGoKrMaritimeClient(key) as client:
        read = _ferry_reader("specs", check_owner, log, lambda operation: reserve_call(factory, operation, daily_limit))
        statuses = await _ferry_statuses(client, read, at.astimezone(SEOUL_TZ).date(), "specs", log)
        if not statuses and not forecast.vessels:
            raise ValueError("운항상태와 운항예보에 여객선이 없습니다.")
        # 05:30의 운항상태에는 새벽에 떠난 배만 있다. 날마다 07시에 받아 둔 예보의 배를 먼저 더하고 운항상태로 덮는다.
        if forecast.vessels:
            await ferry_specs.see(factory, forecast.vessels, forecast.collected_at, check_owner)
        result = await ferry_specs.refresh(
            factory, _vessels(statuses),
            lambda ordinal, name: read("specs", client.get_coastal_ferry_specs, ordinal=ordinal, vessel_name=name),
            at=at, per_day=per_day, check_owner=check_owner, log=log)
    if report is not None:
        report.update(result)
    return result["received"]


async def finished_this_month(factory, dataset) -> bool:
    """이달 자료를 게시했고 이어받을 회차도 없는가."""
    return await collected_this_month(factory, dataset) and not await pending(factory, dataset, now_utc())


async def collected_this_month(factory, dataset) -> bool:
    async with factory() as session:
        at = await session.scalar(select(MobilityRecord.collected_at).where(
            MobilityRecord.dataset == dataset, MobilityRecord.ordinal == 0))
    now = now_utc().astimezone(SEOUL_TZ)
    return at is not None and serialize_utc(at).astimezone(SEOUL_TZ).strftime("%Y%m") == now.strftime("%Y%m")


class SavedWithProblem(RuntimeError):
    """받은 것은 저장했지만 운영자가 알아야 할 일이 있다. 성공으로 남기면 자료가 조용히 낡는다."""


async def collect(
    factory, dataset, key=None, vessel=None, *,
    forecast_today=False, check_owner=None, maritime_log=None, parking_log=None, komsa_daily_limit=100,
    specs_per_day=2, report=None,
):
    if vessel is not None and (dataset != "specs" or not vessel.strip()):
        raise ValueError("선박명은 제원 미리보기에만 사용합니다.")
    at = now_utc()
    report = {} if report is None else report
    if dataset not in ("shelters", "parking") and not key:
        raise ValueError("서비스 키 필요")
    if dataset == "specs" and vessel is None:
        return await _refresh_specs(
            factory, key, at, check_owner=check_owner, log=maritime_log, daily_limit=komsa_daily_limit,
            per_day=specs_per_day, report=report)
    progress = None
    if dataset in RESUMABLE:
        progress = await Progress.open(factory, dataset, at, check_owner)
        # 세대 시각은 회차를 시작한 때다. 며칠에 걸쳐 받아도 가장 오래된 자료의 시각을 말한다.
        at = progress.started_at
    if dataset == "shelters":
        from krex import KrexClient

        async with KrexClient() as client:
            items = await shelters(client)
    elif dataset in supplement_collection.DATASETS:
        items = await supplement_collection.collect(factory, dataset, key, at, report, komsa_daily_limit)
    elif dataset.startswith("parking"):
        from datagokr import DataGoKrClient

        async with DataGoKrClient(
            api_key=key if dataset == "parking-live" else None, timeout=60, max_rps=1
        ) as client:
            if dataset == "parking-live":
                items = await lots(client, True, at, check_owner=check_owner, log=parking_log, progress=progress)
            else:
                items = await lots(client, False, at)
    elif dataset == "ev":
        from app.services.ev_collection import stations

        items, received = await stations(factory, key, at)
    else:
        from kric import DataGoKrMaritimeClient

        forecast = await _saved_forecast(factory) if dataset == "ferry" else None
        async with DataGoKrMaritimeClient(key) as client:
            try:
                items = await maritime(
                    client, dataset, at.astimezone(SEOUL_TZ).date(), vessel, forecast_today=forecast_today,
                    check_owner=check_owner, maritime_log=maritime_log, progress=progress,
                    reserve=lambda operation: reserve_call(factory, operation, komsa_daily_limit),
                    daily_limit=komsa_daily_limit, report=report, forecast=forecast,
                )
            except CollectionRestart:
                await progress.discard()
                raise
            finally:
                if progress is not None and report is not None:
                    report["failed_vessels"] = progress.failed
    if vessel is not None:
        return len(items)
    if check_owner is not None:
        check_owner()
    if not items and progress is not None:
        # 게시가 거절할 저장본을 남기면 다음 실행도 부르지 않고 같은 곳에서 실패한다.
        await progress.discard()
    async with factory.begin() as session:
        await publish(session, dataset, items, at)
        if dataset == "ev":
            from app.services.ev_status import publish_stations

            await publish_stations(session, items, at, received)
        if progress is not None:
            await progress.clear(session)
        # 잠금 대기나 대량 삽입 중 종료된 실행도 commit 전에 되돌린다.
        if check_owner is not None:
            check_owner()
    if problem := report.get("problem"):
        raise SavedWithProblem(problem)
    return len(items)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("dataset", choices=[name for name in get_args(Dataset) if name != airport_departure.DATASET])
    parser.add_argument("--vessel", help="제원 건수만 확인하고 저장하지 않음")
    args = parser.parse_args()
    settings = get_settings()
    engine, factory = create_engine_and_session_factory(settings.database_url, collector=True)
    try:
        print(
            "specs preview" if args.vessel is not None else args.dataset,
            await collect(
                factory, args.dataset, settings.data_go_kr_service_key, args.vessel,
                komsa_daily_limit=settings.komsa_daily_call_limit, specs_per_day=settings.komsa_specs_vessels_per_day,
            ),
        )
    except Exception as exc:
        raise SystemExit(type(exc).__name__) from None
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
