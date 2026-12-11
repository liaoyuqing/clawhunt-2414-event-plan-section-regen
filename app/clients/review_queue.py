'''AI 复核队列客户端（S5-GW 对接点）。

本单只提供 add_draft：**没有任何对外发送方法**，输出只进复核队列。
'''
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ReviewQueueItem:
    draft_id: str
    job_id: str
    parent_job_id: str | None
    parent_draft_id: str | None
    section: str | None
    content: dict[str, Any]
    review_level: str = 'L1'


class ReviewQueue(Protocol):
    def add_draft(self, item: ReviewQueueItem) -> str:
        ...  # 返回队列条目 id


@dataclass
class StubReviewQueue:
    '''离线桩：记录入队条目，测试据此断言「新草稿入队、原稿未入队」。'''

    items: list[ReviewQueueItem] = field(default_factory=list)

    def add_draft(self, item: ReviewQueueItem) -> str:
        self.items.append(item)
        return 'rq-' + str(len(self.items))


class HttpReviewQueue:
    '''真实复核队列客户端。字段映射见 README「对接点」一节。'''

    def __init__(self, base_url: str, timeout_s: float = 30.0) -> None:
        self.base_url = base_url.rstrip('/')
        self.timeout_s = timeout_s

    def add_draft(self, item: ReviewQueueItem) -> str:
        import httpx

        payload = {
            'draft_id': item.draft_id,
            'job_id': item.job_id,
            'parent_job_id': item.parent_job_id,
            'parent_draft_id': item.parent_draft_id,
            'feature_code': 'ops.event_plan_section',
            'section': item.section,
            'content': item.content,
            'review_level': item.review_level,
        }
        with httpx.Client(timeout=self.timeout_s) as client:
            resp = client.post(self.base_url + '/v1/review-items', json=payload)
            resp.raise_for_status()
            data = resp.json()
        return str(data.get('id', item.draft_id))
