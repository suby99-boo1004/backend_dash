from __future__ import annotations

from typing import List, Optional, Literal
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
    DashboardPostListItem,
    DashboardPostDetailOut,
)


router = APIRouter(prefix="/api/dashboard", tags=["대시보드"])


def _ensure_admin_role_id_6(db: Session, user_id: int) -> None:
    """관리자만 허용 (users.role_id == 6)

    대표님 고정 규칙: role.id = 6
    """
    role_id = db.execute(
        text("SELECT role_id FROM public.users WHERE id = :id"),
        {"id": user_id},
    ).scalar()
    if role_id is None or int(role_id) != 6:
        raise HTTPException(status_code=403, detail="관리자만 사용할 수 있습니다.")


@router.get("/ping")
def ping():
    return {"ok": True, "module": "dashboard"}


@router.get("/posts", response_model=List[DashboardPostListItem])
def list_posts(
    category: Literal["ALL", "IDEA", "TIP"] = Query("ALL", description="검색 필터: ALL/IDEA/TIP"),
    q: Optional[str] = Query(None, description="검색어(제목/내용/작성자)"),
    db: Session = Depends(get_db),
):
    from .service import DashboardService
    return DashboardService(db).list(category=category, q=q)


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
    # 수정 권한은 유지보수와 동일하게(현재 요구사항에 없음) 인증만 체크
    from .service import DashboardService
    item = DashboardService(db).update(post_id, payload)
    if not item:
        raise HTTPException(status_code=404, detail="대시보드 게시글을 찾을 수 없습니다.")
    return item


@router.post("/posts/{post_id}/attachment")
async def upload_attachment(
    post_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user_id: int = Depends(get_current_user_id),
):
    """첨부파일 업로드 (유지보수와 동일)
    - 허용: .zip, .pdf, .png, .jpg
    - 1개, 20MB 이하
    """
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
    """첨부파일 다운로드 (유지보수와 동일)
    - DB에서 경로 조회 후 전송
    - uploads 루트 밖 경로는 차단
    """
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


@router.delete("/posts/{post_id}")
def delete_post(
    post_id: int,
    db: Session = Depends(get_db),
    user_id: int = Depends(get_current_user_id),
):
    """대시보드 게시글 삭제 (관리자만, role.id=6)

    - 이번 단계는 유지보수와 동일하게 하드 삭제
    - 첨부파일(uploads)은 삭제하지 않음(요청 사항 아님)
    """
    _ensure_admin_role_id_6(db, user_id)

    from .service import DashboardService
    try:
        ok = DashboardService(db).delete_hard(post_id)
    except Exception:
        raise HTTPException(status_code=500, detail="삭제에 실패했습니다.")

    if not ok:
        raise HTTPException(status_code=404, detail="대시보드 게시글을 찾을 수 없습니다.")

    return {"ok": True}
