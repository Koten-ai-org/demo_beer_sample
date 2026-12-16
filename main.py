
#!/usr/bin/env python3
'''Beer-sample catalog UI — FastAPI BFF.

Search follows demo_travel_sample: call rt.agent.run_turn and omit
chat_request so AgentAPI.run_turn calls catalog.load_for_turn
(SCOPE BRIEF + MINI-SCHEMA merge). Do not pass a frozen catalog body.
This BFF does not build a pipeline request.
Scaffolded by zeus_dev_helper_mcp use_sample(sample=beer).
'''
from __future__ import annotations

import json
import logging
import os
import tempfile
import time
import uuid
from collections.abc import Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from zeus_client import TurnStatus, ZeusRuntime, user_facing_answer
from zeus_client.adapters.catalog_fs.store import FsCatalogStore
from zeus_client.adapters.llm_openai_compatible import OpenAICompatibleLlmClient
from zeus_client.adapters.zeus_http import HttpxZeusPort
from zeus_client.adapters.zeus_http.catalog_remote import HttpxCatalogRemote
from zeus_client.domain.catalog import chat_request_filename, scope_chat_requests_subdir
from zeus_client.domain.errors import ZeusClientError

from pour_trace import debug_query_enabled, inspector_envelope

logger = logging.getLogger("demo_beer_sample")

_ROOT = Path(__file__).resolve().parent
load_dotenv(_ROOT / ".env")

PAGE_CAP = 50
PORT = int(os.environ.get("PORT") or "8090")
# One hop on the beer document's brewery_id. get returns that key; project
# reads the brewery name and place from it.
_BEER_DETAIL_FIELDS = (
    "name",
    "style",
    "category",
    "abv",
    "ibu",
    "srm",
    "description",
    "brewery_id",
    "brewery_id.name",
    "brewery_id.city",
    "brewery_id.state",
    "brewery_id.country",
)
# A slim search hit is a source doc key. project accepts that key in ids
# and returns the beer name, style, and brewery. get does not.
_DOC_KEY_FIELDS = _BEER_DETAIL_FIELDS + ("type", "city", "state", "country")

_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_list_checked = False
_offset_honored = False
_LIST_CACHE_CAP = 30.0
_runtime_obj: ZeusRuntime | None = None


def _overlay_client_env() -> None:
    '''Map beer .env names onto the client loader's ZEUS_CLIENT_* keys.'''
    pairs = (
        ("ZEUS_URL", "ZEUS_CLIENT_URL"),
        ("ZEUS_AUTH_MODE", "ZEUS_CLIENT_AUTH_MODE"),
        ("ZEUS_USERNAME", "ZEUS_CLIENT_USERNAME"),
        ("ZEUS_USER", "ZEUS_CLIENT_USERNAME"),
        ("ZEUS_BUCKET", "ZEUS_CLIENT_BUCKET"),
        ("ZEUS_SCOPE", "ZEUS_CLIENT_SCOPE"),
        ("ZEUS_COLLECTION", "ZEUS_CLIENT_COLLECTION"),
        ("ZEUS_MODE", "ZEUS_CLIENT_MODE"),
        ("LLM_BASE_URL", "ZEUS_CLIENT_LLM_BASE_URL"),
        ("LLM_MODEL", "ZEUS_CLIENT_LLM_MODEL"),
        ("LLM_REASONING_EFFORT", "ZEUS_CLIENT_LLM_REASONING_EFFORT"),
    )
    for src, dst in pairs:
        val = (os.environ.get(src) or "").strip()
        if val and not (os.environ.get(dst) or "").strip():
            os.environ[dst] = val
    chat = ""
    for key in (
        "ZEUS_CHAT_REQUESTS_DIR",
        "ZEUS_CLIENT_CHAT_REQUESTS_DIR",
        "ZEUS_CHAT_REQUEST_DIR",
    ):
        chat = (os.environ.get(key) or "").strip()
        if chat:
            break
    if not chat:
        chat = str(_ROOT / "data" / "chat_requests")
    os.environ["ZEUS_CLIENT_CHAT_REQUESTS_DIR"] = chat


_AUTH_MODES = frozenset({"none", "basic", "bearer", "session", "certificate"})


def _env_text(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _resolved_config_path() -> Path:
    '''Write a temp config with real auth mode, user, and mode.

    config.json stores ZEUS_AUTH_MODE, ZEUS_USERNAME, and ZEUS_MODE.
    The client rejects an auth_mode that is not a real mode, and it keeps
    the file's auth_mode when ZEUS_URL is set.
    '''
    data = json.loads((_ROOT / "config.json").read_text(encoding="utf-8"))
    zeus = data.setdefault("zeus", {})
    settings = data.setdefault("settings", {})

    auth = str(zeus.get("auth_mode") or "")
    if auth not in _AUTH_MODES:
        auth = _env_text(auth) or _env_text("ZEUS_AUTH_MODE") or "basic"
    env_auth = _env_text("ZEUS_AUTH_MODE")
    if env_auth in _AUTH_MODES:
        auth = env_auth
    zeus["auth_mode"] = auth if auth in _AUTH_MODES else "basic"

    if str(zeus.get("username") or "") == "ZEUS_USERNAME":
        zeus["username"] = _env_text("ZEUS_USERNAME") or "tester"

    if str(settings.get("mode") or "") == "ZEUS_MODE":
        settings["mode"] = _env_text("ZEUS_MODE") or "analytics"

    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        suffix=".json",
        prefix="beer-config-",
        delete=False,
    )
    try:
        json.dump(data, handle)
        handle.close()
    except Exception:
        handle.close()
        Path(handle.name).unlink(missing_ok=True)
        raise
    return Path(handle.name)


def _build_runtime() -> ZeusRuntime:
    '''Wire Zeus, LLM, catalog store, and catalog remote the way travel does.'''
    _overlay_client_env()
    config_path = _resolved_config_path()
    try:
        rt = ZeusRuntime.from_config(config_path, profile="development")
    finally:
        config_path.unlink(missing_ok=True)
    secrets = rt.services.secrets
    rt.services.zeus = HttpxZeusPort(
        endpoint=rt.config.zeus, secrets=secrets, journal=rt.journal
    )
    rt.services.llm = OpenAICompatibleLlmClient(
        config=rt.config.llm, secrets=secrets, journal=rt.journal
    )
    chat_dir = rt.config.chat_requests_dir or str(_ROOT / "data" / "chat_requests")
    rt.services.catalog = FsCatalogStore(root=chat_dir)
    rt.services.catalog_remote = HttpxCatalogRemote(
        endpoint=rt.config.zeus, secrets=secrets
    )
    return rt


def _copy_live_pin(chat_dir: Path, bucket: str, scope: str, mode: str) -> Path | None:
    '''Copy the synced scope file to the operator pin filename.

    The client loads ``<bucket>__<scope>/chat_request_<mode>_v2.json`` when
    ``base_id`` is unset. The operator copy is
    ``chat_request_<mode>_<base_id>.json`` in ``chat_dir``, named from the
    synced ``_lineage.base_id``. Those are the same bytes. The loader does not
    open that name unless ``base_id`` is set.
    '''
    if not bucket or not scope or not mode:
        return None
    scope_file = (
        chat_dir
        / scope_chat_requests_subdir(bucket, scope)
        / chat_request_filename(mode)
    )
    if not scope_file.is_file():
        return None
    try:
        body = json.loads(scope_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    lineage = body.get("_lineage") if isinstance(body, dict) else None
    base_id = ""
    if isinstance(lineage, dict):
        base_id = str(lineage.get("base_id") or "").strip()
    if not base_id or "/" in base_id or "\\" in base_id or ".." in base_id:
        return None
    dest = chat_dir / chat_request_filename(mode, base_id)
    data = scope_file.read_bytes()
    if dest.is_file():
        try:
            if dest.read_bytes() == data:
                return dest
        except OSError:
            return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return dest


async def _sync_catalog(rt: ZeusRuntime) -> None:
    '''Fetch the live pin into the scope path. A failed sync stays a later 502.'''
    try:
        await rt.catalog.sync()
    except Exception:
        logger.warning("beer catalog sync failed", exc_info=True)
    chat = Path(rt.config.chat_requests_dir or (_ROOT / "data" / "chat_requests"))
    _copy_live_pin(
        chat,
        rt.config.target.bucket,
        rt.config.target.scope,
        rt.config.settings.mode or "analytics",
    )


def _runtime() -> ZeusRuntime:
    global _runtime_obj
    if _runtime_obj is None:
        _runtime_obj = _build_runtime()
    return _runtime_obj


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    rt = _runtime()
    await _sync_catalog(rt)
    try:
        yield
    finally:
        global _runtime_obj
        rt = _runtime_obj
        _runtime_obj = None
        if rt is not None:
            await rt.aclose()


app = FastAPI(title="Beer catalog UI", version="0.1.3", lifespan=_lifespan)
_static = _ROOT / "static"
if _static.is_dir():
    app.mount("/static", StaticFiles(directory=str(_static)), name="static")


def _cache_ttl() -> float:
    raw = (os.environ.get("CELLAR_CACHE_TTL") or "600").strip()
    try:
        return float(raw)
    except ValueError:
        return 600.0


def _list_cache_ttl() -> float:
    '''List cache stays off until one offset probe has finished, then at most 30s.'''
    if not _list_checked:
        return 0.0
    raw = _cache_ttl()
    if raw <= 0:
        return 0.0
    return min(raw, _LIST_CACHE_CAP)


def _force_closed(text: str) -> bool:
    return "session_force_closed" in (text or "").lower()

_CARD_DISPLAY_KEYS = (
    'style',
    'category',
    'abv',
    'ibu',
    'srm',
    'brewery',
    'description',
    'city',
    'state',
    'country',
)
_CARD_SCORE_KEYS = (
    'style',
    'category',
    'abv',
    'ibu',
    'brewery',
    'description',
    'city',
    'state',
    'country',
)

_CARD_SKIP_KEYS = frozenset({'job_fingerprint', 'provenance', 'entity_refs', 'step_costs', 'query_decomposition', 'meta', 'wish_i_knew', 'decomposition', 'node_refs'})

_CARD_LIST_KEYS = ('rows', 'items', 'results', 'entities', 'matches', 'nodes', 'data', 'result', 'body', 'result_json', 'snippet')

_CARD_FILTER_KEYS = frozenset({'offset', 'query_text', 'entity_type', 'where', 'query', 'return', 'limit', 'predicates'})

# Shown on a brewery sheet when the record has them. Internal keys stay off the sheet.
_BREWERY_CONTACT_KEYS = (
    "phone",
    "website",
    "code",
    "address",
    "street",
    "postal_code",
    "zip",
)
_FACT_SKIP = frozenset({
    "id",
    "node_id",
    "name",
    "title",
    "type",
    "entity_type",
    "entity",
    "style",
    "category",
    "abv",
    "ibu",
    "srm",
    "brewery",
    "brewery_id",
    "description",
    "city",
    "state",
    "country",
    "doc_key",
    "source",
    "mode",
    "scope",
    "snippet",
    "metadata",
    "body",
    "node",
    "score",
    *_BREWERY_CONTACT_KEYS,
})

_HOP_TITLES = frozenset({'order', 'pipeline', 'get', 'traverse', 'return', 'search', 'find', 'project', 'describe', 'enrich'})

def _parse_blob(payload: Any) -> Any:
    if isinstance(payload, str):
        text = payload.strip()
        if not text or text[0] not in "{[":
            return None
        try:
            return json.loads(text)
        except (TypeError, ValueError):
            return None
    return payload

def _is_hop_title(name: str) -> bool:
    return name.strip().casefold() in _HOP_TITLES

def _text_value(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, (int, float)):
        return str(value)
    return ""

def _object_value(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    parsed = _parse_blob(value)
    if isinstance(parsed, dict):
        return parsed
    return None

def _fill_missing(merged: dict[str, Any], extra: Any) -> None:
    if not isinstance(extra, dict):
        return
    for key, val in extra.items():
        if merged.get(key) in (None, ""):
            merged[key] = val

def _entity_kind(*values: Any) -> str:
    """Beer or Brewery from a type field. Anything else stays blank."""
    for value in values:
        text = _text_value(value).casefold()
        if text in {"brewery", "breweries"}:
            return "Brewery"
        if text in {"beer", "beers"}:
            return "Beer"
    return ""


def _as_dict(payload: Any) -> dict[str, Any] | None:
    """A dict, or a mapping copied into one. Strings parse when they are JSON."""
    parsed = _parse_blob(payload)
    if isinstance(parsed, dict):
        return parsed
    if isinstance(parsed, Mapping):
        return {str(key): value for key, value in parsed.items()}
    return None


def _joined_brewery(row: dict[str, Any]) -> tuple[str, str, str, str]:
    """Brewery name and place from the row or a joined brewery object.

    A string ``brewery`` is the name. A string ``brewery_id`` is a doc key.
    An object on either key can carry ``name`` plus ``city``, ``state``, and
    ``country``. Flat place fields on the row stay when they are set.
    """
    place = {"city": "", "state": "", "country": ""}

    def take_place(source: dict[str, Any]) -> None:
        for key in ("city", "state", "country"):
            if place[key]:
                continue
            text = _text_value(source.get(key))
            if text:
                place[key] = text

    take_place(row)
    brewery_name = ""
    brewery_text = row.get("brewery")
    if isinstance(brewery_text, str):
        brewery_name = brewery_text.strip()
    for key in ("brewery", "brewery_id"):
        obj = _object_value(row.get(key))
        if obj is None:
            continue
        if not brewery_name:
            brewery_name = _text_value(obj.get("name")) or _text_value(obj.get("title"))
        take_place(obj)
    if not brewery_name:
        raw_id = row.get("brewery_id")
        if isinstance(raw_id, str):
            brewery_name = _pretty_label(raw_id)
    return brewery_name, place["city"], place["state"], place["country"]

def _card_from_row(row: dict[str, Any]) -> dict[str, Any] | None:
    """Card from a find/get row. A where-bag is not a product row.

    City, state, and country stay on the card when the row or a joined
    brewery object already has them.
    """
    body = row.get("body")
    merged = dict(row)
    if isinstance(body, dict):
        merged = dict(body)
        for key in ("id", "node_id", "doc_key"):
            if row.get(key) and not merged.get(key):
                merged[key] = row[key]
    raw_snippet = merged.get("snippet")
    _fill_missing(merged, merged.get("metadata"))
    parsed_snippet = _parse_blob(raw_snippet)
    _fill_missing(merged, parsed_snippet)
    name = merged.get("name") or merged.get("title")
    if not isinstance(name, str) or not name.strip() or _is_hop_title(name):
        return None
    if set(merged) <= _CARD_FILTER_KEYS:
        return None
    brewery, city, state, country = _joined_brewery(merged)
    signals = dict(merged)
    if brewery:
        signals["brewery"] = brewery
    if city:
        signals["city"] = city
    if state:
        signals["state"] = state
    if country:
        signals["country"] = country
    kind = _entity_kind(merged.get("type"), merged.get("entity_type"), merged.get("entity"))
    ident = str(merged.get("id") or merged.get("node_id") or "")
    has_display = any(
        key in signals and signals.get(key) not in (None, "") for key in _CARD_DISPLAY_KEYS
    )
    # A find hit for a brewery is often only a name, a type, and an n_ id.
    # A where-bag has none of those, so it still drops.
    if not has_display and not kind and not ident.startswith("n_"):
        return None
    description = merged.get("description") or ""
    if not isinstance(description, str):
        description = ""
    if (
        not description
        and isinstance(raw_snippet, str)
        and not isinstance(parsed_snippet, dict)
    ):
        description = raw_snippet.strip()
    return {
        "id": str(merged.get("id") or merged.get("node_id") or ""),
        "name": name.strip(),
        "type": kind,
        "style": merged.get("style") or "",
        "category": merged.get("category") or "",
        "abv": merged.get("abv"),
        "ibu": merged.get("ibu"),
        "brewery": brewery,
        "description": description,
        "city": city,
        "state": state,
        "country": country,
    }

def _card_score(card: dict[str, Any]) -> int:
    return sum(1 for key in _CARD_SCORE_KEYS if card.get(key) not in (None, ""))

def _merge_cards(prev: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Keep the richer card and fill place fields the other hop already had."""
    if _card_score(new) > _card_score(prev):
        base, extra = dict(new), prev
    else:
        base, extra = dict(prev), new
    if not base.get("id") and extra.get("id"):
        base["id"] = extra["id"]
    if not base.get("type") and extra.get("type"):
        base["type"] = extra["type"]
    for key in _CARD_SCORE_KEYS:
        if base.get(key) in (None, "") and extra.get(key) not in (None, ""):
            base[key] = extra[key]
    return base

def _matching_card_index(found: list[dict[str, Any]], card: dict[str, Any]) -> int | None:
    name = card["name"].casefold()
    for index, prev in enumerate(found):
        if card["id"] and prev["id"] and card["id"] == prev["id"]:
            return index
        if prev["name"].casefold() == name:
            return index
    return None

def collect_beer_cards(blobs: list[Any], *, limit: int = 50) -> list[dict[str, Any]]:
    """Pull beer cards out of agent-turn hops / public_trace payloads."""
    found: list[dict[str, Any]] = []

    def walk(payload: Any, depth: int = 0) -> None:
        if depth > 8:
            return
        parsed = _parse_blob(payload)
        if isinstance(parsed, list):
            for item in parsed:
                walk(item, depth + 1)
            return
        payload = _as_dict(parsed)
        if payload is None:
            return
        card = _card_from_row(payload)
        if card is not None:
            prev_at = _matching_card_index(found, card)
            if prev_at is None:
                found.append(card)
            else:
                found[prev_at] = _merge_cards(found[prev_at], card)
        for key, val in payload.items():
            if key in _CARD_SKIP_KEYS or key in {"brewery", "brewery_id"}:
                continue
            if (
                key in _CARD_LIST_KEYS
                or isinstance(val, (dict, list))
                or (isinstance(val, str) and val.lstrip()[:1] in "{[")
            ):
                walk(val, depth + 1)

    for blob in blobs:
        walk(blob)
        if len(found) >= limit:
            break
    return found[: max(0, limit)]

def _public_doc_key(value: str) -> str:
    """A brewery source key. A Zeus ``n_`` id is not a brewery_id."""
    text = (value or "").strip()
    allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"
    if (
        not text
        or text.startswith("n_")
        or len(text) > 180
        or any(ch not in allowed for ch in text)
    ):
        return ""
    return text


def _doc_key_value(*values: Any) -> str:
    for value in values:
        key = _public_doc_key(_text_value(value))
        if key:
            return key
    return ""


def _pretty_label(value: Any) -> str:
    """Turn a doc-key token (``central_waters_brewing_company``) into words."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if text and " " not in text and "_" in text:
        return text.replace("_", " ")
    return text

def _catalog_card(item: dict[str, Any]) -> dict[str, Any] | None:
    """Card from one Direct get/find item. Metadata and snippet fill the fields."""
    if not isinstance(item, dict):
        return None
    meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    snippet = _parse_blob(item.get("snippet"))
    extra = snippet if isinstance(snippet, dict) else {}
    body = _as_dict(item.get("body")) or {}

    def pick(*keys: str) -> Any:
        for source in (item, meta, extra, body):
            for key in keys:
                val = source.get(key)
                if val not in (None, ""):
                    return val
        return None

    name = pick("name", "title")
    if not isinstance(name, str) or not name.strip() or _is_hop_title(name):
        return None
    description = pick("description") or ""
    if not isinstance(description, str):
        description = ""
    assembled: dict[str, Any] = {}
    for source in (body, extra, meta, item):
        for key, val in source.items():
            if val not in (None, ""):
                assembled[key] = val
    brewery, city, state, country = _joined_brewery(assembled)
    card: dict[str, Any] = {
        "id": str(pick("id", "node_id") or ""),
        "name": name.strip(),
        "type": _entity_kind(pick("type", "entity_type", "entity")),
        "style": pick("style") or "",
        "category": pick("category") or "",
        "abv": pick("abv"),
        "ibu": pick("ibu"),
        "brewery": brewery,
        "description": description,
        "city": city,
        "state": state,
        "country": country,
    }
    doc_key = _doc_key_value(
        item.get("doc_key"),
        body.get("doc_key"),
        extra.get("doc_key"),
        item.get("source"),
    )
    if doc_key:
        card["doc_key"] = doc_key
    for key in _BREWERY_CONTACT_KEYS:
        text = _text_value(pick(key))
        if text:
            card[key] = text
    if card.get("type") == "Brewery":
        facts: dict[str, str] = {}
        for source in (extra, meta, body):
            if not isinstance(source, dict):
                continue
            for key, val in source.items():
                if key in card or key in facts or key in _FACT_SKIP:
                    continue
                text = _text_value(val)
                if text and len(text) <= 180:
                    facts[str(key)] = text
        if facts:
            card["facts"] = facts
    return card

def list_total(raw: Any) -> int | None:
    """A missing total stays missing. JSON null is not zero."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return max(0, int(raw))

def list_range_label(*, count: int, total: int | None, offset: int = 0) -> str:
    """Page label. A missing total is ``1–N shown`` and never ``of 0``."""
    if count <= 0:
        return "0 shown"
    start = max(0, int(offset)) + 1
    end = max(0, int(offset)) + int(count)
    if total is None:
        return f"{start}–{end} shown"
    return f"{start}–{end} of {total}"

def row_identities(items: list[Any]) -> list[str]:
    found: list[str] = []
    for row in items:
        if not isinstance(row, dict):
            continue
        ident = ""
        for key in ("id", "node_id", "doc_key"):
            value = row.get(key)
            if isinstance(value, str) and value.strip():
                ident = value.strip()
                break
        if not ident:
            node = row.get("node")
            if isinstance(node, dict):
                for key in ("id", "doc_key"):
                    value = node.get(key)
                    if isinstance(value, str) and value.strip():
                        ident = value.strip()
                        break
        if ident and ident not in found:
            found.append(ident)
    return found

def offset_page_differs(page1_ids: list[str], page2_ids: list[str]) -> bool:
    """True only when a live page 2 has different ids from page 1."""
    if not page1_ids or not page2_ids:
        return False
    return list(page1_ids) != list(page2_ids)

def catalog_find_body(entity: str, limit: int, *, offset: int | None = None) -> dict[str, Any]:
    """Direct find for one catalog page. Offset is omitted unless the caller passes it."""
    body: dict[str, Any] = {
        "entity_type": entity,
        "return": "rows",
        "limit": max(1, int(limit)),
        "order_by": "id",
        "asc": True,
    }
    if offset is not None:
        body["offset"] = max(0, int(offset))
    return body

def _doc_key_only_payload(payload: Any, depth: int = 0) -> bool:
    if depth > 8:
        return False
    payload = _parse_blob(payload)
    if isinstance(payload, list):
        return any(_doc_key_only_payload(item, depth + 1) for item in payload)
    if not isinstance(payload, dict):
        return False
    node = payload.get("node") if isinstance(payload.get("node"), dict) else payload
    key = node.get("doc_key") if isinstance(node, dict) else None
    name = node.get("name") or node.get("title") if isinstance(node, dict) else None
    named = isinstance(name, str) and bool(name.strip()) and not _is_hop_title(name)
    if isinstance(key, str) and key.strip() and not named:
        return True
    for value in payload.values():
        if isinstance(value, (dict, list, str)) and _doc_key_only_payload(value, depth + 1):
            return True
    return False

def search_hit_state(blobs: list[Any], *, limit: int = 50) -> dict[str, Any]:
    """Cards from live fields. A doc_key-only hit is an empty state, not a title."""
    cards = collect_beer_cards(blobs, limit=limit)
    if cards:
        return {"items": cards, "empty_state": None, "empty_message": ""}
    if any(_doc_key_only_payload(blob) for blob in blobs):
        return {
            "items": [],
            "empty_state": "fts_doc_key_only",
            "empty_message": (
                "Search returned doc_key hits only. No named card on the live item."
            ),
        }
    return {"items": [], "empty_state": None, "empty_message": ""}


def collect_node_ids(blobs: list[Any]) -> list[str]:
    """n_* ids from a turn. A doc_key is not an id."""
    found: list[str] = []

    def walk(payload: Any, depth: int = 0) -> None:
        if depth > 8:
            return
        parsed = _parse_blob(payload)
        if isinstance(parsed, list):
            for item in parsed:
                walk(item, depth + 1)
            return
        payload = _as_dict(parsed)
        if payload is None:
            return
        for key in ("id", "node_id"):
            value = payload.get(key)
            if isinstance(value, str) and value.startswith("n_") and value not in found:
                found.append(value)
        raw_ids = payload.get("node_ids")
        if isinstance(raw_ids, list):
            for value in raw_ids:
                if isinstance(value, str) and value.startswith("n_") and value not in found:
                    found.append(value)
        for key, value in payload.items():
            if key in _CARD_SKIP_KEYS:
                continue
            if isinstance(value, (dict, list, str)):
                walk(value, depth + 1)

    for blob in blobs:
        walk(blob)
    return found


def collect_doc_keys(blobs: list[Any]) -> list[str]:
    """Source doc keys from a slim search hit. An n_ id is not a doc key."""
    found: list[str] = []

    def add(value: Any) -> None:
        if not isinstance(value, str):
            return
        text = value.strip()
        if not text or text.startswith("n_") or text in found or _is_hop_title(text):
            return
        found.append(text)

    def walk(payload: Any, depth: int = 0) -> None:
        if depth > 8:
            return
        parsed = _parse_blob(payload)
        if isinstance(parsed, list):
            for item in parsed:
                walk(item, depth + 1)
            return
        payload = _as_dict(parsed)
        if payload is None:
            return
        for key in ("doc_keys", "src_keys"):
            raw = payload.get(key)
            if isinstance(raw, list):
                for value in raw:
                    add(value)
        node = payload.get("node") if isinstance(payload.get("node"), dict) else None
        if isinstance(node, dict):
            name = node.get("name") or node.get("title")
            named = isinstance(name, str) and bool(name.strip()) and not _is_hop_title(name)
            if not named:
                add(node.get("doc_key"))
                add(node.get("source"))
        for key, value in payload.items():
            if key in _CARD_SKIP_KEYS:
                continue
            if isinstance(value, (dict, list, str)):
                walk(value, depth + 1)

    for blob in blobs:
        walk(blob)
    return found


def _card_from_project_row(row: dict[str, Any]) -> dict[str, Any] | None:
    """Card from a project row. Dotted brewery fields carry the place."""
    card = _catalog_card(row)
    if card is None:
        return None
    brewery_name = _text_value(_row_field(row, "brewery_id.name"))
    if brewery_name:
        card["brewery"] = brewery_name
    for key, field in (
        ("city", "brewery_id.city"),
        ("state", "brewery_id.state"),
        ("country", "brewery_id.country"),
    ):
        text = _text_value(_row_field(row, field))
        if text:
            card[key] = text
    if not card.get("id"):
        card["id"] = _text_value(row.get("id") or row.get("node_id"))
    if not _entity_kind(card.get("type")):
        card["type"] = _entity_kind(row.get("type")) or "Beer"
    return card


async def _hydrate_doc_keys(
    rt: ZeusRuntime, keys: list[str], cap: int
) -> tuple[list[dict[str, Any]], list[str]]:
    """Named cards from Direct project. Slim search hits only carry doc keys."""
    chosen: list[str] = []
    for key in keys:
        if key.startswith("n_") or key in chosen:
            continue
        chosen.append(key)
        if len(chosen) >= max(0, cap):
            break
    if not chosen:
        return [], []
    try:
        proj = await rt.data.verb(
            "project",
            {"ids": chosen, "fields": list(_DOC_KEY_FIELDS)},
        )
    except ZeusClientError:
        return [], []
    if not getattr(proj, "ok", False):
        return [], []
    by_key: dict[str, dict[str, Any]] = {}
    for row in _result_rows(proj):
        doc = _text_value(row.get("doc_key"))
        if doc and doc not in by_key:
            by_key[doc] = row
    cards: list[dict[str, Any]] = []
    for key in chosen:
        row = by_key.get(key)
        card = _card_from_project_row(row) if isinstance(row, dict) else None
        if card is not None:
            cards.append(card)
    return cards, _verb_req_ids(proj)


async def _hydrate_node_ids(
    rt: ZeusRuntime, ids: list[str], cap: int
) -> tuple[list[dict[str, Any]], list[str]]:
    """Named cards from Direct get. Doc keys are not passed as ids."""
    chosen = [ident for ident in ids if ident.startswith("n_")][: max(0, cap)]
    if not chosen:
        return [], []
    try:
        got = await rt.data.get({"ids": chosen, "include": ["body"]})
    except ZeusClientError:
        return [], []
    if not getattr(got, "ok", False):
        return [], []
    by_id = {
        str(row.get("id")): row
        for row in (_verb_result(got).get("items") or [])
        if isinstance(row, dict) and row.get("id")
    }
    cards: list[dict[str, Any]] = []
    for ident in chosen:
        row = by_id.get(ident)
        card = _catalog_card(row) if isinstance(row, dict) else None
        if card is not None:
            cards.append(card)
    return cards, _verb_req_ids(got)


def _turn_blobs(result: Any) -> list[Any]:
    debug = getattr(result, "debug", None)
    blobs: list[Any] = []
    hops = getattr(debug, "hops", None) or ()
    if isinstance(hops, (list, tuple)):
        blobs.extend(hops)
    trace = getattr(debug, "public_trace", None)
    if trace:
        blobs.append(trace)
    return blobs


def _req_ids(result: Any) -> list[str]:
    debug = getattr(result, "debug", None)
    raw = getattr(debug, "req_ids", None) or ()
    ids = [str(item) for item in raw if item]
    if ids:
        return ids
    for hop in getattr(debug, "hops", None) or ():
        if isinstance(hop, dict) and hop.get("req_id"):
            ids.append(str(hop["req_id"]))
    return ids


def _hop_path(result: Any) -> list[str]:
    path = ["run_turn", "catalog.load_for_turn"]
    debug = getattr(result, "debug", None)
    for hop in getattr(debug, "hops", None) or ():
        if isinstance(hop, dict) and hop.get("name"):
            path.append(str(hop["name"]))
    return path


def _verb_result(result: Any) -> dict[str, Any]:
    body = result.body if isinstance(getattr(result, "body", None), dict) else {}
    inner = body.get("result") if isinstance(body.get("result"), dict) else {}
    return inner


def _result_rows(result: Any) -> list[dict[str, Any]]:
    """Rows from a get (`items`) or a project (`rows`)."""
    body = _verb_result(result)
    for key in ("items", "rows"):
        raw = body.get(key)
        if isinstance(raw, list) and raw:
            return [row for row in raw if isinstance(row, dict)]
    return []


def _row_for_id(rows: list[dict[str, Any]], ident: str) -> dict[str, Any] | None:
    for row in rows:
        if str(row.get("id") or row.get("node_id") or "") == ident:
            return row
    return rows[0] if rows else None


def _row_field(row: dict[str, Any], key: str) -> Any:
    val = row.get(key)
    if val not in (None, ""):
        return val
    head, dot, tail = key.partition(".")
    if not dot:
        return None
    nested = row.get(head)
    if isinstance(nested, dict):
        nested_val = nested.get(tail)
        if nested_val not in (None, ""):
            return nested_val
    return None


def _public_node_id(item_id: str) -> str:
    """A Zeus node id. A doc key is not a get id."""
    ident = (item_id or "").strip()
    allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"
    if (
        len(ident) < 3
        or len(ident) > 82
        or not ident.startswith("n_")
        or any(ch not in allowed for ch in ident)
    ):
        raise HTTPException(status_code=404, detail="not found")
    return ident


def _beer_and_brewery(
    item: dict[str, Any], projected: dict[str, Any] | None
) -> dict[str, Any]:
    """Beer from get, brewery name and place from the brewery_id fields."""
    card = _catalog_card(item) or {}
    row = projected or {}
    if not card.get("name"):
        name = _text_value(_row_field(row, "name"))
        if name:
            card["name"] = name
    for key in ("style", "category", "abv", "ibu"):
        picked = _row_field(row, key)
        if card.get(key) in (None, "") and picked not in (None, ""):
            card[key] = picked
    srm = _row_field(row, "srm")
    meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    if srm in (None, ""):
        srm = meta.get("srm")
    if srm not in (None, ""):
        card["srm"] = srm
    if not card.get("description"):
        description = _text_value(_row_field(row, "description"))
        if description:
            card["description"] = description
    brewery_key = _text_value(_row_field(row, "brewery_id")) or _text_value(
        meta.get("brewery_id")
    )
    brewery_name = _text_value(_row_field(row, "brewery_id.name"))
    city = _text_value(_row_field(row, "brewery_id.city")) or _text_value(card.get("city"))
    state = _text_value(_row_field(row, "brewery_id.state")) or _text_value(
        card.get("state")
    )
    country = _text_value(_row_field(row, "brewery_id.country")) or _text_value(
        card.get("country")
    )
    if not brewery_name:
        brewery_name = _text_value(card.get("brewery")) or _pretty_label(brewery_key)
    if brewery_name:
        card["brewery"] = brewery_name
    card["city"] = city
    card["state"] = state
    card["country"] = country
    if not card.get("id"):
        card["id"] = _text_value(item.get("id") or row.get("id") or row.get("node_id"))
    return {
        "beer": card,
        "brewery": {
            "id": brewery_key,
            "name": brewery_name,
            "city": city,
            "state": state,
            "country": country,
        },
    }


async def _read_beer(item_id: str) -> dict[str, Any]:
    """Direct get of one beer, then the brewery fields on its brewery_id."""
    ident = _public_node_id(item_id)
    rt = _runtime()
    try:
        got = await _get_included(rt, [ident])
    except ZeusClientError as exc:
        raise HTTPException(
            status_code=502,
            detail={"error": exc.public_message or str(exc)},
        ) from exc
    if not getattr(got, "ok", False):
        raise HTTPException(
            status_code=502,
            detail={
                "error": getattr(got, "error", None) or "get failed",
                "req_ids": _verb_req_ids(got),
            },
        )
    item = _row_for_id(_result_rows(got), ident)
    if not isinstance(item, dict):
        raise HTTPException(status_code=404, detail="not found")
    projected: dict[str, Any] | None = None
    proj = None
    try:
        proj = await rt.data.verb(
            "project",
            {"ids": [ident], "fields": list(_BEER_DETAIL_FIELDS)},
        )
    except ZeusClientError:
        proj = None
    projected_ok = proj is not None and getattr(proj, "ok", False)
    if projected_ok:
        projected = _row_for_id(_result_rows(proj), ident)
    detail = _beer_and_brewery(item, projected)
    if not detail["beer"].get("name"):
        raise HTTPException(status_code=404, detail="not found")
    req_ids = _verb_req_ids(got)
    path = ["get"]
    if projected_ok and proj is not None:
        path.append("project")
        for req_id in _verb_req_ids(proj):
            if req_id not in req_ids:
                req_ids.append(req_id)
    logger.info("beer.detail id=%s path=%s", ident, ",".join(path))
    return {
        "ok": True,
        "item": detail["beer"],
        "beer": detail["beer"],
        "brewery": detail["brewery"],
        "path": path,
        "req_ids": req_ids,
    }


def _row_node_id(row: dict[str, Any]) -> str:
    """An ``n_`` id on a find row, including one nested under ``node``."""
    for key in ("id", "node_id"):
        ident = _text_value(row.get(key))
        if ident.startswith("n_"):
            return ident
    node = row.get("node")
    if isinstance(node, dict):
        for key in ("id", "node_id"):
            ident = _text_value(node.get(key))
            if ident.startswith("n_"):
                return ident
    return ""


async def _get_included(rt: ZeusRuntime, ids: list[str]) -> Any:
    """Direct get of node bodies. One retry when the first result is empty."""
    last_error: ZeusClientError | None = None
    last: Any = None
    for _attempt in range(2):
        try:
            got = await rt.data.get({"ids": ids, "include": ["body"]})
        except ZeusClientError as exc:
            last_error = exc
            continue
        last = got
        if getattr(got, "ok", False) and _result_rows(got):
            return got
    if last is None and last_error is not None:
        raise last_error
    return last


async def _read_brewery(item_id: str) -> dict[str, Any]:
    """Direct get of one brewery. Snippet fields stay on the card.

    A non-``n_`` id stays on the search route. ``/api/brewery/moortgat``
    still asks Zeus to get that brewery by the search message.
    """
    ident = _public_node_id(item_id)
    rt = _runtime()
    try:
        got = await _get_included(rt, [ident])
    except ZeusClientError as exc:
        raise HTTPException(
            status_code=502,
            detail={"error": exc.public_message or str(exc)},
        ) from exc
    if not getattr(got, "ok", False):
        raise HTTPException(
            status_code=502,
            detail={
                "error": getattr(got, "error", None) or "get failed",
                "req_ids": _verb_req_ids(got),
            },
        )
    item = _row_for_id(_result_rows(got), ident)
    if not isinstance(item, dict):
        raise HTTPException(status_code=404, detail="not found")
    card = _catalog_card(item)
    if card is None or not card.get("name"):
        raise HTTPException(status_code=404, detail="not found")
    card["type"] = "Brewery"
    logger.info("brewery.detail id=%s", ident)
    return {
        "ok": True,
        "item": card,
        "path": ["get"],
        "req_ids": _verb_req_ids(got),
    }


async def _brewery_id_for_key(doc_key: str) -> dict[str, Any]:
    """Zeus node id for a brewery source key.

    ``project`` accepts that key in ``ids``. ``get`` does not. The beer sheet
    uses the id to open the brewery the same way a brewery tile does.
    """
    key = _public_doc_key(doc_key)
    if not key:
        raise HTTPException(status_code=404, detail="not found")
    rt = _runtime()
    try:
        proj = await rt.data.verb("project", {"ids": [key], "fields": ["name"]})
    except ZeusClientError as exc:
        raise HTTPException(
            status_code=502,
            detail={"error": exc.public_message or str(exc)},
        ) from exc
    if not getattr(proj, "ok", False):
        raise HTTPException(
            status_code=502,
            detail={
                "error": getattr(proj, "error", None) or "project failed",
                "req_ids": _verb_req_ids(proj),
            },
        )
    row = next((item for item in _result_rows(proj) if _row_node_id(item)), None)
    node_id = _row_node_id(row or {})
    if not node_id:
        raise HTTPException(status_code=404, detail="not found")
    logger.info("brewery.key doc_key=%s id=%s", key, node_id)
    return {
        "ok": True,
        "id": node_id,
        "doc_key": _text_value((row or {}).get("doc_key")) or key,
        "name": _text_value((row or {}).get("name")),
        "path": ["project"],
        "req_ids": _verb_req_ids(proj),
    }


def _brewery_beers_payload(
    brewery: dict[str, Any],
    items: list[dict[str, Any]],
    req_ids: list[str],
    path: list[str],
) -> dict[str, Any]:
    name = _text_value(brewery.get("name"))
    title = f"Beers from {name}" if name else "Beers"
    return {
        "ok": True,
        "items": items,
        "cards": items,
        "entity": "Beer",
        "title": title,
        "brewery": {
            "id": _text_value(brewery.get("id")),
            "name": name,
            "city": _text_value(brewery.get("city")),
            "state": _text_value(brewery.get("state")),
            "country": _text_value(brewery.get("country")),
            "doc_key": _text_value(brewery.get("doc_key")),
        },
        "lede": "",
        "answer": "",
        "paged": False,
        "path": path,
        "req_ids": req_ids,
        "empty_message": "" if items else "No beers from this brewery.",
    }


async def _beers_for_brewery(
    item_id: str,
    *,
    limit: int,
    doc_key: str = "",
    brewery_name: str = "",
) -> dict[str, Any]:
    """Beers whose brewery_id is this brewery's source key."""
    cap = max(1, min(int(limit or PAGE_CAP), PAGE_CAP))
    ident = (item_id or "").strip()
    hinted = _public_doc_key(doc_key)
    label = " ".join((brewery_name or "").split())[:180]
    brewery: dict[str, Any] = {}
    req_ids: list[str] = []
    path = ["find"]
    if ident.startswith("n_"):
        detail: dict[str, Any] | None
        try:
            detail = await _read_brewery(ident)
        except HTTPException as exc:
            if exc.status_code != 404 or not hinted:
                raise
            detail = None
        if detail is not None:
            brewery = detail["item"] if isinstance(detail.get("item"), dict) else {}
            for req_id in detail.get("req_ids") or []:
                if req_id not in req_ids:
                    req_ids.append(req_id)
            path = ["get", "find"]
            doc_key = _public_doc_key(_text_value(brewery.get("doc_key"))) or hinted
        else:
            brewery = {
                "id": ident,
                "doc_key": hinted,
                "name": label or _pretty_label(hinted),
            }
            doc_key = hinted
    else:
        doc_key = _public_doc_key(ident) or hinted
        if doc_key:
            brewery = {
                "doc_key": doc_key,
                "name": label or _pretty_label(doc_key),
            }
    if label and not _text_value(brewery.get("name")):
        brewery["name"] = label
    if not doc_key:
        return _brewery_beers_payload(
            brewery, [], req_ids, ["get"] if ident.startswith("n_") else []
        )

    rt = _runtime()
    try:
        found = await rt.data.find(
            {
                "entity_type": "Beer",
                "return": "rows",
                "where": {"brewery_id": doc_key},
                "limit": cap,
            }
        )
    except ZeusClientError as exc:
        raise HTTPException(
            status_code=502,
            detail={"error": exc.public_message or str(exc)},
        ) from exc
    if not getattr(found, "ok", False):
        raise HTTPException(
            status_code=502,
            detail={
                "error": getattr(found, "error", None) or "find failed",
                "req_ids": _verb_req_ids(found),
            },
        )
    for req_id in _verb_req_ids(found):
        if req_id not in req_ids:
            req_ids.append(req_id)
    found_body = _verb_result(found)
    raw_items = found_body.get("items") if isinstance(found_body.get("items"), list) else []
    ids: list[str] = []
    thin: list[dict[str, Any]] = []
    for row in raw_items:
        if not isinstance(row, dict):
            continue
        node_id = _row_node_id(row)
        if node_id and node_id not in ids:
            ids.append(node_id)
        card = _catalog_card(row)
        if card is None and isinstance(row.get("node"), dict):
            card = _catalog_card(row["node"])
        if card is not None:
            thin.append(card)
    items: list[dict[str, Any]] = []
    if ids:
        try:
            got = await _get_included(rt, ids[:cap])
        except ZeusClientError:
            got = None
        if got is not None and getattr(got, "ok", False):
            if "get" not in path:
                path.append("get")
            for req_id in _verb_req_ids(got):
                if req_id not in req_ids:
                    req_ids.append(req_id)
            by_id = {
                str(row.get("id")): row
                for row in (_verb_result(got).get("items") or [])
                if isinstance(row, dict) and row.get("id")
            }
            for node_id in ids:
                row = by_id.get(node_id)
                card = _catalog_card(row) if isinstance(row, dict) else None
                if card is not None:
                    items.append(card)
    if not items:
        items = thin[:cap]
    if items and any(card.get("name") and not card.get("style") for card in items):
        project_ids = [
            str(card.get("id"))
            for card in items
            if str(card.get("id") or "").startswith("n_")
        ][:cap]
        proj = None
        if project_ids:
            try:
                proj = await rt.data.verb(
                    "project",
                    {"ids": project_ids, "fields": list(_BEER_DETAIL_FIELDS)},
                )
            except ZeusClientError:
                proj = None
        if proj is not None and getattr(proj, "ok", False):
            if "project" not in path:
                path.append("project")
            for req_id in _verb_req_ids(proj):
                if req_id not in req_ids:
                    req_ids.append(req_id)
            projected = [
                card
                for row in _result_rows(proj)
                if (card := _card_from_project_row(row)) is not None
            ]
            if projected:
                items = _overlay_cards(items, projected)
    name = _text_value(brewery.get("name"))
    for card in items:
        card["type"] = "Beer"
        if name:
            card["brewery"] = name
        for key in ("city", "state", "country"):
            if brewery.get(key) and not card.get(key):
                card[key] = brewery[key]
    items.sort(key=lambda card: _text_value(card.get("name")).casefold())
    return _brewery_beers_payload(brewery, items, req_ids, path)


def _verb_req_ids(result: Any) -> list[str]:
    found: list[str] = []
    for item in getattr(result, "req_ids", ()) or ():
        text = str(item or "").strip()
        if text and text not in found:
            found.append(text)
    one = str(getattr(result, "req_id", "") or "").strip()
    if one and one not in found:
        found.append(one)
    return found


def _exact_total(result: dict[str, Any]) -> int | None:
    '''Live count only. An approximate entity total is not a page count.'''
    if result.get("approximate") is True:
        return None
    return list_total(result.get("total_count"))


def _blank_list_page(entity: str, cap: int, offset: int) -> dict[str, Any]:
    '''Later page when find ignores offset. Do not repeat page 1 ids.'''
    noun = "breweries" if entity == "Brewery" else "beers"
    lede = "No " + noun + " on this page."
    return {
        "ok": True,
        "paged": True,
        "items": [],
        "cards": [],
        "limit": cap,
        "offset": offset,
        "total": None,
        "pages": None,
        "paging": False,
        "truncated": False,
        "range_label": "0 shown",
        "entity": entity,
        "lede": lede,
        "answer": lede,
        "path": ["find"],
        "req_ids": [],
    }


async def _run_list(entity: str, *, limit: int, offset: int) -> dict[str, Any]:
    '''One catalog page via Direct find, then get.

    The displayed find omits offset. A second find sends offset only to
    probe whether page 2 ids differ. Next stays hidden when they match.
    '''
    global _list_checked, _offset_honored
    cap = max(1, min(int(limit or 24), PAGE_CAP))
    requested = max(0, int(offset or 0))
    now = time.time()
    if _list_checked and not _offset_honored and requested > 0:
        return _blank_list_page(entity, cap, requested)
    if _list_checked:
        skip_guess = requested if _offset_honored else 0
        ttl = _list_cache_ttl()
        key = json.dumps({"list": entity, "limit": cap, "offset": skip_guess}, sort_keys=True)
        if ttl > 0:
            hit = _cache.get(key)
            if hit is not None and now - hit[0] <= ttl:
                return hit[1]
            if hit is not None:
                _cache.pop(key, None)

    rt = _runtime()
    try:
        counted = await rt.data.find({
            "entity_type": entity,
            "return": "count",
            "exact": True,
        })
        page1 = await rt.data.find(catalog_find_body(entity, cap))
    except ZeusClientError as exc:
        raise HTTPException(
            status_code=502,
            detail={"error": exc.public_message or str(exc)},
        ) from exc
    if not getattr(page1, "ok", False):
        raise HTTPException(
            status_code=502,
            detail={"error": getattr(page1, "error", None) or "find failed", "req_ids": _verb_req_ids(page1)},
        )
    probe = None
    try:
        probe = await rt.data.find(catalog_find_body(entity, cap, offset=cap))
    except ZeusClientError:
        probe = None
    page1_body = _verb_result(page1)
    page1_items = page1_body.get("items") if isinstance(page1_body.get("items"), list) else []
    probe_items: list[Any] = []
    if probe is not None and getattr(probe, "ok", False):
        probe_body = _verb_result(probe)
        if isinstance(probe_body.get("items"), list):
            probe_items = probe_body["items"]
    paging = offset_page_differs(row_identities(page1_items), row_identities(probe_items))
    if not paging and requested > 0:
        _list_checked = True
        _offset_honored = False
        return _blank_list_page(entity, cap, requested)
    skip = requested if paging else 0
    found = page1
    if paging and skip:
        try:
            found = await rt.data.find(catalog_find_body(entity, cap, offset=skip))
        except ZeusClientError as exc:
            raise HTTPException(
                status_code=502,
                detail={"error": exc.public_message or str(exc)},
            ) from exc
        if not getattr(found, "ok", False):
            raise HTTPException(
                status_code=502,
                detail={"error": getattr(found, "error", None) or "find failed", "req_ids": _verb_req_ids(found)},
            )

    found_body = _verb_result(found)
    total = _exact_total(_verb_result(counted)) if getattr(counted, "ok", False) else None
    raw_items = found_body.get("items") if isinstance(found_body.get("items"), list) else []
    ids: list[str] = []
    thin: list[dict[str, Any]] = []
    for row in raw_items:
        if not isinstance(row, dict):
            continue
        ident = str(row.get("id") or "")
        if ident.startswith("n_") and ident not in ids:
            ids.append(ident)
        card = _catalog_card(row)
        if card is not None:
            thin.append(card)

    items: list[dict[str, Any]] = []
    got_ok = False
    if ids:
        try:
            got = await rt.data.get({"ids": ids[:PAGE_CAP], "include": ["body"]})
        except ZeusClientError:
            got = None
        if got is not None and getattr(got, "ok", False):
            got_ok = True
            by_id = {
                str(row.get("id")): row
                for row in (_verb_result(got).get("items") or [])
                if isinstance(row, dict) and row.get("id")
            }
            for ident in ids:
                row = by_id.get(ident)
                card = _catalog_card(row) if isinstance(row, dict) else None
                if card is not None:
                    items.append(card)
    if not items:
        items = thin
    for card in items:
        if not _entity_kind(card.get("type")):
            card["type"] = entity

    returned = len(items)
    if not paging or returned == 0:
        truncated = False
    elif total is not None:
        truncated = skip + returned < total
    else:
        truncated = returned >= cap
    pages = (max(1, (total + cap - 1) // cap) if total else (1 if returned == 0 else None))
    noun = "breweries" if entity == "Brewery" else "beers"
    label = list_range_label(count=returned, total=total, offset=skip)
    start = skip + 1
    end = skip + returned
    if returned and total is None:
        lede = f"Showing {noun} {start}–{end}."
    elif returned:
        lede = f"Showing {noun} {start}–{end} of {total}."
    else:
        lede = "No " + noun + " on this page."
    req_ids = _verb_req_ids(found)
    if got_ok:
        req_ids.extend(item for item in _verb_req_ids(got) if item not in req_ids)
    payload = {
        "ok": True,
        "paged": True,
        "items": items,
        "cards": items,
        "limit": cap,
        "offset": skip,
        "total": total,
        "pages": pages,
        "paging": paging,
        "truncated": truncated,
        "range_label": label,
        "entity": entity,
        "lede": lede,
        "answer": lede,
        "path": ["find", "get"] if got_ok else ["find"],
        "req_ids": req_ids,
    }
    first_check = not _list_checked
    _list_checked = True
    _offset_honored = paging
    if not first_check:
        store_ttl = _list_cache_ttl()
        store_key = json.dumps({"list": entity, "limit": cap, "offset": skip}, sort_keys=True)
        if store_ttl > 0:
            _cache[store_key] = (now, payload)
    return payload


def _hops_force_closed(result: Any) -> bool:
    '''True when a hop was refused for the shared session round cap.'''
    debug = getattr(result, "debug", None)
    for hop in getattr(debug, "hops", None) or ():
        if not isinstance(hop, dict):
            continue
        if _force_closed(str(hop.get("error") or "")):
            return True
        if _force_closed(str(hop.get("result_json") or "")):
            return True
    return False


def _pour_enabled() -> bool:
    '''True when this app process has an LLM key after load_dotenv.'''
    for name in ("LLM_API_KEY", "XAI_API_KEY", "OPENAI_API_KEY"):
        if (os.environ.get(name) or "").strip():
            return True
    return False


def _pour_reason() -> str:
    if _pour_enabled():
        return ""
    return "Pour is off until LLM_API_KEY, XAI_API_KEY, or OPENAI_API_KEY is set in .env."


def _search_slot(message: str, limit: int, *, pour: bool) -> tuple[str, int, float, float]:
    '''Cache slot for one question. Pour entries include the inspector body, so they
    do not share a key with detail-route cards.'''
    cap = max(1, min(int(limit or PAGE_CAP), PAGE_CAP))
    ttl = _cache_ttl()
    slot: dict[str, Any] = {"q": message, "limit": cap}
    if pour:
        slot["pour"] = True
    return json.dumps(slot, sort_keys=True), cap, ttl, time.time()


def _take_cached(key: str, now: float, ttl: float) -> dict[str, Any] | None:
    if ttl <= 0:
        return None
    hit = _cache.get(key)
    if hit is None:
        return None
    if now - hit[0] <= ttl:
        return hit[1]
    _cache.pop(key, None)
    return None


def _store_cached(key: str, now: float, ttl: float, payload: dict[str, Any]) -> None:
    if ttl > 0:
        _cache[key] = (now, payload)


def _reusable_hit(
    message: str, limit: int, *, rewind: bool, pour: bool
) -> tuple[dict[str, Any] | None, str, int, float, float]:
    '''Cached body for a non-rewind question, plus the slot a miss should fill.'''
    key, cap, ttl, now = _search_slot(message, limit, pour=pour)
    if message and _pour_enabled() and not rewind:
        return _take_cached(key, now, ttl), key, cap, ttl, now
    return None, key, cap, ttl, now


def _cards_need_place(cards: list[dict[str, Any]]) -> bool:
    """A get of a slim search hit has the beer, and not the brewery's city."""
    if not cards:
        return False
    return any(card.get("name") and not card.get("city") for card in cards)


def _overlay_cards(
    thin: list[dict[str, Any]], hydrated: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Keep the find rows, and fill city and description from Direct get."""
    if not hydrated:
        return thin
    if not thin:
        return hydrated
    by_id = {str(card.get("id")): card for card in hydrated if card.get("id")}
    by_name = {
        str(card.get("name") or "").casefold(): card
        for card in hydrated
        if card.get("name")
    }
    merged: list[dict[str, Any]] = []
    for card in thin:
        extra = by_id.get(str(card.get("id") or "")) or by_name.get(
            str(card.get("name") or "").casefold()
        )
        merged.append(_merge_cards(card, extra) if extra else card)
    return merged


async def _search_turn(
    message: str, *, cap: int, rewind: bool
) -> tuple[dict[str, Any], Any | None, str, Any]:
    '''One catalog turn. Returns the card payload, the turn, the chat id, and config.

    The turn is None when Pour is off or the question is empty. Those payloads
    are not cached. chat_request is omitted on purpose so AgentAPI.run_turn
    calls catalog.load_for_turn (SCOPE BRIEF + MINI-SCHEMA merge).
    '''
    if not _pour_enabled():
        reason = _pour_reason()
        return (
            {
                "ok": False,
                "items": [],
                "cards": [],
                "pour_enabled": False,
                "lede": reason,
                "answer": reason,
                "path": [],
                "req_ids": [],
            },
            None,
            "",
            None,
        )
    if not message:
        return (
            {
                "ok": True,
                "items": [],
                "cards": [],
                "lede": "",
                "answer": "",
                "path": [],
                "req_ids": [],
            },
            None,
            "",
            None,
        )

    rt = _runtime()
    cfg = rt.config
    chat_id = "beer_" + uuid.uuid4().hex[:12]
    # Load first so a missing catalog is HTTP 502 on the current client, which
    # otherwise swallows CATALOG_NOT_FOUND and answers with empty req_ids.
    # Do not pass a frozen body or base_id.
    try:
        await rt.catalog.load_for_turn(cfg.settings.mode, target=cfg.target)
        result = await rt.agent.run_turn(
            message,
            target=cfg.target,
            settings=cfg.settings,
            chat_id=chat_id,
            model=cfg.llm.model,
            enable_sessions=bool(cfg.settings.durable_sessions),
            rewind=bool(rewind),
        )
    except ZeusClientError as exc:
        raise HTTPException(
            status_code=502,
            detail={"error": exc.public_message or str(exc)},
        ) from exc

    answer = user_facing_answer(result.answer or "")
    err = result.error
    err_text = (getattr(err, "message", None) or "") if err is not None else ""
    if result.status == TurnStatus.ERROR:
        raise HTTPException(
            status_code=502,
            detail={
                "error": err_text or "agent turn failed",
                "req_ids": _req_ids(result),
            },
        )

    blobs = _turn_blobs(result)
    shaped = search_hit_state(blobs, limit=cap)
    items = list(shaped.get("items") or [])
    empty_state = shaped.get("empty_state")
    empty_message = shaped.get("empty_message") or ""
    path = _hop_path(result)
    req_ids = _req_ids(result)
    node_ids = collect_node_ids(blobs)
    if not node_ids:
        node_ids = [
            str(card.get("id"))
            for card in items
            if str(card.get("id") or "").startswith("n_")
        ]
    hydrated, get_ids = await _hydrate_node_ids(rt, node_ids, cap)
    if hydrated:
        items = _overlay_cards(items, hydrated)[:cap]
        empty_state = None
        empty_message = ""
        if "get" not in path:
            path.append("get")
        for req_id in get_ids:
            if req_id not in req_ids:
                req_ids.append(req_id)
    doc_keys = collect_doc_keys(blobs) if (not items or _cards_need_place(items)) else []
    if doc_keys:
        projected, proj_ids = await _hydrate_doc_keys(rt, doc_keys, cap)
        if projected:
            items = _overlay_cards(items, projected)[:cap] if items else projected
            empty_state = None
            empty_message = ""
            if "project" not in path:
                path.append("project")
            for req_id in proj_ids:
                if req_id not in req_ids:
                    req_ids.append(req_id)
    if not items and (
        _force_closed(answer) or _force_closed(err_text) or _hops_force_closed(result)
    ):
        raise HTTPException(
            status_code=503,
            detail={"error": "session_force_closed", "req_ids": req_ids},
        )
    kinds = []
    for card in items:
        kind = _entity_kind(card.get("type"))
        if kind and kind not in kinds:
            kinds.append(kind)
    payload = {
        "ok": True,
        "items": items,
        "cards": items,
        "lede": answer,
        "answer": answer,
        "path": path,
        "req_ids": req_ids,
        "empty_state": empty_state,
        "empty_message": empty_message,
        "status": result.status.value if hasattr(result.status, "value") else str(result.status),
    }
    if len(kinds) == 1:
        payload["entity"] = kinds[0]
    return payload, result, chat_id, cfg


async def _run_search(query: str, *, limit: int, rewind: bool = False) -> dict[str, Any]:
    '''Catalog cards for detail routes. The payload has no inspector fields.'''
    message = (query or "").strip()
    hit, key, cap, ttl, now = _reusable_hit(message, limit, rewind=rewind, pour=False)
    if hit is not None:
        return hit
    payload, result, _chat_id, _cfg = await _search_turn(message, cap=cap, rewind=rewind)
    if result is not None and not rewind and payload.get("empty_state") != "fts_doc_key_only":
        _store_cached(key, now, ttl, payload)
    return payload


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "sample": "beer"}


def _zeus_version(url: str) -> str:
    '''Public Zeus /version. Empty when the endpoint does not answer.'''
    if not url:
        return ""
    try:
        import httpx

        resp = httpx.get(url.rstrip("/") + "/version", timeout=2.0)
        resp.raise_for_status()
        payload = resp.json()
    except Exception:
        return ""
    if not isinstance(payload, dict):
        return ""
    return str(payload.get("version") or "").strip()


@app.get("/api/config")
async def api_config() -> dict[str, Any]:
    cfg = _runtime().config
    url = cfg.zeus.url or ""
    return {
        "zeus_url": url,
        "zeus_version": _zeus_version(url),
        "bucket": cfg.target.bucket,
        "scope": cfg.target.scope,
        "collection": cfg.target.collection,
        "mode": cfg.settings.mode,
        "llm_required": True,
        "pour_enabled": _pour_enabled(),
        "pour_reason": _pour_reason(),
        "page_cap": PAGE_CAP,
        "chips": [
            "Fruit Beer",
            "Pumpkin Beer",
            "Belgian and French Ale",
            "ipa",
            "porter",
            "Duvel",
        ],
    }


@app.get("/api/search")
async def api_search(
    q: str = Query("", max_length=500),
    limit: int = Query(PAGE_CAP, ge=1, le=PAGE_CAP),
    debug: str | None = Query(None),
) -> dict[str, Any]:
    '''Pour. debug=1|true|yes|on turns rewind on for this request only.'''
    rewind = debug_query_enabled(debug)
    message = (q or "").strip()
    hit, key, cap, ttl, now = _reusable_hit(message, limit, rewind=rewind, pour=True)
    if hit is not None:
        return hit
    payload, result, chat_id, cfg = await _search_turn(message, cap=cap, rewind=rewind)
    if result is not None:
        payload.update(
            inspector_envelope(
                result,
                rewind=rewind,
                chat_id=chat_id,
                target=cfg.target,
                mode=cfg.settings.mode,
                model=cfg.llm.model,
                provider=cfg.llm.provider,
            )
        )
        if not rewind and payload.get("empty_state") != "fts_doc_key_only":
            _store_cached(key, now, ttl, payload)
    return payload


@app.get("/api/beers")
async def api_beers(
    limit: int = Query(24, ge=1, le=PAGE_CAP),
    offset: int = Query(0, ge=0, le=100000),
) -> dict[str, Any]:
    return await _run_list("Beer", limit=limit, offset=offset)


@app.get("/api/breweries")
async def api_breweries(
    limit: int = Query(24, ge=1, le=PAGE_CAP),
    offset: int = Query(0, ge=0, le=100000),
) -> dict[str, Any]:
    return await _run_list("Brewery", limit=limit, offset=offset)


@app.get("/api/beer/{item_id}")
async def api_beer(item_id: str) -> dict[str, Any]:
    """Beer and its brewery. Direct get plus the brewery_id fields. No Pour."""
    return await _read_beer(item_id)


@app.get("/api/brewery/{item_id}/beers")
async def api_brewery_beers(
    item_id: str,
    limit: int = Query(PAGE_CAP, ge=1, le=PAGE_CAP),
    doc_key: str = Query("", max_length=180),
    brewery_name: str = Query("", max_length=180),
) -> dict[str, Any]:
    """Beers brewed at this brewery. Direct find on brewery_id. No Pour."""
    return await _beers_for_brewery(
        item_id, limit=limit, doc_key=doc_key, brewery_name=brewery_name
    )


@app.get("/api/brewery/key/{doc_key}")
async def api_brewery_key(doc_key: str) -> dict[str, Any]:
    """Resolve a brewery source key to its ``n_`` id. No Pour."""
    return await _brewery_id_for_key(doc_key)


@app.get("/api/brewery/{item_id}")
async def api_brewery(item_id: str) -> dict[str, Any]:
    if (item_id or "").strip().startswith("n_"):
        return await _read_brewery(item_id)
    out = await _run_search("Get the brewery with id " + item_id, limit=1)
    if not out.get("items"):
        raise HTTPException(status_code=404, detail="not found")
    out["item"] = out["items"][0]
    return out


@app.get("/")
@app.get("/search")
async def index() -> FileResponse:
    index_path = _static / "index.html"
    if not index_path.is_file():
        raise HTTPException(status_code=500, detail="static/index.html missing")
    # no-transform keeps Cloudflare from injecting a second analytics beacon.
    return FileResponse(
        index_path,
        headers={"Cache-Control": "public, max-age=0, must-revalidate, no-transform"},
    )


def main() -> None:
    import uvicorn

    host = os.environ.get("HOST", "127.0.0.1")
    uvicorn.run("main:app", host=host, port=PORT, reload=False)


if __name__ == "__main__":
    main()
