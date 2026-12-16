/* MakerWorld print profiles in the existing library link dialog. */
"use strict";
window.initMakerWorldImport = function ({api, folders, currentFolder, canSlice, showStatus, formatDuration, saved}) {
  const el = id => document.getElementById(id);
  const input = el("externalLinkInput"), saveLink = el("externalLinkSaveBtn");
  const profile = el("mwProfile"), folder = el("mwFolder"), login = el("mwLogin");
  const email = el("mwEmail"), password = el("mwPassword"), code = el("mwCode");
  const tr = text => window.Fjord3DI18n?.translateText(text) ?? text;
  const status = (text, kind) => showStatus(el("externalLinkStatus"), text, kind);
  const call = (action, body, method = "POST", signal) => api("/api/makerworld/" + action, {
    method, body, signal, cache: "no-store", headers: {"X-Fjord3D-MakerWorld": "1"},
  });
  let preview, timer, request, connectionRequest, challenge, intendedAction;
  let connected = false, busy = false, signingIn = false;

  function modelId(value = input.value) {
    try {
      const url = new URL(value.trim());
      if (!/^https?:$/.test(url.protocol) || url.username || url.password ||
          !/^(www\.)?makerworld\.com$/i.test(url.host)) return "";
      return url.pathname.match(/^\/(?:[a-z_-]{2,12}\/)?models\/([1-9]\d{0,15})(?:[-/]|$)/i)?.[1] || "";
    } catch { return ""; }
  }

  function selected() {
    return preview?.profiles.find(item => item.id === Number(profile.value));
  }

  function source() {
    const id = selected()?.id;
    return preview && id ? preview.url + "#profileId-" + id : input.value.trim();
  }

  function renderControls() {
    const hasProfiles = Boolean(preview?.profiles.length);
    el("mwPreview").hidden = !preview;
    el("mwChoices").hidden = el("mwActions").hidden = !hasProfiles;
    el("externalLinkTarget").hidden = hasProfiles;
    el("mwHint").hidden = Boolean(input.value.trim());
    el("mwAccount").hidden = !hasProfiles && !connected;
    el("mwAccount").classList.toggle("connected", connected);
    el("mwState").textContent = connected ? "Bambu Cloud forbundet" : "Bambu Cloud";
    el("mwConnect").textContent = connected ? "Afbryd" : "Forbind";
    el("mwOpen").hidden = !canSlice();
    el("mwOpenHint").hidden = !hasProfiles || !canSlice();
    saveLink.textContent = modelId() ? "Gem kun link" : "Gem som objekt";
    saveLink.classList.toggle("primary", !hasProfiles);
    input.disabled = profile.disabled = folder.disabled = saveLink.disabled = busy;
    el("externalLinkCancelBtn").disabled = el("mwReload").disabled = el("mwConnect").disabled = busy;
    el("mwFallback").hidden = Boolean(preview);
    el("mwDownload").disabled = el("mwOpen").disabled = busy || !selected() || !folder.value;
  }

  function profileInfo() {
    const item = selected();
    if (profile.options[0]?.value === "") profile.options[0].text = tr("Vælg en printprofil");
    const info = [
      item?.creator,
      item?.plate_count && item.plate_count + " " + tr(item.plate_count === 1 ? "plade" : "plader"),
      item?.weight_g && item.weight_g + " g",
      item?.print_time_seconds && formatDuration(item.print_time_seconds),
      item?.need_ams && "AMS",
      item?.rating && item.rating.toLocaleString(document.documentElement.lang) + "/5",
    ].filter(Boolean).join(" · ");
    el("mwProfileInfo").textContent = info;
    el("mwProfileInfo").hidden = !info;
  }

  function showProfile() {
    const item = selected();
    const cover = el("mwCover");
    const src = item?.cover_url || preview.cover_url;
    cover.hidden = true;
    if (/^https:\/\/makerworld\.bblmw\.com\//i.test(src)) {
      cover.onload = () => { cover.hidden = false; };
      cover.src = src;
    } else cover.removeAttribute("src");
    el("mwSource").href = item ? source() : preview.url;
    profile.title = item?.title || "";
    profileInfo();
    const printers = el("mwPrinters");
    printers.hidden = !item?.compatible_printers?.length;
    printers.querySelector("span").textContent = item?.compatible_printers?.join(" · ") || "";
    renderControls();
  }

  function clearPreview() {
    clearTimeout(timer);
    request?.abort();
    request = preview = null;
    profile.replaceChildren();
    folder.replaceChildren();
    el("mwRetry").hidden = true;
    el("mwPrinters").open = false;
    status("");
    renderControls();
  }

  async function fetchProfiles() {
    clearPreview();
    if (!modelId()) return;
    const url = input.value.trim();
    const controller = request = new AbortController();
    el("mwFallback").href = "https://makerworld.com/en/models/" + modelId();
    status("Henter printprofiler fra MakerWorld…");
    try {
      const data = await call("preview", {url}, "POST", controller.signal);
      if (request !== controller || url !== input.value.trim() || busy) return;
      preview = data;
      el("mwTitle").textContent = el("mwTitle").title = data.title;
      el("mwAuthor").textContent = [data.creator, data.license].filter(Boolean).join(" · ");
      const chosen = data.profiles.find(p => p.selected);
      if (!chosen) profile.add(new Option(tr("Vælg en printprofil"), ""));
      for (const p of data.profiles) {
        const label = p.title || "#" + p.id;
        profile.add(new Option(label + (p.creator ? " · " + p.creator : ""), p.id, false, p === chosen));
      }
      for (const path of folders()) folder.add(new Option(path, path, false, path === currentFolder()));
      showProfile();
      if (!data.profiles.length) status("Modellen har ingen tilgængelige 3MF-printprofiler.", "error");
      else if (!chosen) status("Profilen fra linket mangler. Vælg en anden printprofil.", "error");
      else status("");
    } catch (err) {
      if (controller.signal.aborted) return;
      status(err.message, "error");
      el("mwRetry").hidden = false;
    }
  }

  function reset() {
    connectionRequest?.abort();
    connected = busy = false;
    clearPreview();
    if (login.open) login.close();
  }

  async function opened(value) {
    if (value) {
      input.value = value;
      fetchProfiles();
    }
    const controller = connectionRequest = new AbortController();
    try {
      const data = await call("connection", undefined, "GET", controller.signal);
      if (connectionRequest === controller && !controller.signal.aborted) {
        connected = data.connected;
        renderControls();
      }
    } catch { /* Saving a plain link remains available. */ }
  }

  function loginStep(data) {
    challenge = data?.challenge || "";
    email.disabled = password.disabled = el("mwCredentials").hidden = Boolean(challenge);
    code.disabled = el("mwCodeLabel").hidden = !challenge;
    el("mwLoginHelp").textContent = !challenge
      ? "Fjord3D sender dit login til Bambu Lab. Din forbindelse gemmes krypteret for din bruger. Adgangskoden gemmes ikke."
      : data.method === "email" ? "Indtast koden fra Bambu Labs e-mail." : "Indtast koden fra din godkendelsesapp.";
    el("mwConfirm").textContent = intendedAction ? "Forbind og hent" : "Forbind";
    el("mwLoginForm").reset();
    showStatus(el("mwLoginStatus"), "");
    if (login.open) (challenge ? code : email).focus();
  }

  function connect(action = "") {
    if (!window.isSecureContext) {
      status("Brug Fjord3D via HTTPS for at hente fra MakerWorld.", "error");
      return;
    }
    connectionRequest?.abort();
    intendedAction = action;
    loginStep();
    login.showModal();
    email.focus();
  }

  function closeLogin() {
    login.close();
    intendedAction = "";
    loginStep();
  }

  async function submitLogin(event) {
    event.preventDefault();
    if (signingIn) return;
    signingIn = el("mwConfirm").disabled = el("mwCancelLogin").disabled = true;
    showStatus(el("mwLoginStatus"), "Forbinder til Bambu Lab…");
    try {
      const pending = call("connection", challenge
        ? {challenge, code: code.value} : {email: email.value.trim(), password: password.value});
      password.value = code.value = "";
      const result = await pending;
      if (!result.connected) {
        loginStep(result);
        return;
      }
      connected = true;
      const action = intendedAction;
      closeLogin();
      renderControls();
      status("");
      if (action) await importProfile(action);
    } catch (err) {
      if (err.data?.reason === "connected") {
        connected = true;
        closeLogin();
        renderControls();
        status(err.message);
        return;
      }
      if (err.data?.reason === "restart") loginStep();
      showStatus(el("mwLoginStatus"), err.message, "error");
      (challenge ? code : password).focus();
    } finally {
      signingIn = el("mwConfirm").disabled = el("mwCancelLogin").disabled = false;
    }
  }

  async function disconnect() {
    busy = true;
    renderControls();
    try {
      await call("connection", {}, "DELETE");
      connected = false;
      status("Bambu Cloud er afbrudt.");
    } catch (err) {
      status(err.message, "error");
    } finally {
      busy = false;
      renderControls();
    }
  }

  async function importProfile(action) {
    const item = selected();
    if (busy || !item || !folder.value) return;
    if (!connected) return connect(action);
    busy = true;
    renderControls();
    status("Henter og kontrollerer 3MF-filen…");
    let result;
    try {
      result = await call("import", {url: source(), instance_id: item.id, folder_path: folder.value});
    } catch (err) {
      if (err.data?.reason === "expired") connected = false;
      if (err.data?.reason === "missing") {
        profile.selectedIndex = -1;
        el("mwRetry").hidden = false;
      }
      status(err.message, "error");
    } finally {
      busy = false;
      renderControls();
    }
    if (result) await saved(result.item, action === "open");
  }

  input.addEventListener("input", () => {
    clearPreview();
    if (modelId()) timer = setTimeout(fetchProfiles, 350);
  });
  input.addEventListener("keydown", event => {
    if (event.key === "Enter" && modelId()) {
      event.preventDefault();
      input.blur();
      if (!preview) fetchProfiles();
    }
  });
  new MutationObserver(profileInfo).observe(document.documentElement, {attributeFilter: ["lang"]});
  profile.addEventListener("change", () => { status(""); showProfile(); });
  folder.addEventListener("change", renderControls);
  el("mwReload").addEventListener("click", fetchProfiles);
  el("mwConnect").addEventListener("click", () => connected ? disconnect() : connect());
  el("mwDownload").addEventListener("click", () => importProfile("save"));
  el("mwOpen").addEventListener("click", () => importProfile("open"));
  el("mwLoginForm").addEventListener("submit", submitLogin);
  el("mwCancelLogin").addEventListener("click", closeLogin);
  login.addEventListener("cancel", event => {
    event.preventDefault();
    if (!signingIn) closeLogin();
  });

  return {
    reset, opened, source, modelId,
    folder: () => preview?.profiles.length ? folder.value : currentFolder(),
    busy: () => busy || login.open,
    savingLink(value) {
      clearTimeout(timer);
      request?.abort();
      busy = value;
      renderControls();
    },
  };
};
