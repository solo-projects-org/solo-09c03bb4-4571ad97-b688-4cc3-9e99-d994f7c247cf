"""Tests for in-place row-cell saving and the counterexample patch flow.

Covers the headline chain (one 桩号 edit resolves the LINK-A/LINK-B
conflict and creates a LINK-B/LINK-C collision), narrow reads, drift
tolerance (others edit rows / receive batches / switch keys), atomic
failure, and the JSON + form HTTP contracts.
"""

import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from roadkey.app import create_app
from roadkey import db as dbmod


@pytest.fixture()
def app(tmp_path):
    return create_app({
        "TESTING": True,
        "DATABASE": str(tmp_path / "cell.sqlite3"),
        "SECRET_KEY": "test",
        "SEED_DEMO": True,
    })


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def ctx(app):
    with app.app_context():
        yield


def chain_id():
    return dbmod.get_station_by_name(dbmod.CHAIN_STATION_NAME)["id"]


def rows_by_batch(state):
    return {row["batch_id"]: row for row in state["rows"]}


# ---------------------------------------------------------------- seed

def test_chain_station_seed_has_original_conflict_and_missing(ctx):
    sid = chain_id()
    state = dbmod.rows_state(sid)
    assert state["key"]["columns"] == ["路线名称", "起点桩号", "验收日期"]
    collisions = [p for p in state["problems"] if p["kind"] == "collision"]
    missing = [p for p in state["problems"] if p["kind"] == "missing"]
    assert len(collisions) == 1
    assert collisions[0]["key"] == ["绕城高速", "K10+000", "2026-05-01"]
    assert {r["batch_id"] for r in collisions[0]["rows"]} == {"LINK-A", "LINK-B"}
    assert len(missing) == 1
    assert missing[0]["columns"] == ["验收日期"]
    assert missing[0]["rows"][0]["batch_id"] == "LINK-D"
    # Batch statuses: the clean甲/丙 batches are in supply scope; 乙/丁 pending.
    statuses = {b["id"]: b["status"] for b in dbmod.list_batches(sid)}
    assert statuses == {
        "LINK-A": "released", "LINK-B": "pending",
        "LINK-C": "released", "LINK-D": "pending",
    }


def test_chain_sample_files_match_seed(ctx):
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "samples")
    mapping = {
        "demo_连锁_甲批已入库.csv": "A",
        "demo_连锁_乙批撞甲.csv": "B",
        "demo_连锁_丙批第三批.csv": "C",
        "demo_连锁_丁批缺日期.csv": "D",
    }
    for filename, marker in mapping.items():
        with open(os.path.join(root, filename), encoding="utf-8") as handle:
            parsed = list(csv.reader(handle))
        assert parsed[0] == dbmod.DEMO_HEADERS
        assert parsed[1:] == dbmod.CHAIN_ROWS[marker]


# ------------------------------------------------------- headline chain

def test_single_stake_edit_resolves_old_conflict_and_hits_third(ctx):
    sid = chain_id()
    state = dbmod.rows_state(sid)
    by_batch = rows_by_batch(state)
    result = dbmod.save_row_cell(
        sid, by_batch["LINK-B"]["id"], "起点桩号", "K12+000",
        base_version=state["version"], base_key_id=state["key"]["id"],
    )
    assert result["ok"] is True
    assert result["changed"] is True
    assert result["stale"] is False
    assert result["key_changed"] is False
    # In-sync fast path uses only the changed row + affected key groups.
    assert result["read_scope"].startswith("narrow")
    assert result["read_stats"]["changed_row_reads"] == 1
    assert result["read_stats"]["group_queries"] >= 1

    removed_batches = {r["batch_id"] for p in result["removed"] for r in p["rows"]}
    added_pairs = [{r["batch_id"] for r in p["rows"]} for p in result["added"]]
    assert removed_batches == {"LINK-A", "LINK-B"}
    assert any(pair == {"LINK-B", "LINK-C"} for pair in added_pairs)
    assert result["added"][0]["key"] == ["绕城高速", "K12+000", "2026-05-01"]

    # The correction is persisted...
    stored = {r["batch_id"]: r for r in dbmod.collect_rows(sid)}
    assert stored["LINK-B"]["data"]["起点桩号"] == "K12+000"
    # ...but batch status / supply scope are untouched by a cell correction.
    statuses = {b["id"]: b["status"] for b in dbmod.list_batches(sid)}
    assert statuses["LINK-B"] == "pending" and statuses["LINK-C"] == "released"

    # The refreshed full picture: old A/B collision gone, new B/C collision
    # listed, D's missing date still pending.
    fresh = dbmod.rows_state(sid)
    collisions = [p for p in fresh["problems"] if p["kind"] == "collision"]
    assert len(collisions) == 1
    assert {r["batch_id"] for r in collisions[0]["rows"]} == {"LINK-B", "LINK-C"}
    assert any(p["kind"] == "missing" for p in fresh["problems"])


def test_editing_non_key_column_moves_no_counterexample(ctx):
    sid = chain_id()
    state = dbmod.rows_state(sid)
    by_batch = rows_by_batch(state)
    before_pids = {p["pid"] for p in state["problems"]}
    result = dbmod.save_row_cell(
        sid, by_batch["LINK-A"]["id"], "备注", "验收员补注",
        base_version=state["version"], base_key_id=state["key"]["id"],
    )
    assert result["ok"]
    assert result["removed"] == [] and result["added"] == []
    assert result["read_stats"]["group_queries"] == 1
    fresh = dbmod.rows_state(sid)
    assert {p["pid"] for p in fresh["problems"]} == before_pids
    stored = {r["batch_id"]: r for r in dbmod.collect_rows(sid)}
    assert stored["LINK-A"]["data"]["备注"] == "验收员补注"


def test_filling_missing_date_withdraws_missing_counterexample(ctx):
    sid = chain_id()
    state = dbmod.rows_state(sid)
    d_row = rows_by_batch(state)["LINK-D"]
    result = dbmod.save_row_cell(
        sid, d_row["id"], "验收日期", "2026-05-06",
        base_version=state["version"], base_key_id=state["key"]["id"],
    )
    assert any(p["kind"] == "missing" for p in result["removed"])
    assert result["added"] == []
    fresh = dbmod.rows_state(sid)
    assert not [p for p in fresh["problems"] if p["kind"] == "missing"]
    # The original A/B collision is unrelated and remains.
    assert len([p for p in fresh["problems"] if p["kind"] == "collision"]) == 1


def test_clearing_a_key_cell_creates_missing_counterexample(ctx):
    sid = chain_id()
    state = dbmod.rows_state(sid)
    a_row = rows_by_batch(state)["LINK-A"]
    result = dbmod.save_row_cell(
        sid, a_row["id"], "验收日期", "",
        base_version=state["version"], base_key_id=state["key"]["id"],
    )
    assert result["ok"]
    added_missing = [p for p in result["added"] if p["kind"] == "missing"]
    assert len(added_missing) == 1
    assert added_missing[0]["columns"] == ["验收日期"]
    assert added_missing[0]["rows"][0]["batch_id"] == "LINK-A"
    stored = {r["batch_id"]: r for r in dbmod.collect_rows(sid)}
    assert stored["LINK-A"]["data"]["验收日期"] is None


# --------------------------------------------------------- interleaving

def test_stale_page_survives_other_row_edit_and_returns_full_snapshot(ctx):
    sid = chain_id()
    state = dbmod.rows_state(sid)
    base_version, base_key = state["version"], state["key"]["id"]
    by_batch = rows_by_batch(state)

    # Another inspector changes a different row (moves LINK-C away from K12).
    dbmod.edit_row(sid, by_batch["LINK-C"]["id"], "起点桩号", "K14+000")

    # The stale page still saves its own cell (LINK-B K10 -> K12).
    result = dbmod.save_row_cell(
        sid, by_batch["LINK-B"]["id"], "起点桩号", "K12+000",
        base_version=base_version, base_key_id=base_key,
    )
    assert result["ok"] is True
    assert result["stale"] is True
    assert result["key_changed"] is False
    assert result["problems"] is not None  # reconciled full panel
    assert any(e["kind"] == "edit" for e in result["drift"])

    # At apply time C is already at K14, so B's new K12 key is unique; the
    # interleaved other edit jointly resolved the would-be B/C collision.
    collisions = [p for p in result["problems"] if p["kind"] == "collision"]
    assert collisions == []
    missing = [p for p in result["problems"] if p["kind"] == "missing"]
    assert len(missing) == 1 and missing[0]["rows"][0]["batch_id"] == "LINK-D"
    stored = {r["batch_id"]: r for r in dbmod.collect_rows(sid)}
    assert stored["LINK-B"]["data"]["起点桩号"] == "K12+000"
    assert stored["LINK-C"]["data"]["起点桩号"] == "K14+000"


def test_stale_page_survives_other_batch_receipt(ctx):
    sid = chain_id()
    state = dbmod.rows_state(sid)
    base_version, base_key = state["version"], state["key"]["id"]
    b_row = rows_by_batch(state)["LINK-B"]

    # Someone else receives a new batch between page load and save.
    imported = dbmod.import_batch(
        sid, "e.csv", "LINK-E",
        [["绕城高速", "K15+000", "K15+200", "2026-05-02", "戊标", "孙", "交错新批"]],
    )
    assert imported["status"] == "released"

    result = dbmod.save_row_cell(
        sid, b_row["id"], "起点桩号", "K12+000",
        base_version=base_version, base_key_id=base_key,
    )
    assert result["ok"] and result["stale"] is True
    assert any(e["kind"] == "import" and "LINK-E" in e["message"] for e in result["drift"])
    # The new batch participates in current counterexample computation:
    # B moved to K12 which still only collides with LINK-C.
    pairs = [{r["batch_id"] for r in p["rows"]}
             for p in result["problems"] if p["kind"] == "collision"]
    assert {"LINK-B", "LINK-C"} in pairs


def test_stale_page_survives_key_switch_and_reports_new_key(ctx):
    sid = chain_id()
    state = dbmod.rows_state(sid)
    base_version, base_key = state["version"], state["key"]["id"]
    d_row = rows_by_batch(state)["LINK-D"]

    # Someone else switches the effective key to the unique end-stake column.
    dbmod.propose_key(sid, ["终点桩号"], note="交错换键")
    activated = dbmod.activate_proposal(sid)
    assert activated["ok"] is True
    new_key = dbmod.active_keyset(sid)
    assert new_key["columns"] == ["终点桩号"]

    # The old page saves its drafted D date anyway.
    result = dbmod.save_row_cell(
        sid, d_row["id"], "验收日期", "2026-05-06",
        base_version=base_version, base_key_id=base_key,
    )
    assert result["ok"] is True
    assert result["key_changed"] is True
    assert result["stale"] is True
    assert result["key"]["columns"] == ["终点桩号"]
    # Under the apply-time key every end stake is complete and unique.
    assert result["problems"] == []
    stored = {r["batch_id"]: r for r in dbmod.collect_rows(sid)}
    assert stored["LINK-D"]["data"]["验收日期"] == "2026-05-06"
    # The switch released the pending batches under the existing rule.
    statuses = {b["id"]: b["status"] for b in dbmod.list_batches(sid)}
    assert statuses["LINK-B"] == "released" and statuses["LINK-D"] == "released"


# ------------------------------------------------------------- failure

def test_invalid_column_and_foreign_row_fail_atomically(ctx):
    sid = chain_id()
    state = dbmod.rows_state(sid)
    b_row = rows_by_batch(state)["LINK-B"]
    before = dbmod.collect_rows(sid)
    b_before = next(r for r in before if r["id"] == b_row["id"])

    with pytest.raises(dbmod.CellError) as exc:
        dbmod.save_row_cell(sid, b_row["id"], "不存在的列", "K9+999")
    assert exc.value.status == 400

    with pytest.raises(dbmod.CellError) as exc:
        dbmod.save_row_cell(sid, 999999, "备注", "x")
    assert exc.value.status == 404

    # Station-1 row ids must not be editable through station 2.
    demo_first = dbmod.collect_rows(1)[0]
    with pytest.raises(dbmod.CellError) as exc:
        dbmod.save_row_cell(sid, demo_first["id"], "备注", "跨站")
    assert exc.value.status == 404

    after = next(r for r in dbmod.collect_rows(sid) if r["id"] == b_row["id"])
    assert after["data"] == b_before["data"]


# ------------------------------------------------------------- HTTP API

def test_rows_page_bootstraps_inline_ui(client, ctx):
    response = client.get("/station/2/rows")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "rows.js" in html
    assert 'id="rows-boot"' in html
    assert 'id="rows-table" data-station-id="2"' in html
    assert "点击单元格即可改一格" in html or "点任意单元格" in html
    # Headline counterexample is server-rendered for no-JS first paint.
    assert "LINK-A" in html and "LINK-B" in html and "K10+000" in html


def test_state_and_cell_json_contract(client, ctx):
    state = client.get("/station/2/rows/state").get_json()
    assert state["ok"] is True
    assert state["version"] > 0
    assert state["key"]["columns"] == ["路线名称", "起点桩号", "验收日期"]
    b = next(r for r in state["rows"] if r["batch_id"] == "LINK-B")

    response = client.post(
        "/station/2/rows/cell",
        json={"row_id": b["id"], "column": "起点桩号", "value": "K12+000",
              "base_version": state["version"], "base_key_id": state["key"]["id"]},
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    data = response.get_json()
    assert data["ok"] is True
    assert any({r["batch_id"] for r in p["rows"]} == {"LINK-B", "LINK-C"}
               for p in data["added"])

    # Form-encoded requests (and the no-JS-era shape) also work.
    form_response = client.post(
        "/station/2/rows/cell",
        data={"row_id": str(b["id"]), "column": "备注", "value": "表单保存本格"},
    )
    assert form_response.status_code == 200
    assert form_response.get_json()["changed"] is True

    # Validation failure returns JSON 400 and leaves the cell untouched.
    bad = client.post("/station/2/rows/cell",
                      json={"row_id": b["id"], "column": "幽灵列", "value": "x"})
    assert bad.status_code == 400
    assert bad.get_json()["ok"] is False

    assert client.post("/station/999/rows/cell",
                      json={"row_id": 1, "column": "备注", "value": "x"}).status_code == 404
    assert client.get("/station/999/rows/state").status_code == 404


def test_legacy_form_edit_route_still_redirects(client, ctx):
    state = client.get("/station/2/rows/state").get_json()
    a = next(r for r in state["rows"] if r["batch_id"] == "LINK-A")
    response = client.post(
        f"/station/2/row/{a['id']}/edit",
        data={"column": "备注", "value": "无脚本表单保存"},
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/station/2/rows")
    stored = {r["batch_id"]: r for r in dbmod.collect_rows(2)}
    assert stored["LINK-A"]["data"]["备注"] == "无脚本表单保存"


def test_rows_js_passes_syntax_check():
    import shutil
    import subprocess
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available for rows.js syntax check")
    js_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "static", "rows.js")
    completed = subprocess.run([node, "--check", js_path], capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
