/* Rows page: in-place single-cell saving with incremental counterexample
 * updates.  Vanilla JS, no build step.  All DOM updates are surgical so
 * editors open in other cells (uncommitted input) survive save and refresh.
 */
(function () {
  "use strict";

  var bootEl = document.getElementById("rows-boot");
  var boot = {};
  try {
    boot = JSON.parse(bootEl.textContent || "{}");
  } catch (err) {
    boot = {};
  }

  var state = {
    version: boot.version || 0,
    key: boot.key || null,
    problems: Array.isArray(boot.problems) ? boot.problems : []
  };

  var tbody = document.getElementById("problem-tbody");
  var emptyEl = document.getElementById("problem-empty");
  var countEl = document.getElementById("problem-count");
  var keyLabel = document.getElementById("active-key-columns");
  var keyIdLine = document.getElementById("key-id-line");
  var statusEl = document.getElementById("sync-status");
  var toastEl = document.getElementById("toast");
  var driftBanner = document.getElementById("drift-banner");
  var driftText = document.getElementById("drift-text");
  var refreshBtn = document.getElementById("refresh-problems");
  var driftRefreshBtn = document.getElementById("drift-refresh");
  var rowsTable = document.getElementById("rows-table");

  /* ------------------------------------------------------------ helpers */

  function escapeHtml(value) {
    return String(value === null || value === undefined ? "" : value).replace(
      /[&<>"']/g,
      function (ch) {
        return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
      }
    );
  }

  function problemType(p) {
    if (p.kind === "missing") return "缺值";
    return p.scope === "batch" ? "批内撞键" : "跨批撞键";
  }

  function problemPlaces(p) {
    return (p.rows || []).map(function (r) {
      return "批 <code>" + escapeHtml(r.batch_id) + "</code> 第 " + r.line_no + " 行";
    }).join("；");
  }

  function problemDetail(p) {
    if (p.kind === "missing") {
      return "缺 " + (p.columns || []).map(escapeHtml).join("、");
    }
    return "<code>" + (p.key || []).map(escapeHtml).join(" | ") + "</code>";
  }

  function setStatus(text) {
    if (statusEl) statusEl.textContent = text;
  }

  var toastTimer = null;
  function showToast(message, kind) {
    if (!toastEl) return;
    toastEl.hidden = false;
    toastEl.className = "toast " + (kind || "ok");
    toastEl.textContent = message;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toastEl.hidden = true; }, 8000);
  }

  /* Pure patch merge: drop every problem that belonged to the edited row
   * before the save, then add the current problems touching that row. */
  function mergePatch(currentProblems, patch) {
    patch = patch || {};
    var replaced = {};
    (patch.replaced_pids || []).forEach(function (pid) { replaced[pid] = true; });
    var next = (currentProblems || []).filter(function (p) {
      return !replaced[p.pid];
    });
    (patch.problems || []).forEach(function (p) {
      if (!next.some(function (q) { return q.pid === p.pid; })) next.push(p);
    });
    return next;
  }

  /* --------------------------------------------------- problem panel */

  function renderProblems() {
    if (!tbody) return;
    if (!state.problems.length) {
      tbody.innerHTML = "";
      if (emptyEl) emptyEl.hidden = false;
    } else {
      if (emptyEl) emptyEl.hidden = true;
      tbody.innerHTML = state.problems.map(function (p) {
        return '<tr data-pid="' + escapeHtml(p.pid) + '">' +
          "<td>" + problemType(p) + "</td>" +
          "<td>" + problemPlaces(p) + "</td>" +
          "<td>" + problemDetail(p) + "</td></tr>";
      }).join("");
    }
    if (countEl) {
      countEl.textContent = state.problems.length ? "（" + state.problems.length + " 条）" : "";
    }
    if (keyLabel) {
      keyLabel.textContent = state.key && state.key.columns && state.key.columns.length
        ? state.key.columns.join(" + ") : "（尚未定键）";
    }
    if (keyIdLine) {
      keyIdLine.textContent = state.key ? "键组 #" + state.key.id : "";
    }
    var panel = document.getElementById("problem-panel");
    if (panel) panel.dataset.version = String(state.version);
  }

  function showDrift(drift, keyChanged) {
    if (!drift || !drift.length) {
      if (keyChanged && driftBanner) {
        driftText.textContent = "生效键已被他人切换为「" +
          (state.key ? state.key.columns.join(" + ") : "?") +
          "」；反例已按提交时的生效键补齐，可点「刷新整表对齐」全量复核。";
        driftText.style.whiteSpace = "normal";
        driftBanner.hidden = false;
      } else if (driftBanner) {
        driftBanner.hidden = true;
      }
      return;
    }
    var lines = [];
    if (keyChanged) {
      lines.push("生效键已被他人切换为「" +
        (state.key ? state.key.columns.join(" + ") : "?") + "」。");
    }
    lines.push("本页打开后库内还有 " + drift.length + " 条交错变化：");
    drift.slice(-8).forEach(function (e) { lines.push("· " + e.message); });
    if (drift.length > 8) lines.push("… 其余可刷新查看");
    driftText.textContent = lines.join("\n");
    driftText.style.whiteSpace = "pre-line";
    driftBanner.hidden = false;
  }

  function hideDrift() {
    if (driftBanner) driftBanner.hidden = true;
  }

  /* -------------------------------------------------------- row cells */

  function cellDisplayHtml(value) {
    if (value === null || value === undefined || value === "") {
      return '<span class="missing">（空）</span>';
    }
    return escapeHtml(value);
  }

  function renderCell(td, value) {
    td.classList.remove("editing");
    td.dataset.value = value === null || value === undefined ? "" : String(value);
    td.innerHTML = '<span class="cell-text">' + cellDisplayHtml(value) + "</span>" +
      '<span class="cell-pencil" aria-hidden="true">✎</span>';
  }

  function findCell(rowId, column) {
    var cells = rowsTable.querySelectorAll("td.cell");
    for (var i = 0; i < cells.length; i++) {
      if (String(cells[i].dataset.rowId) === String(rowId) &&
          cells[i].dataset.column === column) {
        return cells[i];
      }
    }
    return null;
  }

  function updateRowCells(row, flash) {
    if (!row) return;
    Object.keys(row.data || {}).forEach(function (column) {
      var td = findCell(row.id, column);
      // Never overwrite a cell whose editor is open: its draft is unsaved.
      if (td && !td.classList.contains("editing")) {
        renderCell(td, row.data[column]);
      }
    });
    if (flash) {
      var tr = rowsTable.querySelector('tr[data-row-id="' + row.id + '"]');
      if (tr) {
        tr.classList.remove("row-flash");
        void tr.offsetWidth; // restart the highlight animation
        tr.classList.add("row-flash");
      }
    }
  }

  /* ------------------------------------------------------------- API */

  function stationId() {
    return rowsTable.dataset.stationId;
  }

  function api(url, options) {
    return fetch(url, options).then(function (resp) {
      return resp.json().catch(function () { return null; }).then(function (data) {
        if (!resp.ok || !data || data.ok === false) {
          var err = new Error((data && data.error) || ("服务器返回 HTTP " + resp.status));
          err.status = resp.status;
          err.data = data;
          throw err;
        }
        return data;
      });
    });
  }

  function saveCell(rowId, column, value) {
    return api("/station/" + stationId() + "/rows/cell", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify({
        row_id: rowId,
        column: column,
        value: value,
        base_version: state.version,
        base_key_id: state.key ? state.key.id : null
      })
    });
  }

  function refreshState() {
    return api("/station/" + stationId() + "/rows/state?base_version=" +
      encodeURIComponent(state.version), { headers: { "Accept": "application/json" } });
  }

  function summarizeChanges(data) {
    function label(p) {
      if (p.kind === "missing") return "缺值（" + (p.columns || []).join("、") + "）";
      return problemType(p) + "（" + (p.key || []).join(" | ") + "）";
    }
    var parts = [];
    if (data.removed && data.removed.length) {
      parts.push("撤下冲突/缺值 " + data.removed.map(label).join("；"));
    }
    if (data.added && data.added.length) {
      parts.push("新出现 " + data.added.map(label).join("；"));
    }
    if (!data.changed) return "单元格值未变化。";
    if (!parts.length) return "已保存；该格不在生效键上，反例无变化。";
    return "已保存：" + parts.join("；") + "。";
  }

  function applySave(data) {
    state.version = data.version;
    state.key = data.key || null;
    if (data.problems) {
      // Drift or key switch: server reconciled the whole panel under the
      // apply-time effective key.
      state.problems = data.problems;
      renderProblems();
      showDrift(data.drift || [], data.key_changed);
    } else {
      state.problems = mergePatch(state.problems, data.patch);
      renderProblems();
      hideDrift();
    }
    updateRowCells(data.row, true);
    var scopeNote = data.read_scope && data.read_scope.indexOf("narrow") === 0
      ? "（窄读：改单行 + 受影响键组 " +
        ((data.read_stats && data.read_stats.group_rows) || 0) + " 行明细）"
      : "（检测到交错变化，已全量补齐反例）";
    setStatus("已保存 · 页面版本 v" + state.version +
      (data.stale ? " · 库内有交错变化" : " · 页面与库一致") + " " + scopeNote);
    showToast(summarizeChanges(data) +
      (data.stale && data.problems ? " 其间的反例变化已一并补齐。" : ""), "ok");
  }

  /* ------------------------------------------------------- editors */

  function startEdit(td) {
    if (td.classList.contains("editing")) {
      var existing = td.querySelector("input.cell-input");
      if (existing) { existing.focus(); existing.select(); }
      return;
    }
    var savedValue = td.dataset.value || "";
    td.classList.add("editing");
    td.innerHTML =
      '<span class="cell-editor">' +
        '<input class="cell-input" type="text" value="' + escapeHtml(savedValue) +
          '" aria-label="编辑 ' + escapeHtml(td.dataset.column) + '">' +
        '<button type="button" class="small cell-save-btn">保存</button>' +
        '<button type="button" class="small ghost cell-cancel-btn">取消</button>' +
        '<span class="cell-error" role="alert"></span>' +
      "</span>";
    var input = td.querySelector("input.cell-input");
    var errorEl = td.querySelector(".cell-error");
    var saveBtn = td.querySelector(".cell-save-btn");
    var cancelBtn = td.querySelector(".cell-cancel-btn");
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);

    var busy = false;
    function setBusy(b) {
      busy = b;
      saveBtn.disabled = b;
      cancelBtn.disabled = b;
      input.disabled = b;
    }
    function cancelEdit() {
      // Restore the last saved display; any typed draft is discarded only by
      // explicit Cancel.
      renderCell(td, td.dataset.value);
    }
    function submit() {
      if (busy) return;
      var draft = input.value;
      setBusy(true);
      errorEl.textContent = "";
      saveCell(Number(td.dataset.rowId), td.dataset.column, draft)
        .then(function (data) {
          applySave(data);
          // Close this editor and show the persisted value; sibling open
          // editors were skipped by updateRowCells and keep their drafts.
          renderCell(td, data.row.data[data.edit.column]);
        })
        .catch(function (err) {
          // Atomic failure: server changed nothing; keep the draft and let
          // the inspector retry in place.
          setBusy(false);
          errorEl.textContent = err.message || "保存失败";
          input.focus();
          showToast("保存失败：" + (err.message || "网络错误") +
            "。本次更正与反例变化均未生效，输入已保留，可重试。", "error");
        });
    }

    saveBtn.addEventListener("click", submit);
    cancelBtn.addEventListener("click", cancelEdit);
    input.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") { ev.preventDefault(); submit(); }
      else if (ev.key === "Escape") { ev.preventDefault(); cancelEdit(); }
    });
  }

  rowsTable.addEventListener("click", function (ev) {
    var td = ev.target.closest ? ev.target.closest("td.cell.editable") : null;
    if (!td || !rowsTable.contains(td)) return;
    if (td.classList.contains("editing")) return; // editor buttons handle it
    startEdit(td);
  });

  rowsTable.addEventListener("keydown", function (ev) {
    var target = ev.target;
    if (!target.closest) return;
    var td = target.closest("td.cell.editable");
    if (!td || td.classList.contains("editing")) return;
    if (ev.key === "Enter" || ev.key === " " || ev.key === "Spacebar") {
      ev.preventDefault();
      startEdit(td);
    }
  });

  /* ------------------------------------------------------- refresh */

  function doRefresh(button) {
    if (button) button.disabled = true;
    setStatus("刷新中…");
    refreshState().then(function (data) {
      state.version = data.version;
      state.key = data.key || null;
      state.problems = data.problems || [];
      renderProblems();
      (data.rows || []).forEach(function (row) { updateRowCells(row, false); });
      hideDrift();
      setStatus("已刷新到最新 · 页面版本 v" + state.version);
      showToast("已刷新反例与行表（v" + state.version +
        "）；其他未提交的输入保持不变。", "ok");
    }).catch(function (err) {
      setStatus("刷新失败（仍可继续编辑）");
      showToast("刷新失败：" + (err.message || "网络错误") + "；未提交输入仍保留。", "error");
    }).finally(function () {
      if (button) button.disabled = false;
    });
  }

  if (refreshBtn) refreshBtn.addEventListener("click", function () { doRefresh(refreshBtn); });
  if (driftRefreshBtn) driftRefreshBtn.addEventListener("click", function () { doRefresh(driftRefreshBtn); });

  /* ----------------------------------------------------------- init */

  renderProblems();
  setStatus("页面版本 v" + state.version + " · 点击单元格即可改一格");

  // Exposed for lightweight DOM-logic tests / debugging.
  window.RowCellPage = {
    state: state,
    mergePatch: mergePatch,
    renderProblems: renderProblems,
    applySave: applySave,
    renderCell: renderCell
  };
})();
