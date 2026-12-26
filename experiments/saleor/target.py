"""Bridge dbcheck's disposable PostgreSQL settings to Saleor 3.23.56 Docker image."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from urllib.parse import quote

IMAGE = "ghcr.io/saleor/saleor:3.23.56"
PG_CONTAINER = "dbcheck-saleor-pg16"
APP_CONTAINER = "dbcheck-saleor-app"
NETWORK = "dbcheck-saleor-net"
ROOT = Path(__file__).resolve().parents[3] / "dbcheck-saleor"

SEED_SCRIPT = r"""
import json, os
from datetime import datetime, timezone
from decimal import Decimal
import django
django.setup()
from django.db import connection
from saleor.channel.models import Channel
from saleor.product.models import (
    Category, Product, ProductChannelListing, ProductType,
    ProductVariant, ProductVariantChannelListing,
)
from saleor.warehouse.models import Stock, Warehouse

if os.environ.get("DBCHECK_SEED_DB") != "dbcheck_tpl_scale":
    raise RuntimeError("Only dbcheck_tpl_scale is supported")

scale_rows = int(os.environ.get("DBCHECK_SCALE_ROWS", "2000"))
variants_per_product = 5
num_products = max(100, scale_rows // variants_per_product)
now = datetime(2026, 1, 1, tzinfo=timezone.utc)

channel = Channel.objects.get(slug="default-channel")
channel.is_active = True
channel.save(update_fields=["is_active"])
warehouse = Warehouse.objects.order_by("id").first()
if warehouse is None:
    raise RuntimeError("Default warehouse missing after migrate")
if not channel.warehouses.filter(id=warehouse.id).exists():
    channel.warehouses.add(warehouse)
category = Category.objects.order_by("id").first()
product_type = ProductType.objects.order_by("id").first()
if category is None or product_type is None:
    raise RuntimeError("Default category or product_type missing after migrate")
product_type.has_variants = True
product_type.save(update_fields=["has_variants"])

products = Product.objects.bulk_create([
    Product(
        product_type=product_type,
        category=category,
        name=f"Holdout Product {i:04d}",
        slug=f"holdout-product-{i:04d}",
        description_plaintext=f"Synthetic holdout product {i:04d}.",
        search_document=f"holdout product {i:04d}",
        search_index_dirty=False,
    )
    for i in range(num_products)
], batch_size=500)
ProductChannelListing.objects.bulk_create([
    ProductChannelListing(
        product=p,
        channel=channel,
        is_published=True,
        published_at=now,
        visible_in_listings=True,
        available_for_purchase_at=now,
        currency=channel.currency_code,
        discounted_price_amount=Decimal("10.00"),
    )
    for p in products
], batch_size=500)

variant_objs = []
for i, p in enumerate(products):
    for v in range(variants_per_product):
        variant_objs.append(
            ProductVariant(
                product=p,
                sku=f"SKU-{i:04d}-{v:02d}",
                name=f"Variant {v:02d}",
                track_inventory=True,
                sort_order=v,
            )
        )
variants = ProductVariant.objects.bulk_create(variant_objs, batch_size=1000)

ProductVariantChannelListing.objects.bulk_create([
    ProductVariantChannelListing(
        variant=var,
        channel=channel,
        currency=channel.currency_code,
        price_amount=Decimal("10.00") + Decimal(var.sort_order or 0),
        discounted_price_amount=Decimal("10.00") + Decimal(var.sort_order or 0),
    )
    for var in variants
], batch_size=1000)

Stock.objects.bulk_create([
    Stock(
        warehouse=warehouse,
        product_variant=var,
        quantity=100,
        quantity_allocated=0,
    )
    for var in variants
], batch_size=1000)

defaults_to_update = []
for idx, p in enumerate(products):
    p.default_variant_id = variants[idx * variants_per_product].id
    defaults_to_update.append(p)
Product.objects.bulk_update(defaults_to_update, ["default_variant_id"], batch_size=500)

with connection.cursor() as cur:
    cur.execute("ANALYZE")

print("Fixture:", json.dumps({
    "channels": Channel.objects.count(),
    "warehouses": Warehouse.objects.count(),
    "products": Product.objects.count(),
    "variants": ProductVariant.objects.count(),
    "productChannelListings": ProductChannelListing.objects.count(),
    "variantChannelListings": ProductVariantChannelListing.objects.count(),
    "stocks": Stock.objects.count(),
}))
"""


def _check_local_db() -> None:
    if (
        os.environ.get("PGHOST") != "127.0.0.1"
        or not os.environ.get("PGDATABASE", "").startswith(
            ("dbcheck_tmp_", "dbcheck_tpl_")
        )
    ):
        raise RuntimeError("Expected a disposable local database")


def _docker(
    *args: str,
    check: bool = True,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["docker", *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def _ensure_infra() -> None:
    if _docker("network", "inspect", NETWORK, check=False).returncode != 0:
        _docker("network", "create", "--label", "dbcheck.managed=true", NETWORK)
    pg_info = _docker(
        "inspect",
        "--type",
        "container",
        "--format",
        "{{json .Config.Labels}}",
        PG_CONTAINER,
        check=False,
    )
    if pg_info.returncode == 0:
        labels = json.loads(pg_info.stdout) or {}
        if labels.get("dbcheck.managed") != "true":
            raise RuntimeError(f"Unmanaged container named {PG_CONTAINER}")
        pg_nets = _docker(
            "inspect",
            PG_CONTAINER,
            "--format",
            "{{json .NetworkSettings.Networks}}",
            check=False,
        )
        if pg_nets.returncode == 0 and f'"{NETWORK}"' not in pg_nets.stdout:
            _docker("network", "connect", NETWORK, PG_CONTAINER)


def _load_local_secrets() -> dict[str, str]:
    path = ROOT / ".dbcheck" / "saleor-local.json"
    if not path.is_file():
        raise RuntimeError(f"Missing {path}; run experiments/saleor/prepare.py first")
    return json.loads(path.read_text(encoding="utf-8"))


def _container_db_url() -> str:
    user = quote(os.environ["PGUSER"], safe="")
    password = quote(os.environ["PGPASSWORD"], safe="")
    dbname = os.environ["PGDATABASE"]
    return f"postgres://{user}:{password}@{PG_CONTAINER}:5432/{dbname}"


def _base_env(port: str = "8000") -> tuple[dict[str, str], dict[str, str]]:
    local = _load_local_secrets()
    db_url = _container_db_url()
    env = {
        "DJANGO_SETTINGS_MODULE": "saleor.settings",
        "DATABASE_URL": db_url,
        "DATABASE_URL_REPLICA": db_url,
        "DB_CONN_MAX_AGE": "0",
        "SECRET_KEY": local["secretKey"],
        "DEBUG": "False",
        "ALLOWED_HOSTS": "127.0.0.1,localhost",
        "ALLOWED_CLIENT_HOSTS": "127.0.0.1,localhost",
        "PUBLIC_URL": f"http://127.0.0.1:{port}",
        "ENABLE_SSL": "False",
        "PLAYGROUND_ENABLED": "False",
        "POPULATE_DEFAULTS": "True",
        "SEND_USAGE_TELEMETRY": "False",
        "TELEMETRY_INSTRUMENTORS": "",
        "BREAKER_BOARD_ENABLED": "False",
        "HTTP_IP_FILTER_ENABLED": "True",
        "HTTP_IP_FILTER_ALLOW_LOOPBACK_IPS": "False",
    }
    secret_env = {"RSA_PRIVATE_KEY": local["rsaPrivateKey"]}
    return env, secret_env


def migrate() -> None:
    _check_local_db()
    _ensure_infra()
    env, secret_env = _base_env()
    cmd = ["run", "--rm", "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=saleor", "--network", NETWORK]
    for k in (*env, *secret_env):
        cmd.extend(["-e", k])
    cmd.extend([IMAGE, "python3", "manage.py", "migrate", "--noinput"])
    res = _docker(*cmd, check=False, extra_env=env | secret_env)
    if res.returncode != 0:
        sys.stderr.write(res.stdout + "\n" + res.stderr)
        raise SystemExit(res.returncode)


def seed() -> None:
    _check_local_db()
    if os.environ["PGDATABASE"] != "dbcheck_tpl_scale":
        raise RuntimeError("Only the scale template is supported")
    _ensure_infra()
    env, secret_env = _base_env()
    env["DBCHECK_SEED_DB"] = os.environ["PGDATABASE"]
    env["DBCHECK_SCALE_ROWS"] = os.environ.get("DBCHECK_SCALE_ROWS", "2000")
    cmd = ["run", "--rm", "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=saleor", "--network", NETWORK]
    for k in (*env, *secret_env):
        cmd.extend(["-e", k])
    cmd.extend([IMAGE, "python3", "-c", SEED_SCRIPT])
    res = _docker(*cmd, check=False, extra_env=env | secret_env)
    sys.stdout.write(res.stdout)
    if res.returncode != 0:
        sys.stderr.write(res.stderr)
        raise SystemExit(res.returncode)


def stop_server() -> None:
    """Only remove a container created by this specific fixture."""
    result = _docker(
        "inspect",
        "--type",
        "container",
        "--format",
        "{{json .Config.Labels}}",
        APP_CONTAINER,
        check=False,
    )
    if result.returncode != 0:
        if "No such container" in result.stderr or "No such object" in result.stderr:
            return
        raise RuntimeError(f"Failed to inspect {APP_CONTAINER}: {result.stderr.strip()}")
    labels = json.loads(result.stdout) or {}
    if labels.get("dbcheck.managed") != "true" or labels.get("dbcheck.fixture") != "saleor":
        raise RuntimeError(f"Unmanaged container named {APP_CONTAINER}")
    _docker("rm", "-f", APP_CONTAINER, check=False)


def serve() -> None:
    _check_local_db()
    _ensure_infra()
    port = os.environ.get("PORT", "8000")
    env, secret_env = _base_env(port=port)
    stop_server()
    cmd = [
        "docker",
        "run",
        "--rm",
        "--name",
        APP_CONTAINER,
        "--label",
        "dbcheck.managed=true",
        "--label",
        "dbcheck.fixture=saleor",
        "--network",
        NETWORK,
        "-p",
        f"127.0.0.1:{port}:{port}",
    ]
    for k in (*env, *secret_env):
        cmd.extend(["-e", k])
    cmd.extend(
        [
            IMAGE,
            "uvicorn",
            "saleor.asgi:application",
            "--host=0.0.0.0",
            f"--port={port}",
            "--workers=1",
            "--lifespan=auto",
            "--ws=none",
            "--no-server-header",
            "--no-access-log",
        ]
    )

    def _cleanup(*_args: object) -> None:
        stop_server()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _cleanup)
    signal.signal(signal.SIGINT, _cleanup)

    proc_env = os.environ.copy()
    proc_env.update(env)
    proc_env.update(secret_env)
    proc = subprocess.Popen(cmd, env=proc_env)
    try:
        raise SystemExit(proc.wait())
    finally:
        stop_server()


if __name__ == "__main__":
    action = sys.argv[1]
    if action == "migrate":
        migrate()
    elif action == "seed":
        seed()
    elif action == "serve":
        serve()
    elif action == "stop":
        stop_server()
    else:
        raise ValueError(f"Unknown action: {action}")
