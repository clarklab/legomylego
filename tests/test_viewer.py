import json

import trimesh

from brickkit import paths
from brickkit.model.builder import Model
from brickkit.project import Project
from brickkit.viewer_export import export_model, model_json


def test_viewer_export(engine, tmp_path):
    proj = Project("_sample", paths.MODELS_DIR)
    model = proj.build(engine.catalog)
    dst = export_model(engine, proj, model, site_dir=tmp_path)
    d = json.loads((dst / "model.json").read_text())
    assert d["slug"] == "_sample" and d["parts"] == len(model.flatten())
    assert d["pieces"] >= 1 and 0 < d["price"]["low"] < d["price"]["high"]
    assert {"mechanism", "lights"} <= set(d["features"])
    assert all("details" in c for c in d["checks"])
    glb = trimesh.load(dst / "model.glb", force="scene")
    nodes = set(glb.graph.nodes_geometry)
    assert nodes == {f"p{p.index}" for p in model.flatten()} | {
        n for n in nodes if "c" in n[1:]}                 # no template nodes at the origin
    index = json.loads((tmp_path / "models.json").read_text())
    assert index["models"] == []                          # "_" models stay off the index


def test_viewer_export_companions(engine, tmp_path):
    """A model's [[companions]] (smaller builds shown on its page) are summarised in its
    model.json, with their files copied under companions/<slug>/."""
    import shutil
    models = tmp_path / "models"
    for name in ("_host", "_mini"):
        shutil.copytree(paths.MODELS_DIR / "_sample", models / name,
                        ignore=shutil.ignore_patterns("out", "__pycache__"))
    (models / "_mini" / "out").mkdir()
    (models / "_mini" / "out" / "pick_a_brick.csv").write_text("elementId,quantity\n300101,1\n")
    toml = models / "_host" / "model.toml"
    toml.write_text(toml.read_text() + '\n[[companions]]\nslug = "_mini"\nanchor = "mini"\n'
                    'heading = "The mini"\nprice = { pick_a_brick = 1.5, checked = "2026-10-03" }\n')
    proj = Project("_host", models)
    dst = export_model(engine, proj, proj.build(engine.catalog), site_dir=tmp_path / "site")
    c = json.loads((dst / "model.json").read_text())["companions"][0]
    assert c["slug"] == "_mini" and c["anchor"] == "mini" and c["heading"] == "The mini"
    assert c["pieces"] >= 1 and c["steps"] >= 1 and len(c["dims_mm"]) == 3
    assert c["price"]["pick_a_brick"] == 1.5
    assert c["files"] == {"pick_a_brick_csv": "companions/_mini/pick_a_brick.csv"}
    assert (dst / c["files"]["pick_a_brick_csv"]).exists()


def test_bought_kits_come_in_on_their_own_steps(engine):
    """A minifigure's legs and torso are bought assembled: kits, with no steps of their own.
    Their pieces name the figure's step they go on, or the viewer shows the step empty and
    drops the legs and torso in with the whole figure, steps later."""
    m = Model("Fig", "fig", {}, engine.catalog)
    m.main.place("3958", "Dark Bluish Gray")
    m.main.step("The figure")
    m.minifig("ned", (0, 0, 10), head="3626cpr0754", torso="973c01h01pr9741",
              legs=("970c05", "Dark Blue"))
    placed = m.flatten()
    d = model_json(engine, Project("_sample", paths.MODELS_DIR), m, placed, files={},
                   variants=[("default", "Standard", m)])
    captions = {(s["submodel"], s["local_step"]): s["caption"] for s in d["steps"]}
    assert all((n["sub"], n["local_step"]) in captions for n in d["nodes"])
    came = [(p.owner, captions[n["sub"], n["local_step"]]) for p, n in zip(placed, d["nodes"])]
    assert came.count(("ned_legs", "Legs")) == 3       # hips and two legs
    assert came.count(("ned_torso", "Torso")) == 5     # torso, arms and hands
    kits = {}                                          # ... each one thing to pick up
    for n in d["nodes"]:
        if "kit" in n:
            kits.setdefault(n["kit"]["id"], []).append(n)
    names = {g[0]["kit"]["name"]: len(g) for g in kits.values()}
    assert sorted(names.values()) == [3, 5] and all(names)
    assert {r["name"] for r in d["variants"][0]["bom"]} >= set(names)   # as on the parts list
    assert {p.build_order for p in placed if p.owner.startswith("ned")} == {
        n["join"] for p, n in zip(placed, d["nodes"]) if p.owner.startswith("ned")}
