"""Prepare the local Saleor 3.23.56 checkout. Upstream application code is never patched."""

import json
from pathlib import Path
import secrets
import subprocess
import sys

from dbcheck.config.schema import DbcheckConfig
from dbcheck.introspect.init_brief import render_init_brief
from dbcheck.introspect.routes import discover_routes

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from smoke import APP, smoke  # noqa: E402
REV = "db84d73a152c7e6f6a38af9ca80217ed0d3b63a4"

PRODUCTS_VARIANTS_QUERY = """query ProductsWithVariants($channel: String!, $first: Int!, $after: String) {
  products(channel: $channel, first: $first, after: $after, sortBy: { field: NAME, direction: ASC }) {
    totalCount
    pageInfo {
      hasNextPage
      hasPreviousPage
      startCursor
      endCursor
    }
    edges {
      cursor
      node {
        id
        name
        slug
        category { id name }
        variants {
          id
          sku
          name
          quantityAvailable
          pricing {
            price {
              gross { amount currency }
            }
          }
        }
      }
    }
  }
}"""

PRODUCT_VARIANTS_FLAT_QUERY = """query ProductVariantList($channel: String!, $first: Int!, $after: String) {
  productVariants(channel: $channel, first: $first, after: $after, sortBy: { field: ID, direction: ASC }) {
    totalCount
    pageInfo {
      hasNextPage
      endCursor
    }
    edges {
      cursor
      node {
        id
        sku
        name
        product { id name slug }
        pricing {
          price {
            gross { amount currency }
          }
        }
      }
    }
  }
}"""


def configuration() -> dict:
    cmd = f'"{sys.executable}" "{HERE / "target.py"}"'
    return {
        "postgres": {"containerName": "dbcheck-saleor-pg16", "port": 55446},
        "app": {
            "startCommand": cmd + " serve",
            "startupTimeoutMs": 180000,
            "healthPath": "/health/",
        },
        "migrations": {"command": cmd + " migrate", "timeoutMs": 720000},
        "seed": {"customSeedCommand": cmd + " seed", "scaleRowsPerRootTable": 2000},
    }


def prepare() -> None:
    if (
        subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=APP, text=True
        ).strip()
        != REV
    ):
        raise RuntimeError(f"Expected Saleor 3.23.56 ({REV})")
    config = APP / "dbcheck.config.json"
    flows = APP / "dbcheck.flows.json"
    local_file = APP / ".dbcheck" / "saleor-local.json"
    if config.exists() or flows.exists() or local_file.exists():
        raise RuntimeError("Use the existing configuration")
    local_file.parent.mkdir(exist_ok=True)
    ignore = local_file.parent / ".gitignore"
    if (
        not ignore.exists()
        or local_file.name not in ignore.read_text(encoding="utf8").splitlines()
    ):
        with ignore.open("a", encoding="utf8") as f:
            f.write("\nsaleor-local.json\n")

    rsa_pem = subprocess.check_output(
        [
            "docker",
            "run",
            "--rm",
            "--label",
            "dbcheck.managed=true",
            "--label",
            "dbcheck.fixture=saleor",
            "--network",
            "none",
            "ghcr.io/saleor/saleor:3.23.56",
            "python3",
            "-c",
            "from cryptography.hazmat.primitives.asymmetric import rsa; "
            "from cryptography.hazmat.primitives import serialization; "
            "k = rsa.generate_private_key(public_exponent=65537, key_size=2048); "
            "print(k.private_bytes(serialization.Encoding.PEM, "
            "serialization.PrivateFormat.TraditionalOpenSSL, "
            "serialization.NoEncryption()).decode(), end='')",
        ],
        text=True,
    )
    local_file.write_text(
        json.dumps(
            {"secretKey": secrets.token_hex(32), "rsaPrivateKey": rsa_pem},
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    settings = configuration()
    config.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    try:
        schema = smoke(DbcheckConfig.model_validate(settings))
        write_flows(schema)
    except BaseException:
        config.unlink(missing_ok=True)
        flows.unlink(missing_ok=True)
        (APP / "dbcheck.init.md").unlink(missing_ok=True)
        local_file.unlink(missing_ok=True)
        raise


def write_flows(schema):
    brief = render_init_brief(schema, discover_routes(APP))
    (APP / "dbcheck.init.md").write_text(brief, encoding="utf8")
    checks = [
        {
            "id": "graphql_products_variants_explain",
            "description": "POST GraphQL nested products and variants list using explain_probe and body.query.",
            "steps": [
                {
                    "id": "products_variants",
                    "path": "/graphql/",
                    "method": "POST",
                    "headers": {"Content-Type": "application/json"},
                    "body": {
                        "query": PRODUCTS_VARIANTS_QUERY,
                        "variables": {"channel": "default-channel", "first": 20},
                    },
                    "attack": {"mode": "explain_probe"},
                }
            ],
        },
        {
            "id": "graphql_product_variants_list_explain",
            "description": "POST GraphQL productVariants list using explain_probe and body.query.",
            "steps": [
                {
                    "id": "product_variants",
                    "path": "/graphql/",
                    "method": "POST",
                    "headers": {"Content-Type": "application/json"},
                    "body": {
                        "query": PRODUCT_VARIANTS_FLAT_QUERY,
                        "variables": {"channel": "default-channel", "first": 20},
                    },
                    "attack": {"mode": "explain_probe"},
                }
            ],
        },
    ]
    (APP / "dbcheck.flows.json").write_text(
        json.dumps({"schemaHash": schema.schema_hash, "flows": checks}, indent=2)
        + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    prepare()
