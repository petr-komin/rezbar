from rezbar.ai import tools as T
from rezbar.cam.machine import MachineConfig
from rezbar.model.commands import CommandStack


def _ctx():
    sel = []
    return T.ToolContext(CommandStack(), MachineConfig(), select=sel.append), sel


def test_ai_example_gear_pair_2_to_1():
    """„Udělej dvě kola s převodem 2:1, modul 4, tloušťka 12 mm, díry 8 mm.“"""
    ctx, sel = _ctx()
    T.set_stock(ctx, {"width": 400, "height": 220, "thickness": 12})
    out = T.create_gear_pair(ctx, {"module": 4, "teeth1": 20, "teeth2": 40, "thickness": 12, "bore1": 8, "bore2": 8})
    assert out["ok"], out
    assert out["center_distance"] == 120
    assert out["ratio"].startswith("40:20")
    assert not [i for i in out["validation"] if i["level"] == "error"]
    assert sel[-1] == out["result"][1]


def test_ai_update_selected_gear_and_errors_are_reported():
    ctx, _ = _ctx()
    fid = T.add_feature(ctx, {"type": "gear", "params": {"teeth": 20}, "x": 120, "y": 100})["result"]
    out = T.update_params(ctx, {"id": fid, "params": {"teeth": 24}})
    assert out["ok"] and ctx.stack.project.get(fid).params["teeth"] == 24
    bad = T.update_params(ctx, {"id": fid, "params": {"module": 2}})
    assert bad["ok"]
    assert any("Mezera" in i["message"] for i in bad["validation"])
    err = T.update_params(ctx, {"id": "neni", "params": {"teeth": 3}})
    assert not err["ok"]
    assert T.undo(ctx, {})["undone"]
    assert ctx.stack.project.get(fid).params["module"] == 4


def test_catalog_mentions_all_types():
    txt = T.catalog_text()
    for k in ("gear", "hole", "pocket", "plate", "module", "teeth"):
        assert k in txt
