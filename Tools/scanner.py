"""
Arshia Fantasy Armory - Scanner

Put this file in  <website>/tools/scanner.py  (the website folder is the one that contains tools/, data/,
models/, thumbs/, index.html ...) and run it from the website folder:

    python tools/scanner.py                       finds the resource pack by itself (see find_assets_path)
    python tools/scanner.py --pack "D:/.../Source/ResourcePack"
    python tools/scanner.py --no-paths            do not run build_paths.py afterwards

What it does
1) scans the resource pack  assets/*/items/*.json  for custom names + models
2) data/categories_master.txt  ->  type / works_on / rarity / source
3) writes data/database.json (and an identical data/items.json), then runs build_paths.py (data/paths.json)

Names (so files can be found by NAME, in any folder):
   - every item has its own thumbnail / model name: the JSON file name of its in-game model, e.g.
       minecraft:item/weapons/majestica/abominableblade -> abominableblade.png / abominableblade.bbmodel
   - if two different items would get the same name (e.g. majestica "mjolnir" and the other "mjolnir"),
     the item whose id is NOT that name gets its id instead (cit_mjolnir) - they never share a file
   - armor sets always have 5 entries: <set>_full_set  <set>_helmet  <set>_chestplate  <set>_leggings  <set>_boots
     (the Full Set has its own thumbnail / model named <set>_full_set, it is not the chestplate any more)
"""

import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict

# <website>/tools/scanner.py  ->  WEBSITE_ROOT = <website>
WEBSITE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(WEBSITE_ROOT, "data")
CATEGORIES_FILE = os.path.join(DATA_DIR, "categories_master.txt")
OUTPUT_FILES = [os.path.join(DATA_DIR, "database.json"), os.path.join(DATA_DIR, "items.json")]


def find_assets_path(explicit=None):
    """-> (assets folder or None, list of tried folders). The pack may be given as the pack root or as its assets folder."""
    tried = []
    candidates = []
    if explicit:
        candidates.append(explicit)
    if os.environ.get("FANTASY_PACK"):
        candidates.append(os.environ["FANTASY_PACK"])
    parent = os.path.dirname(WEBSITE_ROOT)
    for base in (parent, WEBSITE_ROOT):
        for sub in (("Source", "ResourcePack"), ("ResourcePack",), ("resourcepack",), ("Source", "resourcepack"), ("pack",)):
            candidates.append(os.path.join(base, *sub))
    for c in candidates:
        c = os.path.abspath(c)
        tried.append(c)
        if os.path.basename(c).lower() == "assets" and os.path.isdir(c):
            return c, tried
        if os.path.isdir(os.path.join(c, "assets")):
            return os.path.join(c, "assets"), tried
    return None, tried


PACK_FROM_MODEL = {
    "majestica": "majestica",
    "nongko": "nongko",
    "fantasy_armor": "fantasy_armor",
    "arshia_armory": "arshia",
}

PIECE_TYPES = [
    ("helmet", "Helmet"),
    ("chestplate", "Chestplate"),
    ("leggings", "Leggings"),
    ("boots", "Boots"),
]


def make_id(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def model_rel_dir_and_base(model: str) -> tuple:
    """
    From model id → (relative_dir, basename)
    relative_dir has no leading/trailing slash; may be "".
    Skips a lone leading "item" segment so we never get thumbs/item/foo.png
    but keeps item/weapons/... → weapons/...
    Also prefixes with namespace when not minecraft (e.g. fantasy_armor/...).
    """
    if not model:
        return "", ""
    if ":" in model:
        ns, path = model.split(":", 1)
    else:
        ns, path = "minecraft", model
    parts = [p for p in path.split("/") if p]
    if not parts:
        return "", ""
    base = parts[-1]
    dirs = parts[:-1]
    # drop only a solitary leading "item" (root items); keep item/weapons → strip "item" still
    # User asked: no "item" folder. Strip every leading "item" segment once.
    if dirs and dirs[0] == "item":
        dirs = dirs[1:]
    # non-minecraft namespaces: put ns as first folder so armors don't collide
    if ns and ns != "minecraft":
        dirs = [ns] + dirs
    rel = "/".join(dirs)
    return rel, base


def asset_names(model: str) -> dict:
    rel, base = model_rel_dir_and_base(model)
    if not base:
        return {"thumbnail": None, "gltf": None}
    if rel:
        thumb = f"thumbs/{rel}/{base}.png"
        gltf = f"models/{rel}/{base}.glb"
    else:
        thumb = f"thumbs/{base}.png"
        gltf = f"models/{base}.glb"
    return {"thumbnail": thumb, "gltf": gltf}


def with_last_segment(model: str, new_base: str) -> str:
    """minecraft:item/foo/bar_chestplate + 'bar_full_set'  ->  minecraft:item/foo/bar_full_set"""
    if not model:
        return ""
    head, sep, _last = model.rpartition("/")
    if not sep:  # "ns:name" without a folder
        ns, colon, _name = model.partition(":")
        return f"{ns}{colon}{new_base}" if colon else new_base
    return f"{head}/{new_base}"


def pick_model_for_piece(models, piece: str) -> str:
    models = list(models or [])
    for m in models:
        if piece in m.lower():
            return m
    return models[0] if models else ""


def base_kind(filename: str) -> str:
    base = filename.replace(".json", "").lower()
    for kind in (
        "sword", "axe", "pickaxe", "shovel", "hoe", "spear", "trident", "mace",
        "shield", "bow", "crossbow", "helmet", "chestplate", "leggings", "boots",
    ):
        if base.endswith("_" + kind) or base.endswith(kind) or kind in base:
            return kind
    return base


def detect_pack(model: str) -> str:
    m = (model or "").lower()
    for key, val in PACK_FROM_MODEL.items():
        if key in m:
            return val
    return "other"


def extract_model(node):
    if not isinstance(node, dict):
        return None
    if node.get("type") == "minecraft:model" and isinstance(node.get("model"), str):
        return node["model"]
    for value in node.values():
        if isinstance(value, (dict, list)):
            r = extract_model(value)
            if r:
                return r
    if isinstance(node, list):
        for item in node:
            r = extract_model(item)
            if r:
                return r
    return None


def walk_cases(node, kind, bucket):
    if isinstance(node, dict):
        if node.get("component") == "minecraft:custom_name" and "cases" in node:
            for case in node.get("cases", []):
                if not isinstance(case, dict):
                    continue
                when = case.get("when")
                model = extract_model(case.get("model"))
                if not when or not model:
                    continue
                for name in (when if isinstance(when, list) else [when]):
                    if not isinstance(name, str):
                        continue
                    bucket[name]["models"].add(model)
                    bucket[name]["works_on_raw"].add(kind)
        for value in node.values():
            walk_cases(value, kind, bucket)
    elif isinstance(node, list):
        for item in node:
            walk_cases(item, kind, bucket)


def parse_categories_master(path: str) -> dict:
    cats = {}
    if not os.path.exists(path):
        print("WARNING: categories_master not found:", path)
        return cats
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("=") or line.startswith("-"):
                continue
            if line.startswith("##") or line.startswith("Format") or line.startswith("rarity:"):
                continue
            if line.startswith("works_on:") or line.startswith("When ") or line.startswith("END"):
                continue
            if "WEAPONS" in line or "ARMOR" in line:
                continue
            if "|" not in line:
                continue
            parts = [p.strip() for p in line.split("|")]
            if len(parts) < 3:
                continue
            name, typ, works = parts[0], parts[1], parts[2]
            if name.lower() == "name":
                continue
            rarity = parts[3].strip().lower() if len(parts) > 3 else "common"
            source = parts[4].strip() if len(parts) > 4 else ""
            works_on = [w.strip().lower() for w in works.split(",") if w.strip()]
            cats[name] = {
                "type": typ,
                "works_on": works_on,
                "rarity": rarity,
                "source": source,
            }
    return cats


def expand_armor_sets(items: list) -> list:
    out = []
    for item in items:
        if item.get("type") != "Full Set":
            out.append(item)
            continue
        models = item.get("models") or []
        chest = pick_model_for_piece(models, "chestplate") or item.get("model") or ""
        full_id = make_id(item["name"]) + "_full_set"
        # the Full Set is its own entry: its model / thumbnail are named <set>_full_set (not the chestplate)
        full_model = with_last_segment(chest, full_id)
        assets = asset_names(full_model)
        full = dict(item)
        full["id"] = full_id
        full["type"] = "Full Set"
        full["works_on"] = ["helmet", "chestplate", "leggings", "boots"]
        full["pieces"] = list(full["works_on"])
        full["group"] = "armor"
        full["model"] = full_model
        full["copy_name"] = item["name"]
        full["thumbnail"] = assets["thumbnail"]
        full["gltf"] = assets["gltf"]
        out.append(full)
        for piece, typ in PIECE_TYPES:
            mid = pick_model_for_piece(models, piece) or item.get("model") or ""
            a = asset_names(mid)
            row = dict(item)
            row["id"] = make_id(item["name"]) + "_" + piece
            row["name"] = item["name"] + " " + typ
            row["copy_name"] = item["name"]
            row["type"] = typ
            row["works_on"] = [piece]
            row["pieces"] = [piece]
            row["group"] = "armor"
            row["model"] = mid
            row["models"] = [mid] if mid else models
            row["thumbnail"] = a["thumbnail"]
            row["gltf"] = a["gltf"]
            out.append(row)
    return out


def unique_asset_names(items):
    """
    A thumbnail / model NAME must belong to exactly one item. If two different items end up with the same
    name (majestica "mjolnir" and cit_mjolnir both come from a model called "mjolnir"), the item whose id is
    not that name gets its own id as the name (cit_mjolnir.png / cit_mjolnir.bbmodel).
    """
    def base_of(path):
        return (path or "").rsplit("/", 1)[-1].rsplit(".", 1)[0]

    owners = defaultdict(list)
    for it in items:
        if it.get("type") != "Full Set":  # full sets are named <id> already
            owners[base_of(it.get("thumbnail"))].append(it)
    renamed = []
    for base, group in owners.items():
        if not base or len(group) < 2:
            continue
        for it in group:
            if it["id"] == base:
                continue  # the item whose id IS the name keeps it
            for key, ext in (("thumbnail", ".png"), ("gltf", ".glb")):
                p = it.get(key)
                if p:
                    head = p.rsplit("/", 1)[0] + "/" if "/" in p else ""
                    it[key] = f"{head}{it['id']}{ext}"
            renamed.append((it["id"], base))
    return renamed


def scan_files(assets_path):
    bucket = defaultdict(lambda: {"models": set(), "works_on_raw": set()})
    for root, _dirs, files in os.walk(assets_path):
        for fn in files:
            if not fn.endswith(".json"):
                continue
            norm = root.replace("\\", "/")
            if "/items" not in norm and not norm.endswith("/items"):
                continue
            path = os.path.join(root, fn)
            kind = base_kind(fn)
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception as e:
                print("Error", path, e)
                continue
            walk_cases(data, kind, bucket)

    cats = parse_categories_master(CATEGORIES_FILE)
    results = []
    unmatched = []

    for name in sorted(bucket.keys(), key=lambda s: s.lower()):
        entry = bucket[name]
        models = sorted(entry["models"])
        model = models[0] if models else ""
        pack = detect_pack(model)
        cat = cats.get(name)
        if not cat:
            for k, v in cats.items():
                if k.lower() == name.lower():
                    cat = v
                    break

        if cat:
            typ = cat["type"]
            works_on = cat["works_on"]
            rarity = cat["rarity"]
            source = cat["source"] or pack
        else:
            unmatched.append(name)
            typ = "Sword"
            works_on = sorted(entry["works_on_raw"])
            rarity = "common"
            source = pack

        group = "armor" if typ in ("Full Set", "Helmet", "Chestplate", "Leggings", "Boots") else "weapon"
        assets = asset_names(model)
        item = {
            "id": make_id(name),
            "name": name,
            "copy_name": name,
            "group": group,
            "type": typ,
            "works_on": works_on,
            "pack": pack,
            "source": source,
            "rarity": rarity,
            "thumbnail": assets["thumbnail"],
            "gltf": assets["gltf"],
            "model": model,
            "models": models,
            "namespace": model.split(":")[0] if ":" in model else "minecraft",
            "viewer": "armor" if group == "armor" else "3d_item",
        }
        if group == "armor":
            item["pieces"] = [w for w in works_on if w in ("helmet", "chestplate", "leggings", "boots")]
        results.append(item)

    results = expand_armor_sets(results)
    for item_id, base in unique_asset_names(results):
        print(f"Name shared with another item: '{base}' -> {item_id} now uses '{item_id}' for its thumbnail/model")

    if unmatched:
        print("Not in categories_master (defaults used):", len(unmatched))
        for n in unmatched[:20]:
            print("  -", n)
        if len(unmatched) > 20:
            print("  ...")
    return results


def save(items):
    os.makedirs(DATA_DIR, exist_ok=True)
    for path in OUTPUT_FILES:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items, f, indent=4, ensure_ascii=False)
        os.replace(tmp, path)  # never leaves a half-written file behind
        print("Created:", os.path.relpath(path, WEBSITE_ROOT))
    print("Total:", len(items))


def main():
    ap = argparse.ArgumentParser(description="Scan the resource pack and write data/database.json")
    ap.add_argument("--pack", help="resource pack folder (the one containing assets/) or its assets folder")
    ap.add_argument("--no-paths", action="store_true", help="do not run build_paths.py afterwards")
    args = ap.parse_args()

    assets, tried = find_assets_path(args.pack)
    if not assets:
        print("ERROR: resource pack not found. Folders tried:")
        for t in tried:
            print("  -", t)
        print('Run again with:  python tools/scanner.py --pack "path/to/ResourcePack"')
        print("(database.json was NOT touched)")
        return 1
    print("Resource pack:", assets)
    print("Scanning...")
    items = scan_files(assets)
    if not items:
        print("ERROR: no items found in", assets, "- database.json was NOT touched")
        return 1
    save(items)
    print("By type:", dict(Counter(i["type"] for i in items).most_common(15)))
    print("Done.")

    if not args.no_paths:
        bp = os.path.join(WEBSITE_ROOT, "build_paths.py")
        if os.path.isfile(bp):
            print("\n--- build_paths.py ---")
            return subprocess.call([sys.executable, bp], cwd=WEBSITE_ROOT)
        print("(build_paths.py not found next to index.html - skipped)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
