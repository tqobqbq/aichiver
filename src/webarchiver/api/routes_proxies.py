from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.db.models import CrawlProxy

router = APIRouter(prefix="/api/proxies", tags=["proxies"])


def _mask_proxy_url(proxy_url: str) -> str:
    parts = urlsplit(proxy_url)
    if not parts.password:
        return proxy_url
    username = parts.username or ""
    hostname = parts.hostname or ""
    port = f":{parts.port}" if parts.port else ""
    userinfo = f"{username}:***@" if username else "***@"
    return urlunsplit((parts.scheme, f"{userinfo}{hostname}{port}", parts.path, parts.query, parts.fragment))


def _serialize_proxy(row: CrawlProxy) -> dict[str, object]:
    return {
        "id": row.id,
        "label": row.label,
        "proxy_url_masked": _mask_proxy_url(row.proxy_url),
        "is_active": row.is_active,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def active_proxy_url(db: Session, proxy_id: int | None) -> str | None:
    if proxy_id is None:
        return None
    row = (
        db.query(CrawlProxy)
        .filter(CrawlProxy.id == proxy_id, CrawlProxy.is_deleted.is_(False), CrawlProxy.is_active.is_(True))
        .one_or_none()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="proxy not found")
    return row.proxy_url


@router.get("")
def list_proxies(db: Session = Depends(db_session)) -> dict[str, list[dict[str, object]]]:
    rows = (
        db.query(CrawlProxy)
        .filter(CrawlProxy.is_deleted.is_(False))
        .order_by(CrawlProxy.id.desc())
        .all()
    )
    return {"items": [_serialize_proxy(row) for row in rows]}


@router.post("")
def create_proxy(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    label = str(payload.get("label") or "").strip()
    proxy_url = str(payload.get("proxy_url") or "").strip()
    if not label:
        raise HTTPException(status_code=400, detail="label is required")
    if not proxy_url:
        raise HTTPException(status_code=400, detail="proxy_url is required")
    if urlsplit(proxy_url).scheme not in {"http", "https", "socks5"}:
        raise HTTPException(status_code=400, detail="proxy_url must start with http, https, or socks5")
    row = CrawlProxy(label=label, proxy_url=proxy_url, is_active=True)
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_proxy(row)


@router.delete("/{proxy_id}")
def delete_proxy(proxy_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    row = (
        db.query(CrawlProxy)
        .filter(CrawlProxy.id == proxy_id, CrawlProxy.is_deleted.is_(False))
        .one_or_none()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="proxy not found")
    row.is_active = False
    row.is_deleted = True
    row.deleted_at = datetime.now(UTC)
    db.commit()
    return {"status": "deleted", "id": proxy_id}
