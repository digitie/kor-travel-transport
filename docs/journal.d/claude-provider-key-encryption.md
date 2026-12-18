## 2026-12-18 — 관리자 설정 provider 키를 공용 암호화로 저장(`claude/commonize-phase2`)

- #419가 꺼 둔 provider 키 DB 저장을 공용 `kortravelcommon.secrets.SecretCipher`(common #251 `c1c206b`, extra `secrets`, AC-16)로 켰다.
  key env는 `TRANSPORT_CREDENTIAL_ENCRYPTION_KEY`(`credential_key_env_name("TRANSPORT_")`), `Settings`가 `.env`로도 받으므로 `from_value`.
- `0071_provider_key_ciphertext`: `runtime_settings.value` → `ciphertext`, `hint` 열, CHECK `ciphertext LIKE 'gAAAAA%'`(평문 차단).
  0069~0070 동안 값 저장이 꺼져 있었으므로 평문 행은 없다고 보고 데이터 이관은 없다(남아 있으면 CHECK 검증이 upgrade를 멈춘다).
- key 없음: 쓰기 503 `SECRET_KEY_MISSING`(쓰기·감사 없음), `writable=false`, 지우기·상태 조회는 그대로. 틀린 key 목록은 `Settings`
  검증 실패(기동 중단). 저장값을 읽지 못하면 env로 넘어가지 않고 비우며 공용 `SecretStatus.unreadable`(common #254 `ba375e76`,
  `status.error` = `SECRET_KEY_MISSING`·`SECRET_DECRYPT_FAILED`)로 알린다. 화면은 공용 설정 구역의 "읽을 수 없음" 표시를 그대로 쓴다.
- key 교체: `python -m app.services.runtime_settings rotate`(AC-16 4단계 중 ③).
- 응답 handler가 공용 `ProblemException`의 `code`를 모두 싣는다(`secret_key_missing_problem()`). #419의 앱 `ProblemCode.SECRET_KEY_MISSING`은 지웠다.
- `0070_ops_console_store_parity` downgrade를 공용 `kortravelcommon.ops.store.store_patch_downgrade_sql`(common #254)로 바꿨다. 0067이 이미
  dev10 모양이라 정확한 역연산이고(dev10 열은 남긴다), 운영자 확정 행이 있으면 55000으로 거절한다. PostgreSQL 왕복 시험
  `test_ops_console_store_parity_migration.py`를 더했다(downgrade 모양·재upgrade 동일·운영자 확정 행 거절).
