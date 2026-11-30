"""Export a model for the viewer site: site/models/<slug>/{model.glb, model.json, ...} and the
site-wide index site/models.json.

GLB: one mesh per (part, fixed colour) in the part's own LDraw frame; one node per placed part
named "p<i>" (main colour, recoloured by the site per colourway) plus "p<i>c<code>" nodes for
sub-pieces that have their own fixed colour. Node matrices map LDraw (LDU, -Y up) to glTF
metres (+Y up, front toward +Z): C = diag(0.0004, -0.0004, -0.0004).

JSON: see `model_json` for the schema; poses are 4x4 row-major matrices in glTF space that
pre-multiply each moving node's rest matrix."""
from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

import numpy as np
import trimesh

from . import paths
from .bom.bom import build_bom
from .ldraw.library import part_id

LDU_M = 0.0004
C = np.diag([LDU_M, -LDU_M, -LDU_M, 1.0])
C_INV = np.linalg.inv(C)
SITE_DIR = paths.ROOT / "site"


def to_gltf(M: np.ndarray) -> np.ndarray:
    """A pose (world-space LDraw transform) expressed in glTF space."""
    return C @ M @ C_INV


CREASE_DEG = 35.0      # corners smooth across faces closer than this, stay sharp beyond it
GAP_LDU = 0.15         # each part is inset this much per side so seams read (as in Blender)


def crease_normals(tris: np.ndarray, angle_deg: float = CREASE_DEG) -> np.ndarray:
    """Per-corner normals for triangles (F, 3, 3): each corner averages the (area-weighted)
    normals of every triangle touching the same position whose normal is within `angle_deg`
    of its own. Matching by position, not by shared edges, matters for LDraw parts: they are
    built from separate primitives, so a tile's top and sides meet at corners without sharing
    an edge, and plain vertex smoothing bends every flat face ("bubbly" shading)."""
    e1, e2 = tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]
    fn = np.cross(e1, e2)
    area = np.linalg.norm(fn, axis=1)
    fnu = np.divide(fn, area[:, None], out=np.zeros_like(fn), where=area[:, None] > 1e-12)
    corners = tris.reshape(-1, 3)
    cn = np.repeat(fnu, 3, axis=0)
    cw = np.repeat(area, 3)
    _, grp = np.unique(np.round(corners * 16).astype(np.int64), axis=0, return_inverse=True)
    grp = grp.reshape(-1)
    order = np.argsort(grp, kind="stable")
    bounds = np.flatnonzero(np.diff(grp[order])) + 1
    out = cn.copy()
    cos_t = math.cos(math.radians(angle_deg))
    for idx in np.split(order, bounds):
        if len(idx) < 2:
            continue
        n = cn[idx]
        s = ((n @ n.T) >= cos_t) * cw[idx][None, :]
        acc = s @ n
        ln = np.linalg.norm(acc, axis=1)
        good = ln > 1e-12
        out[idx[good]] = acc[good] / ln[good][:, None]
    bad = np.linalg.norm(out, axis=1) < 0.5
    out[bad] = (0.0, -1.0, 0.0)          # degenerate slivers: any unit normal will do
    return out


def _indexed(corners: np.ndarray, normals: np.ndarray) -> trimesh.Trimesh:
    """Merge corners that share both position and normal into indexed vertices."""
    key = np.hstack([np.round(corners * 64), np.round(normals * 1000)]).astype(np.int64)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    tm = trimesh.Trimesh(vertices=corners[first], faces=inv.reshape(-1, 3), process=False)
    tm.vertex_normals = normals[first]
    return tm


def _part_meshes(engine, part: str) -> dict[int, trimesh.Trimesh]:
    """{colour code (16 = main): mesh in LDU} with crease-angle normals, inset by GAP_LDU."""
    m = engine.geom_round.mesh(part)                   # (round things round, as in the renders)
    if len(m.tris) == 0:
        return {}
    allv = m.tris.reshape(-1, 3).astype(np.float64)
    lo, hi = allv.min(0), allv.max(0)
    c, ext = (lo + hi) / 2, np.maximum(hi - lo, 1e-6)
    shrink = np.clip((ext - 2 * GAP_LDU) / ext, 0.9, 1.0)
    out = {}
    for code in np.unique(m.colors):
        tris = m.tris[m.colors == code].astype(np.float64)
        if len(tris) == 0:
            continue
        normals = crease_normals(tris)
        corners = c + (tris.reshape(-1, 3) - c) * shrink
        out[int(code)] = _indexed(corners, normals)
    return out


def export_glb(engine, placed, path: Path) -> None:
    scene = trimesh.Scene()
    cache: dict[str, dict[int, trimesh.Trimesh]] = {}
    for p in placed:
        if p.part not in cache:
            cache[p.part] = _part_meshes(engine, p.part)
            for code, tm in cache[p.part].items():
                scene.geometry[f"{part_id(p.part)}__{code}"] = tm     # no node of its own
        world = C @ p.M
        for code in cache[p.part]:
            name = f"p{p.index}" if code == 16 else f"p{p.index}c{code}"
            scene.graph.update(frame_to=name, frame_from=scene.graph.base_frame,
                               matrix=world, geometry=f"{part_id(p.part)}__{code}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(scene.export(file_type="glb", include_normals=True))


def _colors(engine, codes) -> dict:
    out = {}
    for code in sorted(codes):
        lc = engine.lib.colors.get(code)
        c = engine.catalog.colors.by_code.get(code)
        if lc is not None:
            out[str(code)] = {"name": c.name if c else lc.name, "hex": lc.rgb, "alpha": lc.alpha,
                              "material": lc.material}
    return out


def _fixed_codes(engine, placed) -> set:
    codes = set()
    for part in {p.part for p in placed}:
        codes |= {int(c) for c in np.unique(engine.geom.mesh(part).colors) if c not in (16, 24)}
    return codes


def model_json(engine, proj, model, placed, *, files: dict, variants: list[tuple]) -> dict:
    order = model.instruction_order()
    steps = [{"index": n, "submodel": sub, "caption": model.submodels[sub].captions[s],
              "local_step": s} for n, (sub, s) in enumerate(order)]
    nodes = []
    for p in placed:
        nodes.append({"part": part_id(p.part), "name": engine.catalog.part_name(p.part),
                      "join": p.build_order, "sub": p.stage[0], "local_step": p.stage[1],
                      "group": model.group_of(p)})
        if p.kit is not None:                      # bought assembled: one thing to pick up
            nodes[-1]["kit"] = {"id": p.kit, "name": p.buy.name}
    dims = _dims_mm(engine, placed)
    mech = None
    if model.pose is not None:
        samples = [round(float(t), 4) for t in np.linspace(0, 1, 25)]
        poses = []
        for t in samples:
            pose = model.pose(t)
            poses.append({g: to_gltf(pose[g]).reshape(-1).round(6).tolist()
                          for g in model.groups if g in pose})
        mech = {"groups": list(model.groups), "samples": samples, "poses": poses,
                "name": model.meta.get("mechanism_name", "Mechanism"),
                "labels": list(model.meta.get("mechanism_labels", ("start", "end")))}
    lights = []
    for light in model.lights:
        ldu = model.light_position(light, placed)
        if ldu is not None:
            pos = (C @ np.append(ldu, 1.0))[:3]
            lights.append({"name": light["name"], "pos": pos.round(5).tolist(),
                           "color": light["color"], "power": light["power"]})
    glow = [{"tag": t, "strength": s} for t, s in model.glow_tags.items()]
    glow_nodes = sorted({p.index for p in placed for t in model.glow_tags if t in p.tags})
    codes = set(_fixed_codes(engine, placed))
    var_out = []
    for name, title, vmodel in variants:
        vplaced = vmodel.flatten()
        codes |= {p.color.ldraw for p in vplaced}
        var_out.append({"name": name, "title": title, "colors": [p.color.ldraw for p in vplaced],
                        "bom": _bom_rows(engine, vplaced, vmodel.extras)})
    report_path = proj.out / "report.json"
    checks = []
    if report_path.exists():
        rep = json.loads(report_path.read_text())
        checks = [{"name": c["name"], "status": c["status"], "summary": c["summary"],
                   "details": [_item_text(i) for i in c.get("items", [])[:3]]}
                  for c in rep["checks"]]
    cfg = proj.config.get("model", {})
    bom = var_out[0]["bom"] if var_out else _bom_rows(engine, placed, model.extras)
    return {
        "slug": proj.slug, "name": model.name,
        "collection": cfg.get("collection"),
        "description": cfg.get("description", ""), "notice": cfg.get("notice", ""),
        "built": cfg.get("built", ""),             # built with real bricks: the day (else "")
        "parts": len(placed), "pieces": sum(r["qty"] for r in bom), "dims_mm": dims,
        "price": _price(engine, placed, model.extras, proj.out / "price.json"),
        "hardware": _hardware_rows(engine, placed, model),
        "features": {"mechanism": model.pose is not None, "lights": bool(model.lights),
                     "minifigs": len(getattr(model, "minifigs", ()))},
        "front_azimuth": float(model.meta.get("azimuth_offset", 0.0)),
        "colors": _colors(engine, codes), "variants": var_out,
        "nodes": nodes, "steps": steps, "mechanism": mech, "lights": lights,
        "glow_nodes": glow_nodes, "glow": glow, "checks": checks, "files": files,
    }


def _dims_mm(engine, placed) -> list:
    """The model's extents (x, y, z) in mm."""
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    for p in placed:
        a, b = engine.geom.mesh(p.part).bbox
        corners = np.array([[x, y, z] for x in (a[0], b[0]) for y in (a[1], b[1]) for z in (a[2], b[2])])
        w = corners @ p.M[:3, :3].T + p.M[:3, 3]
        lo, hi = np.minimum(lo, w.min(0)), np.maximum(hi, w.max(0))
    return ((hi - lo) * 0.4).round(1).tolist()


def _status(report: Path) -> str:
    if not report.exists():
        return "unknown"
    statuses = {c["status"] for c in json.loads(report.read_text())["checks"]}
    return "fail" if "fail" in statuses else "warn" if "warn" in statuses else "pass"


# a companion's files, copied when its `brickkit all` / `brickkit booklet` made them
COMPANION_FILES = (("booklet", "booklet.pdf"), ("parts_csv", "parts.csv"),
                   ("pick_a_brick_csv", "pick_a_brick.csv"),
                   ("pick_a_brick_x5_csv", "pick_a_brick_x5.csv"),
                   ("bricklink_xml", "bricklink_wanted.xml"),
                   ("bricklink_x5_xml", "bricklink_wanted_x5.xml"))


def export_companions(engine, proj, dst: Path) -> list[dict]:
    """Smaller builds shown in their own section of this model's page (`[[companions]]` in its
    model.toml, each naming another model's slug). Each one's booklet, shopping lists and
    renders are copied to companions/<slug>/ under this model's site folder; its pieces, size,
    steps and checks are summarised, with the hand-checked price and text from the config.
    A companion's `variants` (e.g. a cheaper build) get their own shopping lists."""
    from .project import Project
    root = dst / "companions"
    shutil.rmtree(root, ignore_errors=True)
    out = []
    for c in proj.config.get("companions", []):
        cp = Project(c["slug"], proj.dir.parent)
        model = cp.build(engine.catalog)
        placed = model.flatten()
        cdst = root / cp.slug
        cdst.mkdir(parents=True)

        def copy(src_dir: Path, prefix: str = "") -> dict:
            files = {}
            for key, name in COMPANION_FILES:
                if (src_dir / name).exists():
                    shutil.copy2(src_dir / name, cdst / f"{prefix}{name}")
                    files[key] = f"companions/{cp.slug}/{prefix}{name}"
            return files

        renders = []
        for d in ("hero", "renders"):
            for png in sorted((cp.out / d).glob("*.png")) if (cp.out / d).exists() else []:
                shutil.copy2(png, cdst / f"{d}_{png.name}")
                renders.append(f"companions/{cp.slug}/{d}_{png.name}")
        variants = []
        for v in c.get("variants", []):
            vm = cp.build(engine.catalog, v["name"])
            variants.append({"name": v["name"], "title": v.get("title") or cp.variant_title(v["name"]),
                             "note": v.get("note", ""), "price": v.get("price", {}),
                             "pieces": sum(r["qty"] for r in _bom_rows(engine, vm.flatten(), vm.extras)),
                             "files": copy(cp.out / "variants" / v["name"], f"{v['name']}_")})
        cfg = cp.config.get("model", {})
        out.append({
            "slug": cp.slug, "name": model.name, "anchor": c.get("anchor", cp.slug),
            "eyebrow": c.get("eyebrow", ""), "heading": c.get("heading", model.name),
            "text": c.get("text") or cfg.get("description", ""),
            "pieces": sum(r["qty"] for r in _bom_rows(engine, placed, model.extras)),
            "steps": len(model.instruction_order()), "dims_mm": _dims_mm(engine, placed),
            "price": c.get("price", {}), "status": _status(cp.out / "report.json"),
            "files": copy(cp.out), "renders": renders, "variants": variants})
    return out


def _item_text(item) -> str:
    """One line for a check item: its part/colour and problem, else its values."""
    if not isinstance(item, dict):
        return str(item)
    head = " ".join(str(item[k]) for k in ("part", "colour", "light", "cable", "submodel")
                    if item.get(k) not in (None, ""))
    tail = item.get("problem") or ", ".join(f"{k} {v}" for k, v in item.items()
                                            if k not in ("part", "colour", "light", "cable",
                                                         "submodel", "element_ids", "severity"))
    return f"{head}: {tail}" if head else str(tail)


def _price(engine, placed, extras, saved: Path | None = None) -> dict:
    """The price summary `brickkit bom` wrote (live BrickLink prices when set up), or the
    rough estimate from price bands."""
    if saved is not None and saved.exists():
        return json.loads(saved.read_text())
    from .bom.price import estimate, summary
    return summary(estimate(build_bom(placed, engine.catalog, extras), engine.catalog))


def _hardware_rows(engine, placed, model) -> list[dict]:
    """Bought non-LEGO items (a clock insert): not on the LEGO parts list."""
    from .bom.bom import build_hardware
    return [{"qty": h.qty, "name": h.name, "description": h.description,
             "price_each_usd": [h.low, h.high], "where": h.where, "part": h.id}
            for h in build_hardware(placed, engine.catalog, getattr(model, "hardware_items", ()))]


def _bom_rows(engine, placed, extras=()) -> list[dict]:
    return [{"qty": l.qty, "part": l.ldraw_part, "name": l.name, "colour": l.color.name,
             "hex": engine.lib.colors[l.color.ldraw].rgb if l.color.ldraw in engine.lib.colors else "",
             "element_id": l.element_id, "bricklink_part": l.bl_part,
             "bricklink_colour": l.color.bl_id, "bricklink_type": l.bl_type, "rare": l.rare,
             **({"minifig": l.kind, "rebrickable_part": l.rb_part, "stand_in": l.stand_in}
                if l.kind else {})}
            for l in build_bom(placed, engine.catalog, extras)]


def export_model(engine, proj, model, site_dir: Path | None = None) -> Path:
    site = Path(site_dir or SITE_DIR)
    dst = site / "models" / proj.slug
    dst.mkdir(parents=True, exist_ok=True)
    placed = model.flatten()
    export_glb(engine, placed, dst / "model.glb")
    files = {"glb": "model.glb"}
    for name, src in [("mpd", proj.out / f"{proj.slug}.mpd"), ("booklet", proj.out / "booklet.pdf"),
                      ("video", proj.out / paths.video_name(proj.slug, 1080, 1080)),
                      ("parts_csv", proj.out / "parts.csv"),
                      ("bricklink_xml", proj.out / "bricklink_wanted.xml"),
                      ("pick_a_brick_csv", proj.out / "pick_a_brick.csv"),
                      ("price_estimate", proj.out / "price_estimate.md"),
                      ("video_poster", proj.out / "video_poster.jpg"),
                      ("quick_poster", proj.out / "quick_poster.jpg"),
                      ("turntable", proj.out / "turntable.mp4")]:
        if src.exists():
            shutil.copy2(src, dst / src.name)
            files[name] = src.name
    renders = []
    shutil.rmtree(dst / "renders", ignore_errors=True)
    for d in ("hero_lit", "hero", "hero_open", "renders"):     # first one is the thumbnail
        for png in sorted((proj.out / d).glob("*.png")) if (proj.out / d).exists() else []:
            target = dst / "renders" / f"{d}_{png.name}"
            target.parent.mkdir(exist_ok=True)
            shutil.copy2(png, target)
            renders.append(f"renders/{target.name}")
    files["renders"] = renders
    variants = [("default", proj.config.get("model", {}).get("palette_title", "Standard"), model)]
    for name in proj.variants():
        variants.append((name, proj.variant_title(name), proj.build(engine.catalog, name)))
    data = model_json(engine, proj, model, placed, files=files, variants=variants)
    data["companions"] = export_companions(engine, proj, dst)
    for v in data["variants"][1:]:                    # a colourway's own booklet, if made
        src = proj.out / "variants" / v["name"] / "booklet.pdf"
        if src.exists():
            shutil.copy2(src, dst / f"booklet_{v['name']}.pdf")
            v["files"] = {"booklet": f"booklet_{v['name']}.pdf"}
    (dst / "model.json").write_text(json.dumps(data, separators=(",", ":")))
    update_index(site)
    return dst


def update_index(site: Path) -> None:
    items = []
    for mj in sorted((site / "models").glob("*/model.json")):
        if mj.parent.name.startswith("_"):
            continue                                   # test models stay off the index
        d = json.loads(mj.read_text())
        statuses = {c["status"] for c in d["checks"]}
        status = ("fail" if "fail" in statuses else "warn" if "warn" in statuses else "pass"
                  ) if statuses else "unknown"
        items.append({"slug": d["slug"], "name": d["name"], "description": d.get("description", ""),
                      "collection": d.get("collection"), "steps": len(d.get("steps", [])),
                      "notice": d.get("notice", ""), "parts": d["parts"],
                      "pieces": d.get("pieces", d["parts"]), "dims_mm": d["dims_mm"],
                      "price": d.get("price"), "features": d.get("features", {}),
                      "variants": [v["title"] for v in d["variants"]],
                      "thumbnail": (d["files"].get("renders") or [None])[0],
                      "video": d["files"].get("video"), "poster": d["files"].get("video_poster"),
                      "status": status})
    (site / "models.json").write_text(json.dumps({"models": items}, indent=2))
