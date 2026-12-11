'''演示用操作人 seed：幂等，可重复执行。生产由账号中心同步，不走这里的脚本。'''
from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.operator import Operator

DEMO_OPERATORS: tuple[dict, ...] = (
    {'operator_id': 'ops_demo', 'display_name': '演示运营', 'role': 'operator', 'active': True},
    {'operator_id': 'ops_lead', 'display_name': '演示主管', 'role': 'manager', 'active': True},
    {'operator_id': 'ops_retired', 'display_name': '已停用账号', 'role': 'operator', 'active': False},
)


def seed_operators(session: Session, rows: Iterable[dict] | None = None, *, org_id: str = 'org-demo', site_id: str = 'site-demo') -> list[str]:
    '''插入缺失的操作人（按 operator_id 去重），返回本次新增的 id 列表。'''
    created: list[str] = []
    for row in list(rows if rows is not None else DEMO_OPERATORS):
        exists = session.execute(
            select(Operator).where(Operator.operator_id == row['operator_id'])
        ).scalar_one_or_none()
        if exists is not None:
            continue
        session.add(
            Operator(
                operator_id=row['operator_id'],
                display_name=row['display_name'],
                role=row['role'],
                active=row['active'],
                org_id=org_id,
                site_id=site_id,
                created_by='system',
            )
        )
        created.append(row['operator_id'])
    session.commit()
    return created
