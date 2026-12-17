"""管理用コマンド。

使い方:
    python -m app.cli create-admin --username admin [--display-name 管理者]
    python -m app.cli export-openapi --output ../frontend/openapi.json
    python -m app.cli migrate

create-admin のパスワードは対話入力（画面に表示しない）。作った管理者は初回ログイン時にパスワード変更を求められない。
export-openapi は FastAPI の OpenAPI スキーマを JSON に書き出す（フロントエンドの型生成に使う。サーバーは起動しない）。
migrate は DB を最新のスキーマにする（alembic upgrade head。導入・更新時に install.sh から呼ぶ）。
"""

import argparse
import getpass
import json
import sys
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.database import SessionLocal, init_db
from app.models.user import User, UserRole
from app.schemas.user import UserCreate
from app.services import user_service


class CliError(RuntimeError):
    """利用者に伝えて終了するエラー。"""


def create_admin(db: Session, username: str, display_name: str, password: str) -> User:
    """管理者を作る。入力の検証に失敗したら CliError。"""
    try:
        validated = UserCreate(
            username=username,
            display_name=display_name,
            role=UserRole.ADMIN,
            initial_password=password,
        )
    except ValidationError as exc:
        messages = "; ".join(str(error["msg"]) for error in exc.errors())
        raise CliError(f"入力が正しくありません: {messages}") from exc
    try:
        return user_service.create_user(
            db,
            username=validated.username,
            display_name=validated.display_name,
            role=UserRole.ADMIN,
            password=validated.initial_password,
            must_change_password=False,
        )
    except user_service.UserAlreadyExistsError as exc:
        raise CliError(f"ユーザー名 {username} はすでに使われています。") from exc


def prompt_new_password(prompt: Callable[[str], str] = getpass.getpass) -> str:
    """パスワードを2回入力させ、一致しなければ CliError。"""
    first = prompt("パスワード: ")
    second = prompt("パスワード（確認）: ")
    if first != second:
        raise CliError("パスワードが一致しません。")
    return first


def build_openapi_schema() -> dict[str, Any]:
    """アプリの OpenAPI スキーマを作る（DB や Ollama には接続しない）。"""
    from app.main import app

    return app.openapi()


def export_openapi(output: Path) -> Path:
    """OpenAPI スキーマを UTF-8 の JSON で書き出し、書き出したパスを返す。"""
    output.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(build_openapi_schema(), ensure_ascii=False, indent=2)
    output.write_text(text + "\n", encoding="utf-8")
    return output


def main(argv: Optional[Sequence[str]] = None) -> int:
    """コマンドラインの入口。終了コードを返す。"""
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="SecuDoc_Nexus 管理コマンド")
    subcommands = parser.add_subparsers(dest="command", required=True)
    create = subcommands.add_parser("create-admin", help="管理者を作る（パスワードは対話入力）")
    create.add_argument("--username", required=True)
    create.add_argument("--display-name", default="管理者")
    export = subcommands.add_parser("export-openapi", help="OpenAPI スキーマを JSON に書き出す")
    export.add_argument("--output", type=Path, required=True)
    subcommands.add_parser("migrate", help="DB を最新のスキーマにする（alembic upgrade head）")
    args = parser.parse_args(argv)

    if args.command == "migrate":
        init_db()
        print("データベースを最新のスキーマにしました。")
        return 0

    if args.command == "export-openapi":
        path = export_openapi(args.output)
        print(f"OpenAPI スキーマを書き出しました: {path}")
        return 0

    try:
        password = prompt_new_password()
        init_db()
        with SessionLocal() as db:
            user = create_admin(db, args.username, args.display_name, password)
    except CliError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    print(f"管理者 {user.username} を作成しました。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
