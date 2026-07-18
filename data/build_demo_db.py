"""Generate a small, realistic demo e-commerce SQLite database.

Run it once to get a ``demo.db`` you can point the agent at:

    python data/build_demo_db.py --out demo.db

The data is seeded (fixed ``random.seed``) so everyone gets the exact same
database -- which means the example questions in the README return the same
numbers every time. About 600 rows across five related tables:

    customers -> orders -> order_items <- products
                              reviews  <- (products, customers)

Distributions are deliberately non-uniform (order status is weighted toward
completed, ratings skew high, a handful of customers are "vip") so that
questions like "revenue by category" or "which customers churned" have
interesting, non-trivial answers.
"""

from __future__ import annotations

import argparse
import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

SEED = 42

FIRST_NAMES = [
    "Maria", "Jose", "Ana", "Luis", "Carmen", "Carlos", "Sofia", "Diego",
    "Valentina", "Miguel", "Lucia", "Javier", "Isabella", "Andres", "Camila",
    "Ricardo", "Gabriela", "Fernando", "Daniela", "Roberto", "Paula", "Alejandro",
    "Natalia", "Sergio", "Elena", "Pedro", "Adriana", "Manuel", "Laura", "Oscar",
]
LAST_NAMES = [
    "Gonzalez", "Rodriguez", "Perez", "Martinez", "Garcia", "Lopez", "Sanchez",
    "Ramirez", "Torres", "Flores", "Rivera", "Gomez", "Diaz", "Reyes", "Morales",
    "Castillo", "Ortiz", "Vargas", "Mendoza", "Herrera",
]
COUNTRIES = [
    ("Panama", 0.45), ("Colombia", 0.15), ("Costa Rica", 0.12),
    ("Mexico", 0.10), ("United States", 0.10), ("Spain", 0.08),
]
CITIES = {
    "Panama": ["Panama City", "David", "Colon", "Santiago"],
    "Colombia": ["Bogota", "Medellin", "Cali"],
    "Costa Rica": ["San Jose", "Alajuela"],
    "Mexico": ["Mexico City", "Guadalajara", "Monterrey"],
    "United States": ["Miami", "Houston", "New York"],
    "Spain": ["Madrid", "Barcelona"],
}
SEGMENTS = [("consumer", 0.7), ("business", 0.22), ("vip", 0.08)]

CATEGORIES = {
    "Electronics": (60, 900),
    "Home & Kitchen": (15, 240),
    "Books": (8, 45),
    "Clothing": (12, 120),
    "Sports": (20, 300),
    "Toys": (10, 80),
}
PRODUCT_ADJ = ["Pro", "Lite", "Max", "Classic", "Eco", "Ultra", "Mini", "Plus", "Prime", "Go"]
PRODUCT_NOUN = {
    "Electronics": ["Headphones", "Speaker", "Charger", "Webcam", "Keyboard", "Mouse", "Monitor"],
    "Home & Kitchen": ["Blender", "Kettle", "Cutlery Set", "Cookware", "Toaster", "Mug Set"],
    "Books": ["Novel", "Cookbook", "Guide", "Biography", "Anthology"],
    "Clothing": ["T-Shirt", "Hoodie", "Jacket", "Cap", "Socks Pack"],
    "Sports": ["Yoga Mat", "Dumbbell Set", "Water Bottle", "Running Shoes", "Backpack"],
    "Toys": ["Puzzle", "Building Blocks", "Board Game", "Action Figure"],
}
ORDER_STATUS = [
    ("delivered", 0.50), ("shipped", 0.18), ("paid", 0.14),
    ("pending", 0.08), ("cancelled", 0.06), ("refunded", 0.04),
]
CHANNELS = [("web", 0.6), ("mobile", 0.3), ("store", 0.1)]
REVIEW_SNIPPETS = [
    "Exactly what I needed.", "Good value for the price.", "Arrived quickly.",
    "Better than expected.", "Would buy again.", "Stopped working after a week.",
    "Packaging was damaged.", "Does the job.", "Highly recommended.",
    "Not worth the money.", "Great quality.", "Average, nothing special.",
]


def _weighted(rng: random.Random, choices: list[tuple]) -> str:
    values = [c[0] for c in choices]
    weights = [c[1] for c in choices]
    return rng.choices(values, weights=weights, k=1)[0]


def _rand_date(rng: random.Random, start: date, end: date) -> date:
    delta = (end - start).days
    return start + timedelta(days=rng.randint(0, delta))


SCHEMA = """
DROP TABLE IF EXISTS order_items;
DROP TABLE IF EXISTS reviews;
DROP TABLE IF EXISTS orders;
DROP TABLE IF EXISTS products;
DROP TABLE IF EXISTS customers;

CREATE TABLE customers (
    customer_id  INTEGER PRIMARY KEY,
    name         TEXT    NOT NULL,
    email        TEXT    NOT NULL UNIQUE,
    country      TEXT    NOT NULL,
    city         TEXT    NOT NULL,
    signup_date  TEXT    NOT NULL,
    segment      TEXT    NOT NULL
);

CREATE TABLE products (
    product_id   INTEGER PRIMARY KEY,
    name         TEXT    NOT NULL,
    category     TEXT    NOT NULL,
    price        REAL    NOT NULL,
    cost         REAL    NOT NULL,
    in_stock     INTEGER NOT NULL
);

CREATE TABLE orders (
    order_id      INTEGER PRIMARY KEY,
    customer_id   INTEGER NOT NULL REFERENCES customers(customer_id),
    order_date    TEXT    NOT NULL,
    status        TEXT    NOT NULL,
    channel       TEXT    NOT NULL,
    total_amount  REAL    NOT NULL
);

CREATE TABLE order_items (
    order_item_id INTEGER PRIMARY KEY,
    order_id      INTEGER NOT NULL REFERENCES orders(order_id),
    product_id    INTEGER NOT NULL REFERENCES products(product_id),
    quantity      INTEGER NOT NULL,
    unit_price    REAL    NOT NULL,
    line_total    REAL    NOT NULL
);

CREATE TABLE reviews (
    review_id    INTEGER PRIMARY KEY,
    product_id   INTEGER NOT NULL REFERENCES products(product_id),
    customer_id  INTEGER NOT NULL REFERENCES customers(customer_id),
    rating       INTEGER NOT NULL,
    review_date  TEXT    NOT NULL,
    comment      TEXT
);
"""


def build(out_path: str, n_customers: int = 80, n_products: int = 30,
          n_orders: int = 160, n_reviews: int = 80) -> dict[str, int]:
    rng = random.Random(SEED)

    out = Path(out_path)
    if out.exists():
        out.unlink()

    conn = sqlite3.connect(str(out))
    conn.executescript(SCHEMA)

    today = date(2026, 7, 1)
    start = date(2024, 1, 1)

    # -- customers --
    used_emails: set[str] = set()
    customers = []
    for cid in range(1, n_customers + 1):
        first = rng.choice(FIRST_NAMES)
        last = rng.choice(LAST_NAMES)
        name = f"{first} {last}"
        base_email = f"{first.lower()}.{last.lower()}"
        email = f"{base_email}{cid}@example.com"
        while email in used_emails:
            email = f"{base_email}{cid}{rng.randint(10, 99)}@example.com"
        used_emails.add(email)
        country = _weighted(rng, COUNTRIES)
        city = rng.choice(CITIES[country])
        signup = _rand_date(rng, start, today - timedelta(days=30))
        segment = _weighted(rng, SEGMENTS)
        customers.append((cid, name, email, country, city, signup.isoformat(), segment))
    conn.executemany(
        "INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?, ?)", customers
    )

    # -- products --
    products = []
    for pid in range(1, n_products + 1):
        category = rng.choice(list(CATEGORIES.keys()))
        noun = rng.choice(PRODUCT_NOUN[category])
        adj = rng.choice(PRODUCT_ADJ)
        name = f"{noun} {adj}"
        lo, hi = CATEGORIES[category]
        price = round(rng.uniform(lo, hi), 2)
        cost = round(price * rng.uniform(0.45, 0.75), 2)
        in_stock = 0 if rng.random() < 0.15 else rng.randint(1, 400)
        products.append((pid, name, category, price, cost, in_stock))
    conn.executemany(
        "INSERT INTO products VALUES (?, ?, ?, ?, ?, ?)", products
    )
    product_prices = {p[0]: p[3] for p in products}

    # -- orders + order_items --
    # A few customers are "heavy buyers" to make aggregations interesting.
    heavy = set(rng.sample(range(1, n_customers + 1), k=max(1, n_customers // 10)))
    orders = []
    items = []
    order_totals: dict[int, float] = {}
    item_id = 1
    for oid in range(1, n_orders + 1):
        # Heavy buyers are 4x more likely to be picked.
        pool = list(range(1, n_customers + 1)) + list(heavy) * 3
        customer_id = rng.choice(pool)
        order_date = _rand_date(rng, start, today)
        status = _weighted(rng, ORDER_STATUS)
        channel = _weighted(rng, CHANNELS)

        n_lines = rng.choices([1, 2, 3, 4], weights=[0.4, 0.35, 0.18, 0.07])[0]
        chosen = rng.sample(range(1, n_products + 1), k=min(n_lines, n_products))
        total = 0.0
        for product_id in chosen:
            qty = rng.choices([1, 2, 3], weights=[0.7, 0.22, 0.08])[0]
            unit_price = product_prices[product_id]
            line_total = round(unit_price * qty, 2)
            total += line_total
            items.append((item_id, oid, product_id, qty, unit_price, line_total))
            item_id += 1
        # Cancelled/refunded orders still have items but we keep total for analysis.
        order_totals[oid] = round(total, 2)
        orders.append((oid, customer_id, order_date.isoformat(), status, channel, order_totals[oid]))

    conn.executemany(
        "INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?)", orders
    )
    conn.executemany(
        "INSERT INTO order_items VALUES (?, ?, ?, ?, ?, ?)", items
    )

    # -- reviews --
    # Reviews only from customers who actually ordered the product.
    order_by_customer: dict[int, list[int]] = {}
    for oid, customer_id, *_ in orders:
        order_by_customer.setdefault(customer_id, []).append(oid)
    items_by_order: dict[int, list[int]] = {}
    for _iid, oid, product_id, *_ in items:
        items_by_order.setdefault(oid, []).append(product_id)

    reviews = []
    review_id = 1
    review_pairs_used: set[tuple[int, int]] = set()
    reviewer_ids = [c[0] for c in customers if c[0] in order_by_customer]
    attempts = 0
    while len(reviews) < n_reviews and attempts < n_reviews * 20:
        attempts += 1
        customer_id = rng.choice(reviewer_ids)
        oid = rng.choice(order_by_customer[customer_id])
        candidate_products = items_by_order.get(oid, [])
        if not candidate_products:
            continue
        product_id = rng.choice(candidate_products)
        if (customer_id, product_id) in review_pairs_used:
            continue
        review_pairs_used.add((customer_id, product_id))
        # Ratings skew high but with a real tail.
        rating = rng.choices([5, 4, 3, 2, 1], weights=[0.42, 0.28, 0.15, 0.09, 0.06])[0]
        review_date = _rand_date(rng, start, today)
        comment = rng.choice(REVIEW_SNIPPETS)
        reviews.append((review_id, product_id, customer_id, rating, review_date.isoformat(), comment))
        review_id += 1

    conn.executemany(
        "INSERT INTO reviews VALUES (?, ?, ?, ?, ?, ?)", reviews
    )

    conn.commit()

    counts = {
        "customers": len(customers),
        "products": len(products),
        "orders": len(orders),
        "order_items": len(items),
        "reviews": len(reviews),
    }
    counts["total"] = sum(counts.values())
    conn.close()
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the demo e-commerce SQLite database.")
    parser.add_argument("--out", default="demo.db", help="Output SQLite file (default: demo.db)")
    args = parser.parse_args()

    counts = build(args.out)
    print(f"Built {args.out} with {counts['total']} rows:")
    for table, n in counts.items():
        if table == "total":
            continue
        print(f"  {table:<12} {n}")


if __name__ == "__main__":
    main()
