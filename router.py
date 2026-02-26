from __future__ import annotations

from typing import List, Optional, Literal, Any
from pathlib import Path
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from sqlalchemy import text

from app.core.db import get_db
from app.core.dependencies import get_current_user_id

from .schema import (
    DashboardPostCreateIn,
    DashboardPostUpdateIn,
    DashboardPostDetailOut,
)


router = APIRouter(prefix="/api/dashboard", tags=["대시보드"])


def _ensure_admin_role_id_6(db: Session, user_id: int) -> None:
    """관리자만 허용 (users.role_id == 6)"""
    role_id = db.execute(
        text("SELECT role_id FROM public.users WHERE id = :id"),
        {"id": user_id},
    ).scalar()
    if role_id is None or int(role_id) != 6:
        raise HTTPException(status_code=403, detail="관리자만 사용할 수 있습니다.")


def _ensure_admin_or_operator_role_id_6_7(db: Session, user_id: int) -> None:
    """관리자/운영자만 허용 (users.role_id == 6 or 7)

    role.id: 관리자=6, 운영자=7
    """
    role_id = db.execute(
        text("SELECT role_id FROM public.users WHERE id = :id"),
        {"id": user_id},
    ).scalar()
    if role_id is None or int(role_id) not in (6, 7):
        raise HTTPException(status_code=403, detail="관리자/운영자만 사용할 수 있습니다.")


@router.get("/ping")
def ping():
    return {"ok": True, "module": "dashboard"}


@router.get("/posts")
def list_posts(
    category: Literal["ALL", "IDEA", "TIP"] = Query("ALL", description="검색 필터: ALL/IDEA/TIP"),
    q: Optional[str] = Query(None, description="검색어(제목/내용/작성자)"),
    db: Session = Depends(get_db),
) -> List[dict]:
    """대시보드 게시글 목록

    ✅ 모든 사용자에게 is_pinned 값을 내려줘야(직원 role.id=8 포함) 리스트에서 📌 표시가 가능합니다.
    - 기존 service/schema에 is_pinned가 없을 수 있어 response_model 필터링으로 값이 사라지는 문제가 있어,
      여기서는 dict로 반환해 is_pinned를 그대로 포함합니다.
    """

    # 안전하게 DB에서 직접 조회 (기존 정렬 유지 + pinned 우선)
    where = ["deleted_at IS NULL"]
    params: dict[str, Any] = {}

    if category in ("IDEA", "TIP"):
        where.append("category = :category")
        params["category"] = category

    if q and q.strip():
        params["q"] = f"%{q.strip()}%"
        where.append(
            "(title ILIKE :q OR content ILIKE :q OR COALESCE(created_by_name,'') ILIKE :q)"
        )

    sql = f"""
        SELECT
            id,
            category,
            title,
            created_at,
            ''::text AS created_by_name,
            (attachment_path IS NOT NULL) AS has_attachment,
            COALESCE(is_pinned, false) AS is_pinned
        FROM public.dashboard_posts
        WHERE {' AND '.join(where)}
        ORDER BY COALESCE(is_pinned, false) DESC, created_at DESC, id DESC
    """

    rows = db.execute(text(sql), params).mappings().all()
    return [dict(r) for r in rows]


@router.post("/posts", response_model=DashboardPostDetailOut)
def create_post(
    payload: DashboardPostCreateIn,
    db: Session = Depends(get_db),
    user_id: int = Depends(get_current_user_id),
):
    from .service import DashboardService
    return DashboardService(db).create(user_id, payload)


@router.get("/posts/{post_id}", response_model=DashboardPostDetailOut)
def get_post_detail(
    post_id: int,
    db: Session = Depends(get_db),
):
    from .service import DashboardService
    item = DashboardService(db).get_detail(post_id)
    if not item:
        raise HTTPException(status_code=404, detail="대시보드 게시글을 찾을 수 없습니다.")
    return item


@router.patch("/posts/{post_id}", response_model=DashboardPostDetailOut)
def update_post(
    post_id: int,
    payload: DashboardPostUpdateIn,
    db: Session = Depends(get_db),
    user_id: int = Depends(get_current_user_id),
):
    from .service import DashboardService
    item = DashboardService(db).update(post_id, payload)
    if not item:
        raise HTTPException(status_code=404, detail="대시보드 게시글을 찾을 수 없습니다.")
    return item


@router.patch("/posts/{post_id}/pin")
def set_pinned(
    post_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    user_id: int = Depends(get_current_user_id),
):
    """상단 고정 설정 (관리자/운영자만)

    body: {"is_pinned": true/false}
    """
    _ensure_admin_or_operator_role_id_6_7(db, user_id)
    is_pinned = bool(payload.get("is_pinned"))

    db.execute(
        text(
            """
            UPDATE public.dashboard_posts
            SET is_pinned = :is_pinned,
                updated_at = now()
            WHERE id = :id
              AND deleted_at IS NULL
            """
        ),
        {"id": post_id, "is_pinned": is_pinned},
    )
    db.commit()
    return {"ok": True, "id": post_id, "is_pinned": is_pinned}


@router.post("/posts/{post_id}/attachment")
async def upload_attachment(
    post_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user_id: int = Depends(get_current_user_id),
):
    filename = file.filename or ""
    ext = filename[filename.rfind("."):].lower() if "." in filename else ""
    allowed = {".zip", ".pdf", ".png", ".jpg"}
    if ext not in allowed:
        raise HTTPException(status_code=400, detail="허용되지 않는 파일 형식입니다. (.zip, .pdf, .png, .jpg)")

    max_bytes = 20 * 1024 * 1024
    size = 0
    chunks: list[bytes] = []
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        size += len(chunk)
        if size > max_bytes:
            raise HTTPException(status_code=400, detail="파일 용량은 20MB 이하만 가능합니다.")
        chunks.append(chunk)

    data = b"".join(chunks)

    base_dir = Path(__file__).resolve().parents[2] / "uploads" / "dashboard" / str(post_id)
    base_dir.mkdir(parents=True, exist_ok=True)

    safe_name = (filename or "file").replace("\\", "_").replace("/", "_").strip() or "file"
    stored_name = f"{uuid.uuid4().hex}_{safe_name}"
    file_path = base_dir / stored_name
    file_path.write_bytes(data)

    try:
        db.execute(
            text(
                """
                UPDATE public.dashboard_posts
                SET attachment_name = :attachment_name,
                    attachment_path = :attachment_path,
                    attachment_mime = :attachment_mime,
                    attachment_size = :attachment_size,
                    updated_at = now()
                WHERE id = :id
                """
            ),
            {
                "id": post_id,
                "attachment_name": safe_name,
                "attachment_path": str(file_path),
                "attachment_mime": file.content_type or "",
                "attachment_size": len(data),
            },
        )
        db.commit()
    except Exception:
        db.rollback()

    return {
        "ok": True,
        "filename": safe_name,
        "stored": stored_name,
        "size": len(data),
        "content_type": file.content_type or "",
    }


@router.get("/posts/{post_id}/attachment/download")
def download_attachment(
    post_id: int,
    db: Session = Depends(get_db),
    user_id: int = Depends(get_current_user_id),
):
    row = db.execute(
        text(
            """
            SELECT attachment_name, attachment_path, attachment_mime
            FROM public.dashboard_posts
            WHERE id = :id
              AND deleted_at IS NULL
            """
        ),
        {"id": post_id},
    ).mappings().first()

    if not row or not row.get("attachment_path"):
        raise HTTPException(status_code=404, detail="첨부파일이 없습니다.")

    raw_path = str(row["attachment_path"])
    uploads_root = (Path(__file__).resolve().parents[2] / "uploads").resolve()
    file_path = Path(raw_path).resolve()
    try:
        file_path.relative_to(uploads_root)
    except Exception:
        raise HTTPException(status_code=400, detail="잘못된 파일 경로입니다.")

    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="첨부파일을 찾을 수 없습니다.")

    filename = row.get("attachment_name") or "attachment"
    media_type = row.get("attachment_mime") or "application/octet-stream"
    return FileResponse(path=str(file_path), media_type=media_type, filename=filename)
