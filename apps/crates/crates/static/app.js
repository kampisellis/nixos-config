window.CratesUI = (() => {
  function escapeHtml(s) {
    return String(s || "").replace(/[&<>"']/g, ch => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch]));
  }

  function formatDuration(sec) {
    const n = Number(sec);
    if (!Number.isFinite(n) || n <= 0) return "—";
    const total = Math.round(n);
    if (total >= 3600) {
      const h = Math.floor(total / 3600);
      const m = Math.floor((total % 3600) / 60);
      const s = total % 60;
      return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
    }
    const m = Math.floor(total / 60);
    const s = total % 60;
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  function shortCrateName(crateRel) {
    const cr = String(crateRel || "").trim();
    if (!cr) return "—";
    if (cr === "_Προς_Έλεγχο") return "Προς Έλεγχο";
    const leaf = cr.split("/").pop() || cr;
    return leaf.replace(/^\d+_/, "").trim() || leaf;
  }

  function toast(msg, isError = false) {
    const el = document.getElementById("global-toast");
    if (!el) return;
    el.textContent = msg;
    el.style.borderColor = isError ? "var(--red)" : "var(--border-strong)";
    el.classList.add("show");
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.remove("show"), 4200);
  }

  async function api(url, options = {}) {
    const opts = {
      headers: {
        "Content-Type": "application/json",
        "X-Requested-With": "CratesUI",
        ...(options.headers || {}),
      },
      ...options,
    };
    const resp = await fetch(url, opts);
    let data = {};
    try {
      data = await resp.json();
    } catch (_e) {
      data = { ok: false, error: `HTTP ${resp.status}` };
    }
    if (!resp.ok || data.ok === false) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }
    return data;
  }

  let _modalConfirmFn = null;

  function openConfirm({ title, bodyHtml, confirmLabel = "Επιβεβαίωση", danger = false, requireStep2 = true, onConfirm }) {
    const bd = document.getElementById("confirm-modal");
    const tEl = document.getElementById("modal-title");
    const bEl = document.getElementById("modal-body");
    const cBtn = document.getElementById("modal-confirm-btn");
    const chkWrap = document.getElementById("modal-step2-wrap");
    const chk = document.getElementById("modal-step2-check");

    tEl.textContent = title;
    bEl.innerHTML = bodyHtml;
    cBtn.textContent = confirmLabel;
    cBtn.className = `btn ${danger ? "btn-danger" : "btn-primary"}`;

    if (requireStep2) {
      chkWrap.classList.remove("hidden");
      chk.checked = false;
      cBtn.disabled = true;
      chk.onchange = () => { cBtn.disabled = !chk.checked; };
    } else {
      chkWrap.classList.add("hidden");
      cBtn.disabled = false;
    }

    _modalConfirmFn = onConfirm;
    bd.classList.add("open");
  }

  function closeModal() {
    const bd = document.getElementById("confirm-modal");
    if (bd) bd.classList.remove("open");
    _modalConfirmFn = null;
  }

  document.addEventListener("DOMContentLoaded", () => {
    const bd = document.getElementById("confirm-modal");
    const cBtn = document.getElementById("modal-confirm-btn");
    const cancelBtn = document.getElementById("modal-cancel-btn");
    if (cancelBtn) cancelBtn.onclick = closeModal;
    if (bd) {
      bd.addEventListener("click", (e) => {
        if (e.target === bd) closeModal();
      });
    }
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeModal();
    });
    if (cBtn) {
      cBtn.onclick = async () => {
        const fn = _modalConfirmFn;
        closeModal();
        if (fn) await fn();
      };
    }
  });

  async function pollJobsUntilIdle(onDone) {
    const timer = setInterval(async () => {
      try {
        const st = await api("/api/jobs");
        if (!st.pipeline_running) {
          clearInterval(timer);
          if (onDone) onDone(st);
        }
      } catch (_e) {
        clearInterval(timer);
      }
    }, 2000);
  }

  function initTableSort(root = document) {
    root.querySelectorAll("table").forEach((tbl) => {
      const ths = tbl.querySelectorAll("thead th[data-sort]");
      if (!ths.length) return;
      ths.forEach((th, _i) => {
        if (th.dataset.sortBound) return;
        th.dataset.sortBound = "1";
        th.addEventListener("click", () => {
          const tbody = tbl.querySelector("tbody");
          if (!tbody) return;
          const allThs = Array.from(th.parentElement.children);
          const colIdx = allThs.indexOf(th);
          const asc = !th.classList.contains("sort-asc");
          allThs.forEach((h) => h.classList.remove("sort-asc", "sort-desc"));
          th.classList.add(asc ? "sort-asc" : "sort-desc");

          const sortType = th.dataset.sort || "text";
          const rows = Array.from(tbody.querySelectorAll("tr"));
          rows.sort((ra, rb) => {
            const ca = ra.children[colIdx];
            const cb = rb.children[colIdx];
            const va = (ca?.dataset?.sortVal ?? ca?.textContent ?? "").trim();
            const vb = (cb?.dataset?.sortVal ?? cb?.textContent ?? "").trim();
            let cmp = 0;
            if (sortType === "num") {
              const na = parseFloat(va.replace(/[^\d.-]/g, "")) || 0;
              const nb = parseFloat(vb.replace(/[^\d.-]/g, "")) || 0;
              cmp = na - nb;
            } else {
              cmp = va.localeCompare(vb, "el", { sensitivity: "base" });
            }
            return asc ? cmp : -cmp;
          });
          rows.forEach((r) => tbody.appendChild(r));
        });
      });
    });
  }

  function renderJobsDrawer(st) {
    const activeWrap = document.getElementById("jobs-active-wrap");
    const histWrap = document.getElementById("jobs-history-wrap");
    const clearBtn = document.getElementById("jobs-clear-btn");
    const cntBadge = document.getElementById("jobs-drawer-count");
    if (!activeWrap || !histWrap) return;

    const activeItems = [];
    if (st.pipeline_running && st.pipeline_job) activeItems.push({ ...st.pipeline_job, _kind: "pipeline" });
    if (st.drain_running && st.drain_job) activeItems.push({ ...st.drain_job, _kind: "drain" });

    if (activeItems.length) {
      activeWrap.innerHTML = activeItems.map((j) => `
        <div class="jobs-item">
          <div>
            <span class="dot dot-live" style="margin-right:6px"></span>
            <strong>${escapeHtml(j.batch_id || j.kind)}</strong>
            <span class="text-2">· ${escapeHtml(j.step || j.kind)}</span>
          </div>
          <div class="row-flex">
            ${j._kind === "pipeline" ? '<button type="button" class="btn btn-sm btn-danger" id="jobs-cancel-pipeline-btn">Ακύρωση</button>' : '<a class="btn btn-sm" href="/downloads">Έλεγχος &rarr;</a>'}
          </div>
        </div>
      `).join("");
      const cancelBtn = document.getElementById("jobs-cancel-pipeline-btn");
      if (cancelBtn) {
        cancelBtn.onclick = async () => {
          try {
            await api("/api/jobs/cancel", { method: "POST", body: "{}" });
            toast("Στάλθηκε αίτημα ακύρωσης…");
            setTimeout(async () => {
              renderJobsDrawer(await api("/api/jobs"));
            }, 700);
          } catch (err) {
            toast(err.message, true);
          }
        };
      }
    } else {
      activeWrap.innerHTML = '<div class="muted" style="font-size:12.5px">Καμία ενεργή εργασία.</div>';
    }

    const hist = st.history || [];
    if (cntBadge) cntBadge.textContent = String(hist.length);
    if (clearBtn) clearBtn.disabled = hist.length === 0;
    if (hist.length) {
      histWrap.innerHTML = hist.slice(0, 10).map((j) => {
        const tone = j.status === "completed" ? "ok" : (j.status === "cancelled" || j.status === "paused" ? "warn" : "bad");
        const stText = j.status === "completed" ? "Ολοκληρώθηκε" : (j.status === "cancelled" ? "Ακυρώθηκε" : (j.status === "paused" ? "Παύση" : "Αποτυχία"));
        return `
          <div class="jobs-item">
            <div>
              <span class="dot dot-${tone}" style="margin-right:6px"></span>
              <strong>${escapeHtml(j.batch_id || j.kind)}</strong>
              <span class="muted">· ${escapeHtml(j.kind)} · ${escapeHtml(stText)}</span>
              ${j.error ? `<span class="text-bad" style="margin-left:6px">${escapeHtml(j.error)}</span>` : ""}
            </div>
            <span class="muted tabular">${escapeHtml((j.finished_at || j.started_at || "").replace("T", " ").slice(0, 16))}</span>
          </div>
        `;
      }).join("");
    } else {
      histWrap.innerHTML = '<div class="muted" style="font-size:12.5px">Το ιστορικό είναι κενό.</div>';
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    initTableSort();
    const drawer = document.getElementById("jobs-drawer");
    const toggleBtn = document.getElementById("jobs-toggle-btn");
    const closeBtn = document.getElementById("jobs-close-btn");
    const clearBtn = document.getElementById("jobs-clear-btn");

    if (toggleBtn && drawer) {
      toggleBtn.onclick = async () => {
        const opening = drawer.classList.contains("hidden");
        drawer.classList.toggle("hidden", !opening);
        if (opening) {
          try {
            renderJobsDrawer(await api("/api/jobs"));
          } catch (_e) {}
        }
      };
    }
    if (closeBtn && drawer) {
      closeBtn.onclick = () => drawer.classList.add("hidden");
    }
    if (clearBtn) {
      clearBtn.onclick = async () => {
        try {
          await api("/api/jobs/history/clear", { method: "POST", body: "{}" });
          renderJobsDrawer(await api("/api/jobs"));
          toast("Το ιστορικό εργασιών καθαρίστηκε.");
        } catch (err) {
          toast(err.message, true);
        }
      };
    }
  });

  return {
    escapeHtml,
    formatDuration,
    shortCrateName,
    toast,
    api,
    openConfirm,
    closeModal,
    pollJobsUntilIdle,
    initTableSort,
  };
})();
