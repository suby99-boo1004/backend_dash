from __future__ import annotations

from datetime import datetime
from typing import Optional, Literal

from pydantic import BaseModel, Field


DashboardCategory = Literal["IDEA", "TIP"]


class DashboardPostCreateIn(BaseModel):
    category: DashboardCategory = Field(..., description="IDEA=아이디어, TIP=기술팁")
    title: str
    content: str = ""


class DashboardPostUpdateIn(BaseModel):
    category: DashboardCategory = Field(..., description="IDEA=아이디어, TIP=기술팁")
    title: str
    content: str = ""


class DashboardPostListItem(BaseModel):
    id: int
    category: DashboardCategory
    title: str
    created_at: datetime
    created_by_name: str = ""

    # 리스트에서 구분 표시용(첨부 유무)
    has_attachment: bool = False


class DashboardPostDetailOut(BaseModel):
    id: int
    category: DashboardCategory
    title: str
    content: str = ""

    created_by_user_id: Optional[int] = None
    created_by_name: str = ""

    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    # 첨부파일 메타(유지보수 동일: 1개 고정)
    attachment_name: Optional[str] = None
    attachment_path: Optional[str] = None
    attachment_mime: Optional[str] = None
    attachment_size: Optional[int] = None

    # 다운로드 URL (서버 경로 노출 방지)
    attachment_download_url: Optional[str] = None

    class Config:
        from_attributes = True
