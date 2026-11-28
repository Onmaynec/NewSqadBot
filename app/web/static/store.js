"use strict";

/* v2.3 seller storefront. No third-party scripts, no HTML from product titles. */
(() => {
  const api = (path, opts) => window.portalAPI(path, opts);
  const el = (tag, cls = "", value) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (value !== undefined) node.textContent = String(value);
    return node;
  };
  const add = (parent, ...children) => { parent.append(...children); return parent; };
  const card = (name, sub = "") => add(el("article", "staff-card"),
    el("h3", "", name), el("p", "portal-muted", sub));
  const row = (name, sub = "") => add(el("div", "staff-row"),
    add(el("div", "staff-row-text"), el("strong", "", name), el("small", "", sub)));
  const group = () => el("div", "portal-stack");
  const form = (...nodes) => add(el("div", "staff-form"), ...nodes);
  const button = (label, onClick, variant = "secondary") => {
    const node = el("button", "button " + variant, label);
    node.type = "button"; node.addEventListener("click", onClick); return node;
  };
  const input = (label, value = "", type = "text", max = 100) => {
    const node = el("input", "portal-input");
    node.type = type; node.value = String(value);
    node.maxLength = max; node.placeholder = label; node.setAttribute("aria-label", label);
    return node;
  };
  const textarea = (label, value = "", max = 600) => {
    const node = el("textarea", "portal-textarea");
    node.rows = 3; node.value = String(value); node.maxLength = max;
    node.placeholder = label; node.setAttribute("aria-label", label);
    return node;
  };
  const select = (label, choices, selected) => {
    const node = el("select", "portal-select");
    node.setAttribute("aria-label", label);
    for (const [value, title] of choices) {
      const option = el("option", "", title);
      option.value = value; node.append(option);
    }
    if (selected !== undefined) node.value = String(selected);
    return node;
  };
  const notify = message => window.portalToast(message);
  const fail = err => {if(!window.ObsidianUI.isAbort(err))window.portalToast(err.message || "Операция не выполнена", true);};
  const UI=window.ObsidianUI;
  const track=UI.track, changed=UI.hasDraft;
  const saved = nodes => UI.saved(UI.snapshot(nodes));
  const refresh = () => window.portalReload();
  const currencies = [["RUB", "RUB · ₽"], ["EUR", "EUR · €"], ["USD", "USD · $"]];
  const types = [["digital", "Цифровой товар"], ["nitro_gift", "Подарок Nitro"],
    ["server_boost", "Буст сервера"], ["service", "Услуга"], ["other", "Другое"]];
  const statuses = [["", "Все статусы"], ["awaiting_payment", "Ожидает оплаты"],
    ["payment_reported", "Покупатель сообщил об оплате"], ["processing", "Выполняется"],
    ["completed", "Выполнен"], ["cancelled", "Отменён"]];
  const captions = Object.fromEntries(statuses);
  const money = (value, code) => (Math.floor(value / 100)).toLocaleString("ru-RU") +
    "," + String(value % 100).padStart(2, "0") + " " + code;
  const priceMinor = value => {
    if (!/^\d{1,7}([.,]\d{1,2})?$/.test(value)) throw new Error("Цена: например 399 или 399.50");
    const [major, fractional = ""] = value.replace(",", ".").split(".");
    const minor = Number(major) * 100 + Number(fractional.padEnd(2, "0"));
    if (minor < 1 || minor > 999999999) throw new Error("Цена вне диапазона.");
    return minor;
  };
  const priceText = minor => (Math.floor(minor / 100)) + "." + String(minor % 100).padStart(2, "0");

  async function ask(question) {
    return new Promise(resolve => {
      const overlay = el("div", "portal-modal-overlay");
      const dialog = el("section", "portal-modal");
      dialog.setAttribute("role", "dialog"); dialog.setAttribute("aria-modal", "true");
      const yes = button("Подтвердить", () => done(true), "primary");
      const no = button("Отмена", () => done(false));
      dialog.append(el("h2", "", question), form(no, yes));
      overlay.append(dialog);
      let cleanup = () => overlay.remove();
      function done(value) { cleanup(); resolve(value); }
      if (window.ObsidianDialog) cleanup = window.ObsidianDialog.mount(
        overlay, dialog, () => done(false), no);
      else { document.body.append(overlay); no.focus(); }
    });
  }

  async function productSection() {
    const section = card("Каталог товаров", "Отдельный от NS Coins магазин. Цены вводятся в реальной валюте; оплата вручную.");
    const products = await api("/api/v1/store/products");
    const sku = input("Артикул, например nitro_1m", "", "text", 40);
    const name = input("Название товара", "", "text", 90);
    const description = textarea("Описание и условия", "", 600);
    const category = select("Категория", types, "digital");
    const subcategory = input("Подкатегория", "", "text", 60);
    const variant = input("Вариант / комплектация", "", "text", 60);
    const image = input("HTTPS-ссылка на изображение", "", "url", 500);
    const fulfillment = input("Срок выполнения (часов, необязательно)", "", "number");
    const price = input("Цена (например 399.00)", "", "text", 12);
    const currency = select("Валюта", currencies, "RUB");
    const stock = input("Остаток (-1: под заказ)", "-1", "number");
    stock.min = "-1"; stock.max = "1000000";
    const visible = input("Показывать в каталоге", "", "checkbox");
    visible.checked = true;
    const position = input("Позиция в каталоге", "0", "number");
    position.min = "-999"; position.max = "999";
    const controls = [sku, name, description, category, subcategory, variant, image, fulfillment, price, currency, stock, position, visible];
    const save = button("Сохранить товар", async () => {
      const snapshot=UI.snapshot(controls);
      try {
        const amount = Number(stock.value), sortOrder = Number(position.value);
        if (!Number.isInteger(amount) || !Number.isInteger(sortOrder)) {
          throw new Error("Остаток и позиция должны быть целыми.");
        }
        const current = products.items.find(item => item.sku === sku.value.trim());
        await api("/api/v1/store/products", {method:"POST", body: {
          ...(current ? {expected_stock: current.stock} : {create_only: true}),
          sku:sku.value.trim(), title:name.value.trim(), description:description.value.trim(),
          category:category.value, price_minor:priceMinor(price.value.trim()),
          currency:currency.value, stock:amount === -1 ? null : amount,
          active:visible.checked, sort_order:sortOrder,
          subcategory:subcategory.value.trim(), variant:variant.value.trim(), image_url:image.value.trim(),
          fulfillment_hours:fulfillment.value === "" ? null : Number(fulfillment.value),
        }});
        notify("Товар сохранён");
        UI.saved(snapshot); if(section.isConnected)refresh();
      } catch (err) {fail(err);}
    }, "primary");
    section.append(form(track(sku), track(name), track(description), track(category),
      track(subcategory), track(variant), track(image), track(fulfillment),
      track(price), track(currency), track(stock), track(visible), track(position), save));
    const list = el("div", "staff-list");
    const selected = new Set();
    const catalogSearch = input("Поиск по каталогу");
    const catalogCategory = select("Категория каталога", [["", "Все категории"], ...types], "");
    const bulkAction = select("Массовое изменение", [["show", "Показать"], ["hide", "Скрыть"], ["category", "Категория / подкатегория"]], "show");
    const bulkCategory = select("Новая категория", types, "digital");
    const bulkSubcategory = input("Новая подкатегория", "", "text", 60);
    const bulk = button("Применить к выбранным", async () => {
      if (!selected.size) {fail(new Error("Отметьте товары.")); return;}
      if (!await ask("Изменить выбранные товары (" + selected.size + ")?")) return;
      try {
        const body = {skus:[...selected], ...(bulkAction.value === "category" ?
          {category:bulkCategory.value, subcategory:bulkSubcategory.value} : {active:bulkAction.value === "show"})};
        await api("/api/v1/store/products/bulk", {method:"POST", body}); refresh();
      } catch (err) {fail(err);}
    });
    section.append(form(catalogSearch, catalogCategory, bulkAction, bulkCategory, bulkSubcategory, bulk));
    const productEntries = [];
    for (const item of products.items) {
      const entry = row(item.title + " · " + item.sku,
        money(item.price_minor, item.currency) + " · " + (item.active ? "На витрине" : "Скрыт") +
        " · Остаток: " + (item.stock === null ? "Под заказ" : item.stock) +
        (item.subcategory ? " · " + item.subcategory : "") + (item.variant ? " · " + item.variant : "") +
        (item.fulfillment_hours ? " · " + item.fulfillment_hours + " ч" : ""));
      const checkbox = input("Выбрать " + item.sku, "", "checkbox");
      checkbox.addEventListener("change", () => checkbox.checked ? selected.add(item.sku) : selected.delete(item.sku));
      entry.prepend(checkbox);
      entry.append(button("Редактировать", async () => {
        if(!await window.portalConfirmDiscard())return;
        sku.value = item.sku; name.value = item.title; description.value = item.description;
        category.value = item.category; price.value = priceText(item.price_minor);
        currency.value = item.currency; stock.value = item.stock === null ? "-1" : item.stock;
        position.value = item.sort_order; visible.checked = item.active;
        subcategory.value = item.subcategory || ""; variant.value = item.variant || "";
        image.value = item.image_url || ""; fulfillment.value = item.fulfillment_hours ?? "";
        saved(controls); name.focus();
      }));
      entry.append(button(item.active ? "Скрыть" : "Показать", async () => {
        try {
          await api("/api/v1/store/products/bulk", {method:"POST", body:{
            skus:[item.sku], active:!item.active,
          }});
          refresh();
        } catch (err) {fail(err);}
      }));
      productEntries.push([item, entry]);
      list.append(entry);
    }
    if (!products.items.length) list.append(el("p", "portal-muted",
      "Каталог пуст. Создайте первый товар — например подарочный Nitro или буст."));
    const filterCatalog = () => {
      const q = catalogSearch.value.toLocaleLowerCase();
      for (const [item, entry] of productEntries) {
        entry.hidden = (catalogCategory.value && item.category !== catalogCategory.value) ||
          ![item.title,item.sku,item.subcategory,item.variant].join(" ").toLocaleLowerCase().includes(q);
      }
    };
    catalogSearch.addEventListener("input", filterCatalog);
    catalogCategory.addEventListener("change", filterCatalog);
    section.append(list);
    return section;
  }

  async function orderSection(focusedId = null) {
    const section = card(focusedId ? "Заказ #"+focusedId : "Заказы покупателей",
      "Отметка покупателя «Я оплатил» НЕ подтверждает реальное получение денег. Проверяйте оплату вручную.");
    const filter = select("Фильтр заказов", statuses, "");
    const area = el("div", "staff-list");
    const count = el("p", "portal-muted");
    const search = input("Номер, товар, артикул, Discord ID");
    const prioritySort = select("Сортировка", [["0","Новые сначала"], ["1","Срочные сначала"]], "0");
    let offset = 0, hasMore = false, requestVersion = 0;
    const gate=UI.requestGate();
    const prev = button("Предыдущая страница", async () => {if(await window.portalConfirmDiscard()){offset = Math.max(0, offset-20); void load().catch(fail);}});
    const next = button("Следующая страница", async () => {if (hasMore && await window.portalConfirmDiscard()) {offset += 20; void load().catch(fail);}});
    async function load() {
      const version = ++requestVersion;
      const job=gate.begin();
      const url = "/api/v1/store/orders?" + new URLSearchParams({status:filter.value, q:search.value.trim(),
        priority:prioritySort.value, offset:String(offset), limit:"20"});
      const result = focusedId ? {items:[(await api("/api/v1/store/orders/"+focusedId,{signal:job.signal})).order],has_more:false}
        : await api(url,{signal:job.signal});
      if (version !== requestVersion || !job.current()) return;
      area.replaceChildren();
      hasMore = result.has_more; prev.disabled = offset === 0; next.disabled = !hasMore;
      count.textContent = "Страница " + (Math.floor(offset/20)+1) + " · Показано заказов: " + result.items.length;
      if (!result.items.length) area.append(el("p", "portal-muted", "Заказов нет."));
      for (const item of result.items) {
        const entry = row("#" + item.id + " · " + item.product_title + " × " + item.quantity,
          money(item.price_minor, item.currency) + " · " + captions[item.status] +
          " · Discord ID " + item.user_id + (item.resolution === "expired" ? " · Истёк резерв" : "") +
          (item.priority ? " · " + ["Обычный","Высокий","Срочный"][item.priority] : "") +
          (item.dispute_status ? " · Спор: " + (item.dispute_status === "open" ? "открыт" : "решён") : "") +
          (item.refunded_minor ? " · Возврат " + money(item.refunded_minor,item.currency) : ""));
        if (item.expires_at && item.status === "awaiting_payment") entry.append(
          el("small", "portal-muted", "Резерв до " + new Date(item.expires_at*1000).toLocaleString("ru-RU")));
        let timeline;
        const details = button("История", async () => {
          if (timeline?.isConnected) {timeline.remove(); return;}
          try {
            const result = await api("/api/v1/store/orders/" + item.id);
            timeline = el("div", "staff-list");
            for (const event of result.history) timeline.append(row(
              (captions[event.to] || event.to) + " · " + new Date(event.at * 1000).toLocaleString("ru-RU"),
              "Оператор Discord ID " + event.actor_id));
            for (const event of (result.audit || [])) timeline.append(row(
              event.action + " · " + new Date(event.at * 1000).toLocaleString("ru-RU"),
              JSON.stringify(event.detail) + " · " + event.actor_id));
            entry.append(timeline);
          } catch (err) {fail(err);}
        });
        entry.append(details);
        entry.append(button("Участник",()=>{void window.ObsidianWorkspace.openMember(item.user_id);}));
        const manage = button("Управление", () => {
          if (editor.isConnected) {editor.hidden=!editor.hidden;return;}
          entry.append(editor);[priority,assignee,note,dispute,refund].forEach(track);
        });
        const priority = select("Приоритет", [["0","Обычный"],["1","Высокий"],["2","Срочный"]], item.priority);
        const assignee = input("Discord ID ответственного", item.assignee_id || "", "text", 20);
        const note = textarea("Внутренняя заметка", item.seller_note || "", 1000);
        const dispute = select("Спор", [["","Без изменений"],["open","Открыть спор"],["resolved","Разрешить спор"]], "");
        const refund = input("Возврат (фактически выплаченная сумма)", "", "text", 12);
        const editor = form(priority, assignee, note, dispute, refund,
          button("Сохранить управление", async () => {
            try {
              const body = {priority:Number(priority.value), assignee_id:assignee.value.trim() || null,
                seller_note:note.value};
              if (dispute.value) body.dispute_status = dispute.value;
              if (refund.value.trim()) {
                body.refund_minor = priceMinor(refund.value.trim());
                body.expected_refunded_minor = item.refunded_minor;
                if (!await ask("Подтверждаете, что возврат уже выполнен вручную? Бот деньги не переводит.")) return;
              }
              const snapshot=UI.snapshot([priority,assignee,note,dispute,refund]);
              await api("/api/v1/store/orders/" + item.id + "/manage", {method:"POST",body});
              UI.saved(snapshot); notify("Данные заказа сохранены");
              if(section.isConnected&&await window.portalConfirmDiscard())await load();
            } catch (err) {fail(err);}
          }, "primary"),
          button("Приватный канал заказа", async () => {
            try {
              const result = await api("/api/v1/store/orders/" + item.id + "/contact", {method:"POST",body:{}});
              notify("Discord-канал: " + result.channel_id);
              contact.textContent = "Канал Discord: " + result.channel_id;
            } catch (err) {fail(err);}
          }));
        const contact = el("small", "portal-muted", item.contact_channel_id ? "Канал Discord: " + item.contact_channel_id : "");
        editor.append(contact); entry.append(manage);
        const commands = [
          ["confirm_payment", "Подтвердить оплату", "success"],
          ["complete", "Выполнен", "primary"],
          ["cancel", "Отменить", "danger"],
        ];
        for (const [action, title, style] of commands) {
          if ((action === "complete" && item.status !== "processing") ||
              (action === "confirm_payment" && !["awaiting_payment", "payment_reported"].includes(item.status)) ||
              (action === "cancel" && ["completed", "cancelled"].includes(item.status))) continue;
          entry.append(button(title, async () => {
            if (!await ask("Заказ #" + item.id + ": " + title + "?")) return;
            try {
              await api("/api/v1/store/orders/" + item.id + "/action",
                {method:"POST",body:{action}});
              notify("Статус заказа обновлён"); if(section.isConnected&&await window.portalConfirmDiscard())await load();
            } catch (err) {fail(err);}
          }, style));
        }
        area.append(entry);
      }
    }
    const resetLoad = async () => {if(await window.portalConfirmDiscard()){offset = 0; void load().catch(fail);}};
    filter.addEventListener("change", () => {
      exportLink.href = "/api/v1/store/orders/export" + (filter.value ? "?status=" + encodeURIComponent(filter.value) : "");
      resetLoad();
    });
    prioritySort.addEventListener("change", resetLoad);
    search.addEventListener("change", resetLoad);
    const refreshButton = button("Обновить заказы", async () => {if(await window.portalConfirmDiscard())void load().catch(fail);});
    const exportLink = el("a", "button secondary", "Экспорт CSV");
    exportLink.href = "/api/v1/store/orders/export";
    exportLink.setAttribute("download", "store-orders.csv");
    exportLink.title = "До 10 000 последних заказов в выбранном статусе";
    if(focusedId)section.append(button("← Все заказы",()=>{void window.portalReload();}),count,area);
    else section.append(form(search, filter, prioritySort, refreshButton, exportLink), count, area, form(prev,next));
    await load();
    return section;
  }

  async function settingsSection() {
    const settings = await api("/api/v1/store/settings");
    const section = card("Настройка магазина",
      "Приватный канал принимает новые заказы. Панель продаж можно опубликовать через /store panel.");
    const channel = track(input("Discord ID приватного канала заказов",
      settings.staff_channel_id, "text", 20));
    const payment = track(textarea("Инструкция по оплате для покупателей",
      settings.payment_instructions, 650));
    const saveButton = button("Сохранить настройки", async () => {
      const snapshot=UI.snapshot([channel,payment]);
      try {
        await api("/api/v1/store/settings", {method:"POST", body:{
          staff_channel_id:channel.value.trim(), payment_instructions:payment.value.trim(),
        }});
        UI.saved(snapshot); notify("Настройки магазина обновлены");
      } catch (err) {fail(err);}
    }, "primary");
    const reserve = track(input("Срок нового резерва (минут)", settings.reservation_minutes, "number"));
    section.append(form(channel, payment, saveButton), form(reserve, button("Сохранить срок резервов", async () => {
      const snapshot=UI.snapshot([reserve]);
      try {
        await api("/api/v1/store/settings", {method:"POST", body:{reservation_minutes:Number(reserve.value)}});
        UI.saved(snapshot); notify("Срок сохранён");
      } catch (err) {fail(err);}
    })),
      el("p", "portal-muted", "Канал обязан быть скрыт от @everyone. "
        + "Перед публикацией убедитесь, что бот видит канал. Карточки и банковские реквизиты не сохраняются."));
    return section;
  }

  async function promoSection() {
    const section = card("Промокоды", "Скидка фиксируется при подтверждении заказа. Применение считается при создании заказа.");
    const code = track(input("Промокод", "", "text", 32));
    const percent = track(input("Скидка (%)", "10", "number"));
    const max = track(input("Лимит применений (пусто — безлимит)", "", "number"));
    const expiry = track(input("Действует до", "", "datetime-local"));
    const active = track(select("Статус промокода", [["true","Активен"],["false","Неактивен"]], "true"));
    section.append(form(code, percent, max, expiry, active, button("Сохранить промокод", async () => {
      const snapshot=UI.snapshot([code,percent,max,expiry,active]);
      try {
        await api("/api/v1/store/promos", {method:"POST",body:{code:code.value,
          percent:Number(percent.value), max_uses:max.value ? Number(max.value) : null,
          expires_at:expiry.value ? Math.floor(new Date(expiry.value).getTime()/1000) : null,
          active:active.value === "true"}});
        UI.saved(snapshot); if(section.isConnected)refresh();
      } catch (err) {fail(err);}
    }, "primary")));
    const {items} = await api("/api/v1/store/promos");
    const list = el("div","staff-list");
    for (const item of items) {
      const entry = row(item.code + " · " + item.percent + "%", "Применений " + item.uses + " / " +
        (item.max_uses ?? "∞") + " · " + (item.active ? "Активен" : "Неактивен"));
      entry.append(button("Редактировать", () => {
        code.value = item.code; percent.value = item.percent; max.value = item.max_uses ?? "";
        const date = item.expires_at ? new Date(item.expires_at * 1000) : null;
        expiry.value = date ? new Date(date.getTime() - date.getTimezoneOffset()*60000).toISOString().slice(0,16) : "";
        active.value = String(item.active);saved([code,percent,max,expiry,active]);
      }));
      list.append(entry);
    }
    section.append(list);
    return section;
  }

  async function movementSection() {
    const section = card("Движение остатков", "Журнал начинается с v2.3.0, старые операции не реконструируются.");
    const list = el("div","staff-list");
    const {items:products} = await api("/api/v1/store/products");
    const product = select("Товар", [["","Все товары"], ...products.map(item => [item.id,item.sku])], "");
    let offset = 0;
    const prev = button("Назад", () => {offset = Math.max(0,offset-20); void load().catch(fail);});
    const next = button("Далее", () => {offset += 20; void load().catch(fail);});
    async function load() {
      const result = await api("/api/v1/store/movements?" + new URLSearchParams({
        offset:String(offset),limit:"20", ...(product.value ? {product_id:product.value} : {})}));
      list.replaceChildren(); prev.disabled = offset === 0; next.disabled = !result.has_more;
      const label = {create:"Создание",edit:"Изменение",reserve:"Резерв",cancelled:"Отмена",expired:"Истёк резерв"};
      for (const item of result.items) list.append(row(
        (products.find(p=>p.id===item.product_id)?.sku || item.product_id) + " · " + (label[item.reason] || item.reason),
        (item.before_stock ?? "∞") + " → " + (item.after_stock ?? "∞") +
        (item.order_id ? " · Заказ #" + item.order_id : "") + " · " + new Date(item.created_at*1000).toLocaleString("ru-RU")));
      if (!result.items.length) list.append(el("p","portal-muted","Движений пока нет."));
    }
    product.addEventListener("change", () => {offset=0; void load().catch(fail);});
    section.append(product,list,form(prev,next)); await load(); return section;
  }

  async function storePage() {
    const host = group();
    const analytics = await api("/api/v1/store/analytics");
    const metrics = el("div", "staff-kpis");
    for (const [status, label] of [["awaiting_payment", "Ожидают оплаты"],
      ["payment_reported", "Заявили оплату"], ["processing", "В работе"],
      ["completed", "Выполнены"], ["cancelled","Отменены"]]) {
      metrics.append(add(el("div", "staff-kpi"),
        el("span", "", label.toUpperCase()), el("strong", "", analytics.counts[status] || 0)));
    }
    host.append(metrics);
    const totals = Object.entries(analytics.completed_minor_by_currency).map(
      ([currency, minor]) => money(minor, currency)).join(" · ") || "Нет завершённых заказов";
    host.append(el("p", "portal-muted", "Сумма выполненных заказов: " + totals +
      " · Не заменяет банковскую сверку."));
    const reports = card("Аналитика", "Валюта не конвертируется. Данные основаны на ручных отметках продавца.");
    for (const [label, values] of [["Выполнено за вычетом возвратов", analytics.completed_net_minor_by_currency],
      ["Возвраты (все заказы)", analytics.refunded_minor_by_currency]]) reports.append(row(label,
        Object.entries(values || {}).map(([currency,minor]) => money(minor,currency)).join(" · ") || "—"));
    reports.append(row("Среднее время выполнения после оплаты", analytics.average_fulfillment_seconds == null ?
      "Недостаточно данных" : Math.round(analytics.average_fulfillment_seconds/60) + " мин"),
      row("Истекло резервов", String(analytics.expired || 0)));
    for (const item of analytics.popular_products || []) reports.append(row(item.sku,
      item.quantity + " шт. · " + item.orders + " выполненных заказов"));
    host.append(reports, await productSection(), await orderSection(), await promoSection(),
      await movementSection(), await settingsSection());
    return host;
  }

  window.StaffCenter.loaders["Магазин заказов"] = storePage;
  window.StaffCenter.descriptions["Магазин заказов"] =
    "Реальные товары, частные заказы, ручная оплата и история продавца.";
  window.StoreConsole = {hasDraft: changed,record: orderSection};
})();
