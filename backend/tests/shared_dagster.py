"""공용 Dagster webserver의 GraphQL schema."""

from unittest.mock import patch

import dagster
from graphql import GraphQLSchema
from kortravelcommon.dagster_webserver import create_schema


def shared_webserver_schema() -> GraphQLSchema:
    """설치된 Dagster로 만든 공용 schema.

    Common 1.11.0의 webserver 진입점은 Dagster 1.13.35만 받는다. Transport는 운영 호스트와 같은 1.13.24를 쓰고 webserver를
    띄우지 않으므로 시험에서만 그 버전 검사를 건너뛴다. 다른 버전이면 검사를 그대로 두고, 호스트와 함께 1.13.35로 올리면 이 함수를 지운다.
    """
    if dagster.__version__ != "1.13.24":
        return create_schema().graphql_schema
    with patch("kortravelcommon.dagster_webserver._check_versions"):
        return create_schema().graphql_schema
