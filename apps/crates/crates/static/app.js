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

  return {
    escapeHtml,
    formatDuration,
    shortCrateName,
    toast,
    api,
    openConfirm,
    closeModal,
    pollJobsUntilIdle,
  };
})();
