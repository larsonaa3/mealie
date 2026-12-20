# /// script
# requires-python = ">=3.10"
# dependencies = ["requests>=2.31"]
# ///
"""
Import recipes from an Airtable CSV export into Mealie.

    uv run airtable_import.py Recipes.csv --url http://localhost:9925 --token <API token> --dry-run
    uv run airtable_import.py Recipes.csv --url http://localhost:9925 --token <API token>

Get an API token in Mealie under Profile -> API Tokens. The token can also be passed with the
MEALIE_TOKEN environment variable so it stays out of your shell history.

Column mapping (Airtable -> Mealie):
    Recipe            -> name
    instructions      -> ingredients + steps (split automatically; the original text is kept as a note)
    Photo             -> first photo is the recipe image; every photo is also attached as an asset
    Base Ingredients  -> tags
    Recipe Type       -> category
    Tried (checked)   -> "Tried" tag
    Quantity          -> servings / yield
    Cook Time         -> cook time
    Link              -> original URL
    Notes             -> note

Recipes whose name already exists in Mealie are skipped, so it's safe to run more than once.

Rows with no recipe text (just a screenshot and/or a video link) are created with only the name,
link and photo, unless you pass --ai: then Mealie's "Import with AI" (your Ollama model) reads the
recipe from the photos, and from the video if an audio provider is set up. --ai-all sends every
row through AI instead of the built-in ingredient/step splitter.
"""

from __future__ import annotations

import argparse
import csv
import mimetypes
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import requests

# ---------------------------------------------------------------------------
# CSV parsing


@dataclass
class Photo:
    filename: str
    url: str


@dataclass
class AirtableRow:
    name: str
    text: str
    photos: list[Photo]
    base_ingredients: list[str]
    recipe_type: str
    tried: bool
    quantity: str
    cook_time: str
    link: str
    notes: str


PHOTO_RE = re.compile(r"\s*(.+?)\s+\((https?://[^)\s]+)\)\s*(?:,|$)")
INVISIBLE_RE = re.compile(r"[\ufeff\u200b\u200c\u200d\u2060]")


def clean(value: str | None) -> str:
    return INVISIBLE_RE.sub("", value or "").strip()


def parse_photos(value: str) -> list[Photo]:
    return [Photo(m.group(1).strip(), m.group(2)) for m in PHOTO_RE.finditer(value or "")]


def read_csv(path: str) -> list[AirtableRow]:
    # utf-8-sig strips the byte-order mark Airtable puts at the start of exports
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        rows = []
        for raw in reader:

            def get(col: str, raw: dict[str, str | None] = raw) -> str:
                return clean(raw.get(col))

            name = get("Recipe")
            if not name:
                continue
            rows.append(
                AirtableRow(
                    name=name,
                    text=(raw.get("instructions") or "").strip(),
                    photos=parse_photos(raw.get("Photo") or ""),
                    base_ingredients=[t.strip() for t in get("Base Ingredients").split(",") if t.strip()],
                    recipe_type=get("Recipe Type"),
                    tried=get("Tried").lower() in ("checked", "true", "yes", "1"),
                    quantity=get("Quantity"),
                    cook_time=get("Cook Time"),
                    link=get("Link"),
                    notes=clean(raw.get("Notes")),
                )
            )
    return rows


# ---------------------------------------------------------------------------
# Splitting free-form recipe text into ingredients and steps


@dataclass
class ParsedRecipe:
    ingredients: list[dict[str, Any]] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)


# Lines that switch between the ingredient list and the method. "Recipe" is neutral: people use it
# for both ("RECIPE: 150g ice ..." vs "RECIPE: 1. In a medium bowl ...").
INGREDIENT_HEADERS = {"ingredients", "ingredient", "ingredient list"}
STEP_HEADERS = {"instructions", "instruction", "method", "directions", "steps", "preparation"}
NEUTRAL_HEADERS = {"recipe"}
STEP_TITLE_WORDS = ("method", "instruction", "direction", "step", "storage", "heating", "reheat", "assembly")

NUMBER_BULLET = r"\d+\s*[.)]\)?(?=\s)|\d\ufe0f?\u20e3"
BULLET_RE = re.compile(rf"^(?:'?[-*•·▪◦]+|{NUMBER_BULLET})\s*")
STEP_NUMBER_RE = re.compile(rf"^(?:{NUMBER_BULLET})")
QUANTITY_RE = re.compile(r"^(?:[\d½⅓⅔¼¾⅛]|a\s|an\s|one\s|two\s|three\s|pinch|dash|handful)", re.IGNORECASE)
UNIT_RE = re.compile(
    r"\b(?:cups?|c\.|tbsps?|tablespoons?|tsps?|teaspoons?|oz|ounces?|lbs?|pounds?|g|grams?|kg|ml|l|"
    r"liters?|cloves?|cans?|packages?|slices?|pinch|stalks?|knob|sprigs?|bunch|to taste)\b",
    re.IGNORECASE,
)
COOKING_VERBS = (
    "add", "allow", "allocate", "bake", "beat", "blend", "boil", "bring", "brown", "brush", "chill", "chop",
    "combine", "cook", "cool", "cover", "cut", "dice", "dip", "drain", "drizzle", "flatten", "flip", "fold", "fry",
    "garnish", "grate", "grill", "heat", "knead", "let", "line", "marinate", "melt", "microwave", "mix", "peel",
    "place", "pour", "preheat", "pre-heat", "put", "reduce", "refrigerate", "remove", "repeat", "return", "roll",
    "roast", "saute", "sauté", "scrape", "season", "serve", "simmer", "slice", "spoon", "spray", "spread",
    "sprinkle", "stir", "store", "strain", "thread", "toss", "transfer", "whisk",
)  # fmt: skip
VERB_RE = re.compile(rf"^(?:{'|'.join(map(re.escape, COOKING_VERBS))})\b", re.IGNORECASE)


def unbullet(line: str) -> str:
    return BULLET_RE.sub("", line).strip()


def normalize_header(line: str) -> str:
    return re.sub(r"[^a-z ]", "", line.lower()).strip()


def is_header(line: str) -> bool:
    return normalize_header(line) in INGREDIENT_HEADERS | STEP_HEADERS | NEUTRAL_HEADERS


def is_colon_title(line: str) -> bool:
    """Short lines ending in a colon, like 'Homemade Ranch:' or '1: Break up the canned tomatoes:'."""
    text = unbullet(line)
    return text.endswith(":") and len(text) <= 60


def strong_step(line: str) -> bool:
    text = unbullet(line)
    if STEP_NUMBER_RE.match(line) or VERB_RE.match(text):
        return True
    if len(text) > 100 and not starts_with_amount(text):
        return True
    return text.endswith((".", "!")) and len(text) > 35 and not QUANTITY_RE.match(text)


def strong_ingredient(line: str) -> bool:
    text = unbullet(line)
    if text.endswith((":", ".")) or len(text) > 150:
        return False
    return starts_with_amount(text) or bool(UNIT_RE.match(text) or (QUANTITY_RE.match(text) and len(text) <= 80))


def starts_with_amount(text: str) -> bool:
    """'1/4 tsp ...', '640g / 1.4lb ...', '2 cloves ...'"""
    return bool(QUANTITY_RE.match(text) and UNIT_RE.search(text[:20]))


def is_bare_title(line: str, prev_line: str | None, next_line: str | None, at_start: bool) -> bool:
    """
    An unlabeled section name like 'Korean Glaze' directly above a list of ingredients. Only at the
    start, after a step, or between bulleted lists, so a plain ingredient like 'Salt + Pepper' isn't
    mistaken for one.
    """
    if not next_line or BULLET_RE.match(line) or len(line) > 40 or line.endswith((".", "!", ",")):
        return False
    if not (at_start or (prev_line and BULLET_RE.match(prev_line))):
        return False
    if QUANTITY_RE.match(line) or VERB_RE.match(line):
        return False
    return bool(BULLET_RE.match(next_line) or strong_ingredient(next_line) or (at_start and is_header(next_line)))


def split_recipe_text(text: str) -> ParsedRecipe:
    """
    Best-effort split of free-form text into ingredients and steps. Headers ("INGREDIENTS",
    "Method") are followed when present; otherwise each line is judged on its own, and a line
    with no clear signal takes the kind of the line before it.
    """
    parsed = ParsedRecipe()
    lines = [line for line in (clean(raw) for raw in text.splitlines()) if line]
    explicit_steps = False  # under an "Instructions"/"Method" header: everything is a step
    last_kind = "ingredients"
    pending_title: str | None = None

    for i, line in enumerate(lines):
        next_line = lines[i + 1] if i + 1 < len(lines) else None
        header = normalize_header(line)

        if header in INGREDIENT_HEADERS | NEUTRAL_HEADERS:
            explicit_steps, last_kind = False, "ingredients"
            continue
        if header in STEP_HEADERS:
            explicit_steps, last_kind, pending_title = True, "steps", None
            continue

        if not explicit_steps:
            title = None
            if is_colon_title(line):
                title = unbullet(line).rstrip(":").strip()
            elif is_bare_title(
                line,
                lines[i - 1] if i else None,
                next_line,
                at_start=not (parsed.ingredients or parsed.steps) or last_kind == "steps",
            ):
                title = line
            if title:
                pending_title = title
                lowered = title.lower()
                is_method = any(w in lowered for w in STEP_TITLE_WORDS) and "ingredient" not in lowered
                last_kind = "steps" if is_method else "ingredients"
                continue

        if explicit_steps:
            kind = "steps"
        elif strong_step(line):
            kind = "steps"
        elif strong_ingredient(line):
            kind = "ingredients"
        else:
            kind = last_kind
        last_kind = kind

        if kind == "ingredients":
            parsed.ingredients.append({"note": unbullet(line), "originalText": line, "title": pending_title})
        else:
            step_text = unbullet(line)
            prev = parsed.steps[-1] if parsed.steps else None
            # Short lines after a step ending in ':' ("Add:", "salt", "black pepper") belong to it
            if prev and pending_title is None and len(step_text) <= 30 and not step_text.endswith("."):
                if prev["text"].endswith(":") or prev.get("_list"):
                    sep = " " if prev["text"].endswith(":") else ", "
                    prev["text"] = f"{prev['text']}{sep}{step_text}"
                    prev["_list"] = True
                    continue
            parsed.steps.append({"text": step_text, "title": pending_title or ""})
        pending_title = None

    for step in parsed.steps:
        step.pop("_list", None)
    return parsed


# ---------------------------------------------------------------------------
# Field mapping


def parse_quantity(value: str) -> dict[str, Any]:
    """'4 servings' / 'Serves 4' -> servings; '11 mini waffles' -> yield; anything else -> yield text."""
    if not value:
        return {}
    servings = re.fullmatch(r"(?:serves\s*)?(\d+(?:\.\d+)?)(?:\s*(?:servings?|portions?|people))?", value, re.I)
    if servings:
        return {"recipeServings": float(servings.group(1))}
    amount = re.fullmatch(r"(\d+(?:\.\d+)?)\s+(.+)", value)
    if amount:
        return {"recipeYieldQuantity": float(amount.group(1)), "recipeYield": amount.group(2)}
    return {"recipeYield": value}


def photo_link_expiry(photos: list[Photo]) -> datetime | None:
    """Airtable attachment URLs embed their expiry (ms since epoch) in the path."""
    for photo in photos:
        for part in urlparse(photo.url).path.split("/"):
            if part.isdigit() and len(part) == 13:
                return datetime.fromtimestamp(int(part) / 1000, tz=timezone.utc)
    return None


# ---------------------------------------------------------------------------
# Mealie API


class Mealie:
    def __init__(self, base_url: str, token: str, timeout: int = 30) -> None:
        self.base = base_url.rstrip("/") + "/api"
        self.timeout = timeout
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Bearer {token}"
        self._organizers: dict[tuple[str, str], dict[str, Any]] = {}

    def _req(self, method: str, path: str, timeout: int | None = None, **kw: Any) -> requests.Response:
        r = self.s.request(method, self.base + path, timeout=timeout or self.timeout, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
        return r

    def check(self) -> dict[str, Any]:
        return self._req("GET", "/users/self").json()

    def recipe_exists(self, name: str) -> bool:
        escaped = name.replace("\\", "\\\\").replace('"', '\\"')
        r = self._req("GET", "/recipes", params={"queryFilter": f'name = "{escaped}"', "perPage": 1})
        return r.json().get("total", 0) > 0

    def organizer(self, kind: str, name: str) -> dict[str, Any]:
        """Find a tag/category by name (case-insensitive), creating it if needed."""
        key = (kind, name.lower())
        if key in self._organizers:
            return self._organizers[key]
        r = self._req("GET", f"/organizers/{kind}", params={"search": name, "perPage": 50})
        match = next((i for i in r.json()["items"] if i["name"].lower() == name.lower()), None)
        if not match:
            match = self._req("POST", f"/organizers/{kind}", json={"name": name}).json()
        org = {"id": match["id"], "name": match["name"], "slug": match["slug"], "groupId": match["groupId"]}
        self._organizers[key] = org
        return org

    def create(self, name: str) -> str:
        return self._req("POST", "/recipes", json={"name": name}).json()

    def create_with_ai(
        self, content: str | None, url: str | None, images: list[tuple[str, bytes]], ai_timeout: int
    ) -> str:
        files = [("images", (fn, data, mimetypes.guess_type(fn)[0] or "image/png")) for fn, data in images]
        data = {k: v for k, v in (("content", content), ("url", url)) if v}
        return self._req("POST", "/recipes/create/ai", timeout=ai_timeout, data=data, files=files or None).json()

    def get(self, slug: str) -> dict[str, Any]:
        return self._req("GET", f"/recipes/{slug}").json()

    def patch(self, slug: str, data: dict[str, Any]) -> dict[str, Any]:
        return self._req("PATCH", f"/recipes/{slug}", json=data).json()

    def set_image(self, slug: str, filename: str, data: bytes) -> None:
        ext = filename.rsplit(".", 1)[-1].lower()
        self._req("PUT", f"/recipes/{slug}/image", files={"image": (filename, data)}, data={"extension": ext})

    def add_asset(self, slug: str, filename: str, data: bytes) -> None:
        stem, _, ext = filename.rpartition(".")
        self._req(
            "POST",
            f"/recipes/{slug}/assets",
            files={"file": (filename, data)},
            data={"name": stem or filename, "icon": "mdi-file-image", "extension": ext.lower()},
        )


def download(url: str) -> bytes:
    r = requests.get(url, timeout=60)
    r.raise_for_status()
    return r.content


# ---------------------------------------------------------------------------
# Import


def build_patch(row: AirtableRow, mealie: Mealie | None, include_body: bool) -> dict[str, Any]:
    data: dict[str, Any] = {"name": row.name}
    if row.link:
        data["orgURL"] = row.link
    if row.cook_time:
        data["performTime"] = row.cook_time
    data.update(parse_quantity(row.quantity))

    notes = []
    if row.notes:
        notes.append({"title": "Notes", "text": row.notes})

    if include_body and row.text:
        parsed = split_recipe_text(row.text)
        data["recipeIngredient"] = parsed.ingredients
        data["recipeInstructions"] = parsed.steps
        notes.append({"title": "Original text (from Airtable)", "text": row.text})
    data["notes"] = notes

    # "canned Tomatoes" -> "Canned Tomatoes"; Mealie matches existing tags case-insensitively anyway
    tag_names = list(dict.fromkeys(" ".join(w[:1].upper() + w[1:] for w in t.split()) for t in row.base_ingredients))
    if row.tried:
        tag_names.append("Tried")
    if mealie:
        data["tags"] = [mealie.organizer("tags", t) for t in tag_names]
        data["recipeCategory"] = [mealie.organizer("categories", row.recipe_type)] if row.recipe_type else []
    else:
        data["tags"] = tag_names
        data["recipeCategory"] = [row.recipe_type] if row.recipe_type else []
    return data


def print_preview(row: AirtableRow, data: dict[str, Any], ai: str) -> None:
    print(f"\n=== {row.name}")
    for key in ("orgURL", "recipeServings", "recipeYieldQuantity", "recipeYield", "performTime"):
        if key in data:
            print(f"  {key}: {data[key]}")
    print(f"  category: {data['recipeCategory']}  tags: {data['tags']}")
    print(f"  photos: {[p.filename for p in row.photos]}")
    if wants_ai(row, ai):
        sources = (
            "text"
            if row.text
            else " + ".join(x for x in ("photos" if row.photos else "", "link" if row.link else "") if x)
        )
        print(f"  body: via Import with AI (from {sources})")
        return
    if not row.text:
        print("  body: (no recipe text in Airtable; use --ai to read it from the photo/video)")
        return
    for ing in data.get("recipeIngredient", []):
        title = f"[{ing['title']}] " if ing["title"] else ""
        print(f"  - {title}{ing['note']}")
    for i, step in enumerate(data.get("recipeInstructions", []), 1):
        title = f"[{step['title']}] " if step["title"] else ""
        print(f"  {i}. {title}{step['text'][:110]}{'…' if len(step['text']) > 110 else ''}")


def wants_ai(row: AirtableRow, ai: str) -> bool:
    if ai == "all":
        return True
    return ai == "empty" and not row.text and bool(row.photos or row.link)


def import_row(row: AirtableRow, mealie: Mealie, ai: str, ai_timeout: int) -> str:
    photos: list[tuple[str, bytes]] = []
    for p in row.photos:
        try:
            photos.append((p.filename, download(p.url)))
        except requests.RequestException as e:
            print(f"    ! could not download photo {p.filename}: {e}")

    slug = None
    if wants_ai(row, ai):
        try:
            if row.text:
                # The text is the recipe; photos and the video would only repeat it, slowly
                slug = mealie.create_with_ai(f"{row.name}\n\n{row.text}", None, [], ai_timeout)
            else:
                slug = mealie.create_with_ai(f"Recipe name: {row.name}", row.link or None, photos, ai_timeout)
        except (RuntimeError, requests.RequestException) as e:
            print(f"    ! AI import failed, importing without it: {e}")
    ai_used = slug is not None
    if slug is None:
        slug = mealie.create(row.name)

    # Airtable's values (your recipe name, link, servings, tags, category) win over the AI's
    data = build_patch(row, mealie, include_body=not ai_used)
    if ai_used:
        # Keep the ingredients and steps the AI produced; add Airtable's organizers and notes to its own
        current = mealie.get(slug)
        data["tags"] = _merge(current.get("tags", []), data["tags"])
        data["recipeCategory"] = _merge(current.get("recipeCategory", []), data["recipeCategory"])
        data["notes"] = (current.get("notes") or []) + data["notes"]
        if row.text:
            data["notes"].append({"title": "Original text (from Airtable)", "text": row.text})
    slug = mealie.patch(slug, data)["slug"]

    if photos:
        try:
            mealie.set_image(slug, *photos[0])
        except RuntimeError as e:
            print(f"    ! could not set image: {e}")
        for fn, blob in photos:
            try:
                mealie.add_asset(slug, fn, blob)
            except RuntimeError as e:
                print(f"    ! could not attach {fn}: {e}")
    return slug


def _merge(existing: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen = {o["id"] for o in existing}
    return existing + [o for o in new if o["id"] not in seen]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", help="Airtable CSV export")
    ap.add_argument("--url", default=os.environ.get("MEALIE_URL", "http://localhost:9925"), help="Mealie address")
    ap.add_argument("--token", default=os.environ.get("MEALIE_TOKEN"), help="Mealie API token (or MEALIE_TOKEN)")
    ap.add_argument("--dry-run", action="store_true", help="show what would be imported; change nothing")
    ap.add_argument("--ai", action="store_true", help="use AI for rows with no recipe text (photo/video only)")
    ap.add_argument("--ai-all", action="store_true", help="use AI for every row instead of the built-in splitter")
    ap.add_argument("--ai-timeout", type=int, default=600, help="seconds to wait for each AI import")
    ap.add_argument("--only", help="import only recipes whose name contains this text")
    args = ap.parse_args()

    ai = "all" if args.ai_all else "empty" if args.ai else "off"
    rows = read_csv(args.csv)
    if args.only:
        rows = [r for r in rows if args.only.lower() in r.name.lower()]
    print(f"Read {len(rows)} recipes from {args.csv}")

    expiry = next((e for r in rows if (e := photo_link_expiry(r.photos))), None)
    if expiry:
        if expiry < datetime.now(timezone.utc):
            print(f"! Photo links expired {expiry:%Y-%m-%d %H:%M} UTC. Re-export the CSV to get fresh links.")
        else:
            print(f"Photo links valid until {expiry:%Y-%m-%d %H:%M} UTC")

    if args.dry_run:
        for row in rows:
            print_preview(row, build_patch(row, None, include_body=not wants_ai(row, ai)), ai)
        return 0

    if not args.token:
        ap.error("--token (or MEALIE_TOKEN) is required unless --dry-run")
    mealie = Mealie(args.url, args.token)
    me = mealie.check()
    print(f"Connected to {args.url} as {me.get('username')}")
    recipe_base = f"{args.url.rstrip('/')}/g/{me.get('groupSlug', '')}/r"

    created, skipped, failed = 0, 0, []
    for row in rows:
        if mealie.recipe_exists(row.name):
            print(f"- skip (already in Mealie): {row.name}")
            skipped += 1
            continue
        start = time.monotonic()
        try:
            slug = import_row(row, mealie, ai, args.ai_timeout)
            print(f"+ {row.name} -> {recipe_base}/{slug}  ({time.monotonic() - start:.0f}s)")
            created += 1
        except Exception as e:  # keep going; report at the end
            print(f"x {row.name}: {e}")
            failed.append(row.name)

    print(f"\nDone: {created} imported, {skipped} skipped, {len(failed)} failed")
    for name in failed:
        print(f"  failed: {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
