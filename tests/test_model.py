import pytest

from rezbar.model.commands import (AddFeature, CommandError, CommandStack, DeleteFeature, MoveFeature,
                                   SetStock, UpdateParams, CreateGearPair)
from rezbar.model.project import Project


def test_add_update_undo_redo():
    st = CommandStack()
    fid = st.execute(AddFeature("gear", {"teeth": 30}, 100, 80))
    assert st.project.get(fid).params["teeth"] == 30
    st.execute(UpdateParams(fid, {"teeth": 34, "module": 3}))
    assert st.project.get(fid).params["teeth"] == 34
    st.execute(MoveFeature(fid, x=150))
    assert st.project.get(fid).x == 150
    st.undo()
    assert st.project.get(fid).x == 100
    st.undo()
    assert st.project.get(fid).params["teeth"] == 30
    st.redo()
    assert st.project.get(fid).params["teeth"] == 34
    st.undo(); st.undo()
    assert not st.project.features
    st.redo()
    assert st.project.get(fid).params["teeth"] == 30


def test_invalid_param_rolls_back():
    st = CommandStack()
    fid = st.execute(AddFeature("gear"))
    with pytest.raises(ValueError):
        st.execute(UpdateParams(fid, {"teeth": 2}))
    assert st.project.get(fid).params["teeth"] == 20
    with pytest.raises(CommandError):
        st.execute(SetStock({"material": "beton"}))


def test_delete_unlinks_partner():
    st = CommandStack()
    g1, g2 = st.execute(CreateGearPair(4, 20, 40))
    st.execute(DeleteFeature(g1))
    assert st.project.get(g2).params["mesh_with"] is None
    st.undo()
    assert st.project.get(g2).params["mesh_with"] == g1


def test_mesh_cycle_rejected():
    st = CommandStack()
    g1, g2 = st.execute(CreateGearPair(4, 20, 40))
    with pytest.raises(CommandError):
        st.execute(UpdateParams(g1, {"mesh_with": g2}))


def test_json_roundtrip(tmp_path):
    st = CommandStack()
    st.execute(CreateGearPair(4, 20, 40, thickness=12))
    st.execute(AddFeature("pocket", {"width": 30, "height": 10, "depth": 4}, 50, 20))
    f = tmp_path / "p.json"
    st.project.save(f)
    p2 = Project.load(f)
    assert p2.to_dict() == st.project.to_dict()
