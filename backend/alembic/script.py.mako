"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${create_date}
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
${imports if imports else ""}

revision: str = ${repr(up_revision)}
down_revision: Union[str, None] = ${repr(down_revision)}
branch_labels: Union[str, Sequence[str], None] = ${repr(branch_labels)}
depends_on: Union[str, Sequence[str], None] = ${repr(depends_on)}


def upgrade() -> None:
    """スキーマを1つ進める。"""
    ${upgrades if upgrades else "op.execute('SELECT 1')"}


def downgrade() -> None:
    """スキーマを1つ戻す。"""
    ${downgrades if downgrades else "op.execute('SELECT 1')"}
