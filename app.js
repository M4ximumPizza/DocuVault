pdfjsLib.GlobalWorkerOptions.workerSrc = 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js';

"use strict";

    const API = "/documents";
    const $ = id => document.getElementById(id);
    const state = { user: null, users: [], documents: [], docTotal: 0, docLoading: false, docToken: 0, lastQuery: null, tagFilter: "", tagSel: new Set(), selected: new Set(), lastSelected: null,
      titles: null, titleMap: new Map(), titlesStale: true, outline: undefined, outlineFlat: [],
      view: "library", category: "All", mode: "grid", facets: null, collections: [], saved: [], lastSearch: null, notesTab: "marks", currentResearch: null, collectionId: null, report: null };
    const STD_TAGS = ["important", "review", "question", "reference"];
    const COLORS = ["#ffeb3b", "#7be07b", "#6cb6ff", "#ff9ec7"];

    const quotes = [
      ["The secret of getting ahead is getting started.", "Mark Twain"],
      ["The more that you read, the more things you will know.", "Dr. Seuss"],
      ["Waste no more time arguing what a good man should be. Be one.", "Marcus Aurelius"],
      ["The impediment to action advances action. What stands in the way becomes the way.", "Marcus Aurelius"],
      ["Pride is not the opposite of shame, but its source.", "Uncle Iroh — Avatar: The Last Airbender"],
      ["Life happens wherever you are, whether you make it or not.", "Uncle Iroh — Avatar: The Last Airbender"],
      ["Some things are in our control, and others are not.", "Epictetus — Enchiridion, 1"],
      ["The best revenge is not to be like your enemy.", "Marcus Aurelius — Meditations, 6.6"],
      ["The happiness of your life depends upon the quality of your thoughts.", "Marcus Aurelius — Meditations"],
      ["It is usually best to admit mistakes when they occur, and to seek to restore honor.", "Uncle Iroh — Avatar: The Last Airbender"],
      ["The superior man is modest in his speech, but exceeds in his actions.", "Confucius"],
      ["Your honour is your life. Let none dispute it.", "Captain Navarre — Black Templars"],
      ["To the darkness I bring fire. To the ignorant I bring faith.", "Chaplain Grimaldus — Helsreach"],
      ["Lead us from death to victory, from falsehood to truth.", "Black Templars — Prayer and Vow"],
      ["Sometimes life is like this dark tunnel. You can't always see the light at the end of the tunnel, but if you keep moving, you will       come to a better place.", "Uncle Iroh — Avatar: The Last Airbender"],
      ["The things you think about determine the quality of your mind. Your soul takes on the quality of your thoughts.", "Marcus Aurelius — Meditations, 5.16"],
      ["Choose not to be harmed — and you won't feel harmed. Don't feel harmed — and you haven't been.", "Marcus Aurelius — Meditations, 4.7"],
      ["What is divine deserves our respect because it is good; what is human deserves our affection because it is like us.", "Marcus Aurelius — Meditations, 2.13"]
    ];
    const quote = quotes[Math.floor(Math.random() * quotes.length)];
    $("quoteText").textContent = quote[0];
    $("quoteAuthor").textContent = `— ${quote[1]}`;

    async function api(url, options = {}) {
      const response = await fetch(url, options);
      if (response.status === 401) { showLogin(); throw new Error("Your session has ended. Please sign in again."); }
      if (!response.ok) {
        let msg = await response.text();
        try { const j = JSON.parse(msg); msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch {}
        throw new Error(msg || `Request failed (${response.status})`);
      }
      if (response.status === 204) return null;
      return (response.headers.get("content-type") || "").includes("application/json") ? response.json() : null;
    }
    const send = (url, body, method = "POST") => api(url, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) });

    function escapeHtml(value) {
      const entities = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
      return String(value ?? "").replace(/[&<>"']/g, c => entities[c]);
    }
    const esc = escapeHtml;
    const uid = () => Math.random().toString(36).slice(2, 10) + Date.now().toString(36).slice(-4);
    const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };
    const tagsOf = doc => Array.isArray(doc.tags) ? doc.tags : String(doc.tags || "").split(",").map(x => x.trim()).filter(Boolean);
    const docTitle = d => d.title || d.filename || "Untitled document";
    const fmtBytes = n => n > 1073741824 ? (n / 1073741824).toFixed(1) + " GB" : n > 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB";
    const fmtTime = v => { const d = typeof v === "number" ? new Date(v) : new Date(v); return isNaN(d) ? "—" : d.toLocaleString(); };
    const hilite = text => esc(text).replace(/\u0001/g, "<mark>").replace(/\u0002/g, "</mark>");
    function toast(message) {
      const el = document.createElement("div");
      el.className = "toast"; el.textContent = message;
      $("toastContainer").append(el);
      setTimeout(() => el.remove(), 3800);
    }
    const guard = fn => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message); } };

    /* ---------- generic form dialog ---------- */
    function formDialog(title, fields, okLabel = "Save") {
      return new Promise(resolve => {
        const dlg = $("dlg"), body = $("dlgBody");
        $("dlgTitle").textContent = title; $("dlgOk").textContent = okLabel;
        body.replaceChildren();
        for (const f of fields) {
          const wrap = document.createElement(f.type === "checks" ? "div" : "label");
          if (f.type === "note") { wrap.className = "help"; wrap.textContent = f.text; body.append(wrap); continue; }
          let input;
          if (f.type === "textarea") { input = document.createElement("textarea"); input.className = "field"; input.rows = f.rows || 4; }
          else if (f.type === "select") { input = document.createElement("select"); input.className = "field"; for (const o of f.options) { const op = document.createElement("option"); op.value = o.value ?? o; op.textContent = o.label ?? o; input.append(op); } }
          else if (f.type === "checks") {
            input = document.createElement("div"); input.className = "checks";
            for (const o of f.options) { const l = document.createElement("label"); const c = document.createElement("input"); c.type = "checkbox"; c.value = o.value; c.checked = (f.value || []).includes(o.value); l.append(c, document.createTextNode(o.label)); input.append(l); }
            if (!f.options.length) input.textContent = "Nothing here yet.";
          } else { input = document.createElement("input"); input.className = "field no-icon"; input.type = f.type || "text"; if (f.min !== undefined) input.min = f.min; if (f.max !== undefined) input.max = f.max; }
          if (f.type !== "checks") input.value = f.value ?? "";
          if (f.placeholder) input.placeholder = f.placeholder;
          if (f.required) input.required = true;
          input.dataset.name = f.name;
          const cap = document.createElement("span"); cap.textContent = f.label || "";
          wrap.append(cap, input);
          if (f.help) { const h = document.createElement("span"); h.className = "help"; h.textContent = f.help; wrap.append(h); }
          body.append(wrap);
        }
        const done = result => { dlg.close(); $("dlgForm").onsubmit = null; $("dlgCancel").onclick = null; resolve(result); };
        $("dlgForm").onsubmit = e => {
          e.preventDefault();
          const out = {};
          body.querySelectorAll("[data-name]").forEach(el => {
            out[el.dataset.name] = el.classList.contains("checks") ? [...el.querySelectorAll("input:checked")].map(c => c.value) : el.value;
          });
          done(out);
        };
        $("dlgCancel").onclick = () => done(null);
        dlg.oncancel = e => { e.preventDefault(); done(null); };
        dlg.showModal();
        body.querySelector("input:not([type=checkbox]),textarea,select")?.focus();
      });
    }
    const confirmDialog = async (title, text, ok = "Confirm") => !!(await formDialog(title, [{ type: "note", text }], ok));

    /* ---------- library ---------- */
    /* Server-side paging: only one page of documents is ever held in the browser. Filters, search text, sort and the
       category / tag / favourites views are all applied by the server, so scrolling loads the next page on demand. */
    const PAGE_SIZE = 48;
    const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

    function libraryQuery() {
      const p = new URLSearchParams({ sort: $("sortSelect").value });
      if (state.view === "favorites") p.set("favorite", "1");
      else if (state.category !== "All") p.set("category", state.category);
      if (state.tagFilter) p.set("exact_tag", state.tagFilter);
      const text = $("libraryFilter").value.trim(); if (text) p.set("q", text);
      if ($("libAuthor").value) p.set("author", $("libAuthor").value);
      if ($("libType").value) p.set("doc_type", $("libType").value);
      if ($("libNeedsOcr").checked) p.set("ocr", "missing");
      return p;
    }

    async function loadDocuments({ append = false } = {}) {
      if (append && (state.docLoading || state.documents.length >= state.docTotal)) return;
      const token = append ? state.docToken : ++state.docToken;   // a newer reset makes older responses irrelevant
      state.docLoading = true;
      try {
        const query = libraryQuery(), key = query.toString();
        if (!append) {
          if (key !== state.lastQuery) { state.selected.clear(); state.lastSelected = null; }   // a different view: start a new selection
          state.lastQuery = key; state.titlesStale = true;
          if (!state.documents.length) $("documentsContainer").innerHTML = '<div class="empty" style="grid-column:1/-1"><i class="fa-solid fa-spinner fa-spin"></i><p>Loading…</p></div>';
        }
        query.set("limit", PAGE_SIZE); query.set("offset", append ? state.documents.length : 0);
        const data = await api(`${API}?${query}`);
        if (token !== state.docToken) return;
        let items = data?.items || [];
        state.docTotal = data?.total ?? items.length;
        if (append) {
          const known = new Set(state.documents.map(d => d.id)); items = items.filter(d => !known.has(d.id));
          const from = state.documents.length; state.documents = state.documents.concat(items); renderLibrary(from);
        } else { state.documents = items; renderLibrary(); }
        if (!items.length && state.documents.length < state.docTotal) { state.docTotal = state.documents.length; updateLibraryFooter(); }   // the list shrank meanwhile: stop asking
        maybeLoadMore();
      } catch (error) {
        if (token === state.docToken) { toast(`Could not load documents: ${error.message}`); if (!state.documents.length) $("documentsContainer").innerHTML = ""; }
      } finally { if (token === state.docToken) state.docLoading = false; }
    }

    /* Fetch the next page when the "Load more" footer is near the bottom (also covers tall screens where one page doesn't fill the view). */
    function maybeLoadMore() {
      requestAnimationFrame(() => {
        const more = $("libMore");
        if (more.hidden || state.docLoading || !$("viewLibrary").classList.contains("active")) return;
        if (more.getBoundingClientRect().top < document.querySelector("main.content").getBoundingClientRect().bottom + 700) loadDocuments({ append: true });
      });
    }

    async function loadFacets() {
      try {
        state.facets = await api("/facets");
        const f = state.facets;
        const fill = (id, items, any) => { const el = $(id), cur = el.value; el.innerHTML = `<option value="">${any}</option>` + items.map(i => `<option value="${esc(i.value ?? i)}">${esc(i.value ?? i)}${i.count ? ` (${i.count})` : ""}</option>`).join(""); el.value = cur; };
        fill("fAuthor", f.authors, "Any"); fill("fType", f.doc_types, "Any"); fill("fCategory", f.categories, "Any");
        fill("libAuthor", f.authors, "Any author"); fill("libType", f.doc_types, "Any type");
        $("uploadType").innerHTML = '<option value="">Auto-detect</option>' + f.doc_types.map(t => `<option>${esc(t)}</option>`).join("");
        const n = f.needs_ocr; const b = $("badgeHealth"); b.hidden = !n; b.textContent = n;
        $("badgeTags").textContent = f.tags.length;
        updateStats(); renderCategories();
        if (state.view === "tags") renderTags();
      } catch {}
    }
    function fillLibraryFilters() {}

    function updateStats() {
      const t = state.facets?.totals; if (!t) return;
      $("statTotalDocs").textContent = t.documents;
      $("statFavoriteDocs").textContent = t.favorites;
      $("statCategoryCount").textContent = state.facets.categories.length;
      $("statTotalPages").textContent = t.pages;
      $("badgeAllDocs").textContent = t.documents;
      $("badgeFavorites").textContent = t.favorites;
    }

    function renderCategories() {
      const box = $("categoryNavList"); box.replaceChildren();
      const mk = (label, count, icon, cat) => {
        const b = document.createElement("button");
        b.className = `nav-item${state.view === "library" && state.category === cat ? " active" : ""}`;
        b.innerHTML = `<i class="${icon}"></i><span>${esc(label)}</span><span class="nav-badge">${count}</span>`;
        b.addEventListener("click", () => { state.category = cat; switchView("library"); });
        box.append(b);
      };
      mk("All Categories", state.facets?.totals?.documents ?? 0, "fa-solid fa-border-all", "All");
      (state.facets?.categories || []).forEach(c => mk(c.value, c.count, "fa-regular fa-folder", c.value));
    }

    function updateLibraryFooter() {
      const shown = state.documents.length, total = state.docTotal;
      $("libCount").textContent = total ? `${shown < total ? shown + " of " : ""}${plural(total, "document")}` : "";
      $("libMore").hidden = shown >= total;
      $("libMoreText").textContent = `Showing ${shown} of ${total}`;
      const chip = $("libTagChip");
      chip.hidden = !state.tagFilter;
      chip.innerHTML = state.tagFilter ? `<i class="fa-solid fa-tag"></i> #${esc(state.tagFilter)} <button class="x" data-action="clear-tag-filter" aria-label="Remove the tag filter">×</button>` : "";
    }

    /* Renders state.documents (already filtered and sorted by the server). With `from`, only the newly loaded cards are appended. */
    function renderLibrary(from = 0) {
      const start = typeof from === "number" ? from : 0;
      const docs = state.documents, box = $("documentsContainer");
      box.className = `doc-grid${state.mode === "list" ? " list" : ""}`;
      if (!start) box.replaceChildren();
      updateLibraryFooter();
      if (!docs.length) { box.innerHTML = '<div class="empty" style="grid-column:1/-1"><i class="fa-regular fa-folder-open"></i><p>No documents found.</p></div>'; updateSelectionUI(); return; }
      const fragment = document.createDocumentFragment();
      for (const d of docs.slice(start)) {
        const id = esc(d.id), title = docTitle(d), picked = state.selected.has(d.id);
        const tags = tagsOf(d).map(t => `<button type="button" class="tag tag-link" data-action="filter-tag" data-tag="${esc(t)}" title="Show documents tagged #${esc(t)}">#${esc(t)}</button>`).join("");
        const noText = ["needed", "failed"].includes(d.ocr_status);
        const ocrBadge = d.ocr_status === "needed" ? `<span class="badge warn" title="This PDF has little or no extractable text, so it can't be searched">No text layer</span>`
          : d.ocr_status === "failed" ? `<span class="badge err" title="${esc(d.ocr_message)}">OCR failed</span>`
          : d.ocr_status === "queued" || d.ocr_status === "running" ? `<span class="badge">OCR ${esc(d.ocr_status)}…</span>`
          : d.ocr_status === "done" ? `<span class="badge ok" title="Text was recognised by OCR">OCR text</span>` : "";
        const card = document.createElement("article");
        card.className = `doc-card${picked ? " selected" : ""}`;
        card.dataset.docId = d.id;
        card.innerHTML = `
          <div class="doc-card-top">
            <span class="sel-wrap"><input type="checkbox" class="doc-select" data-doc-id="${id}" aria-label="Select ${esc(title)}"${picked ? " checked" : ""}></span>
            <div class="pdf-icon"><i class="fa-solid fa-file-pdf"></i></div>
            <div class="doc-info">
              <h4 class="doc-title" contenteditable="${isAdmin()}" data-doc-id="${id}" data-original-title="${esc(title)}" title="${isAdmin() ? "Click to rename" : ""}">${esc(title)}</h4>
              <div class="doc-meta"><span title="${esc(d.filename || "")}">${esc(d.author || d.filename || "")}</span><span>•</span><span>${esc(d.pages ?? "—")} pages</span></div>
            </div>
          </div>
          <div class="card-details"><span class="category-pill">${esc(d.category || "General")}</span><span class="badge">${esc(d.doc_type || "")}</span> ${ocrBadge}</div>
          <div class="tags">${tags}</div>
          <div class="doc-card-actions">
            <button class="star${d.favorite ? " active" : ""}" data-action="favorite" data-doc-id="${id}" aria-label="Toggle favorite" title="Toggle favorite"><i class="${d.favorite ? "fa-solid" : "fa-regular"} fa-star"></i></button>
            <div class="actions">
              ${noText ? `<button class="btn" data-action="ocr" data-doc-id="${id}" title="Recognise text so this document becomes searchable"><i class="fa-solid fa-eye"></i> OCR</button>` : ""}
              <button class="btn" data-action="details" data-doc-id="${id}" title="Edit author, type, category, tags"><i class="fa-solid fa-pen-to-square"></i></button>
              <button class="btn" data-action="collect" data-doc-id="${id}" title="Add to a collection or reading list"><i class="fa-solid fa-folder-plus"></i></button>
              <button class="btn" data-action="preview" data-doc-id="${id}" data-title="${esc(title)}"><i class="fa-regular fa-eye"></i> Read</button>
              <a class="btn primary" href="${API}/${encodeURIComponent(d.id)}/download" target="_blank" rel="noopener" aria-label="Open PDF"><i class="fa-solid fa-arrow-up-right-from-square"></i></a>
            </div>
          </div>`;
        fragment.append(card);
      }
      box.append(fragment);
      updateSelectionUI();
    }

    /* ---------- multi-select and batch actions ---------- */
    function syncSelectionCheckboxes() {
      document.querySelectorAll("#documentsContainer .doc-card").forEach(card => {
        const on = state.selected.has(card.dataset.docId);
        card.classList.toggle("selected", on);
        const box = card.querySelector(".doc-select"); if (box) box.checked = on;
      });
    }
    function updateSelectionUI() {
      const n = state.selected.size, inLibrary = ["library", "favorites"].includes(state.view);
      $("batchBar").hidden = !(n && inLibrary);
      document.body.classList.toggle("has-batch-bar", !!n && inLibrary);
      $("batchCount").textContent = `${n} selected`;
      const loaded = state.documents.map(d => d.id), every = loaded.length > 0 && loaded.every(id => state.selected.has(id));
      $("libSelectAll").checked = every;
      $("libSelectAll").indeterminate = !every && loaded.some(id => state.selected.has(id));
      const more = $("btnSelectMatching");
      more.hidden = state.docTotal <= n;
      more.textContent = `Select all ${state.docTotal} matching`;
    }
    function clearSelection() { state.selected.clear(); state.lastSelected = null; syncSelectionCheckboxes(); updateSelectionUI(); }
    const selectAllMatching = guard(async () => {
      const p = libraryQuery(); p.set("ids_only", 1);
      const r = await api(`${API}?${p}`);
      r.ids.forEach(id => state.selected.add(id));
      if (r.truncated) toast(`Selected the first ${r.ids.length} of ${r.total} documents (the limit for one batch).`);
      syncSelectionCheckboxes(); updateSelectionUI();
    });

    const runBatch = guard(async kind => {
      if (kind === "clear") return clearSelection();
      const ids = [...state.selected]; if (!ids.length) return;
      const n = ids.length, noun = plural(n, "document");
      let payload, summary;
      if (kind === "favorite" || kind === "unfavorite") {
        payload = { action: "favorite", value: kind === "favorite" };
        summary = r => `${kind === "favorite" ? "Starred" : "Unstarred"} ${plural(r.affected, "document")}`;
      } else if (kind === "category") {
        const cats = (state.facets?.categories || []).map(c => c.value);
        const r = await formDialog(`Set the category of ${noun}`, [
          { name: "existing", label: "Existing category", type: "select", options: cats.length ? cats : ["Uncategorized"], value: cats.includes(state.category) ? state.category : cats[0] },
          { name: "fresh", label: "Or a new category", placeholder: "e.g. Linux security" }], "Apply");
        if (!r) return;
        payload = { action: "set_category", category: (r.fresh || "").trim() || r.existing };
        summary = x => `Moved ${plural(x.affected, "document")} to “${x.category}”`;
      } else if (kind === "tags") {
        const r = await formDialog(`Tags for ${noun}`, [
          { name: "mode", label: "Action", type: "select", options: [{ value: "add_tags", label: "Add these tags" }, { value: "remove_tags", label: "Remove these tags" }], value: "add_tags" },
          { name: "tags", label: "Tags (comma separated)", required: true, placeholder: "e.g. security, review" }], "Apply");
        if (!r) return;
        payload = { action: r.mode, tags: r.tags };
        summary = x => `${plural(x.affected, "document")} updated`;
      } else if (kind === "collection") {
        const all = (await api("/collections")).items;
        const r = await formDialog(`Add ${noun} to a collection`, [
          { name: "cid", label: "Collection", type: "select", value: "", options: [{ value: "", label: all.length ? "— choose —" : "— none yet —" }, ...all.map(c => ({ value: c.id, label: `${c.name}${c.kind === "reading_list" ? " (reading list)" : ""}` }))] },
          { name: "newName", label: "Or create a new one", placeholder: "e.g. Linux security reading" },
          { name: "kind", label: "New one is a", type: "select", value: "collection", options: [{ value: "collection", label: "Collection" }, { value: "reading_list", label: "Reading list" }] }], "Add");
        if (!r) return;
        let cid = r.cid;
        if (r.newName.trim()) cid = (await send("/collections", { name: r.newName, kind: r.kind })).id;
        if (!cid) return toast("Choose a collection, or type a name to create a new one.");
        payload = { action: "add_to_collection", collection_id: cid };
        summary = x => `Added ${plural(x.affected, "document")} to the collection` + (x.affected < n ? ` (${n - x.affected} already in it)` : "");
      } else if (kind === "delete") {
        if (!(await confirmDialog(`Delete ${noun}?`, `This permanently removes ${n === 1 ? "this PDF" : "these PDFs"} from the library, together with the extracted text, highlights, notes, bookmarks and collection entries. It cannot be undone except by restoring a backup.`, `Delete ${n}`))) return;
        payload = { action: "delete" };
        summary = x => `Deleted ${plural(x.affected, "document")}`;
      } else return;
      const res = await send(`${API}/batch`, { ids, ...payload });
      toast(summary(res));
      clearSelection(); state.titlesStale = true;
      await loadDocuments(); loadFacets();
    });

    const toggleFavorite = guard(async button => {
      const id = button.dataset.docId; button.disabled = true;
      try {
        await api(`${API}/${encodeURIComponent(id)}/favorite`, { method: "POST" });
        const doc = state.documents.find(d => d.id === id);
        if (doc) {
          doc.favorite = doc.favorite ? 0 : 1;
          if (state.facets?.totals) state.facets.totals.favorites += doc.favorite ? 1 : -1;
          if (state.view === "favorites" && !doc.favorite) dropDoc(id);   // it no longer belongs in this view
        }
        updateStats(); renderLibrary();
      } finally { button.disabled = false; }
    });

    /* Does a document still belong in the view that is on screen? Used after edits so the list needn't be re-fetched. */
    function matchesView(d) {
      if (state.view === "favorites") { if (!d.favorite) return false; }
      else if (state.category !== "All" && (d.category || "General") !== state.category) return false;
      if (state.tagFilter && !tagsOf(d).some(t => t.toLowerCase() === state.tagFilter.toLowerCase())) return false;
      const author = $("libAuthor").value, type = $("libType").value;
      return (!author || (d.author || "").toLowerCase().includes(author.toLowerCase())) && (!type || d.doc_type === type);
    }
    function dropDoc(id) {
      const i = state.documents.findIndex(d => d.id === id);
      if (i > -1) { state.documents.splice(i, 1); state.docTotal = Math.max(0, state.docTotal - 1); }
      state.selected.delete(id);
    }

    const saveTitle = guard(async el => {
      const id = el.dataset.docId, old = el.dataset.originalTitle, title = el.textContent.trim();
      if (!title || title === old) { el.textContent = old; return; }
      try {
        await send(`${API}/${encodeURIComponent(id)}/title`, { title }, "PATCH");
        const doc = state.documents.find(d => d.id === id); if (doc) doc.title = title;
        state.titlesStale = true; renderLibrary(); toast("Title saved");
      } catch (e) { el.textContent = old; throw e; }
    });

    const editDetails = guard(async id => {
      const d = state.documents.find(x => x.id === id); if (!d) return;
      const types = state.facets?.doc_types || ["Book", "Paper", "Article", "Report", "Manual", "Notes", "Slides", "Other"];
      const r = await formDialog("Document details", [
        { name: "title", label: "Title", value: d.title || "", required: true },
        { name: "author", label: "Author", value: d.author || "" },
        { name: "doc_type", label: "Document type", type: "select", options: types, value: d.doc_type || "Other" },
        { name: "category", label: "Category", value: d.category || "General" },
        { name: "tags", label: "Tags (comma separated)", value: tagsOf(d).join(", ") }]);
      if (!r) return;
      Object.assign(d, await send(`${API}/${encodeURIComponent(id)}/metadata`, r, "PATCH"));
      state.titlesStale = true; if (!matchesView(d)) dropDoc(d.id);
      renderLibrary(); loadFacets(); toast("Details saved");
    });

    const collectDialog = guard(async id => {
      const [all, mine] = await Promise.all([api("/collections"), api(`${API}/${encodeURIComponent(id)}/collections`)]);
      const r = await formDialog("Add to collections", [
        { name: "ids", type: "checks", options: all.items.map(c => ({ value: c.id, label: `${c.name}${c.kind === "reading_list" ? " (reading list)" : ""}` })), value: mine.ids },
        { name: "newName", label: "Or create a new one", placeholder: "e.g. Linux security reading" },
        { name: "kind", label: "New one is a", type: "select", options: [{ value: "collection", label: "Collection" }, { value: "reading_list", label: "Reading list" }] }]);
      if (!r) return;
      const want = new Set(r.ids);
      if (r.newName.trim()) want.add((await send("/collections", { name: r.newName, kind: r.kind })).id);
      for (const c of all.items) {
        if (want.has(c.id) && !mine.ids.includes(c.id)) await send(`/collections/${c.id}/items`, { doc_id: id });
        if (!want.has(c.id) && mine.ids.includes(c.id)) await api(`/collections/${c.id}/items/${id}`, { method: "DELETE" });
      }
      for (const cid of want) if (!all.items.some(c => c.id === cid) || !mine.ids.includes(cid)) await send(`/collections/${cid}/items`, { doc_id: id }).catch(() => {});
      toast("Collections updated"); if (state.view === "collections") loadCollections();
    });

    const startOcr = guard(async id => {
      await api(`${API}/${encodeURIComponent(id)}/ocr`, { method: "POST" });
      const d = state.documents.find(x => x.id === id); if (d) d.ocr_status = "queued";
      renderLibrary(); toast("OCR started in the background. Progress is on the Library Health page.");
    });

    /* ---------- views ---------- */
    function switchView(view) {
      if (readOnly() && ADMIN_VIEWS.has(view)) view = "library";   // the server refuses these too; this just avoids a dead end
      state.view = view;
      const cap = view === "favorites" ? "Library" : view[0].toUpperCase() + view.slice(1);
      document.querySelectorAll(".page").forEach(el => el.classList.toggle("active", el.id === `view${cap}`));
      document.querySelectorAll(".nav-item[data-view]").forEach(el => el.classList.toggle("active", el.dataset.view === view));
      $("statsBar").hidden = !["library", "favorites"].includes(view);
      renderCategories();
      if (view === "library" || view === "favorites") loadDocuments(); else updateSelectionUI();
      if (view === "tags") loadTags();
      if (view === "notes") { loadNotes(); if (state.notesTab === "research") loadResearch(); }
      if (view === "collections") loadCollections();
      if (view === "health") loadHealth();
      if (view === "backups") loadBackups();
      if (view === "users") loadUsers();
      if (view === "search") loadSavedSearches();
      pollTimers();
    }

    /* ---------- search ---------- */
    const FILTERS = { author: "fAuthor", doc_type: "fType", category: "fCategory", tag: "fTag", date_from: "fFrom", date_to: "fTo", min_pages: "fMin", max_pages: "fMax" };
    function readSearchState() {
      const filters = {}; for (const [k, id] of Object.entries(FILTERS)) if ($(id).value.trim()) filters[k] = $(id).value.trim();
      if ($("fFav").checked) filters.favorite = "1";
      const scope = [["scText", "text"], ["scMeta", "meta"], ["scNotes", "notes"]].filter(([id]) => $(id).checked).map(([, s]) => s);
      return { q: $("searchInput").value.trim(), filters, scope };
    }
    function applySearchState(s) {
      $("searchInput").value = s.query ?? s.q ?? "";
      for (const [k, id] of Object.entries(FILTERS)) $(id).value = s.filters?.[k] ?? "";
      $("fFav").checked = s.filters?.favorite === "1";
      const scope = s.filters?.scope || ["text", "meta", "notes"];
      $("scText").checked = scope.includes("text"); $("scMeta").checked = scope.includes("meta"); $("scNotes").checked = scope.includes("notes");
      updateFilterCount();
    }
    function updateFilterCount() {
      const n = Object.keys(readSearchState().filters).length;
      $("filterCount").hidden = !n; $("filterCount").textContent = n;
    }
    function searchParams() {
      const { q, filters, scope } = readSearchState();
      const p = new URLSearchParams({ q, scope: scope.join(",") || "text" });
      for (const [k, v] of Object.entries(filters)) p.set(k, v);
      return p;
    }

    async function runSearch(event) {
      event?.preventDefault();
      const s = readSearchState();
      if (!s.q && !Object.keys(s.filters).length) { toast("Enter something to search for, or choose a filter."); return; }
      const box = $("searchResultsContainer");
      box.innerHTML = '<div class="empty"><i class="fa-solid fa-spinner fa-spin"></i><p>Searching…</p></div>';
      try {
        const data = await api(`/search?${searchParams()}`);
        state.lastSearch = data;
        renderSearchResults(data);
      } catch (e) {
        box.innerHTML = `<div class="empty"><i class="fa-solid fa-triangle-exclamation"></i><p>Search failed: ${esc(e.message)}</p></div>`;
      }
    }

    const SOURCE_LABEL = { text: ["page", "Text"], note: ["note", "Sticky note"], highlight: ["highlight", "Highlight"], bookmark: ["highlight", "Bookmark"], meta: ["meta", "Details"], filter: ["meta", "Filter"] };
    function renderSearchResults(data) {
      const box = $("searchResultsContainer"), items = data.items || [];
      if (!items.length) { box.innerHTML = `<div class="empty"><i class="fa-solid fa-magnifying-glass"></i><p>No results for “${esc(data.query)}”. Try fewer words, or widen the filters and search scope.</p></div>`; return; }
      const groups = new Map();
      for (const it of items) { if (!groups.has(it.id)) groups.set(it.id, { doc: it, hits: [] }); groups.get(it.id).hits.push(it); }
      const terms = esc(JSON.stringify(data.terms || []));
      const hitHtml = h => {
        const [cls, label] = SOURCE_LABEL[h.source] || ["meta", h.source];
        return `<button class="hit ${cls}" data-action="open-hit" data-doc-id="${esc(h.id)}" data-page="${h.page}" data-terms="${terms}" data-ann="${esc(h.ann_id || "")}" data-title="${esc(docTitle(h))}">
          <span class="badge page">p. ${h.page}</span><span class="excerpt"><strong>${label}</strong> · ${hilite(h.excerpt || "")}</span></button>`;
      };
      box.innerHTML = `<p class="muted small" style="margin:0 0 10px">${groups.size} document${groups.size === 1 ? "" : "s"}, ${items.length} match${items.length === 1 ? "" : "es"}. Click a match to open the PDF at that page.</p>` +
        `<div class="stack">` + [...groups.values()].map(g => {
          const d = g.doc, first = g.hits.slice(0, 4), rest = g.hits.slice(4);
          const meta = [d.author, d.doc_type, `${d.pages} pages`, d.category].filter(Boolean).map(esc).join(" · ");
          return `<article class="result-doc">
            <div class="row between"><button class="result-title" data-action="open-hit" data-doc-id="${esc(d.id)}" data-page="${g.hits[0].page}" data-terms="${terms}" data-title="${esc(docTitle(d))}">${esc(docTitle(d))}</button>
            <span class="muted small">${g.hits.length} match${g.hits.length === 1 ? "" : "es"}</span></div>
            <div class="muted small" style="margin-top:2px">${meta}</div>
            ${first.map(hitHtml).join("")}
            ${rest.length ? `<details class="more-hits"><summary>${rest.length} more in this document</summary>${rest.map(hitHtml).join("")}</details>` : ""}
          </article>`;
        }).join("") + `</div>`;
    }

    const loadSavedSearches = guard(async () => {
      state.saved = (await api("/saved-searches")).items;
      const box = $("savedSearches");
      box.innerHTML = state.saved.length ? state.saved.map(s => `<span class="chip"><button data-action="run-saved" data-id="${s.id}" title="${esc(s.query)}">${esc(s.name)}</button><button class="x" data-action="del-saved" data-id="${s.id}" aria-label="Delete saved search ${esc(s.name)}">×</button></span>`).join("")
        : '<span class="muted small">None yet. Try saving “Linux security” or “logic and mathematics”.</span>';
    });

    const saveSearch = guard(async () => {
      const s = readSearchState();
      if (!s.q && !Object.keys(s.filters).length) { toast("Run a search or choose filters first, then save it."); return; }
      const r = await formDialog("Save this search", [{ name: "name", label: "Name", value: s.q.replace(/["()]/g, "").slice(0, 40), required: true, placeholder: "e.g. Minecraft internals" }]);
      if (!r) return;
      await send("/saved-searches", { name: r.name, query: s.q, filters: { ...s.filters, scope: s.scope } });
      toast("Search saved"); loadSavedSearches();
    });

    /* ---------- notes ---------- */
    const loadNotes = guard(async () => {
      const sel = { tag: $("notesTag").value, doc: $("notesDoc").value };
      const p = new URLSearchParams({ q: $("notesQuery").value, tag: sel.tag, kind: $("notesKind").value, doc_id: sel.doc, sort: $("notesSort").value });
      const data = await api(`/notes?${p}`);
      $("notesTag").innerHTML = '<option value="">Any tag</option>' + data.tags.map(t => `<option value="${esc(t.value)}">#${esc(t.value)} (${t.count})</option>`).join("");
      $("notesTag").value = sel.tag;
      const docs = await ensureTitles();
      $("notesDoc").innerHTML = '<option value="">All documents</option>' + docs.map(d => `<option value="${esc(d.id)}">${esc(docTitle(d))}</option>`).join("");
      $("notesDoc").value = sel.doc;
      $("notesCount").textContent = `${data.total} item${data.total === 1 ? "" : "s"}`;
      const list = $("notesList");
      if (!data.items.length) { list.innerHTML = '<div class="empty"><i class="fa-solid fa-highlighter"></i><p>No highlights or notes yet.<br>Open a PDF, select some text and choose Highlight.</p></div>'; return; }
      list.innerHTML = data.items.map(n => {
        const body = n.kind === "bookmark" ? `<p class="note-text"><i class="fa-solid fa-bookmark"></i> ${esc(n.title || "Bookmark")}${n.section ? " (section)" : ""}${n.text ? " — " + esc(n.text) : ""}</p>`
          : `${n.kind === "highlight" && n.quote ? `<blockquote>${n.before ? `<span class="ctx">…${esc(n.before)} </span>` : ""}<mark style="background:${esc(n.color || "#ffeb3b")}66">${esc(n.quote)}</mark>${n.after ? `<span class="ctx"> ${esc(n.after)}…</span>` : ""}</blockquote>` : ""}${n.text ? `<p class="note-text">${esc(n.text)}</p>` : ""}`;
        return `<article class="note-card" style="--c:${esc(n.color || "var(--accent)")}">
          <header><button class="note-doc" data-action="open-hit" data-doc-id="${esc(n.doc_id)}" data-page="${n.page}" data-ann="${esc(n.id)}" data-title="${esc(n.doc_title)}">${esc(n.doc_title)}</button>
            <span class="badge page">p. ${n.page}</span><span class="badge">${n.kind === "highlight" ? "Highlight" : n.kind === "note" ? "Sticky note" : n.section ? "Section" : "Bookmark"}</span>
            ${n.tags.map(t => `<span class="tag on">#${esc(t)}</span>`).join("")}</header>${body}
          <footer><button class="btn sm" data-action="open-hit" data-doc-id="${esc(n.doc_id)}" data-page="${n.page}" data-ann="${esc(n.id)}" data-title="${esc(n.doc_title)}"><i class="fa-solid fa-arrow-up-right-from-square"></i> Open page</button>
            <button class="btn sm" data-action="edit-note" data-doc-id="${esc(n.doc_id)}" data-ann="${esc(n.id)}" data-kind="${n.kind}" data-text="${esc(n.kind === "bookmark" ? n.title : n.text)}" data-tags="${esc(n.tags.join(", "))}"><i class="fa-solid fa-pen"></i> Edit</button>
            <button class="btn sm danger" data-action="del-note" data-doc-id="${esc(n.doc_id)}" data-ann="${esc(n.id)}"><i class="fa-regular fa-trash-can"></i></button></footer></article>`;
      }).join("");
    });

    const editNote = guard(async el => {
      const isMark = el.dataset.kind === "bookmark";
      const r = await formDialog(isMark ? "Rename bookmark" : "Edit note", [
        { name: "text", label: isMark ? "Name" : "Note", type: isMark ? "text" : "textarea", value: el.dataset.text, required: isMark },
        { name: "tags", label: "Tags (comma separated)", value: el.dataset.tags, help: "Suggested: " + STD_TAGS.join(", ") }]);
      if (!r) return;
      await send(`${API}/${encodeURIComponent(el.dataset.docId)}/annotations/${encodeURIComponent(el.dataset.ann)}`, isMark ? { title: r.text, tags: r.tags } : { text: r.text, tags: r.tags }, "PATCH");
      loadNotes();
    });
    const deleteNote = guard(async el => {
      if (!(await confirmDialog("Delete this note?", "This removes it from the document's annotations.", "Delete"))) return;
      await api(`${API}/${encodeURIComponent(el.dataset.docId)}/annotations/${encodeURIComponent(el.dataset.ann)}`, { method: "DELETE" });
      loadNotes();
    });

    function exportNotes() {
      const p = new URLSearchParams({ context: $("exportContext").checked ? 1 : 0, tag: $("notesTag").value, doc_id: $("notesDoc").value });
      const a = document.createElement("a"); a.href = `/notes/export?${p}`; a.download = ""; document.body.append(a); a.click(); a.remove();
    }

    /* id + title of every document, fetched on demand (a few dozen bytes each) for the pickers below */
    async function ensureTitles() {
      if (!state.titles || state.titlesStale) {
        state.titles = (await api(`${API}/titles`)).items.sort((a, b) => docTitle(a).localeCompare(docTitle(b)));
        state.titleMap = new Map(state.titles.map(d => [d.id, docTitle(d)]));
        state.titlesStale = false;
      }
      return state.titles;
    }

    /* research notes */
    const loadResearch = guard(async () => {
      const data = await api("/research-notes");
      $("researchList").innerHTML = data.items.map(n => `<button class="list-item${state.currentResearch?.id === n.id ? " active" : ""}" data-action="open-research" data-id="${esc(n.id)}"><strong>${esc(n.title)}</strong><span>${n.sources.length} source${n.sources.length === 1 ? "" : "s"} · ${fmtTime(n.updated_at)}</span></button>`).join("") || '<p class="muted small">No research notes yet.</p>';
      state.researchItems = data.items;
      if (!state.currentResearch) renderResearchEditor(null);
    });
    async function renderResearchEditor(note) {
      state.currentResearch = note ? JSON.parse(JSON.stringify(note)) : { id: null, title: "", body: "", sources: [] };
      const n = state.currentResearch, docs = await ensureTitles().catch(() => state.titles || []);
      $("researchEditor").innerHTML = `<h3>${n.id ? "Edit research note" : "New research note"}</h3><p class="muted small">Write your own synthesis and cite the documents and pages it draws on.</p>
        <div class="stack"><input id="rnTitle" class="field no-icon" placeholder="Title" value="${esc(n.title)}">
        <textarea id="rnBody" class="field" rows="10" placeholder="Your thoughts, arguments and connections…">${esc(n.body)}</textarea>
        <div><strong class="small">Sources</strong><div id="rnSources"></div>
          <div class="row" style="margin-top:8px"><select id="rnDoc" class="select" style="max-width:260px">${docs.map(d => `<option value="${esc(d.id)}">${esc(docTitle(d))}</option>`).join("")}</select>
          <input id="rnPage" type="number" min="0" class="field no-icon" style="width:90px" placeholder="Page"><button class="btn" data-action="rn-add-source">Add source</button></div></div>
        <div class="row"><button class="btn primary" data-action="rn-save"><i class="fa-solid fa-floppy-disk"></i> Save note</button>${n.id ? '<button class="btn danger" data-action="rn-delete">Delete</button>' : ""}</div></div>`;
      renderRnSources();
    }
    function renderRnSources() {
      const n = state.currentResearch, t = id => state.titleMap.get(id) || "Missing document";
      $("rnSources").innerHTML = n.sources.map((s, i) => `<div class="source-row"><span>${esc(t(s.doc_id))}${s.page ? ", p. " + s.page : ""}</span>${s.page ? `<button class="btn sm" data-action="open-hit" data-doc-id="${esc(s.doc_id)}" data-page="${s.page}" data-title="${esc(t(s.doc_id))}">Open</button>` : ""}<button class="btn sm danger" data-action="rn-remove-source" data-i="${i}">×</button></div>`).join("") || '<p class="muted small">No sources yet.</p>';
    }
    const saveResearch = guard(async () => {
      const n = state.currentResearch; n.title = $("rnTitle").value; n.body = $("rnBody").value;
      const payload = { title: n.title, body: n.body, sources: n.sources.map(s => ({ doc_id: s.doc_id, page: s.page })) };
      if (n.id) await send(`/research-notes/${n.id}`, payload, "PUT"); else n.id = (await send("/research-notes", payload)).id;
      toast("Research note saved"); await loadResearch();
    });

    /* ---------- tags ---------- */
    const loadTags = guard(async () => { await loadFacets(); renderTags(); });
    function renderTags() {
      const f = state.facets; if (!f) return;
      const names = new Set(f.tags.map(t => t.value));
      for (const t of [...state.tagSel]) if (!names.has(t)) state.tagSel.delete(t);
      const needle = $("tagsQuery").value.trim().toLowerCase();
      const tags = f.tags.filter(t => t.value.toLowerCase().includes(needle)).sort($("tagsSort").value === "count"
        ? (a, b) => b.count - a.count || a.value.localeCompare(b.value, undefined, { sensitivity: "base" })
        : (a, b) => a.value.localeCompare(b.value, undefined, { sensitivity: "base" }));
      $("tagsSummary").textContent = `${plural(f.tags.length, "tag")} across ${plural(f.totals?.documents ?? 0, "document")}`;
      $("tagsList").innerHTML = tags.map(t => `<div class="tagm-item">
        <input type="checkbox" data-action="tag-select" data-tag="${esc(t.value)}" aria-label="Select tag ${esc(t.value)}"${state.tagSel.has(t.value) ? " checked" : ""}>
        <button class="tag-name" data-action="tag-open" data-tag="${esc(t.value)}" title="Show the documents with this tag">#${esc(t.value)}</button>
        <span class="badge">${plural(t.count, "document")}</span>
        <button class="btn sm" data-action="tag-rename" data-tag="${esc(t.value)}"><i class="fa-solid fa-pen"></i> Rename</button></div>`).join("")
        || `<div class="empty"><i class="fa-solid fa-tags"></i><p>${f.tags.length ? "No tags match that filter." : "No tags yet.<br>Add tags from a document's edit button, or while importing."}</p></div>`;
      updateMergeButton();
    }
    function updateMergeButton() {
      const n = state.tagSel.size, b = $("btnMergeTags");
      b.disabled = n < 2; b.innerHTML = `<i class="fa-solid fa-code-merge"></i> ${n > 1 ? `Merge ${n} selected` : "Merge selected"}`;
    }
    const sameTag = (a, b) => a.toLowerCase() === b.toLowerCase();
    const renameTag = guard(async tag => {
      const r = await formDialog("Rename tag", [{ name: "to", label: `Rename #${tag} to`, value: tag, required: true,
        help: "Applies to every document that has this tag. If the new name already exists, the two tags are merged." }]);
      if (!r) return;
      const to = r.to.trim().replace(/^#/, "");
      if (!to || to === tag) return;
      if (to.includes(",")) return toast("A tag name can't contain commas.");
      const clash = state.facets.tags.find(t => sameTag(t.value, to) && t.value !== tag);
      if (clash && !(await confirmDialog("Merge tags?", `#${clash.value} already exists on ${plural(clash.count, "document")}. #${tag} will be merged into it.`, "Merge"))) return;
      const res = await send("/tags/rename", { from: tag, to });
      toast(`#${tag} → #${res.to}: ${plural(res.updated, "document")} updated`);
      state.tagSel.delete(tag); if (state.tagFilter && sameTag(state.tagFilter, tag)) state.tagFilter = res.to;
      await loadFacets(); renderTags();
    });
    const mergeTags = guard(async () => {
      const names = [...state.tagSel]; if (names.length < 2) return;
      const counts = new Map(state.facets.tags.map(t => [t.value, t.count]));
      const best = names.slice().sort((a, b) => counts.get(b) - counts.get(a) || a.localeCompare(b))[0];
      const r = await formDialog("Merge tags", [
        { type: "note", text: `Merge ${names.map(n => "#" + n).join(", ")} into one tag. Every document that has any of them gets the tag below.` },
        { name: "to", label: "Merged tag name", value: best, required: true, help: "The most used name is suggested. Type something else to use a new name." }], "Merge");
      if (!r) return;
      const to = r.to.trim().replace(/^#/, "");
      if (!to || to.includes(",")) return toast("Enter one tag name without commas.");
      const res = await send("/tags/rename", { sources: names, to });
      toast(`Merged ${names.length} tags into #${res.to}: ${plural(res.updated, "document")} updated`);
      if (state.tagFilter && names.some(n => sameTag(n, state.tagFilter))) state.tagFilter = res.to;
      state.tagSel.clear(); await loadFacets(); renderTags();
    });
    function showTag(tag) { state.tagFilter = tag; state.category = "All"; switchView(state.view === "favorites" ? "favorites" : "library"); }

    /* ---------- collections ---------- */
    const loadCollections = guard(async () => {
      state.collections = (await api("/collections")).items;
      $("collectionList").innerHTML = state.collections.map(c => `<button class="list-item${state.collectionId === c.id ? " active" : ""}" data-action="open-collection" data-id="${esc(c.id)}"><strong>${esc(c.name)}</strong><span>${c.kind === "reading_list" ? "Reading list" : "Collection"} · ${c.docs} document${c.docs === 1 ? "" : "s"}${c.kind === "reading_list" && c.docs ? ` · ${c.read_docs}/${c.docs} read` : ""}</span></button>`).join("")
        || '<p class="muted small">No collections yet. Create one, or use the folder button on a document.</p>';
      if (state.collectionId && state.collections.some(c => c.id === state.collectionId)) await showCollection(state.collectionId);
      else $("collectionDetail").innerHTML = '<div class="empty"><i class="fa-solid fa-bookmark"></i><p>Select a collection to see its documents.</p></div>';
    });
    const showCollection = guard(async id => {
      state.collectionId = id;
      const c = await api(`/collections/${id}`), rl = c.kind === "reading_list", done = c.documents.filter(d => d.is_read).length;
      document.querySelectorAll("#collectionList .list-item").forEach(el => el.classList.toggle("active", el.dataset.id === id));
      $("collectionDetail").innerHTML = `<div class="row between" style="margin-bottom:12px"><div><h3 style="margin:0">${esc(c.name)}</h3><span class="muted small">${esc(c.description || (rl ? "Reading list" : "Collection"))}</span></div>
        <div class="row"><button class="btn" data-action="rename-collection" data-id="${esc(id)}">Rename</button><button class="btn danger" data-action="delete-collection" data-id="${esc(id)}">Delete</button></div></div>
        ${rl && c.documents.length ? `<div class="progress" style="margin-bottom:12px"><div style="width:${Math.round(done / c.documents.length * 100)}%"></div></div>` : ""}
        ${c.documents.map(d => `<div class="coll-doc${d.is_read ? " read" : ""}">
          ${rl ? `<input type="checkbox" ${d.is_read ? "checked" : ""} data-action="coll-read" data-cid="${esc(id)}" data-doc-id="${esc(d.id)}" aria-label="Mark as read">` : ""}
          <div class="info"><div class="t" style="font-weight:600">${esc(docTitle(d))}</div><div class="muted small">${[d.author, d.pages + " pages", d.category].filter(Boolean).map(esc).join(" · ")}</div></div>
          ${rl ? `<button class="btn sm" data-action="coll-move" data-dir="up" data-cid="${esc(id)}" data-doc-id="${esc(d.id)}" aria-label="Move up">↑</button><button class="btn sm" data-action="coll-move" data-dir="down" data-cid="${esc(id)}" data-doc-id="${esc(d.id)}" aria-label="Move down">↓</button>` : ""}
          <button class="btn sm" data-action="preview" data-doc-id="${esc(d.id)}" data-title="${esc(docTitle(d))}">Read</button>
          <button class="btn sm danger" data-action="coll-remove" data-cid="${esc(id)}" data-doc-id="${esc(d.id)}" aria-label="Remove from collection">×</button></div>`).join("") || '<div class="empty"><p>Empty. Add documents with the folder button in the library.</p></div>'}`;
    });

    /* ---------- upload with duplicate warning ---------- */
    let queuedDuplicates = new Set();
    async function sha256Hex(file) {
      if (!window.crypto?.subtle) return null;       // plain-http LAN: the server still rejects duplicates
      if (file.size > 400 * 1048576) return null;
      const buf = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
      return [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, "0")).join("");
    }
    async function updateQueue() {
      const files = [...$("fileInput").files];
      queuedDuplicates = new Set();
      $("dupWarning").hidden = true;
      $("uploadQueuePreview").replaceChildren(...files.map(file => {
        const row = document.createElement("div"), name = document.createElement("span"), size = document.createElement("span");
        row.className = "queue-item"; row.dataset.name = file.name;
        name.textContent = file.name; size.textContent = `${(file.size / 1048576).toFixed(1)} MB`;
        row.append(name, size); return row;
      }));
      if (!files.length) return;
      try {
        const hashes = [];
        for (const f of files) { const h = await sha256Hex(f); if (h) hashes.push({ name: f.name, sha256: h }); }
        if (!hashes.length) return;
        const res = await send(`${API}/check-duplicates`, { files: hashes });
        const known = new Map(res.duplicates.map(d => [d.sha256, d]));
        const msgs = [];
        for (const h of hashes) {
          const d = known.get(h.sha256);
          if (d) { queuedDuplicates.add(h.name); msgs.push(`“${h.name}” is already in your library as “${d.title || d.filename}”.`); }
        }
        const seen = new Set();
        for (const h of hashes) { if (seen.has(h.sha256)) { queuedDuplicates.add(h.name + "#dup"); msgs.push(`“${h.name}” appears twice in this batch.`); } seen.add(h.sha256); }
        document.querySelectorAll("#uploadQueuePreview .queue-item").forEach(r => { if (queuedDuplicates.has(r.dataset.name)) r.classList.add("dup"); });
        if (msgs.length) { $("dupWarning").hidden = false; $("dupWarning").innerHTML = "<strong>Duplicates detected.</strong> They will be skipped, not imported twice.<br>" + msgs.map(esc).join("<br>"); }
      } catch {}
    }

    /* Files are sent in a few multipart requests (up to 10 files / 200 MB each) one after another, instead of one request per PDF. */
    const UPLOAD_BATCH_FILES = 10, UPLOAD_BATCH_BYTES = 200 * 1048576;
    function uploadBatches(files) {
      const batches = []; let current = [], bytes = 0;
      for (const f of files) {
        if (current.length && (current.length >= UPLOAD_BATCH_FILES || bytes + f.size > UPLOAD_BATCH_BYTES)) { batches.push(current); current = []; bytes = 0; }
        current.push(f); bytes += f.size;
      }
      if (current.length) batches.push(current);
      return batches;
    }

    async function uploadFiles(event) {
      event.preventDefault();
      const files = [...$("fileInput").files];
      if (!files.length) return toast("Select at least one PDF file");
      const button = $("btnSubmitUpload"), log = $("uploadResults");
      button.disabled = true; log.innerHTML = "";
      let uploaded = 0, dupes = 0, failed = 0;
      const lines = new Map(), pdfs = [];
      for (const file of files) {
        const line = document.createElement("div"); log.append(line); lines.set(file, line);
        if (file.type !== "application/pdf" && !file.name.toLowerCase().endsWith(".pdf")) { failed++; line.textContent = `❌ ${file.name} is not a PDF`; }
        else { line.textContent = `🕓 ${file.name} (waiting)`; pdfs.push(file); }
      }
      const category = $("uploadCategory").value.trim() || "General", tags = $("uploadTags").value.trim(), docType = $("uploadType").value;
      const batches = uploadBatches(pdfs);
      for (const [n, batch] of batches.entries()) {
        batch.forEach(f => { lines.get(f).textContent = `⏳ ${f.name}…${batches.length > 1 ? ` (request ${n + 1} of ${batches.length})` : ""}`; });
        const body = new FormData();
        batch.forEach(f => body.append("files", f, f.name));
        body.append("category", category); body.append("tags", tags); body.append("doc_type", docType);
        try {
          const { results } = await api(`${API}/batch-upload`, { method: "POST", body });
          batch.forEach((file, i) => {
            const r = results[i] || { status: "failed", error: "The server returned no result for this file" }, line = lines.get(file);
            if (r.status === "duplicate") { dupes++; line.textContent = `⚠️ ${file.name}: already in the library as “${r.title || r.filename}” (skipped)`; }
            else if (r.status === "imported") { uploaded++; line.textContent = `✅ ${file.name}: indexed ${r.pages} pages` + (r.ocr_status === "needed" ? " · no text layer found, run OCR to make it searchable" : ""); }
            else { failed++; line.textContent = `❌ ${file.name}: ${r.error}`; }
          });
        } catch (e) { batch.forEach(f => { failed++; lines.get(f).textContent = `❌ ${f.name}: ${e.message}`; }); }
      }
      const summary = document.createElement("strong"); summary.textContent = `Finished: ${uploaded} imported, ${dupes} duplicate${dupes === 1 ? "" : "s"} skipped, ${failed} failed.`; log.append(summary);
      $("uploadForm").reset(); $("uploadCategory").value = "General"; updateQueue();
      button.disabled = false; state.titlesStale = true; await loadDocuments(); loadFacets();
    }

    /* ---------- library health ---------- */
    const SECTIONS = [
      ["missing_pdf", "Missing PDF files", "bad", "The database knows these documents but the PDF file is gone or the path is broken. Restore them from a backup."],
      ["hash_mismatch", "Files that changed or are corrupted", "bad", "The file no longer matches the checksum recorded when it was imported."],
      ["missing_text_file", "Missing extracted-text files", "bad", "Re-indexing recreates these from the PDF."],
      ["needs_ocr", "No extractable text (needs OCR)", "warn", "Scanned or image-only. These can't be searched until OCR has run."],
      ["not_indexed", "Not in the search index", "warn", "Failed or interrupted indexing. Re-indexing fixes this."],
      ["missing_metadata", "Missing metadata", "warn", "No title, author or page count. Use the pencil button in the library to fill it in."]
    ];
    const loadHealth = guard(async (verify = false) => {
      $("healthSummary").innerHTML = '<p class="muted">Checking the library…</p>';
      const r = state.report = await api(`/library/report?verify_hashes=${verify ? 1 : 0}`);
      const s = r.summary;
      const tile = (n, label, cls) => `<div class="health-tile ${n ? cls : "good"}"><div class="n">${n}</div><div class="muted small">${label}</div></div>`;
      $("healthSummary").innerHTML = tile(s.documents, "documents", "good").replace("good", "good") +
        tile(s.missing_pdf, "missing PDFs", "bad") + tile(r.duplicates.length, "duplicate groups", "warn") + tile(s.needs_ocr, "need OCR", "warn") +
        tile(s.not_indexed, "not indexed", "warn") + tile(r.orphan_files.length, "unreferenced files", "warn") +
        (s.verified_hashes ? tile(s.hash_mismatch, "checksum mismatches", "bad") : "");
      const row = (d, btn = "") => `<div class="issue-row"><span class="t" title="${esc(d.detail || "")}"><strong>${esc(d.title)}</strong> <span class="muted">${esc(d.detail || "")}</span></span>${btn}</div>`;
      let html = SECTIONS.filter(([k]) => r[k].length).map(([k, label, cls, help]) =>
        `<details class="issue"><summary><span class="badge ${cls === "bad" ? "err" : "warn"}">${r[k].length}</span>${label}</summary><div class="issue-body"><p class="muted small" style="margin:0 0 6px">${help}</p>${r[k].slice(0, 200).map(d => row(d, k === "needs_ocr" ? `<button class="btn sm" data-action="ocr" data-doc-id="${esc(d.id)}">Run OCR</button>` : "")).join("")}</div></details>`).join("");
      if (r.duplicates.length) html += `<details class="issue"><summary><span class="badge warn">${r.duplicates.length}</span>Duplicate documents (identical SHA-256)</summary><div class="issue-body">${r.duplicates.map(g => g.map((d, i) => row({ ...d, detail: (i ? "duplicate" : "kept") + (d.has_annotations ? " · has annotations (will be merged)" : "") })).join("") + "<hr style='border:0;border-top:1px solid var(--border-subtle);width:100%'>").join("")}</div></details>`;
      if (r.orphan_files.length) html += `<details class="issue"><summary><span class="badge warn">${r.orphan_files.length}</span>Files in originals/ that no record uses</summary><div class="issue-body">${r.orphan_files.map(f => `<div class="issue-row"><span class="t">${esc(f.filename)}</span><span class="muted">${fmtBytes(f.size_bytes)}</span></div>`).join("")}<p class="muted small">Reported only. These are never deleted automatically.</p></div></details>`;
      $("healthSections").innerHTML = html || '<div class="panel"><strong>All good.</strong> <span class="muted">No problems found.</span></div>';
      renderCleanupPanel(); loadOcrPanel();
    });

    function renderCleanupPanel(preview) {
      const r = state.report; if (!r) return;
      const opts = [["reindex", `Re-index ${r.not_indexed.length} document(s) missing from the search index`, r.not_indexed.length],
        ["remove_duplicates", `Remove ${r.duplicates.reduce((n, g) => n + g.length - 1, 0)} duplicate copy/copies (keeps the oldest, merges notes)`, r.duplicates.length],
        ["remove_missing_records", `Remove ${r.missing_pdf.length} record(s) whose PDF file is missing (also deletes their notes)`, r.missing_pdf.length]];
      const box = $("cleanupPanel");
      box.innerHTML = `<h3>Cleanup</h3><p class="muted small">Step 1: choose actions and preview the report. Step 2: confirm. Nothing is deleted from the preview.</p>
        <div class="stack">${opts.map(([k, label, n]) => `<label class="check-chip row"><input type="checkbox" data-clean="${k}" ${n ? "" : "disabled"}> ${esc(label)}</label>`).join("")}
        <div class="row"><button class="btn" data-action="clean-preview">Preview cleanup report</button>
        <button class="btn danger" data-action="clean-apply" ${preview ? "" : "disabled"}>Apply this cleanup…</button></div>
        <div id="cleanPreview">${preview ? preview : ""}</div></div>`;
    }
    const selectedCleanup = () => [...document.querySelectorAll("[data-clean]:checked")].map(c => c.dataset.clean);
    const previewCleanup = guard(async () => {
      const actions = selectedCleanup(); if (!actions.length) return toast("Choose at least one cleanup action.");
      const res = await send("/library/cleanup", { actions, dry_run: true });
      const html = Object.entries(res.actions).map(([k, v]) => `<div class="issue"><div class="issue-body" style="padding-top:10px"><strong>${esc(k.replace(/_/g, " "))}: ${v.count} item(s) would change</strong>${v.items.map(i => `<div class="issue-row"><span class="t">${esc(i.title)} <span class="muted">${esc(i.detail || "")}</span></span></div>`).join("")}</div></div>`).join("");
      state.cleanupActions = actions;
      renderCleanupPanel(html);
      document.querySelectorAll("[data-clean]").forEach(c => c.checked = actions.includes(c.dataset.clean));
    });
    const applyCleanup = guard(async () => {
      const actions = selectedCleanup(); if (!actions.length) return;
      if (!(await confirmDialog("Apply cleanup?", "This changes your library as shown in the preview. Removed records cannot be undone except by restoring a backup. Make sure you have a recent verified backup.", "Apply cleanup"))) return;
      const res = await send("/library/cleanup", { actions, dry_run: false, confirm: true });
      toast("Cleanup finished: " + Object.entries(res.actions).map(([k, v]) => `${k.replace(/_/g, " ")} ${v.count}`).join(", "));
      await loadDocuments(); loadFacets(); loadHealth();
    });

    /* OCR + jobs */
    const loadOcrPanel = guard(async () => {
      const [st, jobs] = await Promise.all([api("/ocr/status"), api("/jobs?limit=30")]);
      state.activeJobs = jobs.items.filter(j => ["queued", "running"].includes(j.status)).length;
      const stat = j => ({ queued: "Queued", running: "Running", done: "Done", failed: "Failed", cancelled: "Cancelled" }[j.status]);
      $("ocrPanel").innerHTML = `<div class="row between"><div><h3>OCR and background jobs</h3><p class="muted small" style="margin:0">Scanned books and image-only reports become searchable. The original PDF is never changed; recognised text is stored separately and the search index is rebuilt.</p></div>
        <button class="btn primary" data-action="ocr-all" ${st.available && st.needed ? "" : "disabled"}><i class="fa-solid fa-eye"></i> Run OCR on ${st.needed} document${st.needed === 1 ? "" : "s"}</button></div>
        ${st.available ? "" : `<div class="dup-warn" style="margin-top:10px"><strong>OCR engine not installed.</strong> ${esc(st.help)}</div>`}
        <div style="margin-top:12px">${jobs.items.length ? jobs.items.map(j => `<div class="issue-row" style="margin-bottom:6px"><span class="t"><strong>${esc(j.title)}</strong> <span class="muted">${esc(j.kind === "ocr" ? "OCR" : "Re-index")} · ${esc(j.message)}</span></span>
          ${j.status === "running" && j.total ? `<div class="progress" style="width:110px"><div style="width:${Math.round(j.done / j.total * 100)}%"></div></div>` : ""}
          <span class="badge ${j.status === "done" ? "ok" : j.status === "failed" ? "err" : ""}">${stat(j)}</span>
          ${j.status === "failed" ? `<button class="btn sm" data-action="retry-job" data-id="${esc(j.id)}" title="Put this job back in the queue"><i class="fa-solid fa-rotate-right"></i> Retry</button>` : ""}
          ${["queued", "running"].includes(j.status) ? `<button class="btn sm danger" data-action="cancel-job" data-id="${esc(j.id)}">Cancel</button>` : ""}</div>`).join("") + `<button class="btn sm" data-action="clear-jobs">Clear finished</button>` : '<p class="muted small">No jobs yet.</p>'}</div>`;
    });

    /* ---------- backups ---------- */
    const loadBackups = guard(async () => {
      const d = await api("/backup/status"), s = d.status, sum = d.summary, c = d.config;
      state.backupRunning = d.job.running;
      const ent = (e, label) => e ? `<dt>${label}</dt><dd><span class="badge ${e.ok ? "ok" : "err"}">${e.ok ? "Success" : "Failed"}</span> ${esc(fmtTime(e.time_utc))}<br><span class="muted small">${esc(e.message)}</span></dd>` : `<dt>${label}</dt><dd class="muted">Never</dd>`;
      const latest = d.archives[0]?.name || "docuvault-YYYYMMDDTHHMMSSZ.tar.gz";
      const archiveBtns = n => `<button class="btn sm" data-action="backup-act" data-act="verify" data-archive="${esc(n)}">Verify</button><button class="btn sm" data-action="backup-act" data-act="test-restore" data-archive="${esc(n)}">Test restore</button>`;
      $("backupPanel").innerHTML = `
        <div class="view-head"><div><h2>Backups</h2><p>Automatic backups are verified immediately and, when configured, copied to another device. A restore is tested regularly so you know recovery really works.</p></div>
          <div class="row"><a class="btn" href="/library/export-json" download title="Document details, tags, collections, research notes and saved searches as one JSON file (the PDFs are not included)"><i class="fa-solid fa-file-export"></i> Export library JSON</a>
          <button class="btn primary" data-action="backup-act" data-act="backup" ${d.job.running ? "disabled" : ""}><i class="fa-solid fa-floppy-disk"></i> Back up now</button>
          <button class="btn" data-action="backup-act" data-act="verify" ${d.job.running || !d.archives.length ? "disabled" : ""}>Verify latest</button>
          <button class="btn" data-action="backup-act" data-act="test-restore" ${d.job.running || !d.archives.length ? "disabled" : ""}>Test restore</button></div></div>
        ${d.script_found ? "" : '<div class="dup-warn">docuvault_backup.py was not found next to app.py, so backups cannot run.</div>'}
        <div class="banner ${sum.level}"><i class="fa-solid ${sum.level === "ok" ? "fa-circle-check" : "fa-triangle-exclamation"}" style="font-size:22px;color:var(--${sum.level === "ok" ? "green" : sum.level === "warning" ? "gold" : "red"})"></i>
          <div><h3>${esc(sum.headline)}</h3>${d.job.running ? `<span class="muted"><i class="fa-solid fa-spinner fa-spin"></i> Running ${esc(d.job.kind)}…</span>` : ""}${sum.reasons.length ? `<ul>${sum.reasons.map(r => `<li>${esc(r)}</li>`).join("")}</ul>` : ""}</div></div>
        ${d.job.output && !d.job.running && d.job.exit_code ? `<pre class="code">${esc(d.job.output)}</pre>` : ""}
        <div class="two-pane" style="grid-template-columns:1fr 1fr;align-items:start">
          <div class="panel"><h3>Status</h3><dl class="kv">${ent(s.last_backup, "Last backup")}${ent(s.last_verify, "Last verification")}${ent(s.last_test_restore, "Last restore test")}
            <dt>Off-site copy</dt><dd>${c.offsite_configured ? `<span class="badge ${(s.last_backup?.offsite?.ok === false) ? "err" : "ok"}">${esc(c.offsite_dir)}</span>` : '<span class="badge warn">Not configured</span> <span class="muted small">Set PDF_LIBRARY_OFFSITE_DIR to a share on another device.</span>'}</dd>
            <dt>Schedule</dt><dd>${c.interval_hours ? `Every ${c.interval_hours} hour(s), keeping ${c.retention} archives` : "Disabled (PDF_LIBRARY_BACKUP_INTERVAL_HOURS=0)"}</dd><dt>Folder</dt><dd>${esc(c.dir)}</dd></dl></div>
          <div class="panel"><h3>Archives</h3>${d.archives.length ? d.archives.map(a => `<div class="issue-row" style="margin-bottom:6px"><span class="t">${esc(a.name)} <span class="muted">${fmtBytes(a.size_bytes)}</span></span>${archiveBtns(a.name)}</div>`).join("") : '<p class="muted small">No archives yet.</p>'}</div></div>
        <div class="panel"><h3>How to restore</h3><p class="muted small">Restoring replaces the live library, so it is run from a shell, with the app stopped. The archive is verified first and the old data is kept in a pre-restore folder.</p>
          <ol class="small" style="line-height:1.9;margin:0 0 8px;padding-left:20px"><li>Stop the DocuVault container.</li><li>Run the command below in a shell that has the same <code>${esc(c.base)}</code> mount (for example <code>docker run --rm -v …:${esc(c.base)} …</code>).</li><li>Start DocuVault again. Search indexes rebuild automatically.</li></ol>
          <pre class="code">python docuvault_backup.py restore ${esc(c.dir)}/${esc(latest)} --replace</pre>
          <p class="muted small" style="margin:6px 0">Lost the machine? Restore from the off-site copy:</p>
          <pre class="code">python docuvault_backup.py restore ${esc(c.offsite_dir || "/mnt/other-device/docuvault-backups")}/${esc(latest)} --replace</pre></div>`;
      updateBackupDot(sum);
    });
    function updateBackupDot(sum) { const dot = $("backupDot"); dot.className = `nav-dot ${sum.level}`; dot.title = sum.headline; }
    const refreshBackupDot = async () => { try { updateBackupDot((await api("/backup/status")).summary); } catch {} };
    const backupAction = guard(async el => {
      await send("/backup/run", { action: el.dataset.act, archive: el.dataset.archive || undefined });
      toast({ backup: "Backup started", verify: "Verification started", "test-restore": "Restore test started" }[el.dataset.act]);
      await loadBackups();
    });

    let pollHandle = null;
    function pollTimers() {
      clearInterval(pollHandle);
      if (state.view === "health" || state.view === "backups") {
        pollHandle = setInterval(() => {
          if (state.view === "health" && (state.activeJobs || 0) > 0) { loadOcrPanel(); loadFacets(); }
          if (state.view === "backups" && state.backupRunning) loadBackups();
        }, 2500);
      }
    }

    /* ================= Reader ================= */
    let pdfDoc = null, pageNum = 1, scale = 1.3, currentTool = "select", annotationsList = [], isDrawing = false, currentPath = null, activeDocId = null, activeDocTitle = "";
    let renderToken = 0, dirtyAnnotations = false, pageObserver = null, readerTerms = [], pendingJump = null, panelTab = "notes", saveTimer = null, saving = null;
    const pageElements = new Map();
    let outlineToken = 0;
    const BASE_ANNOTATION_SCALE = 1.3; // keeps coordinates of freehand annotations made by earlier versions
    const pdfPages = $("pdfPages"), previewContent = $("previewContent");
    const measureCtx = document.createElement("canvas").getContext("2d");
    const defaultColor = () => $("annotColor").value;

    async function openPreview(id, title, opts = {}) {
      if (activeDocId && $("previewModal").classList.contains("active")) await flushSave();
      activeDocId = String(id); activeDocTitle = title || "";
      outlineToken++; state.outline = undefined; state.outlineFlat = [];
      $("previewTitle").textContent = title || "Document Preview & Annotations";
      $("previewModal").classList.add("active");
      pdfPages.innerHTML = '<div class="empty"><i class="fa-solid fa-spinner fa-spin"></i><p>Loading PDF…</p></div>';
      pageElements.clear(); annotationsList = []; setAnnotationDirty(false);
      readerTerms = (opts.terms || []).flatMap(t => String(t).split(/\s+/)).filter(w => w.length > 1);
      pendingJump = opts.page ? { page: Number(opts.page), ann: opts.ann || "", scrolled: false } : null;
      if (pageObserver) pageObserver.disconnect();
      hideSelPopover();
      try { annotationsList = (await api(`${API}/${encodeURIComponent(activeDocId)}/annotations`)).data || []; }
      catch (e) { annotationsList = []; toast(`Could not load saved annotations: ${e.message}`); }
      try {
        pdfDoc = await pdfjsLib.getDocument(`${API}/${encodeURIComponent(activeDocId)}/download`).promise;
        pageNum = 1; $("readerPageJump").max = pdfDoc.numPages; $("readerPageJump").value = 1;
        await buildContinuousPages();
        previewContent.scrollTop = 0;
        if (pendingJump) goToPage(pendingJump.page, false);
        updateReaderControls(); loadOutline(); renderPanel();
      } catch (e) {
        pdfPages.innerHTML = `<div class="empty"><i class="fa-solid fa-triangle-exclamation"></i><p>Could not load this PDF: ${esc(e.message)}</p></div>`;
      }
    }

    async function buildContinuousPages() {
      if (pageObserver) pageObserver.disconnect();
      const token = ++renderToken;
      pdfPages.innerHTML = ""; pageElements.clear();
      pageObserver = new IntersectionObserver(entries => {
        for (const entry of entries) {
          const info = pageElements.get(Number(entry.target.dataset.page));
          if (info && entry.isIntersecting) renderOnePage(info, token).catch(err => console.error("PDF page render failed", err));
        }
        const rootRect = previewContent.getBoundingClientRect(), centerY = rootRect.top + rootRect.height * 0.42;
        let closest = null, best = Infinity;
        for (const c of pageElements.values()) {
          const r = c.wrap.getBoundingClientRect();
          if (r.bottom <= rootRect.top || r.top >= rootRect.bottom) continue;
          const dist = Math.abs((r.top + r.bottom) / 2 - centerY);
          if (dist < best) { closest = c; best = dist; }
        }
        if (closest && !(pendingJump && !pendingJump.scrolled)) { pageNum = closest.num; $("readerPageJump").value = pageNum; updateReaderControls(); }
      }, { root: previewContent, rootMargin: "900px 0px", threshold: 0.01 });

      for (let num = 1; num <= pdfDoc.numPages; num++) {
        if (token !== renderToken) return;
        const page = await pdfDoc.getPage(num), viewport = page.getViewport({ scale });
        const wrap = document.createElement("section");
        wrap.className = "pdf-page-wrap"; wrap.dataset.page = num;
        wrap.style.width = `${viewport.width}px`; wrap.style.height = `${viewport.height}px`;
        wrap.setAttribute("aria-label", `Page ${num}`);
        const label = document.createElement("span"); label.className = "pdf-page-label"; label.textContent = `PAGE ${num}`; wrap.append(label);
        const info = { num, page, wrap, width: viewport.width, height: viewport.height, renderedScale: 0, canvas: null, annotCanvas: null, textLayer: null, hlLayer: null, findLayer: null, links: [], rendering: null };
        pageElements.set(num, info); pdfPages.append(wrap); pageObserver.observe(wrap);
      }
      if (token !== renderToken) return;
      updateReaderControls();
    }

function ensureLayers(info) {
      if (info.canvas) return;
      const mk = (tag, cls) => { const e = document.createElement(tag); e.className = cls; return e; };
      info.canvas = mk("canvas", "pdf-page-canvas"); info.hlLayer = mk("div", "hl-layer"); info.findLayer = mk("div", "find-layer");
      info.textLayer = mk("div", "textLayer"); info.annotCanvas = mk("canvas", "annotation-layer"); info.annotCanvas.dataset.page = info.num;
      info.wrap.prepend(info.canvas, info.hlLayer, info.findLayer, info.textLayer, info.annotCanvas);
      attachAnnotationEvents(info.annotCanvas, info.num);
      info.wrap.addEventListener("click", e => onPageClick(e, info));
      info.wrap.addEventListener("mousemove", e => {
        if (currentTool !== "select" || !info.links?.length) {
          info.wrap.classList.remove("pdf-link-hover");
          return;
        }
        const r = info.wrap.getBoundingClientRect();
        const x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height;
        info.wrap.classList.toggle("pdf-link-hover", info.links.some(q =>
          x >= q.x && x <= q.x + q.w && y >= q.y && y <= q.y + q.h
        ));
      });
      info.wrap.addEventListener("mouseleave", () => info.wrap.classList.remove("pdf-link-hover"));
      applyToolToLayers();
    }

    async function renderOnePage(info, token = renderToken) {
      if (token !== renderToken || info.renderedScale === scale || info.rendering) return info.rendering;
      const requestedScale = scale;
      info.rendering = (async () => {
        ensureLayers(info);
        const viewport = info.page.getViewport({ scale: requestedScale });
        info.wrap.style.width = `${viewport.width}px`; info.wrap.style.height = `${viewport.height}px`;
        for (const c of [info.canvas, info.annotCanvas]) { c.width = Math.ceil(viewport.width); c.height = Math.ceil(viewport.height); }
        await info.page.render({ canvasContext: info.canvas.getContext("2d", { alpha: false }), viewport }).promise;
        if (token !== renderToken || requestedScale !== scale) return;
        await buildTextLayer(info, viewport, token);
        await buildPdfLinks(info, viewport, token);
        if (token !== renderToken || requestedScale !== scale) return;
        info.width = viewport.width; info.height = viewport.height; info.renderedScale = requestedScale;
        redrawAnnotations(info.num); drawHighlights(info); drawFindMatches(info); drawBookmarkFlag(info);
        if (pendingJump && pendingJump.page === info.num && !pendingJump.scrolled) finishJump(info);
      })();
      try { await info.rendering; } finally { info.rendering = null; }
    }


    /* PDF hyperlinks: retain the text layer for selection, and route clicks through
       the PDF.js link annotations so links do not block text highlighting. */
    async function buildPdfLinks(info, viewport, token) {
      info.links = [];
      let annotations = [];
      try { annotations = await info.page.getAnnotations({ intent: "display" }); }
      catch (error) { console.warn("Could not read PDF link annotations", error); return; }
      if (token !== renderToken) return;

      for (const a of annotations) {
        if (a.subtype !== "Link" || (!a.url && !a.dest)) continue;
        if (!Array.isArray(a.rect) || a.rect.length !== 4) continue;
        const r = viewport.convertToViewportRectangle(a.rect);
        const x = Math.min(r[0], r[2]) / viewport.width;
        const y = Math.min(r[1], r[3]) / viewport.height;
        const w = Math.abs(r[2] - r[0]) / viewport.width;
        const h = Math.abs(r[3] - r[1]) / viewport.height;
        if (w <= 0 || h <= 0) continue;
        info.links.push({ x, y, w, h, url: a.url || a.unsafeUrl || null, dest: a.dest || null });
      }
    }

    async function followPdfLink(link) {
      if (!link) return;
      if (link.url) {
        try {
          const url = new URL(link.url, window.location.href);
          if (!["http:", "https:", "mailto:"].includes(url.protocol)) {
            toast("This PDF link uses an unsupported URL scheme.");
            return;
          }
          if (url.protocol === "mailto:") window.location.href = url.href;
          else window.open(url.href, "_blank", "noopener,noreferrer");
        } catch {
          toast("This PDF contains an invalid hyperlink.");
        }
        return;
      }
      if (link.dest && pdfDoc) {
        try {
          const dest = typeof link.dest === "string"
            ? await pdfDoc.getDestination(link.dest)
            : link.dest;
          if (!dest || !dest[0]) return;
          const pageIndex = await pdfDoc.getPageIndex(dest[0]);
          goToPage(pageIndex + 1);
        } catch (error) {
          console.warn("Could not follow internal PDF link", error);
          toast("Could not navigate to that PDF destination.");
        }
      }
    }

    /* Selectable text: transparent spans positioned over the canvas (needed for select/copy/highlight). */
    async function buildTextLayer(info, viewport, token) {
      const layer = info.textLayer; layer.replaceChildren();
      const content = await info.page.getTextContent();
      if (token !== renderToken) return;
      const frag = document.createDocumentFragment();
      let prevSpan = null, prevY = null;
      for (const item of content.items) {
        if (!item.str) { continue; }
        const tx = pdfjsLib.Util.transform(viewport.transform, item.transform);
        const fontHeight = Math.hypot(tx[2], tx[3]);
        if (!fontHeight) continue;
        if (prevSpan && Math.abs(tx[5] - prevY) > fontHeight * 0.5) prevSpan.dataset.eol = "1";   // new line: join with a space
        const style = content.styles[item.fontName] || {};
        const ascent = fontHeight * (style.ascent || (style.descent ? 1 + style.descent : 0.85));
        const angle = Math.atan2(tx[1], tx[0]);
        const span = document.createElement("span");
        span.textContent = item.str;
        span.style.left = `${angle === 0 ? tx[4] : tx[4] + ascent * Math.sin(angle)}px`;
        span.style.top = `${angle === 0 ? tx[5] - ascent : tx[5] - ascent * Math.cos(angle)}px`;
        span.style.fontSize = `${fontHeight}px`;
        span.style.fontFamily = style.fontFamily || "sans-serif";
        measureCtx.font = `${fontHeight}px ${style.fontFamily || "sans-serif"}`;
        const w = measureCtx.measureText(item.str).width, target = item.width * viewport.scale;
        const sx = w > 0 && target > 0 ? target / w : 1;
        span.style.transform = `${angle ? `rotate(${angle}rad) ` : ""}scaleX(${sx})`;
        if (item.hasEOL) span.dataset.eol = "1";
        prevSpan = span; prevY = tx[5];
        frag.append(span);
      }
      layer.append(frag);
    }

    const rectDiv = (cls, r, color) => { const d = document.createElement("div"); d.className = cls; d.style.cssText = `left:${r.x * 100}%;top:${r.y * 100}%;width:${r.w * 100}%;height:${r.h * 100}%;${color ? `background:${color}` : ""}`; return d; };

    function drawHighlights(info, flashId) {
      if (!info.hlLayer) return;
      info.hlLayer.replaceChildren();
      for (const a of annotationsList) {
        if (a.type !== "textmark" || Number(a.page) !== info.num) continue;
        for (const r of a.rects || []) { const d = rectDiv("hl-rect", r, a.color || "#ffeb3b"); d.dataset.ann = a.id; if (a.id === flashId) d.classList.add("flash"); info.hlLayer.append(d); }
      }
    }
    function drawBookmarkFlag(info) {
      info.wrap.querySelector(".pdf-bookmark")?.remove();
      if (annotationsList.some(a => a.type === "bookmark" && Number(a.page) === info.num)) {
        const f = document.createElement("i"); f.className = "pdf-bookmark fa-solid fa-bookmark"; info.wrap.append(f);
      }
    }
    function drawFindMatches(info) {
      if (!info.findLayer) return;
      info.findLayer.replaceChildren();
      if (!readerTerms.length || !info.textLayer) return;
      const re = new RegExp([...new Set(readerTerms)].map(t => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|"), "gi");
      const wrapRect = info.wrap.getBoundingClientRect();
      if (!wrapRect.width) return;
      for (const span of info.textLayer.children) {
        const node = span.firstChild; if (!node) continue;
        re.lastIndex = 0; let m;
        while ((m = re.exec(node.data)) && m[0]) {
          const range = document.createRange(); range.setStart(node, m.index); range.setEnd(node, m.index + m[0].length);
          for (const r of range.getClientRects()) if (r.width > 0.5) info.findLayer.append(rectDiv("find-rect", { x: (r.left - wrapRect.left) / wrapRect.width, y: (r.top - wrapRect.top) / wrapRect.height, w: r.width / wrapRect.width, h: r.height / wrapRect.height }));
        }
      }
    }
    function finishJump(info) {
      pendingJump.scrolled = true;
      const target = info.findLayer?.firstElementChild || (pendingJump.ann && info.hlLayer?.querySelector(`[data-ann="${CSS.escape(pendingJump.ann)}"]`));
      if (target) target.scrollIntoView({ block: "center", behavior: "auto" }); else info.wrap.scrollIntoView({ block: "start" });
      pageNum = info.num; $("readerPageJump").value = pageNum; updateReaderControls();
      if (pendingJump.ann) flashAnnotation(pendingJump.ann);
    }
    function flashAnnotation(id) {
      const a = annotationsList.find(x => x.id === id); if (!a) return;
      const info = pageElements.get(Number(a.page)); if (info) { drawHighlights(info, id); setTimeout(() => drawHighlights(info), 1800); }
      document.querySelector(`.pn-card[data-ann="${CSS.escape(id)}"]`)?.classList.add("flash");
      setTimeout(() => document.querySelector(`.pn-card[data-ann="${CSS.escape(id)}"]`)?.classList.remove("flash"), 1800);
    }
    function onPageClick(e, info) {
      if (currentTool !== "select" || !window.getSelection().isCollapsed) return;
      const r = info.wrap.getBoundingClientRect(), x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height;

      // Check PDF hyperlinks first. The link layer is intentionally non-blocking,
      // so normal drag-selection and highlighting continue to work over link text.
      const link = (info.links || []).find(q =>
        x >= q.x && x <= q.x + q.w && y >= q.y && y <= q.y + q.h
      );
      if (link) {
        e.preventDefault();
        e.stopPropagation();
        followPdfLink(link);
        return;
      }

      const hit = annotationsList.find(a => a.type === "textmark" && Number(a.page) === info.num && (a.rects || []).some(q => x >= q.x && x <= q.x + q.w && y >= q.y && y <= q.y + q.h));
      if (hit) { showPanel("notes"); flashAnnotation(hit.id); }
    }

    /* ---------- text selection -> highlight ---------- */
    function layerInfoFor(node) {
      const layer = (node.nodeType === 1 ? node : node.parentElement)?.closest(".textLayer"); if (!layer) return null;
      return [...pageElements.values()].find(i => i.textLayer === layer) || null;
    }
    function clipRange(range, layer) {
      const r = range.cloneRange();
      if (!layer.contains(r.startContainer)) r.setStart(layer, 0);
      if (!layer.contains(r.endContainer)) r.setEnd(layer, layer.childNodes.length);
      return r;
    }
    function marksFromSelection() {
      const sel = window.getSelection();
      if (!sel || sel.isCollapsed || !sel.rangeCount) return [];
      const range = sel.getRangeAt(0), out = [];
      for (const info of pageElements.values()) {
        if (!info.textLayer || !range.intersectsNode(info.textLayer)) continue;
        const r = clipRange(range, info.textLayer);
        let full = "", s0 = -1, s1 = -1;
        for (const sp of info.textLayer.children) {
          const t = sp.textContent, tn = sp.firstChild;
          if (r.intersectsNode(sp)) {
            let a = 0, b = t.length;
            if (r.startContainer === tn) a = r.startOffset; else if (r.startContainer === sp) a = r.startOffset > 0 ? t.length : 0;
            if (r.endContainer === tn) b = r.endOffset; else if (r.endContainer === sp) b = r.endOffset > 0 ? t.length : 0;
            if (a < b) { if (s0 < 0) s0 = full.length + a; s1 = full.length + b; }
          }
          full += t + (sp.dataset.eol ? " " : "");
        }
        if (s0 < 0) continue;
        const norm = s => s.replace(/\s+/g, " ");
        const quote = norm(full.slice(s0, s1)).trim(); if (!quote) continue;
        const clipWords = (s, fromEnd) => { s = norm(s); if (s.length <= 100) return s.trim(); s = fromEnd ? s.slice(-100) : s.slice(0, 100); const i = fromEnd ? s.indexOf(" ") : s.lastIndexOf(" "); return (fromEnd ? s.slice(i + 1) : s.slice(0, i)).trim(); };
        const wr = info.wrap.getBoundingClientRect();
        let rects = [...r.getClientRects()].filter(q => q.width > 1 && q.height > 1).map(q => ({ x: (q.left - wr.left) / wr.width, y: (q.top - wr.top) / wr.height, w: q.width / wr.width, h: q.height / wr.height }));
        rects.sort((p, q) => p.y - q.y || p.x - q.x);
        const merged = [];
        for (const q of rects) {
          const last = merged[merged.length - 1];
          if (last && Math.abs((last.y + last.h / 2) - (q.y + q.h / 2)) < Math.min(last.h, q.h) * 0.6 && q.x <= last.x + last.w + 0.012) {
            const x2 = Math.max(last.x + last.w, q.x + q.w), y1 = Math.min(last.y, q.y), y2 = Math.max(last.y + last.h, q.y + q.h);
            last.w = x2 - last.x; last.y = y1; last.h = y2 - y1;
          } else merged.push({ ...q });
        }
        const clamp = v => Math.max(0, Math.min(1, +v.toFixed(5)));
        out.push({ page: info.num, quote, before: clipWords(full.slice(0, s0), true), after: clipWords(full.slice(s1), false),
          rects: merged.map(q => ({ x: clamp(q.x), y: clamp(q.y), w: clamp(q.w), h: clamp(q.h) })) });
      }
      return out;
    }

    function addTextMarks(marks, { color = defaultColor(), tags = [], text = "" } = {}) {
      const created = [];
      for (const m of marks) {
        const a = { id: uid(), type: "textmark", ...m, color, tags: [...tags], text, created: Date.now() };
        annotationsList.push(a); created.push(a);
        const info = pageElements.get(m.page); if (info) drawHighlights(info);
      }
      if (created.length) { markDirty(); renderPanel(); }
      window.getSelection().removeAllRanges(); hideSelPopover();
      return created;
    }

    let popColor = null, popTags = new Set();
    function showSelPopover() {
      const sel = window.getSelection();
      if (currentTool === "pen" || currentTool === "marker" || currentTool === "note") return hideSelPopover();
      if (!sel || sel.isCollapsed || !sel.rangeCount || !layerInfoFor(sel.anchorNode)) return hideSelPopover();
      if (currentTool === "highlight") { const m = marksFromSelection(); if (m.length) addTextMarks(m); return; }
      const rect = sel.getRangeAt(0).getBoundingClientRect(), pop = $("selPopover");
      popColor = popColor || defaultColor();
      pop.innerHTML = `${COLORS.map(c => `<button class="swatch${c === popColor ? " on" : ""}" style="background:${c}" data-pop-color="${c}" aria-label="Color ${c}"></button>`).join("")}
        <button class="btn primary sm" data-pop="highlight"><i class="fa-solid fa-highlighter"></i> Highlight</button>
        <button class="btn sm" data-pop="note"><i class="fa-solid fa-comment-medical"></i> Add note</button>
        <button class="btn sm" data-pop="copy"><i class="fa-regular fa-copy"></i> Copy</button>
        <div class="tag-row">${STD_TAGS.map(t => `<button class="tag-btn${popTags.has(t) ? " on" : ""}" data-pop-tag="${t}">#${t}</button>`).join("")}</div>`;
      pop.hidden = false;
      const w = pop.offsetWidth, h = pop.offsetHeight;
      pop.style.left = `${Math.max(8, Math.min(window.innerWidth - w - 8, rect.left + rect.width / 2 - w / 2))}px`;
      pop.style.top = `${rect.bottom + h + 14 > window.innerHeight ? Math.max(8, rect.top - h - 8) : rect.bottom + 8}px`;
    }
    function hideSelPopover() { $("selPopover").hidden = true; }
    $("selPopover").addEventListener("mousedown", e => e.preventDefault());   // keep the text selected
    $("selPopover").addEventListener("click", guard(async e => {
      const c = e.target.closest("[data-pop-color]"), t = e.target.closest("[data-pop-tag]"), a = e.target.closest("[data-pop]");
      if (c) { popColor = c.dataset.popColor; $("annotColor").value = popColor; $("selPopover").querySelectorAll(".swatch").forEach(s => s.classList.toggle("on", s === c)); }
      if (t) { const g = t.dataset.popTag; popTags.has(g) ? popTags.delete(g) : popTags.add(g); t.classList.toggle("on"); }
      if (!a) return;
      const marks = marksFromSelection(); if (!marks.length) return hideSelPopover();
      if (a.dataset.pop === "copy") { await navigator.clipboard?.writeText(marks.map(m => m.quote).join("\n\n")).catch(() => {}); toast("Copied"); hideSelPopover(); return; }
      if (a.dataset.pop === "highlight") addTextMarks(marks, { color: popColor || defaultColor(), tags: [...popTags] });
      if (a.dataset.pop === "note") {
        const keep = { color: popColor || defaultColor(), tags: [...popTags] };
        const r = await formDialog("Note for this highlight", [{ type: "note", text: `“${marks[0].quote.slice(0, 160)}${marks[0].quote.length > 160 ? "…" : ""}”` }, { name: "text", label: "Your note", type: "textarea" }]);
        if (r) addTextMarks(marks, { ...keep, text: r.text });
      }
      popTags = new Set();
    }));
    let selTimer = null;
    document.addEventListener("selectionchange", () => { clearTimeout(selTimer); selTimer = setTimeout(() => { if (!window.getSelection().isCollapsed && !previewContent.matches(":active")) showSelPopover(); else if (window.getSelection().isCollapsed) hideSelPopover(); }, 350); });
    previewContent.addEventListener("mouseup", () => setTimeout(showSelPopover, 30));
    previewContent.addEventListener("scroll", hideSelPopover, { passive: true });

    /* ---------- freehand pen / marker / sticky notes (existing behaviour, now with ids) ---------- */
    function attachAnnotationEvents(overlay, page) {
      overlay.addEventListener("pointerdown", async e => {
        if (!pdfDoc || currentTool === "select" || currentTool === "highlight") return;
        const rect = overlay.getBoundingClientRect(), factor = BASE_ANNOTATION_SCALE / scale;
        const point = { x: (e.clientX - rect.left) * factor, y: (e.clientY - rect.top) * factor };
        e.preventDefault();
        if (currentTool === "note") {
          const existing = annotationsList.find(a => a.type === "note" && Number(a.page) === Number(page) && Math.hypot((a.x || 0) - point.x, (a.y || 0) - point.y) <= 18);
          const r = await formDialog(existing ? "Edit sticky note" : "New sticky note", [{ name: "text", label: "Note (leave empty to delete)", type: "textarea", value: existing?.text || "" }]);
          if (r === null) return;
          if (existing) { if (r.text.trim()) existing.text = r.text.trim(); else annotationsList.splice(annotationsList.indexOf(existing), 1); }
          else if (r.text.trim()) annotationsList.push({ id: uid(), type: "note", page, x: point.x, y: point.y, text: r.text.trim(), color: defaultColor(), tags: [], created: Date.now() });
          markDirty(); redrawAnnotations(page); renderPanel(); return;
        }
        overlay.setPointerCapture?.(e.pointerId); isDrawing = true;
        currentPath = { id: uid(), type: currentTool === "marker" ? "highlight" : "pen", page, color: defaultColor(), points: [point], created: Date.now() };
      });
      overlay.addEventListener("pointermove", e => {
        if (!isDrawing || !currentPath || currentPath.page !== page) return;
        const rect = overlay.getBoundingClientRect(), factor = BASE_ANNOTATION_SCALE / scale;
        currentPath.points.push({ x: (e.clientX - rect.left) * factor, y: (e.clientY - rect.top) * factor });
        redrawAnnotations(page, currentPath);
      });
      const finish = () => {
        if (!isDrawing) return; isDrawing = false;
        if (currentPath && currentPath.points.length > 1) { annotationsList.push(currentPath); markDirty(); }
        currentPath = null; redrawAnnotations(page);
      };
      overlay.addEventListener("pointerup", finish); overlay.addEventListener("pointercancel", finish);
    }

    function drawPath(ctx, p, k = 1) {
      if (!p.points || p.points.length < 2) return;
      ctx.save(); ctx.beginPath(); ctx.strokeStyle = p.color || "#ffeb3b"; ctx.lineWidth = (p.type === "highlight" ? 12 : 3) * k;
      ctx.globalAlpha = p.type === "highlight" ? 0.38 : 1; ctx.lineCap = ctx.lineJoin = "round";
      ctx.moveTo(p.points[0].x / BASE_ANNOTATION_SCALE * scale, p.points[0].y / BASE_ANNOTATION_SCALE * scale);
      for (let i = 1; i < p.points.length; i++) ctx.lineTo(p.points[i].x / BASE_ANNOTATION_SCALE * scale, p.points[i].y / BASE_ANNOTATION_SCALE * scale);
      ctx.stroke(); ctx.restore();
    }
    function redrawAnnotations(page = pageNum, inProgress = null) {
      const info = pageElements.get(Number(page)), overlay = info?.annotCanvas;
      if (!overlay || !overlay.isConnected) return;
      const ctx = overlay.getContext("2d"), k = scale / BASE_ANNOTATION_SCALE;
      ctx.clearRect(0, 0, overlay.width, overlay.height);
      annotationsList.filter(a => Number(a.page) === Number(page)).forEach(a => {
        if (a.type === "pen" || a.type === "highlight") drawPath(ctx, a, k);
        else if (a.type === "note") {
          const x = a.x * k, y = a.y * k; ctx.save(); ctx.fillStyle = a.color || "#ffeb3b"; ctx.strokeStyle = "#252525"; ctx.lineWidth = 1;
          ctx.fillRect(x - 11, y - 11, 22, 22); ctx.strokeRect(x - 11, y - 11, 22, 22); ctx.fillStyle = "#111"; ctx.font = "bold 13px sans-serif"; ctx.fillText("N", x - 4, y + 5); ctx.restore();
        }
      });
      if (inProgress) drawPath(ctx, inProgress, k);
    }
    function redrawAll() { for (const info of pageElements.values()) { redrawAnnotations(info.num); drawHighlights(info); drawBookmarkFlag(info); } }

    /* ---------- saving (automatic, debounced) ---------- */
    function setAnnotationDirty(dirty) {
      dirtyAnnotations = dirty;
      const status = $("annotationStatus");
      status.textContent = dirty ? "Unsaved changes" : "All changes saved";
      status.classList.toggle("dirty", dirty); status.classList.toggle("saved", !dirty);
      $("saveAnnotationsBtn").innerHTML = dirty ? '<i class="fa-solid fa-floppy-disk"></i> Save' : '<i class="fa-solid fa-check"></i> Saved';
      $("undoAnnotationBtn").disabled = annotationsList.length === 0;
    }
    function markDirty() { setAnnotationDirty(true); clearTimeout(saveTimer); saveTimer = setTimeout(() => saveNow().catch(() => {}), 900); }
    async function saveNow() {
      if (!activeDocId) return;
      clearTimeout(saveTimer);
      const id = activeDocId, snapshot = JSON.stringify(annotationsList);
      saving = (async () => {
        try {
          await api(`${API}/${encodeURIComponent(id)}/annotations`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ data: JSON.parse(snapshot) }) });
          if (id === activeDocId && JSON.stringify(annotationsList) === snapshot) setAnnotationDirty(false);
        } catch (e) { toast(`Failed to save annotations: ${e.message}`); throw e; }
      })();
      try { await saving; } finally { saving = null; }
    }
    async function flushSave() { if (dirtyAnnotations) await saveNow().catch(() => {}); }

    /* ---------- navigation / zoom ---------- */
    function updateReaderControls() {
      if (!pdfDoc) return;
      $("readerPageJump").max = pdfDoc.numPages; $("pageInfo").textContent = `of ${pdfDoc.numPages}`;
      $("zoomLevel").textContent = `${Math.round(scale * 100)}%`;
      $("prevPageBtn").disabled = pageNum <= 1; $("nextPageBtn").disabled = pageNum >= pdfDoc.numPages;
      $("undoAnnotationBtn").disabled = annotationsList.length === 0;
    }
    function goToPage(num, smooth = true) {
      if (!pdfDoc) return;
      const target = Math.max(1, Math.min(pdfDoc.numPages, Math.round(Number(num) || 1))), info = pageElements.get(target);
      if (!info) return;
      pageNum = target; $("readerPageJump").value = target;
      info.wrap.scrollIntoView({ behavior: smooth ? "smooth" : "auto", block: "start" });
      renderOnePage(info).catch(console.error); updateReaderControls();
    }
    async function changeZoom(next) {
      if (!pdfDoc) return;
      scale = Math.max(0.65, Math.min(2.6, next)); const current = pageNum;
      await buildContinuousPages(); updateReaderControls(); goToPage(current, false);
    }
    function applyToolToLayers() {
      document.querySelectorAll(".annotation-layer").forEach(l => {
        const drawing = ["pen", "marker", "note"].includes(currentTool);
        l.classList.toggle("passive", !drawing);
        l.style.cursor = currentTool === "note" ? "copy" : "crosshair";
        l.style.touchAction = drawing ? "none" : "pan-y";
      });
    }
    function setTool(tool) {
      currentTool = tool;
      document.querySelectorAll("[data-tool]").forEach(b => { const on = b.dataset.tool === tool; b.classList.toggle("primary", on); b.classList.toggle("active", on); });
      applyToolToLayers(); hideSelPopover();
    }
    document.querySelectorAll("[data-tool]").forEach(btn => btn.addEventListener("click", () => setTool(btn.dataset.tool)));

    $("saveAnnotationsBtn").addEventListener("click", () => saveNow().then(() => toast("Saved")).catch(() => {}));
    $("prevPageBtn").addEventListener("click", () => goToPage(pageNum - 1));
    $("nextPageBtn").addEventListener("click", () => goToPage(pageNum + 1));
    $("readerPageJump").addEventListener("change", e => goToPage(e.target.value));
    $("zoomOutBtn").addEventListener("click", () => changeZoom(scale - 0.13));
    $("zoomInBtn").addEventListener("click", () => changeZoom(scale + 0.13));
    $("togglePanelBtn").addEventListener("click", () => $("readerPanel").classList.toggle("collapsed"));
    $("fitWidthBtn").addEventListener("click", async () => {
      if (!pdfDoc) return;
      const page = (pageElements.get(pageNum) || pageElements.get(1))?.page || await pdfDoc.getPage(pageNum);
      await changeZoom((Math.max(320, previewContent.clientWidth - 60)) / page.getViewport({ scale: 1 }).width);
    });
    $("undoAnnotationBtn").addEventListener("click", () => {
      if (!annotationsList.length) return;
      const removed = annotationsList.pop(); markDirty(); redrawAll(); renderPanel(); updateReaderControls();
    });
    $("addBookmarkBtn").addEventListener("click", () => addBookmark(false));

    async function addBookmark(section) {
      if (!pdfDoc) return;
      const r = await formDialog(section ? "Name this section" : "Bookmark this page", [
        { name: "title", label: section ? "Section name" : "Bookmark name", value: `Page ${pageNum}`, required: true },
        ...(section ? [{ name: "text", label: "Description (optional)", type: "textarea", rows: 2 }] : [])]);
      if (!r) return;
      annotationsList.push({ id: uid(), type: "bookmark", page: pageNum, title: r.title.trim(), text: (r.text || "").trim(), section, tags: [], created: Date.now() });
      markDirty(); drawBookmarkFlag(pageElements.get(pageNum)); renderPanel(); showPanel("marks");
    }

    /* ---------- side panel ---------- */
    function showPanel(tab) { $("readerPanel").classList.remove("collapsed"); panelTab = tab; renderPanel(); }
    function renderPanel() {
      document.querySelectorAll("[data-ptab]").forEach(b => b.classList.toggle("active", b.dataset.ptab === panelTab));
      const body = $("panelBody"); if (!pdfDoc && panelTab !== "notes") return;
      if (panelTab === "notes") renderNotesPanel(body);
      else if (panelTab === "marks") renderMarksPanel(body);
      else if (panelTab === "outline") renderOutlinePanel(body);
      else if (panelTab === "find") renderFindPanel(body);
      else if (panelTab === "related") renderRelatedPanel(body);
    }
    const tagButtons = a => [...new Set([...STD_TAGS, ...(a.tags || [])])].map(t => `<button class="tag-btn${(a.tags || []).includes(t) ? " on" : ""}" data-pn="tag" data-ann="${esc(a.id)}" data-tag="${esc(t)}">#${esc(t)}</button>`).join("") + `<button class="tag-btn" data-pn="newtag" data-ann="${esc(a.id)}">+ tag</button>`;
    function renderNotesPanel(body) {
      const items = annotationsList.filter(a => a.type === "textmark" || a.type === "note").sort((a, b) => a.page - b.page || (a.created || 0) - (b.created || 0));
      body.innerHTML = items.length ? items.map(a => `<div class="pn-card" data-ann="${esc(a.id)}" style="--c:${esc(a.color || "#ffeb3b")}">
        <div class="pn-head"><span class="badge page">p. ${a.page}</span><span class="grow muted small">${a.type === "note" ? "Sticky note" : "Highlight"}</span>
          <button class="btn sm danger" data-pn="delete" data-ann="${esc(a.id)}" aria-label="Delete"><i class="fa-regular fa-trash-can"></i></button></div>
        ${a.type === "textmark" ? `<div class="quote-text" data-pn="jump" data-ann="${esc(a.id)}" data-page="${a.page}">“${esc(a.quote)}”</div>` : `<div class="quote-text" data-pn="jump" data-ann="${esc(a.id)}" data-page="${a.page}"></div>`}
        <textarea data-pn="text" data-ann="${esc(a.id)}" placeholder="Add a note…">${esc(a.text || "")}</textarea>
        <div class="tag-row">${tagButtons(a)}</div></div>`).join("")
        : '<div class="empty" style="padding:24px 8px"><i class="fa-solid fa-highlighter"></i><p>Select text on a page to highlight it. Highlights, notes and tags appear here and in Research Notes.</p></div>';
    }
    function renderMarksPanel(body) {
      const items = annotationsList.filter(a => a.type === "bookmark").sort((a, b) => a.page - b.page);
      body.innerHTML = `<div class="row"><button class="btn sm primary" data-pn="add-bookmark"><i class="fa-regular fa-bookmark"></i> Bookmark page ${pageNum}</button><button class="btn sm" data-pn="add-section"><i class="fa-solid fa-heading"></i> Name a section</button></div>` +
        (items.length ? items.map(a => `<div class="pn-card" style="--c:var(--red)"><div class="pn-head"><span class="badge page">p. ${a.page}</span><span class="grow"><strong>${esc(a.title)}</strong> ${a.section ? '<span class="badge">section</span>' : ""}</span>
          <button class="btn sm" data-pn="rename" data-ann="${esc(a.id)}" aria-label="Rename"><i class="fa-solid fa-pen"></i></button><button class="btn sm danger" data-pn="delete" data-ann="${esc(a.id)}" aria-label="Delete"><i class="fa-regular fa-trash-can"></i></button></div>
          ${a.text ? `<div class="small muted" style="margin-top:4px">${esc(a.text)}</div>` : ""}<button class="btn sm" style="margin-top:6px" data-pn="jump" data-ann="${esc(a.id)}" data-page="${a.page}">Go to page</button></div>`).join("")
          : '<p class="muted small">No bookmarks yet. Bookmark pages you will come back to, or name sections of a long book.</p>');
    }
    /* ---------- outline (the PDF's own table of contents) ---------- */
    async function destPage(doc, dest) {       // a PDF destination is either a name or an explicit [pageRef, ...] array
      let d = dest;
      if (typeof d === "string") d = await doc.getDestination(d);
      if (!Array.isArray(d) || !d.length) return null;
      return Number.isInteger(d[0]) ? d[0] + 1 : (await doc.getPageIndex(d[0])) + 1;
    }
    async function loadOutline() {
      const token = ++outlineToken, doc = pdfDoc;
      state.outline = undefined; state.outlineFlat = [];
      try {
        const raw = await doc.getOutline();
        if (token !== outlineToken || doc !== pdfDoc) return;
        const flat = [];
        const walk = (items, depth) => (items || []).map(it => {
          const node = { i: flat.length, title: String(it.title || "").replace(/\s+/g, " ").trim() || "Untitled", dest: it.dest ?? null, url: it.url || null,
            bold: !!it.bold, italic: !!it.italic, page: null, collapsed: false, children: [] };
          flat.push(node);
          node.children = walk(it.items, depth + 1);
          node.collapsed = depth >= 1 && node.children.length > 0;   // chapters open, deeper levels start collapsed
          return node;
        });
        state.outline = walk(raw, 0); state.outlineFlat = flat;
      } catch { if (token === outlineToken) { state.outline = null; state.outlineFlat = []; } }
      if (token !== outlineToken) return;
      if (panelTab === "outline") renderPanel();
      resolveOutlinePages(token, doc);
    }
    async function resolveOutlinePages(token, doc) {     // fills in "p. N" beside each entry in the background
      let count = 0;
      for (const node of state.outlineFlat) {
        if (token !== outlineToken || doc !== pdfDoc) return;
        if (node.dest == null) continue;
        try { node.page = await destPage(doc, node.dest); } catch { node.page = null; }
        const el = document.querySelector(`[data-ol-page="${node.i}"]`); if (el && node.page) el.textContent = node.page;
        if (++count % 25 === 0) await new Promise(r => setTimeout(r));
      }
    }
    function renderOutlinePanel(body) {
      if (state.outline === undefined) { body.innerHTML = '<p class="muted small"><i class="fa-solid fa-spinner fa-spin"></i> Reading the table of contents…</p>'; return; }
      if (!state.outline || !state.outline.length) {
        body.innerHTML = '<div class="empty" style="padding:24px 8px"><i class="fa-solid fa-list-ol"></i><p>This PDF has no built-in table of contents.<br>Use Bookmarks → “Name a section” to make your own.</p></div>'; return;
      }
      const node = n => `<div class="ol-node${n.collapsed ? " collapsed" : ""}"><div class="ol-line">
        ${n.children.length ? `<button class="ol-toggle" data-pn="outline-toggle" data-oi="${n.i}" aria-label="Expand or collapse ${esc(n.title)}" aria-expanded="${!n.collapsed}"><i class="fa-solid fa-chevron-down"></i></button>` : '<span class="ol-toggle"></span>'}
        <button class="ol-go${n.bold ? " bold" : ""}${n.italic ? " italic" : ""}" data-pn="outline-go" data-oi="${n.i}" title="${esc(n.title)}"><span class="ol-title">${esc(n.title)}</span><span class="ol-page" data-ol-page="${n.i}">${n.page ?? ""}</span></button></div>
        ${n.children.length ? `<div class="ol-children">${n.children.map(node).join("")}</div>` : ""}</div>`;
      body.innerHTML = `<div class="small muted">${state.outlineFlat.length} entr${state.outlineFlat.length === 1 ? "y" : "ies"} · click one to jump to it</div><div class="ol-tree">${state.outline.map(node).join("")}</div>`;
    }

    function renderFindPanel(body) {
      body.innerHTML = `<form class="row" data-pn="find-form"><input id="findInput" class="field no-icon" style="flex:1" placeholder="Find in this document…" value="${esc(state.findQuery || "")}"><button class="btn primary sm" type="submit">Find</button></form><div id="findResults" class="stack">${state.findHtml || '<p class="muted small">Search this document and jump to each page. Matches are highlighted on the page.</p>'}</div>`;
    }
    const runFind = guard(async q => {
      state.findQuery = q; if (!q.trim()) { readerTerms = []; state.findHtml = ""; for (const i of pageElements.values()) drawFindMatches(i); return renderPanel(); }
      const data = await api(`/search?${new URLSearchParams({ q, doc_id: activeDocId, scope: "text,notes", limit: 100 })}`);
      readerTerms = (data.terms || []).flatMap(t => t.split(/\s+/)).filter(w => w.length > 1);
      state.findHtml = data.items.length ? `<p class="muted small" style="margin:0">${data.items.length} page${data.items.length === 1 ? "" : "s"} with matches</p>` + data.items.map(h => `<button class="hit ${h.source === "text" ? "" : "note"}" data-pn="jump" data-page="${h.page}" data-ann="${esc(h.ann_id || "")}"><span class="badge page">p. ${h.page}</span><span class="excerpt">${hilite(h.excerpt || "")}</span></button>`).join("") : '<p class="muted small">No matches in this document.</p>';
      for (const i of pageElements.values()) drawFindMatches(i);
      renderPanel();
    });
    const renderRelatedPanel = guard(async body => {
      const data = await api(`${API}/${encodeURIComponent(activeDocId)}/related`);
      const link = l => `<div class="pn-card" style="--c:var(--accent)"><div class="pn-head"><span class="grow"><strong>${esc(l.title)}</strong></span><button class="btn sm danger" data-pn="unlink" data-id="${esc(l.id)}" aria-label="Remove link">×</button></div>
        <div class="small muted">${l.direction === "out" ? "This" : "Their"} ${l.this_page ? "p. " + l.this_page : "document"} ${l.direction === "out" ? "→" : "←"} ${l.other_page ? "p. " + l.other_page : "document"}${l.note ? " · " + esc(l.note) : ""}</div>
        <button class="btn sm" style="margin-top:6px" data-pn="open-doc" data-doc-id="${esc(l.doc_id)}" data-page="${l.other_page || 1}" data-title="${esc(l.title)}">Open</button></div>`;
      body.innerHTML = `<button class="btn sm primary" data-pn="add-link"><i class="fa-solid fa-link"></i> Link page ${pageNum} to another document</button>
        <strong class="small">Linked documents</strong>${data.links.map(link).join("") || '<p class="muted small">No confirmed links yet.</p>'}
        <strong class="small">Possibly related</strong>${data.suggested.map(s => `<div class="pn-card" style="--c:var(--subtle)"><strong>${esc(s.title)}</strong><div class="small muted">${esc(s.reasons.join(", "))}</div>
          <div class="row" style="margin-top:6px"><button class="btn sm" data-pn="open-doc" data-doc-id="${esc(s.doc_id)}" data-page="1" data-title="${esc(s.title)}">Open</button><button class="btn sm" data-pn="confirm-link" data-doc-id="${esc(s.doc_id)}">Confirm link</button></div></div>`).join("") || '<p class="muted small">Nothing suggested. Suggestions come from shared tags, author and category.</p>'}`;
    });
    const addLink = guard(async (dstDoc) => {
      const others = (await ensureTitles()).filter(d => d.id !== activeDocId);
      const r = await formDialog("Link to another document", [
        { name: "dst", label: "Document", type: "select", options: others.map(d => ({ value: d.id, label: docTitle(d) })), value: dstDoc },
        { name: "page", label: "Page in that document (optional)", type: "number", min: 0 },
        { name: "note", label: "Why are they related?", placeholder: "e.g. extends the argument in chapter 3" }]);
      if (!r) return;
      await send("/links", { src_doc: activeDocId, src_page: pageNum, dst_doc: r.dst, dst_page: Number(r.page) || 0, note: r.note });
      toast("Linked"); renderPanel();
    });

    $("readerPanel").addEventListener("click", guard(async e => {
      const el = e.target.closest("[data-pn],[data-ptab]"); if (!el) return;
      if (el.dataset.ptab) { panelTab = el.dataset.ptab; return renderPanel(); }
      const id = el.dataset.ann, a = annotationsList.find(x => x.id === id);
      switch (el.dataset.pn) {
        case "jump": { if (el.dataset.ann) { pendingJump = null; } goToPage(el.dataset.page); if (id) setTimeout(() => flashAnnotation(id), 400); break; }
        case "delete": annotationsList = annotationsList.filter(x => x.id !== id); markDirty(); redrawAll(); renderPanel(); break;
        case "tag": if (a) { a.tags = a.tags || []; const t = el.dataset.tag; a.tags = a.tags.includes(t) ? a.tags.filter(x => x !== t) : [...a.tags, t]; markDirty(); renderPanel(); } break;
        case "newtag": { const r = await formDialog("Add tag", [{ name: "tag", label: "Tag", required: true, placeholder: "e.g. thesis" }]); if (r && a) { const t = r.tag.trim().toLowerCase().replace(/^#/, ""); if (t && !(a.tags || []).includes(t)) { a.tags = [...(a.tags || []), t]; markDirty(); renderPanel(); } } break; }
        case "outline-go": {
          const node = state.outlineFlat[Number(el.dataset.oi)]; if (!node) break;
          if (node.dest != null) {
            const page = node.page ?? await destPage(pdfDoc, node.dest).catch(() => null);
            if (page) { node.page = page; pendingJump = null; goToPage(page); } else toast("Couldn't work out which page that entry points to.");
          } else if (node.url && /^https?:\/\//i.test(node.url)) window.open(node.url, "_blank", "noopener");
          break;
        }
        case "outline-toggle": {
          const node = state.outlineFlat[Number(el.dataset.oi)]; if (!node) break;
          node.collapsed = !node.collapsed;
          el.closest(".ol-node").classList.toggle("collapsed", node.collapsed); el.setAttribute("aria-expanded", String(!node.collapsed));
          break;
        }
        case "add-bookmark": addBookmark(false); break;
        case "add-section": addBookmark(true); break;
        case "rename": { const r = await formDialog("Rename", [{ name: "title", label: "Name", value: a.title, required: true }]); if (r) { a.title = r.title.trim(); markDirty(); renderPanel(); } break; }
        case "add-link": addLink(); break;
        case "confirm-link": addLink(el.dataset.docId); break;
        case "unlink": await api(`/links/${el.dataset.id}`, { method: "DELETE" }); renderPanel(); break;
        case "open-doc": openPreview(el.dataset.docId, el.dataset.title, { page: el.dataset.page }); break;
      }
    }));
    $("readerPanel").addEventListener("focusout", e => {
      if (e.target.dataset?.pn === "text") { const a = annotationsList.find(x => x.id === e.target.dataset.ann); if (a && a.text !== e.target.value) { a.text = e.target.value; markDirty(); } }
    });
    $("readerPanel").addEventListener("submit", e => { if (e.target.dataset?.pn === "find-form") { e.preventDefault(); runFind($("findInput").value); } });

    async function closePreview() {
      if ($("dlg").open) return;
      await flushSave();
      $("previewModal").classList.remove("active"); hideSelPopover();
      if (pageObserver) pageObserver.disconnect();
      renderToken++; outlineToken++; state.outline = undefined; state.outlineFlat = [];
      pdfDoc = null; activeDocId = null; pageElements.clear(); pdfPages.innerHTML = "";
      if (state.view === "notes") loadNotes();
    }
    window.addEventListener("beforeunload", e => { if (dirtyAnnotations) { saveNow().catch(() => {}); e.preventDefault(); e.returnValue = ""; } });

    document.addEventListener("keydown", e => {
      if (!$("previewModal").classList.contains("active") || $("dlg").open || $("shortcutsDlg").open) return;
      if (e.target.matches("input, textarea, select, [contenteditable='true']")) return;
      const k = e.key.toLowerCase();
      if (e.key === "ArrowLeft") { e.preventDefault(); goToPage(pageNum - 1); }
      else if (e.key === "ArrowRight") { e.preventDefault(); goToPage(pageNum + 1); }
      else if (k === "v") setTool("select"); else if (k === "h") setTool("highlight"); else if (k === "p") setTool("pen");
      else if (k === "m") setTool("marker"); else if (k === "n") setTool("note"); else if (k === "b") addBookmark(false);
      else if ((e.ctrlKey || e.metaKey) && k === "s") { e.preventDefault(); saveNow(); }
    });

    /* ================= Wiring ================= */
    function toggleTheme() {
      const root = document.documentElement;
      root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
      $("themeIcon").className = root.dataset.theme === "dark" ? "fa-solid fa-moon" : "fa-solid fa-sun";
    }

    const openHit = el => { const terms = el.dataset.terms ? JSON.parse(el.dataset.terms) : []; openPreview(el.dataset.docId, el.dataset.title, { page: el.dataset.page, terms, ann: el.dataset.ann }); };

    document.addEventListener("click", guard(async event => {
      const target = event.target;
      const nav = target.closest("[data-view]"); if (nav) switchView(nav.dataset.view);
      const batchBtn = target.closest("[data-batch]"); if (batchBtn) runBatch(batchBtn.dataset.batch);
      const mode = target.closest("[data-mode]");
      if (mode) { state.mode = mode.dataset.mode; $("btnGridView").classList.toggle("active", state.mode === "grid"); $("btnListView").classList.toggle("active", state.mode === "list"); renderLibrary(); }
      const nt = target.closest("[data-ntab]");
      if (nt) { state.notesTab = nt.dataset.ntab; document.querySelectorAll("[data-ntab]").forEach(b => b.classList.toggle("active", b === nt)); $("notesMarks").hidden = state.notesTab !== "marks"; $("notesResearch").hidden = state.notesTab !== "research"; if (state.notesTab === "research") loadResearch(); }
      const action = target.closest("[data-action]"); const a = action?.dataset.action, id = action?.dataset.docId;
      if (a === "preview") openPreview(id, action.dataset.title);
      else if (a === "favorite") toggleFavorite(action);
      else if (a === "details") editDetails(id);
      else if (a === "collect") collectDialog(id);
      else if (a === "ocr") startOcr(id);
      else if (a === "open-hit") openHit(action);
      else if (a === "run-saved") { const s = state.saved.find(x => x.id === Number(action.dataset.id)); if (s) { applySearchState(s); runSearch(); } }
      else if (a === "del-saved") { await api(`/saved-searches/${action.dataset.id}`, { method: "DELETE" }); loadSavedSearches(); }
      else if (a === "edit-note") editNote(action);
      else if (a === "del-note") deleteNote(action);
      else if (a === "open-research") renderResearchEditor(state.researchItems.find(n => n.id === action.dataset.id));
      else if (a === "rn-add-source") { const n = state.currentResearch; n.sources.push({ doc_id: $("rnDoc").value, page: Number($("rnPage").value) || 0 }); renderRnSources(); }
      else if (a === "rn-remove-source") { state.currentResearch.sources.splice(Number(action.dataset.i), 1); renderRnSources(); }
      else if (a === "rn-save") saveResearch();
      else if (a === "rn-delete") { if (await confirmDialog("Delete research note?", "This cannot be undone.", "Delete")) { await api(`/research-notes/${state.currentResearch.id}`, { method: "DELETE" }); state.currentResearch = null; loadResearch(); } }
      else if (a === "open-collection") showCollection(action.dataset.id);
      else if (a === "rename-collection") { const c = state.collections.find(x => x.id === action.dataset.id); const r = await formDialog("Rename collection", [{ name: "name", label: "Name", value: c.name, required: true }, { name: "description", label: "Description", value: c.description }]); if (r) { await send(`/collections/${c.id}`, r, "PATCH"); loadCollections(); } }
      else if (a === "delete-collection") { if (await confirmDialog("Delete this collection?", "The documents stay in your library.", "Delete")) { await api(`/collections/${action.dataset.id}`, { method: "DELETE" }); state.collectionId = null; loadCollections(); } }
      else if (a === "coll-remove") { await api(`/collections/${action.dataset.cid}/items/${id}`, { method: "DELETE" }); loadCollections(); }
      else if (a === "coll-move") { await send(`/collections/${action.dataset.cid}/items/${id}`, { move: action.dataset.dir }, "PATCH"); showCollection(action.dataset.cid); }
      else if (a === "ocr-all") { const r = await api("/ocr/scan", { method: "POST" }); toast(`OCR queued for ${r.queued} document(s)`); loadOcrPanel(); }
      else if (a === "filter-tag") { state.tagFilter = action.dataset.tag; switchView(state.view === "favorites" ? "favorites" : "library"); }
      else if (a === "clear-tag-filter") { state.tagFilter = ""; loadDocuments(); }
      else if (a === "tag-open") showTag(action.dataset.tag);
      else if (a === "tag-rename") renameTag(action.dataset.tag);
      else if (a === "retry-job") { await api(`/jobs/${action.dataset.id}/retry`, { method: "POST" }); toast("Job queued again"); loadOcrPanel(); loadFacets(); }
      else if (a === "cancel-job") { await api(`/jobs/${action.dataset.id}/cancel`, { method: "POST" }); loadOcrPanel(); }
      else if (a === "clear-jobs") { await api("/jobs/clear", { method: "POST" }); loadOcrPanel(); }
      else if (a === "clean-preview") previewCleanup();
      else if (a === "clean-apply") applyCleanup();
      else if (a === "backup-act") backupAction(action);
      if (target.closest("[data-close=preview]") || target === $("previewModal")) closePreview();
      if (target.closest("#themeToggle")) toggleTheme();
      if (target.closest("#searchTrigger")) { switchView("search"); $("searchInput").focus(); }
    }));
    document.addEventListener("change", guard(async e => {
      const t = e.target;
      if (t.dataset.action === "tag-select") { t.checked ? state.tagSel.add(t.dataset.tag) : state.tagSel.delete(t.dataset.tag); updateMergeButton(); }
      if (t.dataset.action === "coll-read") { await send(`/collections/${t.dataset.cid}/items/${t.dataset.docId}`, { is_read: t.checked }, "PATCH"); showCollection(t.dataset.cid); loadCollections(); }
    }));

    $("documentsContainer").addEventListener("focusout", e => { if (e.target.matches(".doc-title")) saveTitle(e.target); });
    $("documentsContainer").addEventListener("keydown", e => {
      if (!e.target.matches(".doc-title")) return;
      if (e.key === "Enter") { e.preventDefault(); e.target.blur(); }
      if (e.key === "Escape") { e.target.textContent = e.target.dataset.originalTitle; e.target.blur(); }
    });

    $("libraryFilter").addEventListener("input", debounce(() => loadDocuments(), 250));
    ["sortSelect", "libAuthor", "libType", "libNeedsOcr"].forEach(id => $(id).addEventListener("change", () => loadDocuments()));
    $("btnLoadMore").addEventListener("click", () => loadDocuments({ append: true }));
    new IntersectionObserver(entries => { if (entries.some(e => e.isIntersecting)) maybeLoadMore(); },
      { root: document.querySelector("main.content"), rootMargin: "700px 0px" }).observe($("libMore"));

    $("documentsContainer").addEventListener("click", e => {          // checkbox on a card; Shift+click selects a range
      const box = e.target.closest(".doc-select"); if (!box) return;
      const id = box.dataset.docId, add = box.checked;
      if (e.shiftKey && state.lastSelected && state.lastSelected !== id) {
        const order = state.documents.map(d => d.id), a = order.indexOf(state.lastSelected), b = order.indexOf(id);
        if (a > -1 && b > -1) for (const x of order.slice(Math.min(a, b), Math.max(a, b) + 1)) add ? state.selected.add(x) : state.selected.delete(x);
      } else add ? state.selected.add(id) : state.selected.delete(id);
      state.lastSelected = id; syncSelectionCheckboxes(); updateSelectionUI();
    });
    $("libSelectAll").addEventListener("change", e => {
      for (const d of state.documents) e.target.checked ? state.selected.add(d.id) : state.selected.delete(d.id);
      syncSelectionCheckboxes(); updateSelectionUI();
    });
    $("btnSelectMatching").addEventListener("click", selectAllMatching);
    $("tagsQuery").addEventListener("input", renderTags);
    $("tagsSort").addEventListener("change", renderTags);
    $("btnMergeTags").addEventListener("click", mergeTags);

    /* keyboard shortcut cheat sheet */
    const openShortcuts = () => { if (!$("shortcutsDlg").open && !$("dlg").open) $("shortcutsDlg").showModal(); };
    $("btnShortcuts").addEventListener("click", openShortcuts);
    $("shortcutsDlg").addEventListener("click", e => { if (e.target === $("shortcutsDlg")) $("shortcutsDlg").close(); });
    $("searchForm").addEventListener("submit", runSearch);
    Object.values(FILTERS).concat(["fFav"]).forEach(id => $(id).addEventListener("change", updateFilterCount));
    $("btnClearFilters").addEventListener("click", () => { applySearchState({ query: $("searchInput").value, filters: {} }); });
    $("btnSaveSearch").addEventListener("click", saveSearch);
    $("uploadForm").addEventListener("submit", uploadFiles);
    $("fileInput").addEventListener("change", updateQueue);
    $("btnExportNotes").addEventListener("click", exportNotes);
    $("btnNewResearch").addEventListener("click", () => { renderResearchEditor(null); });
    $("btnNewCollection").addEventListener("click", guard(async () => {
      const r = await formDialog("New collection", [{ name: "name", label: "Name", required: true, placeholder: "e.g. Logic and mathematics" }, { name: "kind", label: "Type", type: "select", options: [{ value: "collection", label: "Collection (unordered group)" }, { value: "reading_list", label: "Reading list (ordered, track progress)" }] }, { name: "description", label: "Description (optional)" }]);
      if (r) { const c = await send("/collections", r); state.collectionId = c.id; loadCollections(); }
    }));
    ["notesTag", "notesKind", "notesDoc", "notesSort"].forEach(id => $(id).addEventListener("change", loadNotes));
    $("notesQuery").addEventListener("input", debounce(loadNotes, 250));
    $("btnRefreshHealth").addEventListener("click", () => loadHealth());
    $("btnVerifyHashes").addEventListener("click", () => { toast("Re-reading every PDF to verify checksums. This can take a while for large libraries."); loadHealth(true); });

    $("dropzone").addEventListener("click", () => $("fileInput").click());
    $("dropzone").addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("fileInput").click(); } });
    $("fileInput").addEventListener("click", e => e.stopPropagation());
    ["dragover", "dragenter"].forEach(type => $("dropzone").addEventListener(type, e => { e.preventDefault(); $("dropzone").classList.add("dragging"); }));
    ["dragleave", "drop"].forEach(type => $("dropzone").addEventListener(type, e => {
      e.preventDefault(); $("dropzone").classList.remove("dragging");
      if (type === "drop") {
        const files = [...e.dataTransfer.files].filter(f => f.type === "application/pdf" || f.name.toLowerCase().endsWith(".pdf"));
        const transfer = new DataTransfer(); files.forEach(f => transfer.items.add(f)); $("fileInput").files = transfer.files; updateQueue();
      }
    }));

    window.addEventListener("keydown", e => {
      const modal = $("dlg").open || $("shortcutsDlg").open;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k" && !modal) { e.preventDefault(); switchView("search"); $("searchInput").focus(); }
      if (e.key === "?" && !e.ctrlKey && !e.metaKey && !e.altKey && !modal && !e.target.closest?.("input, textarea, select, [contenteditable='true']")) { e.preventDefault(); openShortcuts(); }
      if (e.key === "Escape" && !modal) {
        if (!$("selPopover").hidden) hideSelPopover();
        else if (!$("previewModal").classList.contains("active") && state.selected.size) clearSelection();
        else closePreview();
      }
    });

    /* ================= Accounts and access ================= */
    const ADMIN_VIEWS = new Set(["upload", "health", "backups", "users"]);
    const isAdmin = () => state.user?.role === "admin";
    const readOnly = () => !isAdmin();   // true = cannot change the shared library (personal notes/favourites/collections are always allowed)
    let appStarted = false;

    function showLogin(setupNeeded = false) {
      $("appRoot").hidden = true; $("loginScreen").hidden = false;
      $("loginSetup").hidden = !setupNeeded; $("loginError").hidden = true;
      $("previewModal").classList.remove("active");
      state.user = null; $("loginPass").value = "";
      setTimeout(() => $("loginUser").focus(), 50);
    }
    function startApp() {
      document.body.classList.toggle("role-reader", readOnly());
      $("userName").textContent = state.user.username;
      $("userRole").textContent = isAdmin() ? "Administrator" : "Reader";
      $("loginScreen").hidden = true; $("appRoot").hidden = false;
      if (appStarted) return location.reload();          // signed in again in a tab that was already running: start clean
      appStarted = true;
      loadFacets(); loadDocuments(); loadSavedSearches();
      if (isAdmin()) { refreshBackupDot(); setInterval(refreshBackupDot, 120000); }
    }
    async function bootAuth() {
      try {
        const r = await fetch("/auth/me", { headers: { Accept: "application/json" } });
        if (r.ok) { state.user = (await r.json()).user; return startApp(); }
        const j = await r.json().catch(() => ({}));
        showLogin(!!j.setup_needed);
      } catch {
        showLogin(); $("loginError").textContent = "Can't reach the server. Check the connection and reload."; $("loginError").hidden = false;
      }
    }
    $("loginForm").addEventListener("submit", async e => {
      e.preventDefault();
      const btn = $("loginBtn"); btn.disabled = true; $("loginError").hidden = true;
      try {
        const r = await fetch("/auth/login", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ username: $("loginUser").value.trim(), password: $("loginPass").value }) });
        const j = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : "Sign-in failed.");
        state.user = j.user; $("loginPass").value = ""; startApp();
      } catch (err) { $("loginError").textContent = err.message; $("loginError").hidden = false; $("loginPass").select(); }
      finally { btn.disabled = false; }
    });
    $("btnLogout").addEventListener("click", async () => { await fetch("/auth/logout", { method: "POST" }).catch(() => {}); location.reload(); });
    $("btnChangePw").addEventListener("click", guard(async () => {
      const r = await formDialog("Change your password", [
        { name: "current", label: "Current password", type: "password", required: true },
        { name: "next", label: "New password", type: "password", required: true, help: "At least 10 characters. You will stay signed in here; other devices are signed out." },
        { name: "again", label: "Repeat the new password", type: "password", required: true }], "Change password");
      if (!r) return;
      if (r.next !== r.again) return toast("The two new passwords don't match.");
      await send("/auth/password", { current_password: r.current, new_password: r.next });
      toast("Password changed.");
    }));

    /* ---------- user management (administrators) ---------- */
    const loadUsers = guard(async () => {
      const { items } = await api("/users"); state.users = items;
      $("usersList").innerHTML = items.map(u => {
        const me = u.id === state.user.id;
        const last = u.last_login_at ? `last signed in ${fmtTime(u.last_login_at)}` : "never signed in";
        return `<div class="user-row${u.disabled ? " off" : ""}">
          <div class="grow"><strong>${esc(u.username)}</strong> ${me ? '<span class="badge">you</span>' : ""} <span class="badge ${u.role === "admin" ? "warn" : ""}">${u.role === "admin" ? "Administrator" : "Reader"}</span>${u.disabled ? ' <span class="badge err">Disabled</span>' : ""}
            <div class="meta">${last} · ${u.sessions} active session${u.sessions === 1 ? "" : "s"}</div></div>
          <div class="row">
            <button class="btn sm" data-uaction="reset" data-uid="${esc(u.id)}"><i class="fa-solid fa-key"></i> Reset password</button>
            ${me ? "" : `<button class="btn sm" data-uaction="role" data-uid="${esc(u.id)}">Make ${u.role === "admin" ? "reader" : "administrator"}</button>
            <button class="btn sm" data-uaction="disable" data-uid="${esc(u.id)}">${u.disabled ? "Enable" : "Disable"}</button>
            <button class="btn sm danger" data-uaction="delete" data-uid="${esc(u.id)}"><i class="fa-regular fa-trash-can"></i></button>`}
          </div></div>`;
      }).join("") || '<div class="empty"><p>No users.</p></div>';
    });
    $("usersList").addEventListener("click", guard(async e => {
      const b = e.target.closest("[data-uaction]"); if (!b) return;
      const u = state.users.find(x => x.id === b.dataset.uid); if (!u) return;
      const act = b.dataset.uaction;
      if (act === "reset") {
        const r = await formDialog(`Reset password for ${u.username}`, [{ name: "password", label: "New password", type: "password", required: true, help: "At least 10 characters. They will be signed out on every device." }], "Reset password");
        if (r) { await send(`/users/${u.id}`, { password: r.password }, "PATCH"); toast("Password reset"); }
      } else if (act === "role") {
        const to = u.role === "admin" ? "reader" : "admin";
        if (await confirmDialog(`Make ${u.username} ${to === "admin" ? "an administrator" : "a reader"}?`, to === "admin" ? "They will be able to upload, edit and delete everything, and manage users." : "They will only be able to browse, search, view and download.", "Change role")) { await send(`/users/${u.id}`, { role: to }, "PATCH"); }
      } else if (act === "disable") {
        await send(`/users/${u.id}`, { disabled: !u.disabled }, "PATCH");
      } else if (act === "delete") {
        if (await confirmDialog(`Delete ${u.username}?`, "Their account is removed and they are signed out. Documents and notes are not affected.", "Delete")) await api(`/users/${u.id}`, { method: "DELETE" });
      }
      loadUsers();
    }));
    $("btnNewUser").addEventListener("click", guard(async () => {
      const r = await formDialog("Add a user", [
        { name: "username", label: "Username", required: true, help: "3–32 letters, numbers, dot, dash or underscore." },
        { name: "role", label: "Role", type: "select", options: [{ value: "reader", label: "Reader — browse, search, view, download" }, { value: "admin", label: "Administrator — full control" }] },
        { name: "password", label: "Password", type: "password", required: true, help: "At least 10 characters. Tell them to change it after signing in." }], "Create user");
      if (r) { await send("/users", r); toast("User created"); loadUsers(); }
    }));

    bootAuth();
