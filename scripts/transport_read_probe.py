# SPDX-License-Identifier: GPL-3.0-or-later
"""기존 조회 진단기의 서버 증명을 loopback backend로만 보낸다."""

import os
import re
from urllib.parse import parse_qsl, urlsplit
from urllib.request import Request


def read_request(base: str, path: str) -> Request:
    origin = urlsplit(base)
    if (origin.scheme != "http" or origin.netloc not in {"127.0.0.1:12302", "localhost:12302", "[::1]:12302"}
            or origin.path not in {"", "/"} or origin.query or origin.fragment):
        raise ValueError("조회 진단은 loopback backend 12302만 사용할 수 있습니다.")
    if not path.startswith("/") or path.startswith("//") or any(
            key == "key" for key, _ in parse_qsl(urlsplit(path).query, keep_blank_values=True)):
        raise ValueError("인증 정보를 뺀 상대 API 경로가 필요합니다.")
    proof = os.environ.get("TRANSPORT_ADMIN_READ_PROOF", "")
    if not re.fullmatch("[0-9a-f]{64}", proof):
        raise RuntimeError("수집 조회 증명이 설정되지 않았습니다.")
    request = Request(base.rstrip("/") + path, headers={"Accept": "application/json"})
    request.add_unredirected_header("X-Transport-Read-Proof", proof)
    return request
