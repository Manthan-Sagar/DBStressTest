"""Bridge dbcheck's disposable PostgreSQL 16 settings to unmodified Mealie v3.33.0."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import sys
import types
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

APP_ROOT = Path.cwd().resolve()
DATA_DIR = APP_ROOT / ".dbcheck" / "data"
NS = uuid.UUID("8f5c02b2-5f93-4e2f-9d1a-6c52e90f3330")
GROUP_NAME = "Home"
HOUSEHOLD_NAME = "Family"


def det_uuid(label: str) -> str:
    """Deterministic UUID carrying version-4 bits to satisfy Mealie's Pydantic UUID4 fields."""
    raw = bytearray(hashlib.sha256(NS.bytes + label.encode("utf-8")).digest()[:16])
    raw[6] = (raw[6] & 0x0F) | 0x40
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


ADMIN_ID = uuid.UUID(det_uuid("admin-user"))


def _check_disposable_env() -> tuple[str, str]:
    host = os.environ.get("PGHOST", "")
    dbname = os.environ.get("PGDATABASE", "")
    if host != "127.0.0.1" or not dbname.startswith(("dbcheck_tmp_", "dbcheck_tpl_")):
        raise RuntimeError(f"Expected a disposable local dbcheck database, got host={host!r} db={dbname!r}")
    port = os.environ.get("PORT", "9000")
    return dbname, port


def _install_ldap_disabled_guard() -> None:
    """Provide a fail-closed stub for python-ldap (unused with LDAP_ENABLED=false).

    python-ldap==3.4.8 fails to build on Windows without OpenLDAP C headers, and
    mealie/core/security/security.py imports LDAPProvider eagerly at module load.
    No Mealie source files are modified.
    """
    if "ldap" in sys.modules:
        return

    def _blocked(name: str):
        def _getattr(attr: str):
            raise RuntimeError(f"LDAP is disabled in the local dbcheck benchmark ({name}.{attr})")

        return _getattr

    ldap_mod = types.ModuleType("ldap")
    ldap_mod.__getattr__ = _blocked("ldap")  # type: ignore[attr-defined]
    filter_mod = types.ModuleType("ldap.filter")
    filter_mod.__getattr__ = _blocked("ldap.filter")  # type: ignore[attr-defined]
    ldapobject_mod = types.ModuleType("ldap.ldapobject")

    class _DisabledLDAPObject:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("LDAP is disabled in the local dbcheck benchmark")

    ldapobject_mod.LDAPObject = _DisabledLDAPObject  # type: ignore[attr-defined]
    sys.modules["ldap"] = ldap_mod
    sys.modules["ldap.filter"] = filter_mod
    sys.modules["ldap.ldapobject"] = ldapobject_mod


def _configure_mealie_env(dbname: str, port: str) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    os.environ.pop("POSTGRES_URL_OVERRIDE", None)
    os.environ.update(
        PRODUCTION="true",
        TESTING="true",
        DATA_DIR=str(DATA_DIR),
        DB_ENGINE="postgres",
        POSTGRES_USER=os.environ["PGUSER"],
        POSTGRES_PASSWORD=os.environ["PGPASSWORD"],
        POSTGRES_SERVER=os.environ["PGHOST"],
        POSTGRES_PORT=os.environ["PGPORT"],
        POSTGRES_DB=dbname,
        DEFAULT_GROUP=GROUP_NAME,
        DEFAULT_HOUSEHOLD=HOUSEHOLD_NAME,
        API_PORT=port,
        API_HOST="127.0.0.1",
        BASE_URL=f"http://127.0.0.1:{port}",
        LOG_LEVEL="WARNING",
        ALLOW_SIGNUP="false",
        LDAP_ENABLED="false",
        OIDC_AUTH_ENABLED="false",
        SMTP_HOST="",
        SMTP_FROM_EMAIL="mealie@example.invalid",
        OPENAI_API_KEY="",
    )
    if str(APP_ROOT) not in sys.path:
        sys.path.insert(0, str(APP_ROOT))
    _install_ldap_disabled_guard()


def _copy_rows(cur, table: str, columns: list[str], rows: list[tuple]) -> None:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    for row in rows:
        writer.writerow(["" if v is None else ("t" if v is True else ("f" if v is False else v)) for v in row])
    buf.seek(0)
    cols = ", ".join(f'"{c}"' for c in columns)
    cur.copy_expert(f"COPY {table} ({cols}) FROM STDIN WITH (FORMAT csv, NULL '')", buf)


def _migrate() -> None:
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text

    from mealie.db.db_setup import engine

    alembic_ini = APP_ROOT / "mealie" / "alembic" / "alembic.ini"
    cfg = Config(str(alembic_ini))
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm;"))
    engine.dispose()


def _read_bearer_token() -> str:
    env_tok = os.environ.get("FIXTURE_TOKEN")
    if env_tok:
        return env_tok
    flows_path = APP_ROOT / "dbcheck.flows.json"
    flows = json.loads(flows_path.read_text(encoding="utf-8"))
    auth = flows["flows"][0]["steps"][0]["headers"]["Authorization"]
    return auth.removeprefix("Bearer ").strip()


def _seed(dbname: str) -> None:
    if dbname != "dbcheck_tpl_scale":
        raise RuntimeError(f"Only dbcheck_tpl_scale is supported for seeding, got {dbname!r}")

    import psycopg2
    from mealie.core.security import hash_password
    from mealie.db import init_db
    from mealie.db.db_setup import engine, session_context
    from mealie.db.models._model_base import SqlAlchemyBase
    from mealie.db.models.users.users import AuthMethod, LongLiveToken, User
    from mealie.repos.all_repositories import get_repositories

    n_recipes = int(os.environ.get("DBCHECK_SCALE_ROWS", "2000"))
    if n_recipes < 100:
        raise ValueError(f"Use at least 100 recipes, got {n_recipes}")

    token = _read_bearer_token()

    # Use Mealie's own group/household initialization so all preferences rows match production.
    with session_context() as session:
        repos = get_repositories(session)
        default_group = init_db.default_group_init(repos, GROUP_NAME)
        group_repos = get_repositories(session, group_id=default_group.id, household_id=None)
        default_household = group_repos.households.get_by_name(HOUSEHOLD_NAME)
        if default_household is None:
            default_household = init_db.default_household_init(group_repos, HOUSEHOLD_NAME)

        admin = User(
            session=session,
            id=ADMIN_ID,
            full_name="Benchmark User",
            username="bench",
            email="bench@example.invalid",
            password=hash_password("LocalBenchOnly!2026"),
            auth_method=AuthMethod.MEALIE,
            group=GROUP_NAME,
            household=HOUSEHOLD_NAME,
            admin=True,
        )
        session.add(admin)
        session.flush()
        session.add(LongLiveToken(name="dbcheck-local", token=token, user_id=admin.id))
        session.commit()
        group_id = str(default_group.id)
        user_id = str(admin.id)

    engine.dispose()

    # Bulk-load synthetic recipes, tags, categories, tools, units, foods, ingredients, and instructions.
    norm = SqlAlchemyBase.normalize
    base_dt = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc).replace(tzinfo=None)
    base_date = date(2026, 1, 1)

    n_tags = 120
    n_categories = 20
    n_tools = 30
    n_foods = 200
    unit_names = [
        ("cup", "cups", "cup", "cups"),
        ("tablespoon", "tablespoons", "tbsp", "tbsp"),
        ("teaspoon", "teaspoons", "tsp", "tsp"),
        ("gram", "grams", "g", "g"),
        ("kilogram", "kilograms", "kg", "kg"),
        ("milliliter", "milliliters", "ml", "ml"),
        ("liter", "liters", "l", "l"),
        ("ounce", "ounces", "oz", "oz"),
        ("pound", "pounds", "lb", "lb"),
        ("clove", "cloves", "clove", "cloves"),
        ("piece", "pieces", "pc", "pcs"),
        ("pinch", "pinches", "pinch", "pinches"),
    ]
    food_special = ["garlic", "olive oil", "tomato", "onion", "basil", "lemon", "pasta", "butter"]
    conn = psycopg2.connect(
        host=os.environ["PGHOST"],
        port=os.environ["PGPORT"],
        dbname=dbname,
        user=os.environ["PGUSER"],
        password=os.environ["PGPASSWORD"],
    )
    try:
        with conn, conn.cursor() as cur:
            tag_ids = [det_uuid(f"tag-{i}") for i in range(n_tags)]
            _copy_rows(
                cur,
                "tags",
                ["id", "group_id", "name", "slug", "created_at", "update_at"],
                [(tag_ids[i], group_id, f"Tag {i}", f"tag-{i}", base_dt, base_dt) for i in range(n_tags)],
            )

            cat_ids = [det_uuid(f"category-{i}") for i in range(n_categories)]
            _copy_rows(
                cur,
                "categories",
                ["id", "group_id", "name", "slug", "created_at", "update_at"],
                [(cat_ids[i], group_id, f"Category {i}", f"category-{i}", base_dt, base_dt) for i in range(n_categories)],
            )

            tool_ids = [det_uuid(f"tool-{i}") for i in range(n_tools)]
            _copy_rows(
                cur,
                "tools",
                ["id", "group_id", "name", "slug", "on_hand", "created_at", "update_at"],
                [(tool_ids[i], group_id, f"Tool {i}", f"tool-{i}", False, base_dt, base_dt) for i in range(n_tools)],
            )

            unit_ids = [det_uuid(f"unit-{i}") for i in range(len(unit_names))]
            _copy_rows(
                cur,
                "ingredient_units",
                [
                    "id", "group_id", "name", "plural_name", "description", "abbreviation",
                    "plural_abbreviation", "use_abbreviation", "fraction",
                    "name_normalized", "plural_name_normalized", "abbreviation_normalized",
                    "plural_abbreviation_normalized", "created_at", "update_at",
                ],
                [
                    (
                        unit_ids[i], group_id, uname, uplural, "", abbr, pabbr, False, True,
                        norm(uname), norm(uplural), norm(abbr), norm(pabbr), base_dt, base_dt,
                    )
                    for i, (uname, uplural, abbr, pabbr) in enumerate(unit_names)
                ],
            )

            food_ids = [det_uuid(f"food-{i}") for i in range(n_foods)]
            food_names = [food_special[i] if i < len(food_special) else f"ingredient food {i}" for i in range(n_foods)]
            _copy_rows(
                cur,
                "ingredient_foods",
                [
                    "id", "group_id", "name", "plural_name", "description", "on_hand",
                    "name_normalized", "plural_name_normalized", "created_at", "update_at",
                ],
                [
                    (
                        food_ids[i], group_id, fname, f"{fname}s", "", False,
                        norm(fname), norm(f"{fname}s"), base_dt, base_dt,
                    )
                    for i, fname in enumerate(food_names)
                ],
            )

            recipes_rows = []
            settings_rows = []
            nutrition_rows = []
            tag_links = []
            cat_links = []
            tool_links = []
            ing_rows = []
            instr_rows = []
            ing_id = 1

            # Give the newest 200 recipes identical created_at to exercise tie-breaking pagination.
            tie_cap = max(0, n_recipes - 200)
            for i in range(n_recipes):
                rid = det_uuid(f"recipe-{i}")
                created = base_dt + timedelta(seconds=min(i, tie_cap))
                updated = created + timedelta(seconds=1)
                has_garlic = (i % 10 == 0)
                name = f"Garlic Herb Dish {i}" if has_garlic else f"Weeknight Kitchen Dish {i}"
                slug = f"recipe-{i}"
                desc = (
                    f"Synthetic local recipe {i} featuring garlic, olive oil, and pantry staples."
                    if has_garlic
                    else f"Synthetic local recipe {i} with balanced spices and seasonal produce."
                )
                recipes_rows.append((
                    rid, slug, group_id, user_id, float((i % 5) + 1), name, desc, None,
                    "30 Minutes", "10 Minutes", "20 Minutes", 1800, 600, 1200,
                    "4 servings", 4.0, 4.0, None,
                    base_date + timedelta(days=i % 365), updated,
                    norm(name), norm(desc), None, None, False, created, updated,
                ))
                settings_rows.append((i + 1, rid, True, True, False, False, False, False, True))
                nutrition_rows.append((i + 1, rid, "350", "40", "25", "12", "5", "18", "3", "420", "6", "0", "8"))

                # 8 tags per recipe; tag-0 hits 10% of recipes, tag-1 hits 5%, others spread evenly.
                chosen_tags: list[str] = []
                if i % 10 == 0:
                    chosen_tags.append(tag_ids[0])
                if i % 20 == 0:
                    chosen_tags.append(tag_ids[1])
                cursor_t = 2 + (i * 5) % (n_tags - 2)
                while len(chosen_tags) < 8:
                    tid = tag_ids[cursor_t]
                    if tid not in chosen_tags:
                        chosen_tags.append(tid)
                    cursor_t = 2 + ((cursor_t - 2 + 7) % (n_tags - 2))
                for tid in chosen_tags:
                    tag_links.append((rid, tid))

                # 2 categories and 3 tools per recipe.
                c0 = i % n_categories
                cat_links.append((rid, cat_ids[c0]))
                cat_links.append((rid, cat_ids[(c0 + 5) % n_categories]))
                t0 = i % n_tools
                for off in (0, 3, 11):
                    tool_links.append((rid, tool_ids[(t0 + off) % n_tools]))

                # 12 ingredients per recipe linked to real foods and units.
                chosen_foods: list[int] = []
                if has_garlic:
                    chosen_foods.append(0)
                if i % 4 == 0:
                    chosen_foods.append(1)
                cursor_f = 2 + (i * 7) % (n_foods - 2)
                while len(chosen_foods) < 12:
                    if cursor_f not in chosen_foods:
                        chosen_foods.append(cursor_f)
                    cursor_f = 2 + ((cursor_f - 2 + 13) % (n_foods - 2))
                for pos, fi in enumerate(chosen_foods):
                    ui = (i + pos) % len(unit_ids)
                    fname = food_names[fi]
                    note = f"fresh {fname}, prepared"
                    orig = f"{pos + 1} {unit_names[ui][0]} {note}"
                    ing_rows.append((
                        ing_id, pos, rid, None, note, unit_ids[ui], food_ids[fi],
                        float(pos + 1), orig, det_uuid(f"ingref-{i}-{pos}"),
                        None, norm(note), norm(orig), created, updated,
                    ))
                    ing_id += 1

                for pos in range(3):
                    instr_rows.append((
                        det_uuid(f"instr-{i}-{pos}"), rid, pos, "", "",
                        f"Step {pos + 1} for local recipe {i}: combine and cook evenly.", None, None,
                    ))

            _copy_rows(
                cur,
                "recipes",
                [
                    "id", "slug", "group_id", "user_id", "rating", "name", "description", "image",
                    "total_time", "prep_time", "perform_time",
                    "total_time_seconds", "prep_time_seconds", "perform_time_seconds",
                    "recipe_yield", "recipe_yield_quantity", "recipe_servings", "org_url",
                    "date_added", "date_updated", "name_normalized", "description_normalized",
                    "last_made", "recipeCuisine", "is_ocr_recipe", "created_at", "update_at",
                ],
                recipes_rows,
            )
            _copy_rows(
                cur,
                "recipe_settings",
                ["id", "recipe_id", "public", "show_nutrition", "show_assets", "landscape_view", "disable_comments", "locked", "disable_amount"],
                settings_rows,
            )
            _copy_rows(
                cur,
                "recipe_nutrition",
                [
                    "id", "recipe_id", "calories", "carbohydrate_content", "cholesterol_content",
                    "fat_content", "fiber_content", "protein_content", "saturated_fat_content",
                    "sodium_content", "sugar_content", "trans_fat_content", "unsaturated_fat_content",
                ],
                nutrition_rows,
            )
            _copy_rows(cur, "recipes_to_tags", ["recipe_id", "tag_id"], tag_links)
            _copy_rows(cur, "recipes_to_categories", ["recipe_id", "category_id"], cat_links)
            _copy_rows(cur, "recipes_to_tools", ["recipe_id", "tool_id"], tool_links)
            _copy_rows(
                cur,
                "recipes_ingredients",
                [
                    "id", "position", "recipe_id", "title", "note", "unit_id", "food_id",
                    "quantity", "original_text", "reference_id", "referenced_recipe_id",
                    "note_normalized", "original_text_normalized", "created_at", "update_at",
                ],
                ing_rows,
            )
            _copy_rows(
                cur,
                "recipe_instructions",
                ["id", "recipe_id", "position", "type", "title", "text", "summary", "duration_seconds"],
                instr_rows,
            )

            # Advance integer serial sequences past explicitly loaded IDs.
            for tbl in ("recipe_settings", "recipe_nutrition", "recipes_ingredients"):
                cur.execute(
                    f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), COALESCE((SELECT MAX(id) FROM {tbl}), 1), true)"
                )
            cur.execute("ANALYZE")
        print(
            f"Seeded Mealie fixture: recipes={n_recipes} tags={n_tags} "
            f"recipe_tags={len(tag_links)} foods={n_foods} ingredients={len(ing_rows)}"
        )
    finally:
        conn.close()


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("migrate", "serve", "seed"):
        raise SystemExit("Usage: target.py <migrate|serve|seed>")
    action = sys.argv[1]
    dbname, port = _check_disposable_env()
    _configure_mealie_env(dbname, port)
    if action == "migrate":
        _migrate()
    elif action == "seed":
        _seed(dbname)
    elif action == "serve":
        import uvicorn

        uvicorn.run(
            "mealie.app:app",
            host="127.0.0.1",
            port=int(port),
            workers=1,
            log_level="warning",
            ws="websockets-sansio",
        )


if __name__ == "__main__":
    main()
