(function () {
  "use strict";

  const boot = document.getElementById("shareBootstrap");
  const token = (boot && boot.dataset.token) || "";

  const state = {
    share: null,
    files: [],
    thumbPollTimer: null,
  };

  const els = {
    shareTitle: document.getElementById("shareTitle"),
    shareMeta: document.getElementById("shareMeta"),
    shareAuthBox: document.getElementById("shareAuthBox"),
    shareVisitorInput: document.getElementById("shareVisitorInput"),
    sharePasswordInput: document.getElementById("sharePasswordInput"),
    shareAuthBtn: document.getElementById("shareAuthBtn"),
    shareAuthStatus: document.getElementById("shareAuthStatus"),
    shareMainBox: document.getElementById("shareMainBox"),
    shareUploadBox: document.getElementById("shareUploadBox"),
    shareFolderSelect: document.getElementById("shareFolderSelect"),
    shareUploadBtn: document.getElementById("shareUploadBtn"),
    shareFileInput: document.getElementById("shareFileInput"),
    shareUploadStatus: document.getElementById("shareUploadStatus"),
    shareFileGrid: document.getElementById("shareFileGrid"),
  };

  const htmlEscapeEl = document.createElement("span");

  function esc(value) {
    htmlEscapeEl.textContent = String(value == null ? "" : value);
    return htmlEscapeEl.innerHTML.replace(/"/g, "&quot;").replace(/'/g, "&#039;");
  }

  function showStatus(el, message, kind = "ok") {
    if (!el) return;
    if (!message) {
      el.classList.add("hidden");
      el.classList.remove("ok", "error");
      el.textContent = "";
      return;
    }
    el.classList.remove("hidden");
    el.classList.remove("ok", "error");
    el.classList.add(kind === "ok" ? "ok" : "error");
    el.textContent = message;
  }

  const PRIMARY_UPLOAD_ALLOWED_EXTS = new Set([".stl", ".step", ".zip", ".3mf", ".obj"]);
  const PRIMARY_UPLOAD_ALLOWED_LABEL = ".stl, .step, .zip, .3mf og .obj";

  function fileExt(filename) {
    const name = String(filename || "").trim().toLowerCase();
    const idx = name.lastIndexOf(".");
    return idx >= 0 ? name.slice(idx) : "";
  }

  function isSupportedPrimaryUpload(file) {
    return !!file && PRIMARY_UPLOAD_ALLOWED_EXTS.has(fileExt(file.name));
  }

  function unsupportedPrimaryUploadMessage(files) {
    const list = Array.from(files || []).filter(Boolean);
    const names = list.slice(0, 3).map((file) => String(file && file.name ? file.name : "Fil")).join(", ");
    const extra = list.length > 3 ? ` +${list.length - 3} flere` : "";
    const subject = list.length === 1 ? names : `${list.length} filer${names ? ` (${names}${extra})` : ""}`;
    return `${subject} understøttes ikke. Upload kun ${PRIMARY_UPLOAD_ALLOWED_LABEL} filer.`;
  }

  async function api(path, options = {}) {
    const init = Object.assign({ credentials: "same-origin" }, options);
    if (init.body && typeof init.body === "object" && !(init.body instanceof FormData)) {
      init.headers = Object.assign({}, init.headers, { "Content-Type": "application/json" });
      init.body = JSON.stringify(init.body);
    }
    const res = await fetch(path, init);
    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { ok: false, error: text || "Ugyldigt svar" };
    }
    if (!res.ok || data.ok === false) {
      const err = new Error((data && data.error) || `HTTP ${res.status}`);
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function filePreviewHtml(file) {
    const displayName = fileDisplayName(file);
    if (file.thumb_url) {
      return `<img class="${file.is_3d_openable ? "mesh-thumb" : ""}" src="${esc(file.thumb_url)}" alt="${esc(displayName)}" loading="lazy">`;
    }
    if (file.external_cover_url) {
      return `<img src="${esc(file.external_cover_url)}" alt="${esc(displayName || "Link")}" loading="lazy" decoding="async">`;
    }
    if (String(file.mime_type || "").startsWith("image/")) {
      return `<img src="${esc(file.content_url)}" alt="${esc(file.filename)}" loading="lazy">`;
    }
    if (String(file.mime_type || "").startsWith("video/")) {
      return `<video src="${esc(file.content_url)}" muted preload="metadata" controls></video>`;
    }
    if (file.is_3d) {
      if (String(file.thumb_status || "").toLowerCase() === "error") {
        return `<div class="placeholder">Thumbnail fejl</div>`;
      }
      return `<div class="placeholder">Genererer 3D thumbnail...</div>`;
    }
    return `<div class="placeholder">${esc(file.ext || "fil").toUpperCase()}</div>`;
  }

  function fileDisplayName(file) {
    const externalTitle = String((file && file.external_title) || "").trim();
    if (externalTitle) return externalTitle;
    return String((file && file.filename) || "-").trim() || "-";
  }

  function fileExternalSourceLabel(file) {
    const explicit = String((file && file.external_source) || "").trim();
    if (explicit) return explicit;
    const rawUrl = String((file && file.external_url) || "").trim();
    if (!rawUrl) return "";
    try {
      const parsed = new URL(rawUrl);
      return parsed.hostname.replace(/^www\./i, "");
    } catch (_err) {
      return "";
    }
  }

  function fileTypeBadgeHtml(file) {
    const rawExt = String((file && file.ext) || fileExt(file && file.filename) || "").trim();
    const label = file && file.is_external_link ? "LINK" : (rawExt.replace(/^\./, "").toUpperCase() || "FIL");
    const cls = label.toLowerCase().replace(/[^a-z0-9]+/g, "-") || "file";
    return `<span class="file-ext-badge file-ext-${esc(cls)}" title="Filtype: ${esc(label)}">${esc(label)}</span>`;
  }

  function renderFiles() {
    if (!els.shareFileGrid) return;
    syncThumbPoller();
    if (!state.files.length) {
      els.shareFileGrid.innerHTML = `<div class="panel"><p class="hint">Ingen filer i delingen endnu.</p></div>`;
      return;
    }
    els.shareFileGrid.innerHTML = state.files
      .map((file) => {
        const id = Number(file.id || 0);
        const displayName = fileDisplayName(file);
        const externalSource = fileExternalSourceLabel(file);
        const metaParts = [];
        if (externalSource) metaParts.push(externalSource);
        const note = String(file.note || "").trim();
        if (note) metaParts.push(note);
        metaParts.push(`Antal: ${Number(file.quantity || 1)}`);
        return `
          <article class="file-card" data-file-id="${id}">
            <div class="file-preview">${fileTypeBadgeHtml(file)}${filePreviewHtml(file)}</div>
            <div class="file-body">
              <div class="file-name">${esc(displayName)}</div>
              <div class="file-meta">${esc(metaParts.join("  -  "))}</div>
              <div class="file-actions">
                ${file.is_3d_openable ? `<button class="btn" type="button" data-view-id="${id}">3D</button>` : ""}
                <a class="btn" href="${esc(file.external_url || file.download_url)}" target="_blank" rel="noopener">${file.external_url ? "Åbn link" : "Download"}</a>
                ${state.share && state.share.can_delete ? `<button class="btn danger" data-delete-id="${id}">Slet</button>` : ""}
              </div>
            </div>
          </article>
        `;
      })
      .join("");
  }

  function pendingThumbs() {
    return state.files.filter(f => f.thumb_supported && !f.thumb_url && ["queued", "processing"].includes(f.thumb_status));
  }

  function syncThumbPoller() {
    clearTimeout(state.thumbPollTimer);
    if (!document.hidden && !state.polling && pendingThumbs().length) {
      state.thumbPollTimer = setTimeout(pollThumbnails, 5000);
    }
  }

  async function pollThumbnails() {
    const files = state.files;
    const pending = pendingThumbs();
    state.polling = true;
    try {
      for (let i = 0; i < pending.length; i += 200) {
        const batch = pending.slice(i, i + 200);
        const data = await api("/api/share/" + encodeURIComponent(token) + "/thumbnails", {
          method:"POST", body:{file_ids:batch.map(f => f.id)}, signal:AbortSignal.timeout?.(15000)
        });
        if (state.files !== files) return;
        const updates = new Map(data.items.map(f => [f.id, f]));
        for (const file of batch) {
          const status = updates.get(file.id);
          const card = els.shareFileGrid.querySelector('[data-file-id="' + file.id + '"]');
          if (!status) {
            card?.remove();
            files.splice(files.indexOf(file), 1);
            continue;
          }
          Object.assign(file, status);
          if (card && file.thumb_url) card.querySelector(".file-preview").innerHTML = fileTypeBadgeHtml(file) + filePreviewHtml(file);
        }
      }
    } catch (err) {
      if ([401,403].includes(err.status) && state.files === files) {
        state.files = [];
        renderFiles();
        showStatus(els.shareAuthStatus, err.message, "error");
      }
    } finally {
      state.polling = false;
      syncThumbPoller();
    }
  }

  document.addEventListener("visibilitychange", syncThumbPoller);

  async function loadFiles() {
    const data = await api(`/api/share/${encodeURIComponent(token)}/files`);
    state.files = Array.isArray(data.items) ? data.items : [];
    renderFiles();
  }

  async function loadShareInfo() {
    try {
      const data = await api(`/api/share/${encodeURIComponent(token)}/info`);
      state.share = data.share || null;
      applyShareState();
      await loadFiles();
    } catch (err) {
      const needsAuth = err.data && err.data.requires_auth;
      if (needsAuth) {
        if (els.shareAuthBox) els.shareAuthBox.classList.remove("hidden");
        if (els.shareMainBox) els.shareMainBox.classList.add("hidden");
        showStatus(els.shareAuthStatus, err.message || "Adgang kræver login", "error");
        return;
      }
      showStatus(els.shareAuthStatus, err.message || "Kunne ikke åbne delingen", "error");
    }
  }

  function applyShareState() {
    if (!state.share) return;
    if (els.shareAuthBox) els.shareAuthBox.classList.add("hidden");
    if (els.shareMainBox) els.shareMainBox.classList.remove("hidden");
    if (els.shareTitle) els.shareTitle.textContent = state.share.share_name || "Delt mappe";
    if (els.shareMeta) {
      const folders = Array.isArray(state.share.folder_paths) ? state.share.folder_paths.join(", ") : "-";
      els.shareMeta.textContent = `Mapper: ${folders}  -  Rettighed: ${state.share.permission || "view"}`;
    }
    if (els.shareUploadBox) {
      els.shareUploadBox.classList.toggle("hidden", !state.share.can_upload);
    }
    if (els.shareFolderSelect) {
      const folders = Array.isArray(state.share.folder_paths) ? state.share.folder_paths : [];
      els.shareFolderSelect.innerHTML = folders.map((f) => `<option value="${esc(f)}">${esc(f)}</option>`).join("");
    }
  }

  async function authShare() {
    const password = (els.sharePasswordInput && els.sharePasswordInput.value) || "";
    const visitorName = (els.shareVisitorInput && els.shareVisitorInput.value) || "";
    await api(`/api/share/${encodeURIComponent(token)}/auth`, {
      method: "POST",
      body: { password, visitor_name: visitorName },
    });
    showStatus(els.shareAuthStatus, "", "ok");
    await loadShareInfo();
  }

  function makeClientUploadId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return `upload-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  }

  async function setShareUploadThumbnailDefer(deferToken, active) {
    const action = active ? "start" : "finish";
    return api(`/api/share/${encodeURIComponent(token)}/upload/thumbnail-defer/${action}`, {
      method: "POST",
      body: { token: deferToken },
    });
  }

  function uploadSingleTus(file, folder, clientUploadId, onProgress) {
    return new Promise((resolve, reject) => {
      if (!(window.tus && typeof window.tus.Upload === "function")) {
        reject(new Error("tus-js-client er ikke tilgængelig"));
        return;
      }
      const upload = new window.tus.Upload(file, {
        endpoint: `/api/share/${encodeURIComponent(token)}/upload/tus`,
        chunkSize: 8 * 1024 * 1024,
        retryDelays: [0, 1500, 3000, 5000],
        removeFingerprintOnSuccess: true,
        metadata: {
          filename: file.name,
          folder: folder,
          lastModified: String(file.lastModified || 0),
          clientUploadId: clientUploadId,
        },
        onError: reject,
        onProgress: (uploadedBytes, totalBytes) => {
          if (typeof onProgress === "function") onProgress(uploadedBytes, totalBytes);
        },
        onSuccess: resolve,
      });
      upload.findPreviousUploads().then((previousUploads) => {
        if (previousUploads && previousUploads.length) {
          upload.resumeFromPreviousUpload(previousUploads[0]);
        }
        upload.start();
      }).catch(() => upload.start());
    });
  }

  async function startUpload(files) {
    const rawList = Array.from(files || []);
    if (!rawList.length) return;
    const unsupported = rawList.filter((file) => !isSupportedPrimaryUpload(file));
    const list = rawList.filter((file) => isSupportedPrimaryUpload(file));
    if (unsupported.length) {
      const message = unsupportedPrimaryUploadMessage(unsupported);
      if (!list.length) {
        showStatus(els.shareUploadStatus, message, "error");
        return;
      }
      showStatus(els.shareUploadStatus, message, "error");
    }
    const folder = (els.shareFolderSelect && els.shareFolderSelect.value) || "";
    let uploadedCount = 0;
    let failedCount = unsupported.length;
    const thumbnailDeferToken = makeClientUploadId();
    let thumbnailDeferStarted = false;
    try {
      try {
        await setShareUploadThumbnailDefer(thumbnailDeferToken, true);
        thumbnailDeferStarted = true;
      } catch (_err) {
        thumbnailDeferStarted = false;
      }
      for (let i = 0; i < list.length; i += 1) {
        const file = list[i];
        const clientUploadId = makeClientUploadId();
        try {
          await uploadSingleTus(file, folder, clientUploadId, (uploaded, total) => {
            const pct = total > 0 ? Math.round((uploaded / total) * 100) : 0;
            showStatus(els.shareUploadStatus, `Uploader ${i + 1}/${list.length}: ${file.name} (${pct}%)`, "ok");
          });
          uploadedCount += 1;
        } catch (err) {
          failedCount += 1;
          showStatus(els.shareUploadStatus, `Upload fejlede for ${file.name}: ${err.message || err}`, "error");
        }
      }
    } finally {
      if (thumbnailDeferStarted) {
        try {
          await setShareUploadThumbnailDefer(thumbnailDeferToken, false);
        } catch (_err) {
          // Upload success should not depend on thumbnail scheduling cleanup.
        }
      }
    }
    const failedPart = failedCount ? ` · fejl: ${failedCount}` : "";
    showStatus(els.shareUploadStatus, `Upload færdig: ${uploadedCount}/${rawList.length} filer${failedPart}.`, failedCount ? "error" : "ok");
    await loadFiles();
  }

  async function deleteShareFile(fileId) {
    await api(`/api/share/${encodeURIComponent(token)}/file/${encodeURIComponent(String(fileId))}`, {
      method: "DELETE",
    });
    await loadFiles();
  }

  function bindEvents() {
    const fileById = id => state.files.find(f => f.id === Number(id));
    const open = window.initModelPreview({
      modules:window.loadFjordThree, grid:els.shareFileGrid, fileById,
      formatSize:bytes => Math.ceil(bytes/1024)+" KB", selecting:()=>false, canSlice:()=>false,
    });
    els.shareFileGrid.addEventListener("click", event => {
      const view = event.target.closest("[data-view-id]");
      if (view) open(fileById(view.dataset.viewId));
    });
    if (els.shareAuthBtn) {
      els.shareAuthBtn.form.addEventListener("submit", event => {
        event.preventDefault();
        authShare().catch((err) => {
          showStatus(els.shareAuthStatus, err.message || "Kunne ikke godkende adgang", "error");
        });
      });
    }

    if (els.shareUploadBtn && els.shareFileInput) {
      els.shareUploadBtn.addEventListener("click", () => els.shareFileInput.click());
      els.shareFileInput.addEventListener("change", async () => {
        const files = Array.from(els.shareFileInput.files || []);
        await startUpload(files);
        els.shareFileInput.value = "";
      });
    }

    if (els.shareFileGrid) {
      els.shareFileGrid.addEventListener("click", (event) => {
        const btn = event.target.closest("[data-delete-id]");
        if (!btn) return;
        const id = Number(btn.dataset.deleteId || 0);
        if (!id) return;
        if (!window.confirm("Vil du slette filen?")) return;
        deleteShareFile(id).catch((err) => {
          showStatus(els.shareUploadStatus, err.message || "Kunne ikke slette filen", "error");
        });
      });
    }
  }

  bindEvents();
  loadShareInfo();
})();
