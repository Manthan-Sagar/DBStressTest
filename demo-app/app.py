"""Demo FastAPI + psycopg 3 target app with the 6 planted bugs from booklet §15."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any

import psycopg
from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from psycopg_pool import AsyncConnectionPool

pool: AsyncConnectionPool | None = None
# Holds intentionally leaked connections for Bug #5 (forgotten rollback + release).
_leaked_conns: list[psycopg.AsyncConnection[Any]] = []


@asynccontextmanager
async def lifespan(_: FastAPI):
    global pool
    dsn = os.environ["DATABASE_URL"]
    pool = AsyncConnectionPool(conninfo=dsn, min_size=2, max_size=40, open=False)
    await pool.open()
    try:
        yield
    finally:
        for conn in _leaked_conns:
            try:
                await conn.close()
            except Exception:
                pass
        _leaked_conns.clear()
        if pool is not None:
            await pool.close()


app = FastAPI(title="dbcheck-demo-app", lifespan=lifespan)


def _get_pool() -> AsyncConnectionPool:
    assert pool is not None, "Connection pool not initialized"
    return pool


@app.get("/health")
async def health() -> dict[str, str]:
    async with _get_pool().connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT 1")
            await cur.fetchone()
    return {"status": "ok"}


@app.post("/api/users", status_code=201)
async def create_user(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    email = payload.get("email")
    name = payload.get("name", "Test User")
    if not isinstance(email, str) or not email.strip():
        raise HTTPException(status_code=400, detail="email is required")
    async with _get_pool().connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "INSERT INTO users (email, name) VALUES (%s, %s) RETURNING id, email, name",
                (email, name),
            )
            row = await cur.fetchone()
            assert row is not None
            user_id = int(row[0])
            await cur.execute(
                "INSERT INTO wallets (user_id, balance) VALUES (%s, 0.00) RETURNING id",
                (user_id,),
            )
            w_row = await cur.fetchone()
            assert w_row is not None
        await conn.commit()
    return {"user": {"id": user_id, "email": row[1], "name": row[2]}, "wallet_id": int(w_row[0])}


@app.get("/api/users/{user_id}")
async def get_user(user_id: int) -> dict[str, Any]:
    async with _get_pool().connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT id, email, name, role FROM users WHERE id = %s", (user_id,))
            row = await cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="user not found")
    return {"id": int(row[0]), "email": row[1], "name": row[2], "role": row[3]}


@app.get("/api/wallets/{wallet_id}")
async def get_wallet(wallet_id: int) -> dict[str, Any]:
    async with _get_pool().connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT id, user_id, balance FROM wallets WHERE id = %s", (wallet_id,))
            row = await cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="wallet not found")
    return {"id": int(row[0]), "user_id": int(row[1]), "balance": float(row[2])}


@app.post("/api/wallets/{wallet_id}/deposit")
async def deposit_wallet(wallet_id: int, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        amount = Decimal(str(payload["amount"]))
    except Exception:
        raise HTTPException(status_code=400, detail="invalid amount")
    if amount <= 0:
        raise HTTPException(status_code=400, detail="amount must be positive")
    async with _get_pool().connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE wallets SET balance = balance + %s, updated_at = now() WHERE id = %s RETURNING balance",
                (amount, wallet_id),
            )
            row = await cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="wallet not found")
            await cur.execute(
                "INSERT INTO wallet_ledger (wallet_id, kind, amount) VALUES (%s, 'deposit', %s)",
                (wallet_id, amount),
            )
        await conn.commit()
    return {"wallet_id": wallet_id, "balance": float(row[0])}


# BUG #1: Lost update (double-spend) — reads balance without FOR UPDATE or atomic WHERE.
@app.post("/api/wallets/{wallet_id}/withdraw")
async def withdraw_wallet(wallet_id: int, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        amount = Decimal(str(payload["amount"]))
    except Exception:
        raise HTTPException(status_code=400, detail="invalid amount")
    if amount <= 0:
        raise HTTPException(status_code=400, detail="amount must be positive")
    async with _get_pool().connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT balance FROM wallets WHERE id = %s", (wallet_id,))
            row = await cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="wallet not found")
            balance = Decimal(str(row[0]))
            if balance < amount:
                raise HTTPException(status_code=409, detail="insufficient funds")
            new_balance = balance - amount
            await cur.execute(
                "INSERT INTO wallet_ledger (wallet_id, kind, amount) VALUES (%s, 'withdraw', %s)",
                (wallet_id, amount),
            )
            await cur.execute(
                "UPDATE wallets SET balance = %s, updated_at = now() WHERE id = %s",
                (new_balance, wallet_id),
            )
        await conn.commit()
    return {"wallet_id": wallet_id, "balance": float(new_balance)}


# BUG #2: Deadlock (40P01) — locks from_id then to_id without canonical ordering.
@app.post("/api/wallets/transfer")
async def transfer_wallet(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    from_id = int(payload["from_id"])
    to_id = int(payload["to_id"])
    amount = Decimal(str(payload["amount"]))
    async with _get_pool().connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT balance FROM wallets WHERE id = %s FOR UPDATE", (from_id,))
            src = await cur.fetchone()
            await cur.execute("SELECT balance FROM wallets WHERE id = %s FOR UPDATE", (to_id,))
            dst = await cur.fetchone()
            if src is None or dst is None:
                raise HTTPException(status_code=404, detail="wallet not found")
            if Decimal(str(src[0])) < amount:
                raise HTTPException(status_code=409, detail="insufficient funds")
            await cur.execute(
                "UPDATE wallets SET balance = balance - %s, updated_at = now() WHERE id = %s",
                (amount, from_id),
            )
            await cur.execute(
                "UPDATE wallets SET balance = balance + %s, updated_at = now() WHERE id = %s",
                (amount, to_id),
            )
        await conn.commit()
    return {"from_id": from_id, "to_id": to_id, "amount": float(amount)}


# BUG #3: N+1 query loop — fetches orders then queries order_items per order.
@app.get("/api/orders")
async def list_orders(limit: int = Query(default=20, ge=1, le=200)) -> dict[str, Any]:
    async with _get_pool().connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT id, user_id, status, total_amount, created_at FROM orders ORDER BY id LIMIT %s",
                (limit,),
            )
            order_rows = await cur.fetchall()
            orders: list[dict[str, Any]] = []
            for oid, uid, status, total, created_at in order_rows:
                await cur.execute(
                    "SELECT id, sku, quantity, unit_price FROM order_items WHERE order_id = %s",
                    (oid,),
                )
                items = [
                    {
                        "id": int(ir[0]),
                        "sku": ir[1],
                        "quantity": int(ir[2]),
                        "unit_price": float(ir[3]),
                    }
                    for ir in await cur.fetchall()
                ]
                orders.append(
                    {
                        "id": int(oid),
                        "user_id": int(uid),
                        "status": status,
                        "total_amount": float(total),
                        "created_at": created_at.isoformat(),
                        "items": items,
                    }
                )
    return {"orders": orders}


# BUG #4: Missing index (Seq Scan) on orders(status, user_id).
@app.get("/api/orders/search")
async def search_orders(
    status: str = Query(...),
    user_id: int = Query(...),
) -> dict[str, Any]:
    async with _get_pool().connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT id, user_id, status, total_amount FROM orders WHERE status = %s AND user_id = %s",
                (status, user_id),
            )
            rows = await cur.fetchall()
    return {
        "orders": [
            {"id": int(r[0]), "user_id": int(r[1]), "status": r[2], "total_amount": float(r[3])}
            for r in rows
        ]
    }


# BUG #5 & BUG #6a:
# - Invalid promo_code leaks an open `idle in transaction` connection (no rollback / putconn).
# - Unvalidated quantity crashes with HTTP 500 on negative / INT4 overflow values.
@app.post("/api/orders", status_code=201)
async def create_order(payload: dict[str, Any] = Body(...)) -> Any:
    user_id = int(payload["user_id"])
    sku = payload.get("sku", "SKU-0001")
    quantity = payload["quantity"]
    unit_price = Decimal(str(payload.get("unit_price", "10.00")))
    promo_code = payload.get("promo_code")

    conn = await _get_pool().getconn()
    try:
        async with conn.cursor() as cur:
            await cur.execute("SELECT 1")
            await cur.fetchone()
            if promo_code:
                await cur.execute(
                    "SELECT discount_pct FROM promo_codes WHERE code = %s AND active = true",
                    (promo_code,),
                )
                promo = await cur.fetchone()
                if promo is None:
                    # BUG #5: forgot await conn.rollback() and await pool.putconn(conn)!
                    _leaked_conns.append(conn)
                    return JSONResponse(status_code=400, content={"detail": "invalid promo code"})
            total = unit_price * Decimal(str(quantity))
            await cur.execute(
                "INSERT INTO orders (user_id, status, total_amount, promo_code) "
                "VALUES (%s, 'pending', %s, %s) RETURNING id",
                (user_id, total, promo_code),
            )
            order_row = await cur.fetchone()
            assert order_row is not None
            order_id = int(order_row[0])
            await cur.execute(
                "INSERT INTO order_items (order_id, sku, quantity, unit_price) VALUES (%s, %s, %s, %s)",
                (order_id, sku, quantity, unit_price),
            )
        await conn.commit()
        await _get_pool().putconn(conn)
        return {"order_id": order_id, "total_amount": float(total)}
    except Exception:
        await conn.rollback()
        await _get_pool().putconn(conn)
        raise


# BUG #6b: Silently cascades DELETE through ON DELETE CASCADE and wipes historical orders/items.
@app.delete("/api/users/{user_id}")
async def delete_user(user_id: int) -> dict[str, Any]:
    async with _get_pool().connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("DELETE FROM users WHERE id = %s RETURNING id", (user_id,))
            row = await cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail="user not found")
        await conn.commit()
    return {"deleted_user_id": int(row[0])}
