"""Idempotent SQLite sanitizer for known scraper price/history/category glitches.

Safe to run repeatedly on both GitHub Actions (`db-state`) and local (`db-state-local`) DBs.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path


def decode_koton_concat_price(val: float) -> float | None:
    """Decode Koton concatenated '<old_cents><sale_cents>' integers back to sale price."""
    try:
        num = int(round(float(val)))
    except (TypeError, ValueError):
        return None
    if num < 100_000:
        return None
    s = str(num)
    candidates: list[tuple[float, float]] = []
    start = 0
    while True:
        j = s.find("99", start)
        if j == -1 or j + 2 >= len(s):
            break
        left_s, right_s = s[: j + 2], s[j + 2 :]
        if not right_s.startswith("0") and len(left_s) >= 4 and len(right_s) >= 4:
            old_p = int(left_s) / 100.0
            sale_p = int(right_s) / 100.0
            if 50.0 <= sale_p <= 30_000.0 and 50.0 <= old_p <= 50_000.0 and old_p >= sale_p:
                candidates.append((old_p, sale_p))
        start = j + 1
    if not candidates:
        return None
    nines = [c for c in candidates if abs((c[1] * 100) % 100 - 99) < 0.1]
    return (nines[0] if nines else candidates[0])[1]


def sanitize_sqlite_db(db_path: Path) -> dict[str, int]:
    """Repair corrupted prices, delete glitch history rows, and remove stray leaks."""
    stats = {
        "koton_products_fixed": 0,
        "koton_products_deleted": 0,
        "koton_history_deleted": 0,
        "koton_badges_cleared": 0,
        "inventus_history_deleted": 0,
        "mediamarkt_history_deleted": 0,
        "gamegaraj_history_deleted": 0,
        "usb_products_deleted": 0,
    }
    if not db_path.exists():
        return stats

    con = sqlite3.connect(str(db_path), timeout=15)
    try:
        cur = con.cursor()
        tables = {r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "products" not in tables or "price_history" not in tables:
            return stats

        # 1. Identify all Koton products that ever had a concatenated >= 100k price
        affected_koton_ids = {
            r[0]
            for r in cur.execute(
                """
                SELECT id FROM products WHERE LOWER(site)='koton' AND current_price >= 100000
                UNION
                SELECT DISTINCT h.product_id FROM price_history h
                JOIN products p ON p.id = h.product_id
                WHERE LOWER(p.site)='koton' AND h.price >= 100000
                """
            ).fetchall()
        }

        for pid, cur_price in cur.execute(
            "SELECT id, current_price FROM products WHERE LOWER(site)='koton' AND current_price >= 100000"
        ).fetchall():
            real_price = decode_koton_concat_price(cur_price)
            if real_price is not None:
                cur.execute("UPDATE products SET current_price=? WHERE id=?", (real_price, pid))
                stats["koton_products_fixed"] += 1
            else:
                cur.execute("DELETE FROM price_history WHERE product_id=?", (pid,))
                cur.execute("DELETE FROM products WHERE id=?", (pid,))
                affected_koton_ids.discard(pid)
                stats["koton_products_deleted"] += 1

        # 2. Remove ALL corrupted Koton price_history rows (>= 100k) so no fake 100% drops remain
        stats["koton_history_deleted"] = cur.execute(
            """
            DELETE FROM price_history
            WHERE price >= 100000 AND product_id IN (
                SELECT id FROM products WHERE LOWER(site)='koton'
            )
            """
        ).rowcount

        # 3. For every affected Koton product, reset its history to a clean single baseline
        #    at its repaired current_price and clear stale promo/discount badges.
        if affected_koton_ids:
            for pid in sorted(affected_koton_ids):
                row = cur.execute(
                    "SELECT current_price, in_stock, last_seen_at FROM products WHERE id=?",
                    (pid,),
                ).fetchone()
                if not row:
                    continue
                clean_price, in_stock, last_seen_at = row
                if clean_price is None or clean_price <= 0 or clean_price >= 100_000:
                    continue
                cur.execute("DELETE FROM price_history WHERE product_id=?", (pid,))
                cur.execute(
                    "INSERT INTO price_history (product_id, price, in_stock, recorded_at) VALUES (?, ?, ?, ?)",
                    (pid, clean_price, in_stock, last_seen_at),
                )
                cur.execute("UPDATE products SET badges_json='[]' WHERE id=?", (pid,))
                stats["koton_badges_cleared"] += 1

        # Also clear any stale '%' discount badges across Koton products if price history is flat
        # (user requested removing Koton's misleading discount labels derived from bad scrape)
        cur.execute(
            "UPDATE products SET badges_json='[]' WHERE LOWER(site)='koton' AND badges_json LIKE '%İNDİRİM%'"
        )

        # 4. Delete known glitch history points in Inventus, MediaMarkt, and GameGaraj
        stats["inventus_history_deleted"] = cur.execute(
            """
            DELETE FROM price_history
            WHERE price < 100 AND product_id IN (
                SELECT id FROM products WHERE LOWER(site)='inventus' AND current_price >= 500
            )
            """
        ).rowcount
        stats["mediamarkt_history_deleted"] = cur.execute(
            """
            DELETE FROM price_history
            WHERE price < 100 AND product_id IN (
                SELECT id FROM products WHERE LOWER(site)='mediamarkt' AND current_price >= 1000
            )
            """
        ).rowcount
        stats["gamegaraj_history_deleted"] = cur.execute(
            """
            DELETE FROM price_history
            WHERE price < 60000 AND product_id IN (
                SELECT id FROM products WHERE LOWER(site)='gamegaraj' AND current_price >= 200000
            )
            """
        ).rowcount

        # 5. Delete stray USB DataTraveler flash drives leaking into RAM
        usb_ids = [
            r[0]
            for r in cur.execute(
                "SELECT id FROM products WHERE LOWER(title) LIKE '%data traveler%' OR LOWER(title) LIKE '%datatraveler%'"
            ).fetchall()
        ]
        for uid in usb_ids:
            cur.execute("DELETE FROM price_history WHERE product_id=?", (uid,))
            cur.execute("DELETE FROM products WHERE id=?", (uid,))
        stats["usb_products_deleted"] = len(usb_ids)

        con.commit()
    finally:
        con.close()
    return stats


def main() -> int:
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("data/deal_hunter.db")
    stats = sanitize_sqlite_db(target)
    print(f"[sanitize_db] {target}: {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
