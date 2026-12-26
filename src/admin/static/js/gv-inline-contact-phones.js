(() => {
  "use strict";

  const fa = "۰۱۲۳۴۵۶۷۸۹";
  const toFa = value => String(value ?? "").replace(/\d/g, d => fa[Number(d)]);

  function sync(widget) {
    const rows = [...widget.querySelectorAll("[data-phone-row]")];
    const hidden = widget.querySelector("[data-phone-json]");
    if (!hidden) return;

    if (rows.length && !rows.some(row => row.querySelector("[data-primary]").checked)) {
      rows[0].querySelector("[data-primary]").checked = true;
    }

    hidden.value = JSON.stringify(rows.map(row => ({
      id: row.dataset.phoneId || null,
      label: row.querySelector("[data-label]").value.trim(),
      phone: row.querySelector("[data-phone]").value.trim(),
      is_primary: row.querySelector("[data-primary]").checked
    })));
  }

  function addRow(widget, item = {}) {
    const rows = widget.querySelector("[data-phone-rows]");
    const row = document.createElement("div");
    row.dataset.phoneRow = "1";
    row.dataset.phoneId = item.id || "";
    row.className = "grid grid-cols-1 md:grid-cols-[1fr_1.4fr_auto_auto] gap-2 items-center rounded-xl border border-green-100 bg-white p-2";

    const label = document.createElement("input");
    label.dataset.label = "1";
    label.maxLength = 80;
    label.placeholder = "انتخاب یا تایپ عنوان...";
    label.value = (item.label && item.label !== "اصلی") ? item.label : "موبایل";
    label.className = "w-full rounded-lg border px-3 py-2";
    const labelList = document.createElement("datalist");
    labelList.id = "gv-phone-label-options-" + Math.random().toString(36).slice(2);
    ["موبایل", "موبایل ۱", "موبایل ۲", "فروشگاه", "فروشگاه ۱", "فروشگاه ۲", "دفتر", "واتساپ", "منزل", "سایر"].forEach(value => {
      const option = document.createElement("option");
      option.value = value;
      labelList.appendChild(option);
    });
    label.setAttribute("list", labelList.id);

    const phone = document.createElement("input");
    phone.dataset.phone = "1";
    phone.type = "tel";
    phone.inputMode = "numeric";
    phone.dir = "ltr";
    phone.maxLength = 40;
    phone.placeholder = "شماره تماس";
    phone.value = toFa(item.phone || "");
    phone.className = "w-full rounded-lg border px-3 py-2 text-right";

    const primaryLabel = document.createElement("label");
    primaryLabel.className = "flex items-center gap-2 text-sm whitespace-nowrap";
    const primary = document.createElement("input");
    primary.type = "radio";
    primary.dataset.primary = "1";
    primary.name = widget.dataset.phoneGroup || (widget.dataset.phoneGroup = "gv-phone-primary-" + Math.random().toString(36).slice(2));
    primary.checked = Boolean(item.is_primary);
    primaryLabel.append(primary, document.createTextNode("اصلی"));

    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "حذف";
    remove.className = "rounded-lg border border-red-200 px-3 py-2 text-sm text-red-700";
    remove.addEventListener("click", () => {
      row.remove();
      sync(widget);
    });

    [label, phone].forEach(input => input.addEventListener("input", () => {
      if (input === phone) input.value = toFa(input.value);
      sync(widget);
    }));
    primary.addEventListener("change", () => sync(widget));

    row.append(label, labelList, phone, primaryLabel, remove);
    rows.appendChild(row);
    sync(widget);
  }

  window.gvLoadInlinePhoneWidget = (widget, items) => {
    if (!widget) return;
    widget.querySelector("[data-phone-rows]").replaceChildren();
    if (Array.isArray(items) && items.length) {
      items.forEach(item => addRow(widget, item));
    } else {
      addRow(widget);
    }
    sync(widget);
  };

  document.querySelectorAll("[data-inline-phone-widget]").forEach(widget => {
    if (widget.dataset.phoneWidgetReady) return;
    widget.dataset.phoneWidgetReady = "1";

    widget.querySelector("[data-phone-add]")?.addEventListener("click", () => {
      addRow(widget);
    });

    addRow(widget);
  });

  console.info("[GreenVita] Inline contact phone widgets ready.");
})();
