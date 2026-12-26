(() => {
  'use strict';

  const form = document.getElementById('gv-stock-adjustment-form');
  if (!form || form.dataset.ready === 'true') return;
  form.dataset.ready = 'true';

  const $ = (selector, root = document) => root.querySelector(selector);
  const tbody = $('#gv-adjustment-rows');
  const template = $('#gv-adjustment-row-template');
  const addButton = $('#gv-adjustment-add-row');
  const submitButton = $('#gv-adjustment-submit');
  const message = $('#gv-adjustment-message');
  const historyBody = $('#gv-adjustment-history');
  const dateInput = $('#gv-adjustment-date');

  let products = [];
  let warehouses = [];

  const normalize = value => String(value ?? '')
    .replace(/[۰-۹٠-٩]/g, ch => {
      const fa = '۰۱۲۳۴۵۶۷۸۹';
      const ar = '٠١٢٣٤٥٦٧٨٩';
      const i = fa.indexOf(ch);
      return String(i >= 0 ? i : ar.indexOf(ch));
    })
    .replace(/٫/g, '.')
    .replace(/[٬,،\s]/g, '')
    .trim();

  const numeric = value => {
    if (normalize(value) === '') return null;
    const result = Number(normalize(value));
    return Number.isFinite(result) ? result : null;
  };

  const formatNumber = value => new Intl.NumberFormat('fa-IR', {
    maximumFractionDigits: 9
  }).format(Number.isFinite(Number(value)) ? Number(value) : 0);

  const roundRial = value => {
    const n = Number(value) || 0;
    return Math.sign(n) * Math.floor(Math.abs(n) / 1000 + 0.5) * 1000;
  };

  const formatMoney = value => new Intl.NumberFormat('fa-IR', {
    maximumFractionDigits: 0
  }).format(roundRial(value));

  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, ch => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  })[ch]);

  function showMessage(text, isError = false) {
    message.textContent = text;
    message.className = isError
      ? 'gv-accounting-message error'
      : 'gv-accounting-message success';
  }

  function selectedProduct(row) {
    const id = $('[data-field="product"]', row).value;
    return products.find(item => String(item.id) === id) || null;
  }

  function selectedUnit(row) {
    return $('[data-field="unit"]', row).selectedOptions[0] || null;
  }

  function refreshDifference(row) {
    const product = selectedProduct(row);
    const warehouse = $('[data-field="warehouse"]', row).value;
    const unit = selectedUnit(row);
    const currentBox = $('[data-current-stock]', row);
    const differenceBox = $('[data-difference]', row);
    const countInput = $('[data-field="counted"]', row);
    const costInput = $('[data-field="unit-cost"]', row);

    if (!product || !unit) {
      currentBox.textContent = '—';
      differenceBox.textContent = '—';
      costInput.disabled = true;
      row.dataset.diffBase = '';
      return;
    }

    const factor = Number(unit.dataset.factor || '1');
    const baseStock = Number(product.balances?.[warehouse] || 0);

    if (!(factor > 0) || !Number.isFinite(baseStock)) {
      currentBox.textContent = 'نامعتبر';
      differenceBox.textContent = 'نامعتبر';
      costInput.disabled = true;
      row.dataset.diffBase = '';
      return;
    }

    const systemStock = baseStock / factor;
    currentBox.textContent = formatNumber(systemStock);

    const entered = countInput.value.trim();
    if (entered === '') {
      differenceBox.textContent = '—';
      differenceBox.style.color = '';
      costInput.disabled = true;
      row.dataset.diffBase = '';
      return;
    }

    const counted = numeric(entered);
    if (counted === null || counted < 0) {
      differenceBox.textContent = 'عدد نامعتبر';
      differenceBox.style.color = '#a32626';
      costInput.disabled = true;
      row.dataset.diffBase = '';
      return;
    }

    const difference = counted - systemStock;
    const baseDifference = difference * factor;
    row.dataset.diffBase = String(baseDifference);

    differenceBox.textContent =
      (difference > 0 ? '+' : '') + formatNumber(difference);
    differenceBox.style.color = difference > 0
      ? '#267342'
      : difference < 0 ? '#a32626' : '';

    costInput.disabled = !(baseDifference > 0.000000001);
  }

  function fillUnits(row, product) {
    const select = $('[data-field="unit"]', row);
    select.replaceChildren();

    const options = Array.isArray(product?.unit_options)
      ? product.unit_options
      : [];

    options.forEach(unit => {
      const option = document.createElement('option');
      option.value = unit.code;
      option.textContent = unit.name;
      option.dataset.name = unit.name;
      option.dataset.factor = String(unit.factor_to_base || '1');
      option.dataset.base = unit.is_base ? 'true' : 'false';
      select.appendChild(option);
    });

    const base = options.find(item => item.is_base) || options[0];
    if (base) select.value = base.code;
    select.disabled = !base;
    refreshDifference(row);
  }

  function addRow() {
    if (tbody.children.length >= 200) {
      showMessage('حداکثر ۲۰۰ ردیف در هر انبارگردانی مجاز است.', true);
      return;
    }

    const row = template.content.firstElementChild.cloneNode(true);
    const productSelect = $('[data-field="product"]', row);
    const warehouseSelect = $('[data-field="warehouse"]', row);
    const unitSelect = $('[data-field="unit"]', row);
    const currentWarehouse =
      $('#gv-warehouse-actions')?.dataset.code || 'main';

    products.forEach(product => {
      const option = document.createElement('option');
      option.value = String(product.id);
      option.textContent = product.name;
      productSelect.appendChild(option);
    });

    warehouses.forEach(warehouse => {
      const option = document.createElement('option');
      option.value = warehouse.code;
      option.textContent = warehouse.name;
      warehouseSelect.appendChild(option);
    });

    warehouseSelect.value = warehouses.some(
      item => item.code === currentWarehouse
    ) ? currentWarehouse : (warehouses[0]?.code || '');

    productSelect.addEventListener('change', () => {
      $('[data-field="counted"]', row).value = '';
      $('[data-field="unit-cost"]', row).value = '';
      fillUnits(row, selectedProduct(row));
    });

    warehouseSelect.addEventListener('change', () => refreshDifference(row));
    unitSelect.addEventListener('change', () => {
      const oldFactor = Number(row.dataset.factor || '1');
      const newFactor = Number(selectedUnit(row)?.dataset.factor || '1');

      if (oldFactor > 0 && newFactor > 0 && oldFactor !== newFactor) {
        const count = $('[data-field="counted"]', row);
        const cost = $('[data-field="unit-cost"]', row);
        const countValue = numeric(count.value);
        const costValue = numeric(cost.value);

        if (countValue !== null) {
          count.value = String(countValue * oldFactor / newFactor);
        }
        if (costValue !== null) {
          cost.value = String(roundRial(costValue * newFactor / oldFactor));
        }
      }

      row.dataset.factor = String(newFactor);
      refreshDifference(row);
    });

    const costInput = $('[data-field="unit-cost"]', row);
    costInput.addEventListener('blur', () => {
      const value = numeric(costInput.value);
      if (value !== null) costInput.value = String(roundRial(value));
    });

    $('[data-field="counted"]', row).addEventListener(
      'input', () => refreshDifference(row)
    );

    $('[data-remove-row]', row).addEventListener('click', () => row.remove());

    tbody.appendChild(row);
    row.dataset.factor = '1';
    productSelect.focus();
    refreshDifference(row);

    productSelect.addEventListener('change', () => {
      row.dataset.factor = String(selectedUnit(row)?.dataset.factor || '1');
    });
  }

  addButton.addEventListener('click', addRow);

  async function loadInventoryData(resetRows = false) {
    const response = await fetch('/finance/api/products', {
      credentials: 'same-origin',
      cache: 'no-store'
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || 'دریافت کالاها ناموفق بود.');

    products = data.products || [];
    warehouses = data.warehouses || [];

    if (!warehouses.length) throw new Error('انبار فعالی وجود ندارد.');
    if (resetRows || tbody.children.length === 0) {
      tbody.replaceChildren();
      addRow();
    }
  }

  async function loadHistory() {
    const response = await fetch('/finance/api/stock-adjustments', {
      credentials: 'same-origin',
      cache: 'no-store'
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || 'دریافت سوابق تعدیل ناموفق بود.');

    const docs = data.documents || [];
    if (!docs.length) {
      historyBody.innerHTML =
        '<tr><td colspan="6" class="gv-finance-empty">هنوز تعدیلی ثبت نشده است.</td></tr>';
      return;
    }

    historyBody.innerHTML = docs.map(doc => {
      const lines = (doc.lines || []).map(line => `
        <tr>
          <td>${escapeHtml(line.product_name)}</td>
          <td>${escapeHtml(line.warehouse)}</td>
          <td>${escapeHtml(formatNumber(line.system_before_base))}</td>
          <td>${escapeHtml(formatNumber(line.counted_quantity))} ${escapeHtml(line.unit)}</td>
          <td>${escapeHtml(formatNumber(line.delta_base))}</td>
          <td>${escapeHtml(formatMoney(line.base_unit_cost))}</td>
        </tr>
      `).join('');

      let displayDate = doc.document_date || '';
      try {
        if (typeof window.gvFormatJalaliDate === 'function') {
          displayDate = window.gvFormatJalaliDate(displayDate);
        }
      } catch (_) {}

      return `
        <tr>
          <td dir="ltr">${escapeHtml(doc.document_no)}</td>
          <td>${escapeHtml(displayDate)}</td>
          <td>${escapeHtml(doc.reason_label)}</td>
          <td>${(doc.lines || []).length.toLocaleString('fa-IR')}</td>
          <td>${escapeHtml(formatMoney(doc.total_amount))}</td>
          <td>
            <details>
              <summary>جزئیات سند</summary>
              <p>${escapeHtml(doc.description || '')}</p>
              <div class="gv-accounting-table-wrap">
                <table class="gv-accounting-table">
                  <thead><tr>
                    <th>کالا</th><th>انبار</th><th>مانده قبلی پایه</th>
                    <th>شمارش</th><th>اختلاف پایه</th><th>بهای واحد پایه</th>
                  </tr></thead>
                  <tbody>${lines}</tbody>
                </table>
              </div>
            </details>
          </td>
        </tr>
      `;
    }).join('');
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    message.textContent = '';

    const lines = [];
    const seen = new Set();

    for (const row of [...tbody.querySelectorAll('[data-stock-adjustment-row]')]) {
      const countText = $('[data-field="counted"]', row).value.trim();
      if (countText === '') continue;

      const product = selectedProduct(row);
      const warehouse = $('[data-field="warehouse"]', row).value;
      const unit = selectedUnit(row);
      const counted = numeric(countText);
      const factor = Number(unit?.dataset.factor || '1');

      if (!product || !warehouse || !unit) {
        showMessage('کالا، انبار و واحد همه ردیف‌های شمارش‌شده را انتخاب کن.', true);
        return;
      }

      if (counted === null || counted < 0 || !(factor > 0)) {
        showMessage(`موجودی شمارش‌شده «${product.name}» معتبر نیست.`, true);
        return;
      }

      const key = `${product.id}:${warehouse}`;
      if (seen.has(key)) {
        showMessage(`کالای «${product.name}» در این انبار تکراری است.`, true);
        return;
      }
      seen.add(key);

      const currentBase = Number(product.balances?.[warehouse] || 0);
      const differenceBase =
        Math.round((counted * factor - currentBase) * 1e9) / 1e9;

      const costText = $('[data-field="unit-cost"]', row).value.trim();
      let unitCost = null;

      if (differenceBase > 0) {
        unitCost = numeric(costText);
        if (unitCost !== null) unitCost = roundRial(unitCost);
        if (unitCost === null || unitCost < 0) {
          showMessage(`برای افزایش موجودی «${product.name}» بهای واحد ورود را وارد کن.`, true);
          $('[data-field="unit-cost"]', row).focus();
          return;
        }
      }

      lines.push({
        product_id: Number(product.id),
        warehouse,
        counted_quantity: normalize(countText),
        unit_code: unit.value,
        unit: unit.dataset.name || unit.textContent,
        unit_cost: unitCost === null ? null : String(unitCost)
      });
    }

    if (!lines.length) {
      showMessage('حداقل موجودی واقعی یک کالا را وارد کن.', true);
      return;
    }

    const changedCount = lines.filter(line => {
      const row = [...tbody.querySelectorAll('[data-stock-adjustment-row]')].find(
        item => $('[data-field="product"]', item).value === String(line.product_id) &&
          $('[data-field="warehouse"]', item).value === line.warehouse
      );
      return row && Math.abs(Number(row.dataset.diffBase || 0)) > 0.000000001;
    }).length;

    if (!changedCount) {
      showMessage('هیچ مغایرتی برای ثبت وجود ندارد.', true);
      return;
    }

    const documentDate = typeof window.gvGetISODate === 'function'
      ? window.gvGetISODate(dateInput)
      : dateInput.value;

    if (!documentDate) {
      showMessage('تاریخ انبارگردانی را وارد کن.', true);
      return;
    }

    const payload = {
      document_date: documentDate,
      reason: $('#gv-adjustment-reason').value,
      description: $('#gv-adjustment-description').value.trim(),
      lines
    };

    if (!window.confirm(
      `آیا انبارگردانی ${lines.length} ردیفی را بررسی و ثبت نهایی می‌کنی؟`
    )) return;

    submitButton.disabled = true;
    addButton.disabled = true;

    try {
      const response = await fetch('/finance/api/stock-adjustments', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload)
      });
      const result = await response.json().catch(() => ({}));

      if (!response.ok) {
        throw new Error(result.detail || 'ثبت تعدیل انجام نشد.');
      }

      showMessage(
        `${result.message} شماره سند: ${result.document.document_no}`
      );

      await loadInventoryData(true);
      await loadHistory();
      $('#gv-adjustment-description').value = '';

    } catch (error) {
      showMessage(error.message, true);
    } finally {
      submitButton.disabled = false;
      addButton.disabled = false;
    }
  });

  if (dateInput && !dateInput.dataset.isoValue) {
    const openingDate = $("#gv-opening-date");
    const openingISO = openingDate?.dataset.isoValue || "";
    if (openingISO) {
      dateInput.dataset.isoValue = openingISO;
      dateInput.value = window.gvFormatJalaliDate(openingISO);
    }
  }

  loadInventoryData()
    .then(loadHistory)
    .catch(error => showMessage(error.message, true));

})();
