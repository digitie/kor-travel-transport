"""저장된 여행·장소와 같은 전역 상태 ID를 만드는 공용 규약의 어댑터."""


def feature_id(kind: str, category: str, dataset_key: str, natural_key: str) -> str:
    from kortravelcommon.feature import make_feature_id

    return make_feature_id(
        bjd_code=None, kind=kind, category=category,
        source_type=f"kor-travel-transport:{dataset_key}", source_natural_key=natural_key,
    )
