/* Idea to 3D palette UI.
 * Talks to the Python add-in through adsk.fusionSendData (JS -> Python) and
 * window.fusionJavaScriptHandler (Python -> JS). When opened in a normal
 * browser (no Fusion), it runs in a demo mode with a sample part.
 */
(function () {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));
  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  };

  const state = {
    settings: null,
    printers: {},
    materials: [],
    models: [],
    images: [],      // {media_type, data, url}
    report: null,
    busy: false,
    demo: false,
  };

  const EXAMPLES = [
    ["Phone stand", "A desk phone stand at 65° with a slot for the charging cable."],
    ["Cable clips", "A set of desk-edge cable clips for 3 cables of 6 mm diameter, screw-free, clamps onto a 25 mm desk."],
    ["Hex bit tray", "A storage tray for 24 standard 1/4\" hex bits in a 6 x 4 grid with a finger scoop."],
    ["Wall hook", "A wall hook for headphones with two countersunk holes for M4 screws."],
    ["Plant pot", "A round plant pot 100 mm wide with a drainage hole and a saucer ring."],
  ];
  const REFINE_CHIPS = ["Make the walls thicker", "Add mounting holes for M3 screws", "Round all outside edges", "Make it 20% smaller", "Reduce material use"];

  // ------------------------------------------------------------------ bridge
  function call(action, data) {
    if (state.demo) return Demo.call(action, data || {});
    return adsk.fusionSendData(action, JSON.stringify(data || {})).then((r) => {
      const res = r ? JSON.parse(r) : {};
      if (res && res.ok === false && res.error) throw new Error(res.error);
      return res;
    });
  }

  window.fusionJavaScriptHandler = {
    handle: function (action, data) {
      try {
        onMessage(action, data ? JSON.parse(data) : {});
      } catch (e) {
        console.log("palette error", e);
      }
      return "OK";
    },
  };

  function onMessage(action, data) {
    if (action === "status") return setStatus(data);
    if (action === "result") return showResult(data);
    if (action === "error") return toast(data.message || "Something went wrong.", "error");
    if (action === "deps") return showDeps(data);
    if (action === "update") return showUpdate(data);
    if (action === "update_check") return showUpdateCheck(data);
    if (action === "mcp") return showMcp(data);
    if (action === "queue") return showQueue(data.items || []);
  }

  // ------------------------------------------------------------------- tabs
  function showTab(name) {
    $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
    $$(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + name));
  }
  $$(".tab").forEach((t) => t.addEventListener("click", () => showTab(t.dataset.tab)));
  $("#profileLine").addEventListener("click", () => {
    showTab("settings");
    $("#printCard").scrollIntoView({ behavior: "smooth" });
  });

  // ------------------------------------------------------------------ toast
  let toastTimer;
  function toast(msg, kind) {
    const t = $("#toast");
    t.textContent = msg;
    t.className = "toast " + (kind || "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.add("hidden"), kind === "error" ? 7000 : 3500);
  }

  // ----------------------------------------------------------------- design
  EXAMPLES.forEach(([label, text]) => {
    const c = el("button", "chip", label);
    c.addEventListener("click", () => { $("#prompt").value = text; $("#prompt").focus(); });
    $("#examples").appendChild(c);
  });
  REFINE_CHIPS.forEach((label) => {
    const c = el("button", "chip", label);
    c.addEventListener("click", () => { $("#refine").value = label; $("#refine").focus(); });
    $("#refineChips").appendChild(c);
  });

  function downscale(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onerror = reject;
      reader.onload = () => {
        const img = new Image();
        img.onerror = reject;
        img.onload = () => {
          const max = 1568;
          const s = Math.min(1, max / Math.max(img.width, img.height));
          const c = document.createElement("canvas");
          c.width = Math.round(img.width * s);
          c.height = Math.round(img.height * s);
          c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
          const url = c.toDataURL("image/jpeg", 0.88);
          resolve({ media_type: "image/jpeg", data: url.split(",")[1], url });
        };
        img.src = reader.result;
      };
      reader.readAsDataURL(file);
    });
  }

  async function addFiles(files) {
    for (const f of Array.from(files)) {
      if (!f.type.startsWith("image/")) continue;
      if (state.images.length >= 4) { toast("Up to 4 images.", "error"); break; }
      try { state.images.push(await downscale(f)); } catch (e) { toast("Could not read " + f.name, "error"); }
    }
    renderThumbs();
  }

  function renderThumbs() {
    const box = $("#thumbs");
    box.innerHTML = "";
    state.images.forEach((img, i) => {
      const t = el("div", "thumb");
      const im = el("img");
      im.src = img.url;
      const x = el("button", "", "✕");
      x.title = "Remove";
      x.addEventListener("click", (e) => { e.preventDefault(); state.images.splice(i, 1); renderThumbs(); });
      t.append(im, x);
      box.appendChild(t);
    });
  }

  const drop = $("#drop");
  $("#fileInput").addEventListener("change", (e) => { addFiles(e.target.files); e.target.value = ""; });
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => addFiles(e.dataTransfer.files));
  document.addEventListener("paste", (e) => {
    const files = Array.from(e.clipboardData ? e.clipboardData.files : []);
    if (files.length) addFiles(files);
  });

  function showReference(ref) {
    $("#refEmpty").classList.toggle("hidden", !!ref);
    $("#refCard").classList.toggle("hidden", !ref);
    if (!ref) return;
    $("#refName").textContent = ref.name || "Reference";
    $("#refSummary").textContent = ref.summary || "";
    $("#refThumb").src = ref.thumb || "";
    $("#refThumb").classList.toggle("hidden", !ref.thumb);
  }
  $("#refSelect").addEventListener("click", () => call("reference_selection").then((r) => showReference(r.reference)).catch((e) => toast(e.message, "error")));
  $("#refImport").addEventListener("click", () => call("reference_import").then((r) => showReference(r.reference)).catch((e) => toast(e.message, "error")));
  $("#refClear").addEventListener("click", () => call("reference_clear").then(() => showReference(null)));

  function generate(mode) {
    if (state.busy) return;
    const prompt = mode === "refine" ? $("#refine").value.trim() : $("#prompt").value.trim();
    if (mode === "new" && !prompt && !state.images.length && !$("#refCard").offsetParent) {
      toast("Describe the part or add a photo first.", "error");
      return;
    }
    if (mode === "refine" && !prompt) { toast("Describe the change first.", "error"); return; }
    const payload = { mode, prompt };
    if (mode === "new") payload.images = state.images.map(({ media_type, data }) => ({ media_type, data }));
    showTab("design");
    setStatus({ busy: true, stage: "sending", detail: "" });
    call("generate", payload).catch((e) => { setStatus({ busy: false }); toast(e.message, "error"); });
  }
  $("#generateBtn").addEventListener("click", () => generate("new"));
  $("#refineBtn").addEventListener("click", () => generate("refine"));
  $("#fixBtn").addEventListener("click", () => generate("fix"));
  $("#cancelBtn").addEventListener("click", () => call("cancel").then(() => setStatus({ busy: false })));
  $("#prompt").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) generate("new"); });

  const ORDER = ["sending", "thinking", "writing", "building", "checking"];
  function setStatus(s) {
    state.busy = !!s.busy;
    $("#progress").classList.toggle("hidden", !s.busy);
    ["#generateBtn", "#refineBtn", "#fixBtn"].forEach((id) => { $(id).disabled = !!s.busy; });
    if (!s.busy) return;
    const idx = Math.max(0, ORDER.indexOf(s.stage));
    $$("#steps li").forEach((li, i) => {
      li.classList.toggle("done", i < idx);
      li.classList.toggle("now", i === idx);
    });
    $("#thought").textContent = s.stage === "thinking" && s.detail ? "“…" + s.detail.trim() + "”" : (s.stage === "writing" ? s.detail || "" : "");
  }

  // ------------------------------------------------------------------ result
  const TYPE_ABBR = { extrude: "Ex", revolve: "Rv", fillet: "Fi", chamfer: "Ch", shell: "Sh", rectangular_pattern: "Pa", circular_pattern: "Pc", mirror: "Mi" };
  const fmt = (n, d) => (n === undefined || n === null || isNaN(n) ? "–" : Number(n).toFixed(d === undefined ? 0 : d));

  function showResult(r) {
    state.report = r;
    setStatus({ busy: false });
    const plan = r.plan || {};
    $("#partEmpty").classList.toggle("hidden", !r.plan);
    $("#partBody").classList.toggle("hidden", !r.plan);
    $("#printEmpty").classList.add("hidden");
    $("#printBody").classList.remove("hidden");

    $("#partName").textContent = plan.name || "Part";
    $("#partSummary").textContent = plan.summary || "";

    const st = r.stats || {};
    const printable = (r.parts || []).filter((p) => !p.reference);
    const size = st.size_mm || (printable.length === 1 ? (printable[0].stats || {}).size_mm || [] : []);
    const stats = [
      size.length ? [size.map((v) => fmt(v)).join("×"), "size mm"] : [String(printable.length), printable.length === 1 ? "part" : "parts"],
      [st.volume_mm3 ? fmt(st.volume_mm3 / 1000, 1) + " cm³" : "–", "volume"],
      [st.mass_g ? fmt(st.mass_g, 0) + " g" : "–", "≈ solid mass"],
    ];
    const sbox = $("#stats");
    sbox.innerHTML = "";
    stats.forEach(([v, k]) => { const d = el("div", "stat"); d.append(el("b", "", v), el("span", "", k)); sbox.appendChild(d); });

    renderParams(r.parameters || []);

    const fl = $("#features");
    fl.innerHTML = "";
    (r.features || []).forEach((f) => {
      const src = (plan.features || []).find((p) => p.id === f.id) || {};
      const li = el("li", "feature");
      const body = el("div");
      body.append(el("div", "fname", f.name || f.id), el("div", "fpurpose", f.status === "error" ? "⚠ " + f.message : src.purpose || ""));
      const dot = el("span", "dot" + (f.status === "error" ? " error" : ""));
      dot.title = f.status === "error" ? f.message : "Built";
      li.append(el("span", "ftype", TYPE_ABBR[f.type] || "•"), body, dot);
      fl.appendChild(li);
    });
    const failed = (r.features || []).filter((f) => f.status === "error").length;
    $("#featCount").textContent = (r.features || []).length + " features" + (failed ? " · " + failed + " failed" : "");

    const al = $("#assumptions");
    al.innerHTML = "";
    (plan.assumptions || []).forEach((a) => al.appendChild(el("li", "", a)));

    const designChecks = (r.checks || []).filter((c) => !/^Part: /.test(c.rule));
    renderChecks($("#checks"), designChecks);
    $("#checks").classList.toggle("hidden", !designChecks.length);
    renderParts(r.parts || []);
    setScope(r.scope || "current_part", true);
    renderChecks($("#selfReview"), plan.self_review || []);

    const score = r.score === undefined ? 0 : r.score;
    $("#scoreNum").textContent = score;
    const fg = $("#ringFg");
    fg.style.strokeDashoffset = String(97.4 * (1 - score / 100));
    const color = score >= 85 ? "var(--ok)" : score >= 60 ? "var(--warn)" : "var(--fail)";
    fg.style.stroke = color;
    const fails = (r.checks || []).filter((c) => c.status === "fail").length;
    const warns = (r.checks || []).filter((c) => c.status === "warn").length;
    $("#scoreTitle").textContent = score >= 85 ? "Ready to print" : score >= 60 ? "Printable with care" : "Needs changes";
    $("#scoreHint").textContent = fails + " failed · " + warns + " warnings" + (st.best_orientation ? " · best orientation: " + st.best_orientation : "");
    $("#fixBtn").classList.toggle("hidden", !fails && !warns && !failed);
    $("#sendFixBtn").classList.toggle("hidden", !fails && !warns && !failed);
    $("#copyFixBtn").classList.toggle("hidden", !fails && !warns && !failed);
    $("#otherChecksCard").classList.toggle("hidden", !designChecks.length && !fails && !warns);
    $("#otherChecksCard .label").textContent = designChecks.length ? "Design checks" : "Fix the problems";

    const ps = plan.print_settings || {};
    const kv = $("#printSettings");
    kv.innerHTML = "";
    [[fmt(ps.layer_height_mm, 2) + " mm", "layer"], [fmt(ps.infill_percent) + "%", "infill"], [ps.walls || "–", "walls"], [(ps.supports || "–").replace(/_/g, " "), "supports"]]
      .forEach(([v, k]) => { const d = el("div"); d.append(el("b", "", v), el("span", "", k)); kv.appendChild(d); });
    $("#orientation").textContent = [plan.print_orientation, ps.notes].filter(Boolean).join(" ");

    setBadge("#partBadge", failed ? failed + "!" : (r.parameters || []).length, failed ? "fail" : "");
    setBadge("#printBadge", score, score >= 85 ? "ok" : score >= 60 ? "warn" : "fail");
    if (r.info && r.info.model) $("#modelLabel").textContent = "Built with " + r.info.model;
    if (state.checking || !r.plan || (r.scope && r.scope !== "current_part")) showTab("print");
    else if (!document.querySelector("#view-print.active")) showTab("part");
    state.checking = false;
  }

  function renderParts(parts) {
    const box = $("#parts");
    box.innerHTML = "";
    const order = { fail: 0, warn: 1, pass: 2, skip: 3 };
    const sorted = parts.slice().sort((a, b) => (order[a.status] - order[b.status]) || a.name.localeCompare(b.name));
    sorted.forEach((p) => {
      const d = el("details", "part " + p.status);
      const sum = el("summary");
      const name = el("div", "pname");
      const sz = (p.stats || {}).size_mm;
      const sub = p.reference ? "Reference body · not checked"
        : [p.status === "pass" ? "Ready to print" : p.status === "warn" ? "Printable with care" : "Needs changes",
           sz ? sz.map((v) => fmt(v)).join(" × ") + " mm" : "",
           (p.stats || {}).mass_g ? "≈ " + fmt(p.stats.mass_g) + " g" : ""].filter(Boolean).join(" · ");
      name.append(el("b", "", p.name), el("span", "", sub));
      sum.append(el("span", "pscore", p.reference ? "REF" : String(p.score)), name, el("span", "pchev", p.reference ? "" : "›"));
      d.appendChild(sum);
      if (!p.reference) {
        const ul = el("ul", "checks");
        renderChecks(ul, p.checks || []);
        d.appendChild(ul);
        if (p.status !== "pass" || parts.length === 1) d.open = true;
      }
      box.appendChild(d);
    });
    if (!parts.length) box.appendChild(el("p", "hint", "No solid bodies found."));
    const nPrint = parts.filter((p) => !p.reference).length;
    const nFail = parts.filter((p) => p.status === "fail").length;
    $("#partsHint").textContent = nPrint + (nPrint === 1 ? " part" : " parts") + (nFail ? " · " + nFail + " need changes" : "") +
      (parts.length > nPrint ? " · " + (parts.length - nPrint) + " reference" : "");
  }

  // ------------------------------------------------------- per-part checking
  state.scope = "current_part";
  const SCOPE_HINT = { current_part: "the part Claude built", all_bodies: "every visible body in the design", selection: "bodies you selected in Fusion" };
  function setScope(scope, quiet) {
    state.scope = scope;
    $$("#scope button").forEach((b) => b.classList.toggle("on", b.dataset.value === scope));
    $("#scopeHint").textContent = "Each body is checked on its own · " + SCOPE_HINT[scope];
    if (!quiet) runCheck();
  }
  function runCheck(scope) {
    state.checking = true;
    call("analyze", { scope: scope || state.scope }).catch((e) => { state.checking = false; toast(e.message, "error"); });
  }
  $$("#scope button").forEach((b) => b.addEventListener("click", () => setScope(b.dataset.value)));
  $("#recheckBtn").addEventListener("click", () => runCheck());
  $("#checkAllBtn").addEventListener("click", () => { setScope("all_bodies", true); runCheck("all_bodies"); });

  function setBadge(id, text, kind) {
    const b = $(id);
    b.textContent = text;
    b.className = "badge " + (kind || "");
  }

  function renderChecks(list, checks) {
    list.innerHTML = "";
    const order = { fail: 0, warn: 1, pass: 2 };
    checks.slice().sort((a, b) => order[a.status] - order[b.status]).forEach((c) => {
      const li = el("li", "check " + c.status);
      const icon = el("span", "st", c.status === "pass" ? "✓" : c.status === "warn" ? "!" : "✕");
      const body = el("div");
      body.append(el("b", "", c.rule), el("p", "", c.detail));
      li.append(icon, body);
      list.appendChild(li);
    });
    if (!checks.length) list.appendChild(el("li", "hint", "Nothing to show."));
  }

  function renderParams(rows) {
    const box = $("#params");
    box.innerHTML = "";
    rows.forEach((p) => {
      const row = el("div", "param");
      const left = el("div");
      left.append(el("div", "param-name", p.name), el("div", "param-comment", p.comment || ""));
      const input = el("input");
      input.type = "text";
      input.value = p.expression;
      input.title = "Current value: " + p.value;
      input.addEventListener("input", () => input.classList.toggle("dirty", input.value !== p.expression));
      input.addEventListener("keydown", (e) => {
        if (e.key === "Escape") { input.value = p.expression; input.classList.remove("dirty", "err"); }
        if (e.key !== "Enter") return;
        input.disabled = true;
        call("set_param", { name: p.name, expression: input.value })
          .then(() => { input.classList.remove("dirty", "err"); toast(p.name + " updated", "success"); })
          .catch((err) => { input.classList.add("err"); toast(err.message, "error"); })
          .finally(() => { input.disabled = false; });
      });
      row.append(left, input);
      box.appendChild(row);
    });
    if (!rows.length) box.appendChild(el("div", "hint", "No parameters."));
  }

  $$("[data-export]").forEach((b) => b.addEventListener("click", () => {
    call("export", { format: b.dataset.export })
      .then((r) => { if (r.path) toast("Saved " + r.path, "success"); })
      .catch((e) => toast(e.message, "error"));
  }));

  // ---------------------------------------------------------------- settings
  function fillSelect(sel, items, value) {
    sel.innerHTML = "";
    items.forEach(([v, label]) => {
      const o = el("option", "", label);
      o.value = v;
      sel.appendChild(o);
    });
    if (value !== undefined) sel.value = value;
  }

  function applySettings(s) {
    state.settings = s;
    const p = s.profile || {};
    fillSelect($("#model"), state.models, s.model);
    $("#effort").value = s.effort || "high";
    fillSelect($("#printer"), Object.entries(state.printers).map(([k, v]) => [k, v.label + " · " + v.volume.join("×")]), p.printer);
    fillSelect($("#material"), state.materials.map((m) => [m, m]), p.material);
    $("#nozzle").value = p.nozzle;
    $("#layer").value = p.layer_height;
    $("#overhang").value = p.max_overhang_deg;
    $$("#process button").forEach((b) => b.classList.toggle("on", b.dataset.value === (p.process || "FDM")));
    $("#replacePrev").checked = !!s.replace_previous;
    $("#autoFix").checked = !!s.auto_fix;
    const src = s.update_source || {};
    $("#updRepo").value = src.repo || "";
    $("#updBranch").value = src.branch || "main";
    $("#tokenHint").textContent = src.has_token ? "An access token is saved. Paste a new one to replace it." :
      "A private repository needs a fine-grained GitHub token with read access to Contents.";
    $("#checkUpdates").checked = s.check_updates !== false;
    const pill = $("#keyPill");
    pill.textContent = s.has_key ? "API key " + s.key_hint : "No API key";
    pill.classList.toggle("ok", !!s.has_key); pill.classList.toggle("bad", !s.has_key);
    $("#keyHint").textContent = s.key_from_env ? "Using ANTHROPIC_API_KEY from the environment." :
      s.has_key ? "Saved key " + s.key_hint + ". Paste a new one to replace it." : "Get a key at console.anthropic.com. Stored in ~/.idea_to_3d/settings.json.";
    const printer = state.printers[p.printer];
    $("#profileText").textContent = [p.process === "SLA" ? "Resin" : p.material, p.process === "SLA" ? "" : p.nozzle + " mm nozzle", printer ? printer.label : ""].filter(Boolean).join(" · ");
  }

  function save(partial) {
    return call("save_settings", partial).then((r) => { if (r.settings) applySettings(r.settings); }).catch((e) => toast(e.message, "error"));
  }

  function profilePatch() {
    return {
      profile: {
        process: ($$("#process button").find((b) => b.classList.contains("on")) || {}).dataset.value || "FDM",
        printer: $("#printer").value,
        build_volume: (state.printers[$("#printer").value] || {}).volume,
        material: $("#material").value,
        nozzle: parseFloat($("#nozzle").value) || 0.4,
        layer_height: parseFloat($("#layer").value) || 0.2,
        max_overhang_deg: parseFloat($("#overhang").value) || 45,
      },
    };
  }

  $("#saveKey").addEventListener("click", () => {
    const key = $("#apiKey").value.trim();
    if (!key) return toast("Paste your API key first.", "error");
    save({ api_key: key }).then(() => { $("#apiKey").value = ""; toast("API key saved.", "success"); });
  });
  $("#model").addEventListener("change", () => save({ model: $("#model").value }));
  $("#effort").addEventListener("change", () => save({ effort: $("#effort").value }));
  $("#replacePrev").addEventListener("change", () => save({ replace_previous: $("#replacePrev").checked }));
  $("#autoFix").addEventListener("change", () => save({ auto_fix: $("#autoFix").checked }));
  ["#printer", "#material", "#nozzle", "#layer", "#overhang"].forEach((id) => $(id).addEventListener("change", () => save(profilePatch())));
  $$("#process button").forEach((b) => b.addEventListener("click", () => {
    $$("#process button").forEach((x) => x.classList.toggle("on", x === b));
    if (b.dataset.value === "SLA") { $("#material").value = "Resin"; $("#printer").value = "resin_mid"; }
    save(profilePatch());
  }));

  // Shared progress widget: task = "deps" | "update".
  function setTask(task, d) {
    const box = $("#" + task + "Task");
    box.classList.remove("hidden");
    const pct = Math.max(0, Math.min(100, Math.round(d.percent || 0)));
    $("#" + task + "Fill").style.width = pct + "%";
    $("#" + task + "Pct").textContent = pct + "%";
    if (d.step) $("#" + task + "Step").textContent = d.step;
    box.classList.toggle("running", !!d.busy);
    box.classList.toggle("ok", !d.busy && d.ok === true);
    box.classList.toggle("fail", !d.busy && d.ok === false);
  }

  function showDeps(d) {
    $("#installBtn").disabled = !!d.busy;
    if (d.busy) {
      setTask("deps", d);
      if (d.line) {
        const log = $("#depsLog");
        log.textContent = (log.textContent + d.line + "\n").split("\n").slice(-200).join("\n");
        log.scrollTop = log.scrollHeight;
      }
      $("#sdkText").innerHTML = "";
      $("#sdkText").append(el("span", "", "Installing dependencies…"));
      return;
    }
    setTask("deps", { busy: false, ok: d.ok, percent: d.ok ? 100 : parseInt($("#depsPct").textContent, 10) || 0,
                      step: d.ok ? "Installed" : "Failed" });
    if (!d.ok && d.message) {
      const log = $("#depsLog");
      log.textContent += "\n" + d.message + "\n";
      $("#depsTask details").open = true;
    }
    if (d.message) toast(d.ok ? d.message : "Install failed. Open “Show details” for the pip output.", d.ok ? "success" : "error");
    setSdk(d.sdk);
  }
  function setSdk(ok) {
    const text = $("#sdkText");
    text.innerHTML = "";
    text.append(el("span", ok ? "ok" : "bad", ok ? "● Anthropic SDK installed" : "● Anthropic SDK missing"));
    $("#installBtn").textContent = ok ? "Reinstall / update SDK" : "Install dependencies";
  }
  $("#installBtn").addEventListener("click", () => {
    $("#depsLog").textContent = "";
    setTask("deps", { busy: true, percent: 1, step: "Starting…" });
    $("#installBtn").disabled = true;
    call("install_deps").catch((e) => { $("#installBtn").disabled = false; toast(e.message, "error"); });
  });

  // ----------------------------------------------------------------- updates
  function updateStatus(text, kind, html) {
    const s = $("#updateStatus");
    s.className = "update-status " + (kind || "");
    if (html) s.innerHTML = html; else s.textContent = text || "";
  }
  function setUpdateBusy(busy) {
    ["#checkUpdateBtn", "#updateBtn", "#zipUpdateBtn"].forEach((id) => { $(id).disabled = busy; });
  }
  function showUpdateCheck(d) {
    $("#checkUpdateBtn").disabled = false;
    if (!d.ok) {
      if (!d.silent) updateStatus("Could not check: " + d.message, "err");
      return;
    }
    if (d.newer) {
      const esc = (t) => String(t).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" })[c]);
      updateStatus("", "new", "Version <b>" + esc(d.remote) + "</b> is available (you have " + esc(d.local) + ").");
      $("#updateBtn").classList.remove("hidden");
      $("#updateBtn").textContent = "Update to " + d.remote;
      $("#updatePill").classList.remove("hidden");
      $("#updatePill").textContent = "Update"; $("#updatePill").title = "Version " + d.remote + " is available";
    } else {
      $("#updateBtn").classList.add("hidden");
      $("#updatePill").classList.add("hidden");
      if (!d.silent) updateStatus("You have the latest version (" + d.local + ").");
    }
  }
  function showUpdate(d) {
    setUpdateBusy(!!d.busy);
    if (d.busy) { setTask("update", d); return; }
    setTask("update", { busy: false, ok: d.ok, percent: d.ok ? 100 : parseInt($("#updatePct").textContent, 10) || 0,
                        step: d.ok ? "Installed" : "Update failed" });
    if (d.ok) {
      updateStatus(d.message, "restart");
      $("#updateBtn").classList.add("hidden");
      $("#updatePill").classList.add("hidden");
      $("#versionText").textContent = "Version " + d.version + " (restart to load)";
      toast("Update installed. Restart Fusion to use it.", "success");
    } else {
      updateStatus(d.message, "err");
      toast(d.message, "error");
    }
  }
  function startUpdate(action) {
    setUpdateBusy(true);
    updateStatus("");
    setTask("update", { busy: true, percent: 2, step: action === "update_zip" ? "Choose a zip file…" : "Starting update…" });
    call(action).then((r) => {
      if (r && r.cancelled) { setUpdateBusy(false); $("#updateTask").classList.add("hidden"); }
    }).catch((e) => { setUpdateBusy(false); showUpdate({ busy: false, ok: false, message: e.message }); });
  }
  $("#checkUpdateBtn").addEventListener("click", () => {
    $("#checkUpdateBtn").disabled = true;
    updateStatus("Checking…");
    call("check_update").catch((e) => { $("#checkUpdateBtn").disabled = false; updateStatus(e.message, "err"); });
  });
  $("#updateBtn").addEventListener("click", () => startUpdate("update_github"));
  $("#zipUpdateBtn").addEventListener("click", () => startUpdate("update_zip"));
  $("#updatePill").addEventListener("click", () => { showTab("settings"); $("#updateCard").scrollIntoView({ behavior: "smooth" }); });
  function saveSource() {
    const src = { repo: $("#updRepo").value.trim(), branch: $("#updBranch").value.trim() || "main" };
    const tok = $("#updToken").value.trim();
    if (tok) src.token = tok;
    save({ update_source: src }).then(() => { $("#updToken").value = ""; });
  }
  ["#updRepo", "#updBranch", "#updToken"].forEach((id) => $(id).addEventListener("change", saveSource));
  $("#checkUpdates").addEventListener("change", () => save({ check_updates: $("#checkUpdates").checked }));


  // --------------------------------------------------------- Claude app mode
  function setEngine(engine) {
    state.engine = engine === "api" ? "api" : "claude_app";
    document.body.classList.toggle("engine-app", state.engine === "claude_app");
    document.body.classList.toggle("engine-api", state.engine === "api");
    $$("#engine button").forEach((b) => b.classList.toggle("on", b.dataset.value === state.engine));
    $("#engineHint").textContent = state.engine === "claude_app"
      ? "Claude Desktop or Claude Code designs the part through this add-in. It uses your Claude subscription, so no API key is needed."
      : "The add-in calls the Anthropic API directly. Needs an API key and is billed per use.";
  }
  $$("#engine button").forEach((b) => b.addEventListener("click", () => { setEngine(b.dataset.value); save({ engine: state.engine }); }));

  function copyText(text, label) {
    const done = () => toast((label || "Copied") + ". Paste it into Claude.", "success");
    const fallback = () => {
      const ta = el("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      let ok = false;
      try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
      document.body.removeChild(ta);
      if (ok) done(); else toast("Could not copy. Select the text and copy it by hand.", "error");
    };
    const browser = () => {
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, fallback);
        else fallback();
      } catch (e) { fallback(); }
    };
    // Fusion's webview on macOS has no clipboard access, so the add-in copies it in Python first.
    if (state.demo) return browser();
    call("copy_text", { text }).then((r) => (r && r.ok ? done() : browser())).catch(browser);
  }

  // --------------------------------------------------------- send to Claude
  const KIND_LABEL = { design: "New design", change: "Change", fix: "Fix print checks" };
  const STATE_LABEL = { pending: "Waiting for Claude", working: "Claude is working", done: "Done" };
  function showQueue(items) {
    state.queue = items;
    const ul = $("#requestList");
    ul.innerHTML = "";
    items.slice(0, 5).forEach((it) => {
      const li = el("li", "req " + it.status);
      const body = el("div", "rtext");
      body.append(el("b", "", KIND_LABEL[it.kind] + (it.text ? ": " + it.text : "")));
      const sub = it.status === "done" ? it.summary || "Finished." :
        it.status === "pending" ? (state.mcp && state.mcp.client ? "Claude will pick this up on its next check." :
          "Open Claude and say “listen to Fusion”.") : "Building and checking in Fusion…";
      body.append(el("p", "", sub + (it.images ? " · " + it.images + " photo" + (it.images > 1 ? "s" : "") : "")));
      li.append(el("span", "rstate", STATE_LABEL[it.status] || it.status), body);
      if (it.status === "pending") {
        const x = el("button", "icon-btn", "✕");
        x.title = "Cancel request";
        x.addEventListener("click", () => call("cancel_request", { id: it.id }).then((r) => showQueue(r.queue || [])));
        li.appendChild(x);
      } else li.appendChild(el("span"));
      ul.appendChild(li);
    });
  }
  function sendToClaude(kind, text, images) {
    return call("send_to_claude", { kind, text, images: images || [] }).then((r) => {
      showQueue(r.queue || []);
      const live = r.running && r.connected;
      toast(live ? "Sent. Claude picks it up while it is listening." : "Queued. In Claude, say “listen to Fusion” to start.", "success");
      return r;
    }).catch((e) => { toast(e.message, "error"); throw e; });
  }
  const LISTEN_TEXT = "Listen to Fusion: use the Idea to 3D tools, call wait_for_request in a loop and do every request I send from the Fusion panel. Fix failed print checks yourself and call complete_request when each one is done.";

  function showMcp(m) {
    if (!m) return;
    state.mcp = m;
    const connected = !!m.client;
    const text = !m.enabled ? "Turned off" : m.error ? "Server error" : connected ? "Connected · " + m.client : "Waiting for Claude";
    ["#connDesign", "#connSettings", "#appPill"].forEach((id) => {
      const n = $(id);
      n.classList.toggle("on", m.enabled && m.running && connected);
      n.classList.toggle("err", !!m.error);
      n.querySelector("span").textContent = id === "#appPill" ? (connected ? "Claude app" : "Claude app · waiting") : text;
    });
    const st = $("#mcpStatus");
    st.className = "mcp-status" + (m.error ? " err" : "");
    st.textContent = m.error ? m.error :
      !m.enabled ? "The local server is off. Turn on “Allow the Claude app to control Fusion” below." :
      "Local server running on 127.0.0.1:" + m.port + (m.last_tool ? " · last action: " + m.last_tool.replace(/_/g, " ") : "") + ".";
    $("#ccCmd").textContent = m.claude_code || "";
    $("#desktopSnippet").textContent = m.desktop_snippet || "";
    $("#mcpEnabled").checked = !!m.enabled;
  }

  function requestText() {
    const desc = $("#prompt").value.trim();
    const prof = (state.settings || {}).profile || {};
    const lines = [
      "Use the Idea to 3D tools for Autodesk Fusion to design this as a parametric, 3D-print-ready part:",
      "",
      desc || "(describe the part here, or use the attached photos)",
    ];
    if ($("#useSelection").checked) lines.push("", "Use the model I have selected in Fusion as the reference (get_reference_from_selection).");
    const printer = [prof.process === "SLA" ? "resin" : prof.material, prof.process === "SLA" ? "" : prof.nozzle + " mm nozzle"].filter(Boolean).join(", ");
    lines.push("", "Printer: " + printer + ". Check the printability report and fix any failed checks before you finish.");
    return lines.join("\n");
  }
  $("#sendRequestBtn").addEventListener("click", () => {
    let text = $("#prompt").value.trim();
    if ($("#useSelection").checked) text += (text ? "\n\n" : "") + "Use the model I have selected in Fusion as the reference (get_reference_from_selection).";
    sendToClaude("design", text, state.images.map(({ media_type, data }) => ({ media_type, data })))
      .then(() => { state.images = []; renderThumbs(); }).catch(() => {});
  });
  $("#copyListenBtn").addEventListener("click", () => copyText(LISTEN_TEXT, "Copied"));
  $("#sendRefineBtn").addEventListener("click", () => {
    const change = $("#refine").value.trim();
    if (!change) return toast("Describe the change first.", "error");
    sendToClaude("change", change).then(() => { $("#refine").value = ""; }).catch(() => {});
  });
  $("#sendFixBtn").addEventListener("click", () => sendToClaude("fix", "").catch(() => {}));
  $("#copyRequestBtn").addEventListener("click", () => {
    if (!$("#prompt").value.trim()) toast("Tip: describe the part first. Copying a template anyway.", "");
    copyText(requestText(), "Request copied");
  });
  $("#copyRefineBtn").addEventListener("click", () => {
    const change = $("#refine").value.trim();
    if (!change) return toast("Describe the change first.", "error");
    const name = state.report && state.report.plan ? state.report.plan.name : "the current part";
    copyText("In Fusion, change " + name + " with the Idea to 3D tools: " + change +
      "\nUse set_parameters for simple dimension changes, otherwise rebuild with build_part, keeping parameter names stable.", "Change copied");
  });
  $("#copyFixBtn").addEventListener("click", () => {
    const issues = [];
    ((state.report || {}).checks || []).filter((c) => c.status !== "pass" && !/^Part: /.test(c.rule)).forEach((c) => issues.push(c));
    ((state.report || {}).parts || []).forEach((p) => (p.checks || []).filter((c) => c.status !== "pass")
      .forEach((c) => issues.push({ status: c.status, rule: p.name + " · " + c.rule, detail: c.detail })));
    const failed = ((state.report || {}).features || []).filter((f) => f.status === "error");
    const lines = ["In Fusion, fix these problems of the current part with the Idea to 3D tools, then check printability again:"];
    issues.forEach((c) => lines.push("- [" + c.status + "] " + c.rule + ": " + c.detail));
    failed.forEach((f) => lines.push("- [fail] feature " + f.id + " did not build: " + f.message));
    copyText(lines.join("\n"), "Fixes copied");
  });
  $("#appSetupLink").addEventListener("click", () => { showTab("settings"); $("#mcpCard").scrollIntoView({ behavior: "smooth" }); });
  $("#installDesktopBtn").addEventListener("click", () => {
    call("mcp_install_desktop").then((r) => {
      if (r.opened) toast("Claude Desktop should open now. Click Install there.", "success");
      else toast("Saved " + r.path + ". Double-click it to install in Claude Desktop.", "success");
    }).catch((e) => toast(e.message, "error"));
  });
  $("#copyCcBtn").addEventListener("click", () => copyText($("#ccCmd").textContent, "Command copied"));
  $("#copySnippetBtn").addEventListener("click", () => copyText($("#desktopSnippet").textContent, "Config copied"));
  $("#mcpEnabled").addEventListener("change", () => call("mcp_enable", { enabled: $("#mcpEnabled").checked }).then((r) => showMcp(r.mcp)).catch((e) => toast(e.message, "error")));
  setInterval(() => { if (state.engine === "claude_app" && !document.hidden) call("mcp_info").then((r) => { showMcp(r.mcp); showQueue(r.mcp.queue || []); }).catch(() => {}); }, 5000);

  // -------------------------------------------------------------------- init
  function init(res) {
    state.printers = res.printers || {};
    state.materials = res.materials || [];
    state.models = res.models || [];
    applySettings(res.settings || {});
    setSdk(res.sdk);
    $("#versionText").textContent = "Version " + (res.version || "?");
    $("#foot").textContent = "Idea to 3D · v" + (res.version || "?");
    if (res.maintenance === "deps") setTask("deps", { busy: true, percent: 50, step: "Installing…" });
    if (res.maintenance === "update") setTask("update", { busy: true, percent: 50, step: "Updating…" });
    if (res.reference) showReference(res.reference);
    if (res.report) showResult(res.report);
    setEngine((res.settings || {}).engine);
    showMcp(res.mcp);
    showQueue((res.mcp || {}).queue || []);
    if (state.engine === "api" && (!res.settings || !res.settings.has_key || !res.sdk)) showTab("settings");
    else if (state.engine === "claude_app" && res.mcp && !res.mcp.client && !res.report) showTab("settings");
    else if (!res.report) showTab("design");
  }

  function boot(tries) {
    if (window.adsk && typeof adsk.fusionSendData === "function") {
      call("ready").then(init).catch((e) => toast(e.message, "error"));
    } else if (tries > 0) {
      setTimeout(() => boot(tries - 1), 100);
    } else {
      state.demo = true;
      Demo.init().then(init);
    }
  }
  boot(20);

  // ------------------------------------------------------------- demo mode
  const Demo = {
    plan: null,
    settings: {
      model: "claude-opus-5-5", effort: "high", replace_previous: true, auto_fix: false,
      has_key: true, key_hint: "…demo", key_from_env: false, check_updates: true, engine: "claude_app",
      update_source: { repo: "alexanderbarati/IdeaTo3D", branch: "main", has_token: false },
      profile: { process: "FDM", printer: "bambu_x1", material: "PLA", nozzle: 0.4, layer_height: 0.2, max_overhang_deg: 45 },
    },
    init() {
      $("#modelLabel").textContent = "Demo mode · open in Fusion to build parts";
      return Promise.resolve({
        settings: this.settings, sdk: false, reference: null, report: null, version: "0.5.0",
        mcp: this.mcp,
        printers: {
          bambu_x1: { label: "Bambu Lab X1 / P1 / A1", volume: [256, 256, 256] },
          prusa_mk4: { label: "Prusa MK4", volume: [250, 210, 220] },
          ender3: { label: "Creality Ender 3", volume: [220, 220, 250] },
          resin_mid: { label: "Resin (Saturn class)", volume: [218, 123, 260] },
        },
        materials: ["PLA", "PETG", "ABS", "ASA", "TPU", "Nylon", "Resin"],
        models: [["claude-opus-5-5", "Opus 5.5 · best"], ["claude-sonnet-5-5", "Sonnet 5.5 · faster"]],
      });
    },
    queue: [],
    mcp: { enabled: true, running: true, port: 7811, error: null, client: null, last_tool: null,
           claude_code: 'claude mcp add --transport http --scope user fusion http://127.0.0.1:7811/mcp --header "Authorization: Bearer demo-token"',
           desktop_snippet: JSON.stringify({ mcpServers: { fusion: { command: "/usr/bin/python3", args: ["/Users/you/…/IdeaTo3D/mcp/bridge.py"] } } }, null, 2) },
    call(action, data) {
      if (action === "mcp_info") return Promise.resolve({ mcp: this.mcp });
      if (action === "mcp_enable") { this.mcp.enabled = data.enabled; return Promise.resolve({ mcp: this.mcp }); }
      if (action === "mcp_install_desktop") {
        setTimeout(() => { this.mcp.client = "claude-ai"; this.mcp.last_tool = "build_part"; showMcp(this.mcp); showResult(DEMO_REPORT); }, 1500);
        return Promise.resolve({ opened: true, path: "~/.idea_to_3d/IdeaTo3D-Fusion.mcpb" });
      }
      if (action === "save_settings") {
        Object.assign(this.settings, data);
        if (data.profile) this.settings.profile = Object.assign({}, this.settings.profile, data.profile);
        return Promise.resolve({ settings: this.settings });
      }
      if (action === "generate") {
        const steps = ["thinking", "thinking", "writing", "building", "checking"];
        const thoughts = ["Choosing a 65° lean so the back rest overhang stays under 45°", "Adding a cable slot through the lip"];
        steps.forEach((s, i) => setTimeout(() => setStatus({ busy: true, stage: s, detail: s === "thinking" ? thoughts[i % 2] : s === "writing" ? (i * 900) + " characters of plan" : "" }), 500 * (i + 1)));
        setTimeout(() => showResult(DEMO_REPORT), 3200);
        return Promise.resolve({ ok: true });
      }
      if (action === "set_param") return Promise.resolve({ ok: true });
      if (action === "send_to_claude") {
        const item = { id: String(Date.now()), kind: data.kind, text: data.text || (data.kind === "fix" ? "" : ""), status: "pending", summary: "", images: (data.images || []).length };
        this.queue.unshift(item);
        setTimeout(() => { item.status = "working"; this.mcp.client = "claude-ai"; showMcp(this.mcp); showQueue(this.queue); }, 1200);
        setTimeout(() => { item.status = "done"; item.summary = "Built Phone Stand: 1 part, all checks pass."; showQueue(this.queue); showResult(DEMO_REPORT); }, 3600);
        return Promise.resolve({ ok: true, id: item.id, queue: this.queue, connected: true, running: true });
      }
      if (action === "cancel_request") { this.queue = this.queue.filter((q) => q.id !== data.id); return Promise.resolve({ queue: this.queue }); }
      if (action === "analyze") {
        setTimeout(() => showResult(data.scope === "all_bodies" ? DEMO_ASSEMBLY : DEMO_REPORT), 500);
        return Promise.resolve({});
      }
      if (action === "cancel") return Promise.resolve({ ok: true });
      if (action.startsWith("reference")) return Promise.reject(new Error("Open the palette inside Fusion to use reference models."));
      if (action === "export") return Promise.reject(new Error("Export works inside Fusion."));
      if (action === "install_deps") {
        const lines = [["Collecting anthropic>=2.16", 14], ["  Downloading anthropic-2.16.0-py3-none-any.whl (310 kB)", 14], ["Collecting httpx<1,>=0.25.0", 22],
          ["Collecting pydantic<3,>=1.9.0", 30], ["  Downloading pydantic_core-2.41.5-cp312-cp312-win_amd64.whl (2.0 MB)", 30], ["Collecting jiter<1,>=0.4.0", 42],
          ["Collecting anyio<5,>=3.5.0", 54], ["Installing collected packages: typing-extensions, sniffio, idna, h11, jiter, distro, certifi, annotated-types, pydantic-core, httpcore, anyio, pydantic, httpx, anthropic", 75],
          ["Successfully installed anthropic-2.16.0 httpx-0.28.1 pydantic-2.12.4 …", 100]];
        lines.forEach(([line, pct], i) => setTimeout(() => showDeps({ busy: true, percent: pct, line,
          step: pct === 100 ? "Installed anthropic-2.16.0 …" : pct >= 75 ? "Installing 14 packages…" : line.trim() }), 450 * (i + 1)));
        setTimeout(() => showDeps({ busy: false, ok: true, sdk: true, message: "Dependencies installed. The add-in is ready." }), 450 * (lines.length + 1));
        return Promise.resolve({ ok: true });
      }
      if (action === "check_update") {
        setTimeout(() => showUpdateCheck({ ok: true, local: "0.2.0", remote: "0.3.0", newer: true }), 600);
        return Promise.resolve({ ok: true });
      }
      if (action === "update_github" || action === "update_zip") {
        [[8, "Checking GitHub for a newer version…"], [30, "Downloading… 120 of 410 KB"], [55, "Downloading… 410 of 410 KB"], [65, "Unpacking…"], [75, "Backing up version 0.2.0…"], [85, "Installing 46 files…"]]
          .forEach(([percent, step], i) => setTimeout(() => showUpdate({ busy: true, percent, step }), 400 * (i + 1)));
        setTimeout(() => showUpdate({ busy: false, ok: true, version: "0.3.0", message: "Updated from 0.2.0 to 0.3.0. Restart Fusion (or stop and run the add-in) to load the new version." }), 2900);
        return Promise.resolve({ ok: true });
      }
      return Promise.resolve({});
    },
  };

  const DEMO_REPORT = {
    plan: {
      name: "Phone Stand",
      summary: "A desk stand that holds a phone at 65° in portrait or landscape. A cable slot lets it charge while standing.",
      assumptions: ["Phone up to 12 mm thick including case", "USB-C plug body 12 × 7 mm"],
      features: [
        { id: "base", purpose: "Wide, flat, stable footprint on the bed." },
        { id: "back", purpose: "Leaning support for the phone." },
        { id: "lip", purpose: "Stops the phone from sliding off." },
        { id: "cable_slot", purpose: "Lets a USB-C cable pass under the phone." },
        { id: "round_top", purpose: "Comfortable hand-contact edges." },
        { id: "foot", purpose: "Compensates elephant foot on the first layer." },
      ],
      print_orientation: "Base flat on the bed; the back rest leans less than 45° so it prints without supports.",
      print_settings: { layer_height_mm: 0.2, infill_percent: 20, walls: 3, supports: "none", notes: "Use a brim if bed adhesion is weak." },
      self_review: [
        { rule: "Overhangs", status: "pass", detail: "Back rest leans about 20° from vertical." },
        { rule: "Wall thickness", status: "pass", detail: "All walls are 4 mm or more." },
        { rule: "Flat base", status: "pass", detail: "Base sits on Z = 0 with a 0.6 mm chamfer." },
      ],
    },
    features: [
      { id: "base", name: "Base plate", type: "extrude", status: "ok" },
      { id: "back", name: "Back rest", type: "extrude", status: "ok" },
      { id: "lip", name: "Front lip", type: "extrude", status: "ok" },
      { id: "cable_slot", name: "Cable slot", type: "extrude", status: "ok" },
      { id: "round_top", name: "Soft top edges", type: "fillet", status: "ok" },
      { id: "foot", name: "Bottom chamfer", type: "chamfer", status: "ok" },
    ],
    checks: [
      { rule: "Timeline", status: "pass", detail: "All 6 features built and are editable in the timeline." },
      { rule: "Small holes", status: "warn", detail: "Cable slot corners are sharp; a 1 mm fillet would reduce stress." },
      { rule: "Parameter math", status: "pass", detail: "All 12 parameters evaluate." },
      { rule: "Part: Phone Stand", status: "pass", detail: "Prints as is (80 × 90 × 95 mm)." },
    ],
    scope: "current_part",
    parts: [
      { name: "Phone Stand", status: "pass", score: 100, reference: false, stats: { size_mm: [80, 90, 95], volume_mm3: 61200, mass_g: 76 },
        checks: [
          { rule: "Build volume", status: "pass", detail: "Part is 80.0 × 90.0 × 95.0 mm; printer fits 256 × 256 × 256 mm." },
          { rule: "Overhangs", status: "pass", detail: "No surface steeper than 45° from vertical." },
          { rule: "Bed contact", status: "pass", detail: "7012 mm² flat contact with the bed." },
          { rule: "Orientation", status: "pass", detail: "The modeled orientation is the best of the six flat orientations." },
        ] },
    ],
    score: 92,
    stats: { parts: 1, volume_mm3: 61200, mass_g: 76 },
    parameters: [
      { name: "base_w", expression: "80 mm", value: "80.00 mm", comment: "Width of the stand" },
      { name: "base_d", expression: "90 mm", value: "90.00 mm", comment: "Depth of the base" },
      { name: "base_t", expression: "6 mm", value: "6.00 mm", comment: "Base plate thickness" },
      { name: "wall", expression: "4 mm", value: "4.00 mm", comment: "Wall thickness of back and lip" },
      { name: "back_h", expression: "95 mm", value: "95.00 mm", comment: "Height of the back rest" },
      { name: "phone_t", expression: "12 mm", value: "12.00 mm", comment: "Phone thickness incl. case" },
      { name: "clearance", expression: "0.2 mm", value: "0.20 mm", comment: "PLA fit clearance per side" },
      { name: "slot_w", expression: "14 mm", value: "14.00 mm", comment: "Cable slot width" },
      { name: "edge_r", expression: "3 mm", value: "3.00 mm", comment: "Hand-contact fillet radius" },
    ],
    info: { model: "claude-opus-5-5" },
  };

  const DEMO_ASSEMBLY = {
    plan: DEMO_REPORT.plan, features: [], scope: "all_bodies", score: 67, parameters: DEMO_REPORT.parameters, info: DEMO_REPORT.info,
    stats: { parts: 2, reference_parts: 2, volume_mm3: 412000, mass_g: 511 },
    checks: [
      { rule: "Part: Lamp body", status: "pass", detail: "Prints as is (140 × 140 × 230 mm)." },
      { rule: "Part: Lamp shade", status: "warn", detail: "Overhangs: 420 mm² overhangs more than 45°." },
    ],
    parts: [
      { name: "Lamp body", status: "pass", score: 100, stats: { size_mm: [140, 140, 230], mass_g: 312 }, checks: [
        { rule: "Build volume", status: "pass", detail: "Part is 140.0 × 140.0 × 230.0 mm; printer fits 256 × 256 × 256 mm." },
        { rule: "Overhangs", status: "pass", detail: "No surface steeper than 45° from vertical." },
        { rule: "Bed contact", status: "pass", detail: "11250 mm² flat contact with the bed." }] },
      { name: "Lamp shade", status: "warn", score: 67, stats: { size_mm: [200, 200, 150], mass_g: 199 }, checks: [
        { rule: "Build volume", status: "pass", detail: "Part is 200.0 × 200.0 × 150.0 mm; printer fits 256 × 256 × 256 mm." },
        { rule: "Overhangs", status: "warn", detail: "420 mm² (2.1% of surface) overhangs more than 45°, worst 60°." },
        { rule: "Orientation", status: "warn", detail: "Printing it upside down reduces overhangs from 420 to 0 mm²." }] },
      { name: "REF socket", status: "skip", reference: true, score: null, stats: {}, checks: [] },
      { name: "REF bulb", status: "skip", reference: true, score: null, stats: {}, checks: [] },
    ],
  };
})();
