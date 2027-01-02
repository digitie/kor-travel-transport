"""내 차의 토큰과 차 식별자를 암호화한다. 키는 `TRANSPORT_MY_CAR_ENCRYPTION_KEY`이고 backend만 받는다.

키 교체는 `python -m app.services.my_car_keys rotate`, 남은 것이 없는지는 `rotate --check`로 본다.
"""

from __future__ import annotations

import argparse
import sys
from uuid import UUID

from kortravelcommon.secrets import SecretCipher, SecretDecryptError
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models import MyCarConnection, MyCarVehicle

KEY_ENV = "TRANSPORT_MY_CAR_ENCRYPTION_KEY"


class MyCarCipher:
    """암호문 안에 주인을 함께 적는다. 다른 사용자의 행으로 옮겨 붙인 암호문은 풀지 않는다."""

    def __init__(self, cipher: SecretCipher) -> None:
        self._cipher = cipher

    @classmethod
    def load(cls, settings: Settings) -> MyCarCipher | None:
        key = settings.transport_my_car_encryption_key
        cipher = SecretCipher.from_value(key.get_secret_value() if key else None, required=False, env_name=KEY_ENV)
        return cls(cipher) if cipher else None

    def seal(self, user_id: UUID, value: str) -> str:
        return self._cipher.encrypt(f"{user_id} {value}")

    def open(self, user_id: UUID, sealed: str) -> str:
        owner, _, value = self._cipher.decrypt(sealed).partition(" ")
        if owner != str(user_id):
            raise SecretDecryptError
        return value

    def current(self, sealed: str) -> bool:
        """첫 키로 암호화했는가."""
        return self._cipher.uses_first_key(sealed)


def rotate(engine: Engine, cipher: MyCarCipher, *, check: bool = False) -> tuple[int, int]:
    """첫 키로 다시 암호화한 값과 풀리지 않는 값의 개수. `check`면 바꾸지 않고 센다.

    연결하는 동안만 쓰는 인증 코드는 2분 뒤 쓸 수 없어 다루지 않는다.
    """
    old = unreadable = 0
    with Session(engine) as db, db.begin():
        # API의 토큰 갱신과 같은 잠금이다. 방금 바뀐 토큰을 옛 값으로 덮지 않는다.
        for row in db.scalars(select(MyCarConnection).with_for_update()).all():
            cars = db.scalars(select(MyCarVehicle).where(MyCarVehicle.connection_id == row.id)).all()
            values: list[tuple[MyCarConnection | MyCarVehicle, str]] = [
                (row, "access_token"), (row, "refresh_token"), *((car, "provider_id") for car in cars)]
            for item, name in values:
                sealed = getattr(item, name)
                try:
                    value = cipher.open(row.user_id, sealed)
                except SecretDecryptError:
                    unreadable += 1
                    continue
                if not cipher.current(sealed):
                    old += 1
                    if not check:
                        setattr(item, name, cipher.seal(row.user_id, value))
    return old, unreadable


def main(engine: Engine, cipher: MyCarCipher | None, argv: list[str] | None = None) -> int:
    """개수만 출력한다. 풀리지 않는 값이 있거나, `--check`에서 옛 키로 된 값이 남았으면 1이다."""
    parser = argparse.ArgumentParser(prog="my-car-keys")
    command = parser.add_subparsers(dest="command", required=True).add_parser(
        "rotate", help="저장한 값을 첫 암호화 키로 다시 암호화한다")
    command.add_argument("--check", action="store_true", help="바꾸지 않고 남은 개수만 본다")
    args = parser.parse_args(argv)
    if cipher is None:
        print(f"{KEY_ENV}가 없습니다.", file=sys.stderr)
        return 1
    old, unreadable = rotate(engine, cipher, check=args.check)
    print(f"{'pending' if args.check else 'rotated'}={old} unreadable={unreadable}")
    return int(bool(unreadable or (args.check and old)))


if __name__ == "__main__":
    from app.core.config import get_settings
    from app.db.session import create_sync_engine

    loaded = get_settings()
    raise SystemExit(main(create_sync_engine(loaded.database_url), MyCarCipher.load(loaded)))
