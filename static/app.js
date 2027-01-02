(() => {
  const money = (n) => `₹${(Number.isFinite(n) ? n : 0).toFixed(2)}`;
  const numeric = (el) => Number.parseFloat(el?.value || "0") || 0;
  let activeQuickPartSelect = null;

  function updateRow(row) {
    const select = row.querySelector(".part-select");
    if (select) {
      const option = select.options[select.selectedIndex];
      const stockCell = row.querySelector(".available-cell");
      if (stockCell) stockCell.textContent = select.value ? `${option.dataset.stock || 0} available` : "—";
      const rateInput = row.querySelector('input[name$="rate"]');
      if (select.value && rateInput && !rateInput.dataset.edited) {
        rateInput.value = option.dataset.rate || "0";
      }
      const taxBox = row.querySelector(".line-tax-selector");
      if (taxBox) {
        const isSelectable = select.value && option?.dataset.taxClass === "Taxable / Non-GST — Selectable at Billing";
        taxBox.hidden = !isSelectable;
        const treatSel = taxBox.querySelector('select[name="line_tax_treatment"]');
        const reasonInp = taxBox.querySelector('input[name="line_tax_reason"]');
        if (!isSelectable) {
          if (treatSel) treatSel.value = "Taxable";
          if (reasonInp) { reasonInp.value = ""; reasonInp.hidden = true; reasonInp.required = false; }
        } else if (treatSel && reasonInp) {
          const needReason = treatSel.value !== "Taxable";
          reasonInp.hidden = !needReason;
          reasonInp.required = needReason;
        }
      }
    }
    const qty = row.querySelector('input[name$="qty"]');
    const rate = row.querySelector('input[name$="rate"]');
    const totalCell = row.querySelector(".line-total");
    if (totalCell && qty && rate) totalCell.textContent = money(numeric(qty) * numeric(rate));
  }

  function updateGrandTotal(form) {
    let subtotal = 0;
    const lines = [];
    form.querySelectorAll(".line-row").forEach((row) => {
      const qty = row.querySelector('input[name$="qty"]');
      const rate = row.querySelector('input[name$="rate"]');
      const sel = row.querySelector(".part-select");
      if (qty && rate) {
        const gross = Math.round(numeric(qty) * numeric(rate) * 100) / 100;
        let gst = sel && sel.value ? (Number.parseFloat(sel.options[sel.selectedIndex]?.dataset.gst || "0") || 0) : 0;
        const taxBox = row.querySelector(".line-tax-selector");
        const treatSel = taxBox && !taxBox.hidden ? taxBox.querySelector('select[name="line_tax_treatment"]') : null;
        if (treatSel && treatSel.value !== "Taxable") gst = 0;
        subtotal += gross;
        lines.push({ gross, gst });
      }
    });
    form.querySelectorAll(".labour-row").forEach((row) => {
      const amtEl = row.querySelector('input[name="labour_amount"]');
      const gstEl = row.querySelector('input[name="labour_gst_rate"]');
      if (amtEl) {
        const gross = Math.round(numeric(amtEl) * 100) / 100;
        const gst = gstEl ? (numeric(gstEl) || 0) : 0;
        subtotal += gross;
        lines.push({ gross, gst });
      }
    });
    const modeEl = form.querySelector("[data-discount-mode]");
    const discEl = form.querySelector("[data-discount]");
    const mode = modeEl ? modeEl.value : "amount";
    const discVal = numeric(discEl);
    let discAmt = mode === "percent" ? (subtotal * Math.min(100, Math.max(0, discVal)) / 100) : Math.max(0, discVal);
    discAmt = Math.min(subtotal, Math.round(discAmt * 100) / 100);
    const preview = form.querySelector("[data-discount-preview]");
    if (preview) preview.textContent = mode === "percent" ? `Discount (${discVal}%): ${money(discAmt)}` : `Discount: ${money(discAmt)}`;

    const gstSelect = form.querySelector("[data-gst-bill-toggle], [data-doc-type-select]");
    const isGst = gstSelect ? (gstSelect.value === "1" || gstSelect.value === "GST Tax Invoice" || gstSelect.value === "GST Tax Invoice Test Preview") : false;
    const basisEl = form.querySelector("[data-price-basis]");
    const basis = basisEl ? basisEl.value : "exclusive";
    const labelEl = form.querySelector("[data-tax-summary-label]");
    if (labelEl) labelEl.textContent = isGst ? `GST Tax Invoice · ${basis}` : (gstSelect?.value || "Without GST");

    let total = 0;
    if (!isGst || basis === "inclusive") {
      total = Math.max(0, subtotal - discAmt);
    } else {
      lines.forEach((ln) => {
        const alloc = subtotal > 0 ? (discAmt * ln.gross / subtotal) : 0;
        const taxable = Math.max(0, ln.gross - alloc);
        const tax = taxable * (ln.gst / 100);
        total += taxable + tax;
      });
    }
    const target = form.querySelector("#grand-total");
    if (target) target.textContent = money(Math.round(total * 100) / 100);
  }

  function validateStock(form) {
    const aggregate = new Map();
    const messages = [];
    form.querySelectorAll(".line-row").forEach((row) => {
      const select = row.querySelector(".part-select");
      const qty = row.querySelector('input[name$="qty"]');
      if (!select || !select.value || !qty) return;
      const option = select.options[select.selectedIndex];
      const id = select.value;
      const stock = Number.parseFloat(option.dataset.stock || "0");
      const requested = numeric(qty);
      if (!Number.isInteger(requested) || requested <= 0) messages.push(`Quantity for ${option.text} must be a whole number greater than zero.`);
      aggregate.set(id, (aggregate.get(id) || 0) + requested);
      if (form.action.includes("/sales/") || form.action.includes("/services/")) {
        if (aggregate.get(id) > stock + 0.0001) messages.push(`Not enough stock for ${option.text}. Available: ${stock}.`);
      }
    });
    if (messages.length) {
      window.alert([...new Set(messages)].join("\n"));
      return false;
    }
    return true;
  }

  function closeQuickPartModal() {
    const modal = document.querySelector("[data-quick-part-modal]");
    if (modal) modal.hidden = true;
    activeQuickPartSelect = null;
  }

  function openQuickPartModal(select = null) {
    const modal = document.querySelector("[data-quick-part-modal]");
    if (!modal) return;
    activeQuickPartSelect = select;
    modal.hidden = false;
    const status = modal.querySelector("[data-quick-part-status]");
    if (status) status.textContent = "";
    const firstInput = modal.querySelector('input[name="part_no"]');
    firstInput?.focus();
  }

  function addQuickPartToPurchase(part) {
    const purchaseForm = document.querySelector("form[data-quick-create-url]");
    if (!purchaseForm) return;
    const appendPartOption = (select) => {
      if (!select || [...select.options].some((option) => option.value === String(part.id))) return;
      const option = document.createElement("option");
      option.value = String(part.id);
      option.textContent = `[${part.item_kind === "tyre" ? "Tyre" : "Spare Part"}] ${part.name} (${part.part_no})`;
      option.dataset.stock = "0";
      option.dataset.rate = String(part.purchase_price);
      option.dataset.gst = String(part.gst_rate || 0);
      const createOption = [...select.options].find((item) => item.value === "__create__");
      select.insertBefore(option, createOption || null);
    };
    purchaseForm.querySelectorAll(".part-select").forEach(appendPartOption);
    const rowTemplate = document.getElementById("purchase-row-template");
    if (rowTemplate) appendPartOption(rowTemplate.content.querySelector(".part-select"));

    let select = activeQuickPartSelect;
    if (!select || !select.isConnected) {
      select = [...purchaseForm.querySelectorAll(".part-select")].find((item) => !item.value);
    }
    if (!select) {
      const addButton = purchaseForm.querySelector('[data-add-row="purchase"]');
      addButton?.click();
      select = purchaseForm.querySelector("#purchase-rows .line-row:last-child .part-select");
    }
    if (select) {
      select.value = String(part.id);
      const row = select.closest(".line-row");
      const qty = row?.querySelector('input[name="qty"]');
      const rate = row?.querySelector('input[name="rate"]');
      if (qty) qty.value = "1";
      if (rate) {
        rate.value = Number(part.purchase_price || 0).toFixed(2);
        rate.dataset.edited = "1";
      }
      updateRow(row);
      updateGrandTotal(purchaseForm);
      qty?.focus();
    }
  }

  function validateNameInput(input) {
    const value = input.value.trim();
    if (!value) {
      input.setCustomValidity(input.required ? "This field is required." : "");
      return;
    }
    const person = input.hasAttribute("data-person-name");
    const valid = person
      ? /^[\p{L}\p{M} .'-]+$/u.test(value)
      : /^[\p{L}\p{M}\p{N} .,&'()\/+\-]+$/u.test(value);
    input.setCustomValidity(valid ? "" : (person
      ? "Use letters, spaces, dots, apostrophes or hyphens only."
      : "Use letters, numbers, spaces and simple punctuation only."));
  }

  document.addEventListener("click", (event) => {
    const add = event.target.closest("[data-add-row]");
    if (add) {
      const kind = add.dataset.addRow;
      const template = document.getElementById(`${kind}-row-template`);
      const target = document.getElementById(kind === "purchase" ? "purchase-rows" : kind === "sale" ? "sale-rows" : kind === "service-part" ? "service-part-rows" : "labour-rows");
      if (template && target) {
        target.appendChild(template.content.cloneNode(true));
        const row = target.lastElementChild;
        if (row) updateRow(row);
        const form = add.closest("form");
        if (form) updateGrandTotal(form);
      }
    }

    const remove = event.target.closest("[data-remove-row]");
    if (remove) {
      const row = remove.closest("tr");
      const body = row?.parentElement;
      if (!row || !body) return;
      if (body.children.length > 1) row.remove();
      else {
        row.querySelectorAll("input").forEach((input) => {
          if (input.type === "number") input.value = input.name.includes("qty") ? "1" : "0";
          else input.value = "";
          delete input.dataset.edited;
          input.setCustomValidity("");
        });
        const select = row.querySelector("select");
        if (select) select.value = "";
        const cell = row.querySelector(".available-cell");
        if (cell) cell.textContent = "—";
        updateRow(row);
      }
      const form = remove.closest("form");
      if (form) updateGrandTotal(form);
    }

    if (event.target.closest("[data-open-quick-part]")) openQuickPartModal();
    if (event.target.closest("[data-close-quick-part]")) closeQuickPartModal();

    const dismiss = event.target.closest("[data-dismiss]");
    if (dismiss) dismiss.closest(".flash")?.remove();

    const toggle = event.target.closest("[data-menu-toggle]");
    if (toggle) {
      const sidebar = document.getElementById("sidebar");
      sidebar?.classList.toggle("open");
      toggle.setAttribute("aria-expanded", sidebar?.classList.contains("open") ? "true" : "false");
    }
  });

  document.addEventListener("input", (event) => {
    const input = event.target;
    if (input.matches("[data-filter-select]")) {
      const target = document.querySelector(input.dataset.filterSelect);
      const q = input.value.trim().toLowerCase();
      target?.querySelectorAll(".part-select").forEach((select) => {
        [...select.options].forEach((opt) => {
          if (!opt.value || opt.value === "__create__" || opt.selected) {
            opt.hidden = false;
            return;
          }
          opt.hidden = Boolean(q) && !opt.textContent.toLowerCase().includes(q);
        });
      });
      return;
    }
    if (input.matches("[data-person-name], [data-label-field]")) validateNameInput(input);
    const form = input.closest("[data-line-form]");
    if (!form) return;
    const row = input.closest(".line-row");
    if (row) {
      if (input.matches('input[name$="rate"]')) input.dataset.edited = "1";
      updateRow(row);
    }
    updateGrandTotal(form);
  });

  document.addEventListener("change", (event) => {
    const input = event.target;
    if (input.matches("[data-person-name], [data-label-field]")) validateNameInput(input);
    if (input.matches(".part-select") && input.value === "__create__") {
      const select = input;
      select.value = "";
      openQuickPartModal(select);
      return;
    }
    const form = input.closest("[data-line-form]");
    if (!form) return;
    const row = input.closest(".line-row");
    if (row) {
      if (input.matches(".part-select")) {
        const rate = row.querySelector('input[name$="rate"]');
        if (rate) delete rate.dataset.edited;
      }
      updateRow(row);
    }
    updateGrandTotal(form);
  });

  document.addEventListener("blur", (event) => {
    if (event.target.matches("[data-vehicle-number]")) {
      event.target.value = event.target.value.toUpperCase().replace(/[\s-]/g, "");
    }
    if (event.target.matches('input[type="tel"]')) {
      event.target.value = event.target.value.trim().replace(/[\s()-]/g, "");
    }
  }, true);

  document.querySelectorAll("[data-line-form]").forEach((form) => {
    form.querySelectorAll(".line-row").forEach(updateRow);
    updateGrandTotal(form);
    form.addEventListener("submit", (event) => {
      if (!validateStock(form)) {
        event.preventDefault();
        return;
      }
      const confirmMsg = form.dataset.confirmEdit;
      if (confirmMsg && !window.confirm(confirmMsg)) {
        event.preventDefault();
      }
    });
  });

  const quickPartForm = document.getElementById("quick-part-form");
  if (quickPartForm) {
    quickPartForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const status = quickPartForm.querySelector("[data-quick-part-status]");
      const submit = quickPartForm.querySelector('button[type="submit"]');
      const payload = Object.fromEntries(new FormData(quickPartForm).entries());
      status.textContent = "Saving spare part…";
      status.className = "modal-status";
      submit.disabled = true;
      try {
        const response = await fetch(quickPartForm.dataset.url, {
          method: "POST",
          headers: { "Content-Type": "application/json", "Accept": "application/json" },
          body: JSON.stringify(payload),
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "Could not create this spare part.");
        addQuickPartToPurchase(result);
        quickPartForm.reset();
        closeQuickPartModal();
        const notice = document.createElement("div");
        notice.className = "flash success quick-create-success";
        notice.textContent = `${result.name} was added. Enter the received quantity and save the purchase.`;
        document.querySelector(".page-content")?.prepend(notice);
      } catch (error) {
        status.textContent = error.message || "Something went wrong. Please try again.";
        status.classList.add("error");
      } finally {
        submit.disabled = false;
      }
    });
  }

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeQuickPartModal();
  });

  // Native Windows Save As integration when running inside PyWebView
  function showDesktopSaveModal(result) {
    let modal = document.getElementById("desktop-save-modal");
    if (!modal) {
      modal = document.createElement("div");
      modal.id = "desktop-save-modal";
      modal.className = "modal-backdrop";
      modal.innerHTML = `
        <section class="modal-card" role="dialog" aria-modal="true" style="max-width:520px">
          <div class="modal-heading">
            <div>
              <p class="eyebrow">FILE SAVED</p>
              <h2 id="desktop-save-title">File saved successfully.</h2>
            </div>
            <button type="button" class="modal-close" data-close-save-modal aria-label="Close">×</button>
          </div>
          <p class="muted" style="margin:0 0 8px">Saved location:</p>
          <p id="desktop-save-path" style="background:#f5f8fd;border:1px solid #dce5f2;border-radius:8px;padding:10px 12px;font-family:monospace;font-size:11px;word-break:break-all;margin:0 0 16px"></p>
          <div class="form-actions">
            <button type="button" class="btn btn-outline" id="desktop-open-folder">Open Folder</button>
            <button type="button" class="btn btn-outline" id="desktop-open-file">Open File</button>
            <button type="button" class="btn btn-primary" data-close-save-modal>Close</button>
          </div>
        </section>`;
      document.body.appendChild(modal);
      modal.addEventListener("click", (e) => {
        if (e.target.closest("[data-close-save-modal]") || e.target === modal) modal.hidden = true;
      });
    }
    const label = result.kind === "pdf" ? "PDF file saved successfully." : "CSV file saved successfully.";
    modal.querySelector("#desktop-save-title").textContent = label;
    modal.querySelector("#desktop-save-path").textContent = result.saved_path;
    modal.querySelector("#desktop-open-file").onclick = () => window.pywebview.api.open_saved_file(result.saved_path);
    modal.querySelector("#desktop-open-folder").onclick = () => window.pywebview.api.open_saved_folder(result.saved_path);
    modal.hidden = false;
  }

  document.addEventListener("click", async (event) => {
    const link = event.target.closest("a[data-desktop-save]");
    if (!link) return;
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.save_export) return;
    event.preventDefault();
    const urlPath = link.getAttribute("href");
    const filename = link.dataset.filename || "export";
    const kind = link.dataset.kind || "csv";
    try {
      const res = await window.pywebview.api.save_export(urlPath, filename, kind);
      if (res && res.ok) {
        showDesktopSaveModal(res);
      } else if (res && !res.cancelled && res.error) {
        window.alert(`Could not save file: ${res.error}`);
      }
    } catch (err) {
      window.alert(`Could not save file: ${err && err.message ? err.message : err}`);
    }
  });

  // UPI QR selector preview & auto-suggest on UPI payment mode
  document.querySelectorAll("[data-qr-selector-panel]").forEach((panel) => {
    const form = panel.closest("form");
    const select = panel.querySelector("[data-qr-select]");
    const img = panel.querySelector("[data-qr-preview-img]");
    const holder = panel.querySelector("[data-qr-preview-holder]");
    const note = panel.querySelector("[data-qr-preview-note]");
    const payMode = form?.querySelector('select[name="payment_mode"]');
    const defaultId = panel.dataset.qrDefaultId || "";

    function renderQrPreview() {
      if (!select) return;
      let opt = select.options[select.selectedIndex];
      if (opt && opt.value === "default" && defaultId) {
        const targetOpt = [...select.options].find((o) => o.value === defaultId);
        if (targetOpt) opt = targetOpt;
      }
      const previewUrl = opt?.dataset.preview || "";
      const holderName = opt?.dataset.holder || "";
      const upiId = opt?.dataset.upi || "";
      if (previewUrl && img) {
        img.src = previewUrl;
        img.hidden = false;
      } else if (img) {
        img.hidden = true;
        img.src = "";
      }
      if (holder) holder.textContent = holderName ? `Payee: ${holderName}${upiId ? ` (${upiId})` : ""}` : "No QR selected";
      if (note) {
        note.textContent = holderName
          ? "Static QR: customer must verify or enter the exact bill amount in their UPI app."
          : "When payment mode is UPI, select a QR or use the category default.";
      }
    }

    if (payMode && select) {
      payMode.addEventListener("change", () => {
        if (payMode.value === "UPI" && select.value === "none" && defaultId) {
          select.value = "default";
        } else if (payMode.value !== "UPI" && select.value === "default") {
          select.value = "none";
        }
        renderQrPreview();
      });
    }
    select?.addEventListener("change", renderQrPreview);
    renderQrPreview();
  });

  // Shared numeric input handler: every number input increments/decrements by exactly 1
  // while preserving manual decimal entry and respecting min/max constraints.
  function stepNumericInputByOne(input, delta) {
    if (!input || input.disabled || input.readOnly) return;
    const raw = String(input.value || "").trim();
    const current = raw === "" ? 0 : Number(raw);
    const base = Number.isFinite(current) ? current : 0;
    let next = base + delta;
    const minAttr = input.getAttribute("min");
    const maxAttr = input.getAttribute("max");
    if (minAttr !== null && minAttr !== "") {
      const minVal = Number(minAttr);
      if (Number.isFinite(minVal) && next < minVal) next = minVal;
    }
    if (maxAttr !== null && maxAttr !== "") {
      const maxVal = Number(maxAttr);
      if (Number.isFinite(maxVal) && next > maxVal) next = maxVal;
    }
    // Avoid IEEE-754 trailing noise while keeping existing decimal places
    const decimals = (raw.split(".")[1] || "").length;
    input.value = decimals > 0 ? next.toFixed(Math.min(decimals, 4)) : String(Math.round(next));
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  document.addEventListener("keydown", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLInputElement) || target.type !== "number") return;
    if (event.key === "ArrowUp") {
      event.preventDefault();
      stepNumericInputByOne(target, 1);
    } else if (event.key === "ArrowDown") {
      event.preventDefault();
      stepNumericInputByOne(target, -1);
    }
  });

  // Global form validation error highlighting, inline messages, scroll/focus, and auto-clear
  function resolveErrorElement(err) {
    if (!err) return null;
    let scope = document;
    if (err.row_index !== null && err.row_index !== undefined && err.row_index !== "") {
      const idx = Number(err.row_index);
      let selector = "tbody tr.line-row";
      if (err.row_group === "labour") selector = "#labour-rows tr";
      else if (err.row_group === "purchase") selector = "#purchase-rows tr";
      else if (err.row_group === "part") selector = "#sale-rows tr, #service-part-rows tr";
      const rows = document.querySelectorAll(selector);
      if (rows[idx]) scope = rows[idx];
    }
    if (err.field) {
      const el = scope.querySelector(`[name="${CSS.escape(err.field)}"]`);
      if (el) return { el, row: scope !== document ? scope : el.closest("tr") };
    }
    if (scope !== document) {
      const fallback = scope.querySelector("select, input");
      return { el: fallback, row: scope };
    }
    return null;
  }

  function applyServerValidationErrors() {
    const dataEl = document.getElementById("form-validation-errors-data");
    if (!dataEl) return;
    let errors = [];
    try {
      errors = JSON.parse(dataEl.textContent || "[]");
    } catch (_e) {
      return;
    }
    if (!Array.isArray(errors) || !errors.length) return;

    let firstTarget = null;
    errors.forEach((err) => {
      const resolved = resolveErrorElement(err);
      if (!resolved || !resolved.el) return;
      const { el, row } = resolved;
      el.classList.add("field-invalid");
      el.setAttribute("aria-invalid", "true");
      if (row) row.classList.add("row-invalid");

      const host = el.closest("label") || el.parentElement;
      if (host && !host.querySelector(`.field-error-msg[data-for="${el.name}"]`)) {
        const msgEl = document.createElement("span");
        msgEl.className = "field-error-msg";
        msgEl.dataset.for = el.name || "";
        msgEl.textContent = err.message;
        if (err.action_url) {
          const link = document.createElement("a");
          link.href = err.action_url;
          link.target = "_blank";
          link.rel = "noopener";
          link.className = "validation-action-link";
          link.textContent = `${err.action_label || "Edit Item GST Settings"} ↗`;
          msgEl.appendChild(document.createTextNode(" "));
          msgEl.appendChild(link);
        }
        host.appendChild(msgEl);
      }
      if (!firstTarget) firstTarget = el;
    });

    if (firstTarget) {
      const detailsParent = firstTarget.closest("details");
      if (detailsParent) detailsParent.open = true;
      firstTarget.scrollIntoView({ behavior: "smooth", block: "center" });
      try { firstTarget.focus({ preventScroll: true }); } catch (_e) {}
    }

    document.querySelectorAll(".validation-jump-link").forEach((link) => {
      link.addEventListener("click", (e) => {
        e.preventDefault();
        const resolved = resolveErrorElement({
          field: link.dataset.focusField || "",
          row_group: link.dataset.rowGroup || "",
          row_index: link.dataset.rowIndex !== "" ? Number(link.dataset.rowIndex) : null,
        });
        if (resolved && resolved.el) {
          const detailsParent = resolved.el.closest("details");
          if (detailsParent) detailsParent.open = true;
          resolved.el.scrollIntoView({ behavior: "smooth", block: "center" });
          try { resolved.el.focus({ preventScroll: true }); } catch (_e) {}
        }
      });
    });

    document.addEventListener("input", clearFieldErrorOnEdit);
    document.addEventListener("change", clearFieldErrorOnEdit);
    document.addEventListener("change", (ev) => {
      const t = ev.target;
      if (!(t instanceof HTMLSelectElement) || t.name !== "line_tax_treatment") return;
      const row = t.closest(".line-row");
      const form = t.closest("form[data-line-form]");
      if (row) updateRow(row);
      if (form) updateGrandTotal(form);
    });
  }

  function clearFieldErrorOnEdit(event) {
    const el = event.target;
    if (!(el instanceof HTMLElement) || !el.classList.contains("field-invalid")) return;
    el.classList.remove("field-invalid");
    el.removeAttribute("aria-invalid");
    const host = el.closest("label") || el.parentElement;
    host?.querySelector(`.field-error-msg[data-for="${el.getAttribute("name") || ""}"]`)?.remove();
    const row = el.closest("tr");
    if (row && !row.querySelector(".field-invalid")) row.classList.remove("row-invalid");
  }

  // Auto-populate customer name, address, and GSTIN when an existing customer's mobile is entered
  document.querySelectorAll('form[data-line-form] input[name="customer_phone"]').forEach((phoneInput) => {
    const lookupCustomer = async () => {
      const digits = (phoneInput.value || "").replace(/\D/g, "").replace(/^91(?=\d{10}$)/, "");
      if (digits.length !== 10) return;
      try {
        const res = await fetch(`/api/customers/lookup?phone=${encodeURIComponent(digits)}`);
        if (!res.ok) return;
        const data = await res.json();
        if (!data || !data.found) return;
        const form = phoneInput.closest("form");
        if (!form) return;
        const nameEl = form.querySelector('input[name="customer_name"]');
        const addrEl = form.querySelector('input[name="customer_address"], textarea[name="customer_address"]');
        const gstinEl = form.querySelector('input[name="customer_gstin"]');
        if (nameEl && !nameEl.value.trim() && data.name) nameEl.value = data.name;
        if (addrEl && !addrEl.value.trim() && data.address) addrEl.value = data.address;
        if (gstinEl && !gstinEl.value.trim() && data.gstin) gstinEl.value = data.gstin;
      } catch (_err) {
        // Ignore network errors during optional autofill
      }
    };
    phoneInput.addEventListener("blur", lookupCustomer);
  });

  // Trigger recalculation on restored forms so totals match preserved line items
  if (typeof recalcForm === "function") {
    document.querySelectorAll("form[data-line-form]").forEach((f) => recalcForm(f));
  }
  applyServerValidationErrors();
})();
