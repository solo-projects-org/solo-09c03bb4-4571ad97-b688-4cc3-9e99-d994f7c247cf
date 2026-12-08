#!/usr/bin/env python3
"""Drive the rows-page cell-edit chain and interleaved corrections over HTTP.

Works against a running roadkey stack, e.g. after `docker compose up --build`
or a local `flask --app wsgi:app run`.

    python3 scripts/demo_row_flow.py [BASE_URL]

It walks the exact narrative from the delivery brief:
  Act 1  主验收员在原页把 LINK-B 的起点桩号 K10+000 改成 K12+000
         -> 解开 LINK-A/LINK-B 原两批冲突，又与第三批 LINK-C 撞键。
  Act 2  交错更正：别人改了 LINK-C 别行、收了 LINK-E 新批；
         主页面点「刷新」补齐反例；再用过期页面保存 LINK-D 缺日期草稿；
         别人换键为「终点桩号」后，本格仍可保存且按新键重算。
  Act 3  保存失败（非法列）不生效、输入保留可重试；随后正确重试成功。

The script is a one-shot walkthrough against a seeded station.  To replay the
pristine scenario: `docker compose down -v` then `docker compose up --build`
(or use a fresh DATABASE file locally).
"""

import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5000").rstrip("/")
CHAIN_NAME = "示例站·桩号改单连锁"

failures = []
checks = 0


def check(name, condition, detail=""):
    global checks
    checks += 1
    mark = "PASS" if condition else "FAIL"
    print("  [%s] %s%s" % (mark, name, (" — " + detail) if detail and not condition else ""))
    if not condition:
        failures.append(name)


def http_request(method, path, body=None, raw=None, content_type=None, allow_redirects=True):
    url = BASE + path
    headers = {"Accept": "application/json"}
    data = None
    if raw is not None:
        data = raw
        headers["Content-Type"] = content_type or "application/octet-stream"
    elif body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    if allow_redirects:
        opener = urllib.request.build_opener(urllib.request.HTTPRedirectHandler())
    else:
        opener = urllib.request.build_opener()
    try:
        with opener.open(request, timeout=20) as response:
            text = response.read().decode("utf-8")
            try:
                payload = json.loads(text)
            except (ValueError, json.JSONDecodeError):
                payload = None
            return response.status, payload, text
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(text)
        except (ValueError, json.JSONDecodeError):
            payload = None
        return exc.code, payload, text


def wait_for_server(timeout=40):
    print("等待服务 %s …" % BASE)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            status, _, _ = http_request("GET", "/")
            if status == 200:
                print("服务已就绪。\n")
                return True
        except Exception:
            pass
        time.sleep(1)
    print("服务在 %ds 内未就绪。" % timeout)
    return False


def find_chain_station():
    status, _, html = http_request("GET", "/")
    if status != 200 or not html:
        return 2
    # The chain card links to /station/<id> and contains the chain name.
    for match in re.finditer(r'href="/station/(\d+)"[^>]*>([^<]*)</a>', html):
        sid, title = int(match.group(1)), match.group(2)
        # Card title is the station name link; the name also appears in the
        # card body, so verify via the state endpoint below.
        if "桩号改单连锁" in title:
            return sid
    # Fallback: probe ids in creation order.
    for sid in range(1, 6):
        code, state, _ = http_request("GET", "/station/%d/rows/state" % sid)
        if code == 200 and state and state.get("key"):
            rows = {r["batch_id"] for r in state.get("rows", [])}
            if "LINK-B" in rows:
                return sid
    return 2


def cell_save(sid, row_id, column, value, base_version=None, base_key_id=None):
    body = {"row_id": row_id, "column": column, "value": value}
    if base_version is not None:
        body["base_version"] = base_version
    if base_key_id is not None:
        body["base_key_id"] = base_key_id
    return http_request("POST", "/station/%d/rows/cell" % sid, body=body)


def form_post(path, fields):
    raw = urllib.parse.urlencode(fields).encode("utf-8")
    return http_request("POST", path, raw=raw,
                        content_type="application/x-www-form-urlencoded")


def import_link_e(sid):
    csv_text = (
        "路线名称,起点桩号,终点桩号,验收日期,施工单位,检查人,备注\r\n"
        "绕城高速,K12+000,K12+900,2026-05-01,戊标,孙,交错新批\r\n"
    )
    boundary = "----rkdemo" + uuid.uuid4().hex
    parts = [
        ("--%s\r\nContent-Disposition: form-data; name=\"batch_id\"\r\n\r\n"
         "LINK-E\r\n" % boundary).encode("utf-8"),
        ("--%s\r\nContent-Disposition: form-data; name=\"file\"; "
         "filename=\"demo_连锁_交错批.csv\"\r\nContent-Type: text/csv\r\n\r\n"
         % boundary).encode("utf-8") + csv_text.encode("utf-8") + b"\r\n",
        ("--%s--\r\n" % boundary).encode("utf-8"),
    ]
    raw = b"".join(parts)
    return http_request("POST", "/station/%d/import" % sid, raw=raw,
                        content_type="multipart/form-data; boundary=%s" % boundary)


def problem_pairs(problems):
    return sorted(
        tuple(sorted(r["batch_id"] for r in p["rows"]))
        for p in problems if p["kind"] == "collision"
    )


def main():
    if not wait_for_server():
        return 2
    sid = find_chain_station()
    print("连锁演示站：/station/%d（%s）\n" % (sid, CHAIN_NAME))

    code, state0, _ = http_request("GET", "/station/%d/rows/state" % sid)
    assert code == 200 and state0["ok"], "无法读取行表状态：%s" % code
    by_batch = {r["batch_id"]: r for r in state0["rows"]}
    b_id, c_id, d_id = by_batch["LINK-B"]["id"], by_batch["LINK-C"]["id"], by_batch["LINK-D"]["id"]
    base_version, base_key = state0["version"], state0["key"]["id"]
    print("初始反例：")
    for p in state0["problems"]:
        print("  -", p["kind"], p.get("key") or p.get("columns"),
              [(r["batch_id"], r["line_no"]) for r in p["rows"]])
    check("初始存在 LINK-A/LINK-B 跨批撞键",
          ("LINK-A", "LINK-B") in problem_pairs(state0["problems"]))
    check("初始存在 LINK-D 缺验收日期",
          any(p["kind"] == "missing" and p["rows"][0]["batch_id"] == "LINK-D"
              for p in state0["problems"]))

    # ------------------------------------------------------- Act 1
    print("\n=== 第一幕：原页改一个桩号（LINK-B 起点 K10+000 → K12+000）===")
    code, res, _ = cell_save(sid, b_id, "起点桩号", "K12+000",
                             base_version=base_version, base_key_id=base_key)
    check("保存返回 200", code == 200, "HTTP %s" % code)
    check("走窄读路径（改单行+受影响键组）",
          bool(res and res["read_scope"].startswith("narrow")),
          str(res and res.get("read_scope")))
    check("页面与库一致时 stale=False", res and res["stale"] is False)
    removed_pairs = problem_pairs(res["removed"])
    added_pairs = problem_pairs(res["added"])
    print("  撤下：", [(p["key"], [(r["batch_id"]) for r in p["rows"]]) for p in res["removed"]])
    print("  新增：", [(p["key"], [(r["batch_id"]) for r in p["rows"]]) for p in res["added"]])
    check("撤下原 LINK-A/LINK-B 冲突", ("LINK-A", "LINK-B") in removed_pairs)
    check("列出新 LINK-B/LINK-C 冲突（撞上第三批）", ("LINK-B", "LINK-C") in added_pairs)
    main_version = res["version"]

    code, state1, _ = http_request("GET", "/station/%d/rows/state" % sid)
    check("刷新状态确认仅余 LINK-B/LINK-C 撞键 + LINK-D 缺值",
          problem_pairs(state1["problems"]) == [("LINK-B", "LINK-C")],
          str(problem_pairs(state1["problems"])))

    # ------------------------------------------------------- Act 2
    print("\n=== 第二幕：交错更正（别人改 LINK-C、收 LINK-E）===")
    code, other, _ = cell_save(sid, c_id, "起点桩号", "K14+000")
    check("他人改别行 LINK-C 仍成功", code == 200 and other and other["ok"], "HTTP %s" % code)

    code, _, _ = import_link_e(sid)
    check("他人收批 LINK-E（导入请求完成）", code in (200, 302), "HTTP %s" % code)
    code, state_drift, _ = http_request("GET", "/station/%d/rows/state" % sid)
    e_row = next((r for r in state_drift["rows"] if r["batch_id"] == "LINK-E"), None)
    check("LINK-E 已在库", e_row is not None)
    print("  交错后当前撞键组：", problem_pairs(state_drift["problems"]))

    print("\n--- 主验收员点「刷新反例与行表」（保留其他未提交输入的前端行为）---")
    code, fresh, _ = http_request("GET", "/station/%d/rows/state?base_version=%d"
                                  % (sid, main_version))
    check("刷新返回最新状态", code == 200 and fresh["ok"])
    check("刷新补齐交错变化：LINK-B 现与 LINK-E 撞键（C 已被改走）",
          ("LINK-B", "LINK-E") in problem_pairs(fresh["problems"]),
          str(problem_pairs(fresh["problems"])))
    check("旧的 LINK-B/LINK-C 冲突已不在",
          ("LINK-B", "LINK-C") not in problem_pairs(fresh["problems"]))

    print("\n--- 主页面用过期版本保存 LINK-D 的验收日期草稿 ---")
    code, res_d, _ = cell_save(sid, d_id, "验收日期", "2026-05-06",
                               base_version=main_version, base_key_id=base_key)
    check("过期页面仍可保存本格", code == 200 and res_d and res_d["ok"], "HTTP %s" % code)
    check("服务端标记 stale 并返回漂移事件",
          res_d and res_d["stale"] and len(res_d.get("drift", [])) >= 2,
          str([e.get("kind") for e in (res_d or {}).get("drift", [])]))
    drift_messages = [e.get("message", "") for e in res_d["drift"]]
    check("漂移含他人改别行 LINK-C 与收批 LINK-E",
          any("LINK-C" in message for message in drift_messages)
          and any("LINK-E" in message for message in drift_messages),
          str(drift_messages))
    check("缺值反例随本次更正撤下",
          not any(p["kind"] == "missing" and p["rows"][0]["batch_id"] == "LINK-D"
                  for p in res_d["problems"]))
    main_version = res_d["version"]

    print("\n--- 别人把生效键换成「终点桩号」---")
    code, _, _ = form_post("/station/%d/keys/propose" % sid,
                           {"column": "终点桩号", "note": "交错演练换键"})
    check("登记候选键成功（跟随跳转）", code == 200, "HTTP %s" % code)
    code, _, _ = form_post("/station/%d/keys/activate" % sid, {})
    check("验数并切换成功（跟随跳转）", code == 200, "HTTP %s" % code)
    code, state_key, _ = http_request("GET", "/station/%d/rows/state" % sid)
    check("生效键已为 终点桩号", state_key["key"]["columns"] == ["终点桩号"],
          str(state_key["key"]["columns"]))
    check("新键下全表无反例（终点桩号全有且唯一）", state_key["problems"] == [],
          str([(p["kind"], p.get("key")) for p in state_key["problems"]]))

    print("\n--- 旧页面再保存一格（LINK-A 备注），按提交后的生效键核对 ---")
    a_id = by_batch["LINK-A"]["id"]
    code, res_k, _ = cell_save(sid, a_id, "备注", "主验员交错后补注",
                               base_version=main_version, base_key_id=base_key)
    check("换键后旧页面仍可保存本格", code == 200 and res_k and res_k["ok"], "HTTP %s" % code)
    check("响应告知 key_changed 并按新键返回全量反例",
          res_k and res_k["key_changed"] is True and res_k["key"]["columns"] == ["终点桩号"]
          and res_k["problems"] == [])

    # ------------------------------------------------------- Act 3
    print("\n=== 第三幕：保存失败原子性与重试 ===")
    code, bad, _ = cell_save(sid, b_id, "不存在的列名", "K9+999")
    check("非法列返回 400", code == 400 and bad and bad["ok"] is False, "HTTP %s" % code)
    code, retry, _ = cell_save(sid, b_id, "备注", "失败后重试保存成功")
    check("同一格用合法列重试成功", code == 200 and retry and retry["ok"], "HTTP %s" % code)
    code, state_end, _ = http_request("GET", "/station/%d/rows/state" % sid)
    b_end = next(r for r in state_end["rows"] if r["batch_id"] == "LINK-B")
    check("失败的非法更正未落库", b_end["data"]["起点桩号"] == "K12+000")
    check("重试的备注已落库", b_end["data"]["备注"] == "失败后重试保存成功")

    print("\n=== 最终状态 ===")
    print("  版本 v%s，生效键 %s，反例 %d 条" % (
        state_end["version"], " + ".join(state_end["key"]["columns"]),
        len(state_end["problems"])))
    page_code, _, page_html = http_request("GET", "/station/%d/rows" % sid)
    check("行表页面 200 且加载 rows.js", page_code == 200 and "rows.js" in page_html)

    print("\n共 %d 项检查，%d 项失败。" % (checks, len(failures)))
    if failures:
        print("失败项：" + "；".join(failures))
        return 1
    print("全部通过。可在浏览器打开 %s/station/%d/rows 查看最终页面。" % (BASE, sid))
    return 0


if __name__ == "__main__":
    sys.exit(main())
