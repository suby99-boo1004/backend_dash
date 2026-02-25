from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Literal

from sqlalchemy.orm import Session
from sqlalchemy import text

from .schema import (
    DashboardPostCreateIn,
    DashboardPostUpdateIn,
    DashboardPostListItem,
    DashboardPostDetailOut,
)


CategoryFilter = Literal["ALL", "IDEA", "TIP"]


def _normalize_q(q: Optional[str]) -> Optional[str]:
    if q is None:
        return None
    q = q.strip()
    return q if q else None


@dataclass
class DashboardService:
    db: Session

    def list(self, category: CategoryFilter = "ALL", q: Optional[str] = None) -> List[DashboardPostListItem]:
        qn = _normalize_q(q)

        where_category = ""
        params: dict = {"q": qn, "q_like": f"%{qn}%" if qn else None}
        if category != "ALL":
            # NOTE: 일부 환경에서 ':param::type' 캐스팅 구문이 파라미터 바인딩으로
            # 인식되지 않아(그대로 DB에 ':'가 전달) SyntaxError가 발생할 수 있습니다.
            # 따라서 CAST(:param AS type) 형태로 고정합니다.
            where_category = "AND p.category = CAST(:category AS public.dashboard_post_category)"
            params["category"] = category

        sql = text(
            f"""
            SELECT
              p.id,
              p.category::text AS category,
              p.title,
              p.created_at,
              COALESCE(u.name, '') AS created_by_name,
              CASE WHEN p.attachment_path IS NOT NULL AND p.attachment_name IS NOT NULL THEN true ELSE false END AS has_attachment
            FROM public.dashboard_posts p
            LEFT JOIN public.users u ON u.id = p.created_by_user_id
            WHERE p.deleted_at IS NULL
              {where_category}
              AND (
                :q IS NULL OR
                p.title ILIKE :q_like OR
                COALESCE(p.content,'') ILIKE :q_like OR
                COALESCE(u.name,'') ILIKE :q_like
              )
            ORDER BY p.created_at DESC, p.id DESC
            """
        )

        rows = self.db.execute(sql, params).mappings().all()
        return [
            DashboardPostListItem(
                id=int(r["id"]),
                category=str(r["category"]),
                title=str(r["title"]),
                created_at=r["created_at"],
                created_by_name=str(r.get("created_by_name") or ""),
                has_attachment=bool(r.get("has_attachment")),
            )
            for r in rows
        ]

    def create(self, user_id: Optional[int], payload: DashboardPostCreateIn) -> DashboardPostDetailOut:
        title = payload.title.strip()
        if not title:
            raise ValueError("제목은 필수입니다.")

        sql = text(
            """
            INSERT INTO public.dashboard_posts
              (category, title, content, created_by_user_id, created_at, updated_at)
            VALUES
              (CAST(:category AS public.dashboard_post_category), :title, :content, :created_by_user_id, now(), now())
            RETURNING id
            """
        )
        try:
            new_id = self.db.execute(
                sql,
                {
                    "category": payload.category,
                    "title": title,
                    "content": (payload.content or "").strip(),
                    "created_by_user_id": user_id,
                },
            ).scalar_one()
            self.db.commit()
        except Exception as e:
            self.db.rollback()
            raise ValueError(f"대시보드 게시글 생성 실패: {type(e).__name__}: {e}")

        item = self.get_detail(int(new_id))
        if not item:
            raise ValueError("대시보드 게시글 생성 후 조회에 실패했습니다.")
        return item

    def update(self, post_id: int, payload: DashboardPostUpdateIn) -> Optional[DashboardPostDetailOut]:
        title = payload.title.strip()
        if not title:
            raise ValueError("제목은 필수입니다.")

        exists = self.db.execute(
            text("SELECT id FROM public.dashboard_posts WHERE id=:id AND deleted_at IS NULL"),
            {"id": post_id},
        ).scalar()
        if not exists:
            return None

        try:
            self.db.execute(
                text(
                    """
                    UPDATE public.dashboard_posts
                    SET category = CAST(:category AS public.dashboard_post_category),
                        title = :title,
                        content = :content,
                        updated_at = now()
                    WHERE id = :id
                    """
                ),
                {
                    "id": post_id,
                    "category": payload.category,
                    "title": title,
                    "content": (payload.content or "").strip(),
                },
            )
            self.db.commit()
        except Exception as e:
            self.db.rollback()
            raise ValueError(f"대시보드 게시글 수정 실패: {type(e).__name__}: {e}")

        return self.get_detail(post_id)

    def get_detail(self, post_id: int) -> Optional[DashboardPostDetailOut]:
        sql = text(
            """
            SELECT
              p.id,
              p.category::text AS category,
              p.title,
              COALESCE(p.content,'') AS content,
              p.created_by_user_id,
              COALESCE(u.name,'') AS created_by_name,
              p.created_at,
              p.updated_at,
              p.attachment_name,
              p.attachment_path,
              p.attachment_mime,
              p.attachment_size
            FROM public.dashboard_posts p
            LEFT JOIN public.users u ON u.id = p.created_by_user_id
            WHERE p.id = :id
              AND p.deleted_at IS NULL
            """
        )

        r = self.db.execute(sql, {"id": post_id}).mappings().first()
        if not r:
            return None

        has_file = bool(r.get("attachment_name")) and bool(r.get("attachment_path"))

        return DashboardPostDetailOut(
            id=int(r["id"]),
            category=str(r["category"]),
            title=str(r["title"]),
            content=str(r.get("content") or ""),
            created_by_user_id=int(r["created_by_user_id"]) if r.get("created_by_user_id") is not None else None,
            created_by_name=str(r.get("created_by_name") or ""),
            created_at=r.get("created_at"),
            updated_at=r.get("updated_at"),
            attachment_name=r.get("attachment_name"),
            attachment_path=None,  # 경로는 응답에서 숨김
            attachment_mime=r.get("attachment_mime"),
            attachment_size=int(r["attachment_size"]) if r.get("attachment_size") is not None else None,
            attachment_download_url=f"/api/dashboard/posts/{post_id}/attachment/download" if has_file else None,
        )

    def delete_hard(self, post_id: int) -> bool:
        try:
            res = self.db.execute(
                text("DELETE FROM public.dashboard_posts WHERE id=:id"),
                {"id": post_id},
            )
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

        return getattr(res, "rowcount", 1) != 0
