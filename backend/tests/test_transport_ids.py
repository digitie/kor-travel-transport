"""공용 식별자 호출과 게시 응답 필드 계약."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from app.transport_dto import StateAddress
from app.transport_ids import feature_id


def test_global_id_uses_only_shared_contract(monkeypatch):
    make = Mock(return_value="fixture")
    monkeypatch.setitem(sys.modules, "kortravelcommon.feature", SimpleNamespace(make_feature_id=make))
    assert feature_id("place", "06020000", "transport_fuel_stations", "A1") == "fixture"
    make.assert_called_once_with(bjd_code=None, kind="place", category="06020000",
                                 source_type="kor-travel-transport:transport_fuel_stations", source_natural_key="A1")
    with pytest.raises(ValidationError):
        StateAddress(raw={})
