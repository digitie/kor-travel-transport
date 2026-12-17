"""컨테이너 재시작으로 유실된 native run을 Common 센서로 정산한다(opt-in, 기본 STOPPED).

code-server 컨테이너가 바뀌면 그 안에서 `DefaultRunLauncher`가 띄운 run worker도 사라지지만 run은
STARTED로 남는다. Common `kortravelcommon.dagster_recovery.native_incarnation_recovery_sensor`는 이
location·repository origin·launcher 태그가 정확히 맞고 시작 시각이 지금 컨테이너 init(시계 오차 포함)보다
앞선 STARTED run만 `RUN_WORKER_RESTART` 실패로 닫는다. RunRequest·kill·DB 직접 쓰기는 없다.

도메인 행 회수(`app.dagster.recovery.reconcile_collection_runs`)와는 겹치지 않는다. 그쪽은 Dagster run
상태를 읽어 `collection_runs` 행을 정리하고 게시 fencing(`OwnerLease`)을 지킨다. 이 센서가 run을 먼저
FAILURE로 닫으면 회수 센서가 다음 tick에 그 run의 행을 더 빨리 정리할 뿐 fencing 규칙은 그대로다.

code-server의 Common heartbeat probe도 첫 healthy 뒤 한 번 같은 location의 옛 STARTED run을 실패로
만든다. 이 센서는 origin·launcher 태그·시계 오차까지 대조하는 더 엄격한 경로이고, 운영에서 origin ID를
확인해 env로 준 경우에만 등록한다(geo와 같은 방식). 둘 다 상태를 다시 읽은 뒤에만 실패를 기록한다.
"""

from __future__ import annotations

import logging
import os
import re

from dagster import SensorDefinition
from kortravelcommon.dagster_recovery import native_incarnation_recovery_sensor

PROJECT = "transport"
LOCATION_NAME = "kor-travel-transport"
SENSOR_NAME = "transport_native_incarnation_recovery"
#: 운영 code location의 RemoteRepositoryOrigin ID(40자 소문자 hex). 비어 있으면 센서를 등록하지 않는다.
ORIGIN_ENV = "TRANSPORT_DAGSTER_NATIVE_RECOVERY_REPOSITORY_ORIGIN_ID"

_ORIGIN = re.compile(r"[0-9a-f]{40}")


def native_recovery_sensors() -> list[SensorDefinition]:
    """origin ID가 유효할 때만 STOPPED 센서 하나. 잘못된 값은 값 없이 경고만 남긴다."""
    origin_id = os.environ.get(ORIGIN_ENV)
    if origin_id is None or not origin_id.strip():
        return []
    if _ORIGIN.fullmatch(origin_id) is None:
        logging.getLogger(__name__).warning("%s 형식이 잘못되어 native 복구 센서를 등록하지 않습니다.", ORIGIN_ENV)
        return []
    return [
        native_incarnation_recovery_sensor(
            name=SENSOR_NAME,
            project=PROJECT,
            location_name=LOCATION_NAME,
            repository_origin_id=origin_id,
        )
    ]
