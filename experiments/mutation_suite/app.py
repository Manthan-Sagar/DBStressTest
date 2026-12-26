"""Standalone FastAPI mutation target with 8 planted bugs and 4 clean controls."""
from __future__ import annotations

import os
import time

from fastapi import FastAPI, HTTPException, Query
import psycopg
from pydantic import BaseModel

app = FastAPI()


def _conn():
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=False)


@app.get("/health")
def health():
    return {"ok": True}


# Bug 1: missing DISTINCT on M2M join (duplicates + inflated total).
@app.get("/items/tags-any-bug")
def tags_any_bug(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=200)):
    offset = (page - 1) * page_size
    with _conn() as conn:
        total = conn.execute(
            "SELECT count(*) FROM items i JOIN item_tags it ON it.item_id = i.id "
            "WHERE i.deleted_at IS NULL AND it.tag_id IN (1, 2)"
        ).fetchone()[0]
        rows = conn.execute(
            "SELECT i.id, i.title FROM items i JOIN item_tags it ON it.item_id = i.id "
            "WHERE i.deleted_at IS NULL AND it.tag_id IN (1, 2) "
            "ORDER BY i.id DESC LIMIT %s OFFSET %s",
            (page_size, offset),
        ).fetchall()
    return {"total": total, "results": [{"id": r[0], "title": r[1]} for r in rows]}


# Control 1: EXISTS M2M filter (distinct IDs + accurate total).
@app.get("/items/tags-any-clean")
def tags_any_clean(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=200)):
    offset = (page - 1) * page_size
    with _conn() as conn:
        total = conn.execute(
            "SELECT count(*) FROM items i WHERE i.deleted_at IS NULL AND EXISTS ("
            "SELECT 1 FROM item_tags it WHERE it.item_id = i.id AND it.tag_id IN (1, 2))"
        ).fetchone()[0]
        rows = conn.execute(
            "SELECT i.id, i.title FROM items i WHERE i.deleted_at IS NULL AND EXISTS ("
            "SELECT 1 FROM item_tags it WHERE it.item_id = i.id AND it.tag_id IN (1, 2)) "
            "ORDER BY i.id DESC LIMIT %s OFFSET %s",
            (page_size, offset),
        ).fetchall()
    return {"total": total, "results": [{"id": r[0], "title": r[1]} for r in rows]}


# Bug 2: off-by-one keyset cursor skips 1 row at every page boundary.
@app.get("/feed/cursor-skip-bug")
def cursor_skip_bug(cursor: int | None = None, limit: int = Query(20, ge=1, le=200)):
    with _conn() as conn:
        if cursor is None:
            rows = conn.execute(
                "SELECT id, title FROM items WHERE deleted_at IS NULL ORDER BY id DESC LIMIT %s",
                (limit,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, title FROM items WHERE deleted_at IS NULL AND id < %s "
                "ORDER BY id DESC LIMIT %s",
                (cursor - 1, limit),
            ).fetchall()
    next_cursor = rows[-1][0] if len(rows) == limit else None
    return {"results": [{"id": r[0], "title": r[1]} for r in rows], "paging": {"next": next_cursor}}


# Control 2: exact keyset cursor.
@app.get("/feed/cursor-clean")
def cursor_clean(cursor: int | None = None, limit: int = Query(20, ge=1, le=200)):
    with _conn() as conn:
        if cursor is None:
            rows = conn.execute(
                "SELECT id, title FROM items WHERE deleted_at IS NULL ORDER BY id DESC LIMIT %s",
                (limit,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, title FROM items WHERE deleted_at IS NULL AND id < %s "
                "ORDER BY id DESC LIMIT %s",
                (cursor, limit),
            ).fetchall()
    next_cursor = rows[-1][0] if len(rows) == limit else None
    return {"results": [{"id": r[0], "title": r[1]} for r in rows], "paging": {"next": next_cursor}}


class CouponReq(BaseModel):
    code: str
    user_id: int = 1


# Bug 3: check-then-insert TOCTOU race.
@app.post("/coupons/redeem-bug")
def redeem_bug(req: CouponReq):
    with _conn() as conn:
        exists = conn.execute(
            "SELECT 1 FROM coupon_redemptions WHERE code = %s AND user_id = %s",
            (req.code, req.user_id),
        ).fetchone()
        if exists:
            raise HTTPException(status_code=409, detail="already redeemed")
        time.sleep(0.03)
        conn.execute(
            "INSERT INTO coupon_redemptions (code, user_id) VALUES (%s, %s)",
            (req.code, req.user_id),
        )
        conn.commit()
    return {"redeemed": True}


# Control 3: atomic unique-constraint redemption.
@app.post("/coupons/redeem-clean")
def redeem_clean(req: CouponReq):
    with _conn() as conn:
        row = conn.execute(
            "INSERT INTO coupon_redemptions_safe (code, user_id) VALUES (%s, %s) "
            "ON CONFLICT (code, user_id) DO NOTHING RETURNING id",
            (req.code, req.user_id),
        ).fetchone()
        conn.commit()
    if not row:
        raise HTTPException(status_code=409, detail="already redeemed")
    return {"redeemed": True}


class TransferReq(BaseModel):
    src: int
    dst: int
    amount: int = 1


# Bug 4: opposite-order lock acquisition triggers 40P01 deadlocks.
@app.post("/transfers/deadlock-bug")
def deadlock_bug(req: TransferReq):
    with _conn() as conn:
        conn.execute("UPDATE wallets SET balance = balance - %s WHERE id = %s", (req.amount, req.src))
        time.sleep(0.05)
        conn.execute("UPDATE wallets SET balance = balance + %s WHERE id = %s", (req.amount, req.dst))
        conn.commit()
    return {"ok": True}


# Control 4: canonical lock ordering avoids deadlocks.
@app.post("/transfers/deadlock-clean")
def deadlock_clean(req: TransferReq):
    with _conn() as conn:
        first, second = sorted((req.src, req.dst))
        conn.execute("SELECT id FROM wallets WHERE id IN (%s, %s) ORDER BY id FOR UPDATE", (first, second))
        conn.execute("UPDATE wallets SET balance = balance - %s WHERE id = %s", (req.amount, req.src))
        time.sleep(0.05)
        conn.execute("UPDATE wallets SET balance = balance + %s WHERE id = %s", (req.amount, req.dst))
        conn.commit()
    return {"ok": True}


class SearchReq(BaseModel):
    limit: int = 10


# Bug 5: N+1 triggered via POST JSON body limit.
@app.post("/search/n1-bug")
def search_n1_bug(req: SearchReq):
    with _conn() as conn:
        rows = conn.execute(
            "SELECT id, title FROM items WHERE deleted_at IS NULL ORDER BY id DESC LIMIT %s",
            (req.limit,),
        ).fetchall()
        out = []
        for item_id, title in rows:
            note = conn.execute("SELECT body FROM item_notes WHERE item_id = %s LIMIT 1", (item_id,)).fetchone()
            out.append({"id": item_id, "title": title, "note": note[0] if note else None})
    return {"results": out}


# Bug 6: list endpoint forgets deleted_at IS NULL filter (detail returns 404).
@app.get("/items/soft-delete-bug")
def soft_delete_bug(page: int = Query(1, ge=1), page_size: int = Query(30, ge=1, le=200)):
    offset = (page - 1) * page_size
    with _conn() as conn:
        rows = conn.execute(
            "SELECT id, title FROM items ORDER BY id DESC LIMIT %s OFFSET %s",
            (page_size, offset),
        ).fetchall()
    return {"results": [{"id": r[0], "title": r[1]} for r in rows]}


# Bug 7: distinct rows, wrong total (+42).
@app.get("/items/wrong-total-bug")
def wrong_total_bug(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=200)):
    offset = (page - 1) * page_size
    with _conn() as conn:
        total = conn.execute("SELECT count(*) FROM items WHERE deleted_at IS NULL").fetchone()[0]
        rows = conn.execute(
            "SELECT id, title FROM items WHERE deleted_at IS NULL ORDER BY id DESC LIMIT %s OFFSET %s",
            (page_size, offset),
        ).fetchall()
    return {"total": total + 42, "results": [{"id": r[0], "title": r[1]} for r in rows]}


class DebitReq(BaseModel):
    amount: int = 1


# Bug 8: classic lost update on wallet balance.
@app.post("/wallets/debit-bug")
def debit_bug(req: DebitReq):
    with _conn() as conn:
        bal = conn.execute("SELECT balance FROM wallets WHERE id = 1").fetchone()[0]
        time.sleep(0.03)
        conn.execute("UPDATE wallets SET balance = %s WHERE id = 1", (bal - req.amount,))
        conn.commit()
    return {"ok": True}
