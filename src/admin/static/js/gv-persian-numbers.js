(() => {
  'use strict';

  if (window.__gvPersianNumbersV1) return;
  window.__gvPersianNumbersV1 = true;

  const FA = '۰۱۲۳۴۵۶۷۸۹';
  const AR = '٠١٢٣٤٥٦٧٨٩';

  const FIELD_HINT =
    /(?:qty|quantity|amount|price|cost|stock|minimum|min_stock|discount|vat|tax|total|debit|credit|balance|phone|mobile|tel|date|number|percent|count|rate|unit_price|unit_cost|manualphone|(^|[_-])no($|[_-])|قیمت|بها|مبلغ|تعداد|موجودی|تخفیف|مالیات|بدهکار|بستانکار|تلفن|موبایل|تاریخ|شماره|درصد|مقدار|هزینه|address|addr|postal|postal_code|zip_code|street|آدرس|نشانی|کدپستی)/i;

  const MONEY_HINT =
    /(?:price|amount|cost|total|discount|tax|vat|debit|credit|balance|payable|fee|money|unit_price|unit_cost|قیمت|بها|مبلغ|جمع|تخفیف|مالیات|هزینه|بدهکار|بستانکار)/i;

  const SCI = /[+-]?(?:\d+(?:\.\d*)?|\.\d+)[eE][+-]?\d+/g;

  function toAscii(value) {
    return String(value ?? '').replace(/[۰-۹٠-٩]/g, ch => {
      const fa = FA.indexOf(ch);
      return String(fa >= 0 ? fa : AR.indexOf(ch));
    });
  }

  function toPersian(value) {
    return String(value ?? '').replace(/\d/g, d => FA[Number(d)]);
  }

  function expandScientific(value) {
    const raw = toAscii(value)
      .replace(/[٬,،\u00a0\s]/g, '')
      .replace(/٫/g, '.');

    return raw.replace(
      /^([+-]?)(\d+)(?:\.(\d*))?[eE]([+-]?\d+)$/,
      (all, sign, integer, fraction, exponentText) => {
        const exponent = Number(exponentText);
        if (!Number.isSafeInteger(exponent) || Math.abs(exponent) > 1000) {
          return all;
        }

        const digits = integer + (fraction || '');
        const point = integer.length + exponent;

        if (point <= 0) {
          return sign + '0.' + '0'.repeat(-point) + digits;
        }
        if (point >= digits.length) {
          return sign + digits + '0'.repeat(point - digits.length);
        }

        return sign + digits.slice(0, point) + '.' + digits.slice(point);
      }
    );
  }

  function asciiForHandler(value) {
    return expandScientific(value)
      .replace(/[٬,،\u00a0\s]/g, '')
      .replace(/٫/g, '.');
  }

  function fieldMeta(el) {
    const label = el.closest('label')?.textContent || '';
    const linkedLabel = el.id
      ? [...document.querySelectorAll('label[for]')]
          .find(item => item.htmlFor === el.id)?.textContent || ''
      : '';

    return [
      el.id,
      el.name,
      el.className,
      el.placeholder,
      el.getAttribute('aria-label'),
      el.dataset?.k,
      label,
      linkedLabel
    ].join(' ');
  }

  function isNumericField(el) {
    if (!el || !['INPUT', 'TEXTAREA'].includes(el.tagName)) return false;

    const type = (el.type || '').toLowerCase();

    if (['hidden', 'password', 'file', 'checkbox', 'radio',
         'button', 'submit', 'reset', 'color'].includes(type)) {
      return false;
    }

    const meta = fieldMeta(el);
    if (/(?:address|addr|street|آدرس|نشانی)/i.test(meta)) return false;

    if (el.hasAttribute('data-gv-jalali-date')) return true;

    const mode = (el.getAttribute('inputmode') || '').toLowerCase();
    if (['numeric', 'decimal', 'tel'].includes(mode)) return true;

    const dataKey = String(el.dataset?.k || '').toLowerCase();
    if (['q', 'p', 'qty', 'quantity', 'price'].includes(dataKey)) return true;

    if (el.dataset?.gvOriginalNumberType === 'number') return true;
    if (FIELD_HINT.test(meta)) return true;

    const value = String(el.value ?? '').trim();
    return !!value && /^[+\-]?[0-9۰-۹٠-٩][0-9۰-۹٠-٩٬,،٫.\s/:eE+\-]*$/.test(value);
  }

  function isMoneyField(el) {
    const dataKey = String(el.dataset?.k || '').toLowerCase();
    return ['p', 'price', 'unit_price'].includes(dataKey) ||
      MONEY_HINT.test(fieldMeta(el));
  }

  function groupMoney(value) {
    const raw = asciiForHandler(value);
    const match = raw.match(/^([+-]?)(\d*)(?:\.(\d*))?$/);

    if (!match) return raw;

    const sign = match[1];
    const integer = match[2] || '';
    const fraction = match[3];

    const grouped = integer.replace(/\B(?=(\d{3})+(?!\d))/g, '٬');
    return sign + grouped +
      (fraction !== undefined ? '.' + fraction : '');
  }

  function formattedInputValue(el) {
    const raw = asciiForHandler(el.value);
    return toPersian(isMoneyField(el) ? groupMoney(raw) : raw);
  }

  function caretUnitCount(value) {
    return (toAscii(value).replace(/٫/g, '.').match(/[0-9.]/g) || []).length;
  }

  function moveCaret(el, count) {
    if (typeof el.setSelectionRange !== 'function') return;

    let position = 0;
    let seen = 0;

    while (position < el.value.length && seen < count) {
      if (/[0-9۰-۹٠-٩.٫]/.test(el.value[position])) seen++;
      position++;
    }

    try {
      el.setSelectionRange(position, position);
    } catch (_) {}
  }

  function prepareInput(el) {
    if (el.type === 'number') {
      const step = el.getAttribute('step');
      el.dataset.gvOriginalNumberType = 'number';
      el.type = 'text';
      el.inputMode = step && step !== '1' ? 'decimal' : 'numeric';
    }

    if (!isNumericField(el)) return;

    ['placeholder', 'title', 'aria-label'].forEach(attr => {
      const value = el.getAttribute(attr);
      if (value) {
        const localized = toPersian(value);
        if (localized !== value) el.setAttribute(attr, localized);
      }
    });

    const formatted = formattedInputValue(el);
    if (el.value !== formatted) el.value = formatted;
  }

  function normalizeInputs(root = document) {
    const fields = [
      ...(root.matches?.('input,textarea') ? [root] : []),
      ...root.querySelectorAll('input,textarea')
    ].filter(isNumericField);

    fields.forEach(el => {
      el.value = asciiForHandler(el.value);
    });
  }

  function restoreInputs(root = document) {
    const fields = [
      ...(root.matches?.('input,textarea') ? [root] : []),
      ...root.querySelectorAll('input,textarea')
    ].filter(isNumericField);

    fields.forEach(el => {
      prepareInput(el);
    });
  }

  function localizeTextNode(node) {
    const parent = node.parentElement;
    if (!parent || parent.closest(
      'script,style,code,pre,textarea,[contenteditable="true"],[dir="ltr"],[translate="no"]'
    )) return;

    let value = node.nodeValue;
    value = value.replace(SCI, match => expandScientific(match));
    value = toPersian(value);

    if (value !== node.nodeValue) node.nodeValue = value;
  }

  function localizeText(root = document.body) {
    if (!root) return;

    if (root.nodeType === Node.TEXT_NODE) {
      localizeTextNode(root);
      return;
    }

    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let node;

    while ((node = walker.nextNode())) {
      localizeTextNode(node);
    }
  }

  function processTree(root) {
    if (!root) return;

    if (root.nodeType === Node.ELEMENT_NODE) {
      if (root.matches?.('input,textarea')) prepareInput(root);
      root.querySelectorAll?.('input,textarea').forEach(prepareInput);
    }

    localizeText(root);
  }

  // Initial values and visible text.
  processTree(document.body);

  // Let existing page handlers receive ASCII values, then restore Persian display.
  document.addEventListener('input', event => {
    const el = event.target;
    if (!isNumericField(el)) return;

    const before = el.selectionStart ?? el.value.length;
    const caretUnitsBefore = caretUnitCount(el.value.slice(0, before));

    el.value = asciiForHandler(el.value);
    moveCaret(el, caretUnitsBefore);

    queueMicrotask(() => {
      if (!el.isConnected) return;
      const currentCursor = el.selectionStart ?? el.value.length;
      const caretUnitsAfter = caretUnitCount(el.value.slice(0, currentCursor));
      el.value = formattedInputValue(el);
      moveCaret(el, caretUnitsAfter);
    });
  }, true);

  document.addEventListener('change', event => {
    const el = event.target;
    if (!isNumericField(el)) return;

    el.value = asciiForHandler(el.value);
    queueMicrotask(() => {
      if (el.isConnected) prepareInput(el);
    });
  }, true);

  document.addEventListener('focusin', event => {
    if (isNumericField(event.target)) prepareInput(event.target);
  }, true);

  // Before save/submit actions, expose standard numeric strings to existing handlers.
  const ACTION =
    /submit|save|final|post|add|apply|search|ثبت|ذخیره|نهایی|ارسال|پرداخت|افزودن|اعمال|جستجو|تأیید|تایید|صدور|برگشت|حذف/i;

  document.addEventListener('click', event => {
    const button = event.target.closest(
      'button,input[type="submit"],[role="button"]'
    );
    if (!button) return;

    const description = [
      button.id,
      button.className,
      button.innerText,
      button.value,
      button.getAttribute('aria-label')
    ].join(' ');

    if (button.type !== 'submit' && !ACTION.test(description)) return;

    normalizeInputs(document);
    setTimeout(() => restoreInputs(document), 0);
  }, true);

  document.addEventListener('submit', event => {
    normalizeInputs(event.target);
    setTimeout(() => restoreInputs(event.target), 0);
  }, true);

  // Handle dynamically added rows, dialogs, tables and fields.
  const observer = new MutationObserver(records => {
    for (const record of records) {
      if (record.type === 'characterData') {
        localizeTextNode(record.target);
        continue;
      }

      if (record.type === 'attributes') {
        const target = record.target;
        if (target.matches?.('input,textarea')) prepareInput(target);
        continue;
      }

      record.addedNodes.forEach(processTree);
    }
  });

  observer.observe(document.body, {
    subtree: true,
    childList: true,
    characterData: true,
    attributes: true,
    attributeFilter: ['value', 'placeholder', 'title', 'aria-label']
  });

  console.info('[GreenVita] Persian numerals enabled.');
})();
