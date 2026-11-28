"use strict";

/* Shared primitives for local owner workflows. No HTML from server data. */
(() => {
  const e = (tag, cls = "", text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  };
  const append = (parent, ...children) => { parent.append(...children); return parent; };
  const button = (text, fn, style = "secondary") => {
    const node = e("button", "button " + style, text);
    node.type = "button"; node.addEventListener("click", fn); return node;
  };
  const input = (label, type = "text", value = "") => {
    const node = e("input", "portal-input");
    node.type = type; node.value = value; node.placeholder = label;
    node.setAttribute("aria-label", label); return node;
  };
  const select = (label, options, selected) => {
    const node = e("select", "portal-select");
    node.setAttribute("aria-label", label);
    for (const [key, caption] of options) {
      const option = e("option", "", caption); option.value = key; node.append(option);
    }
    if (selected !== undefined) node.value = selected;
    return node;
  };
  const textarea = (label, max = 1000, value = "") => {
    const node = e("textarea", "portal-textarea"); node.setAttribute("aria-label", label);
    node.rows = 3; node.maxLength = max; node.value = value; return node;
  };
  const row = (title, meta) => append(e("div", "staff-row"),
    append(e("div", "staff-row-text"), e("strong", "", title), e("small", "", meta)));
  const card = (title, subtitle) => append(e("article", "staff-card"),
    e("h3", "", title), e("p", "portal-muted", subtitle || ""));
  const kinds = {application:"Заявка", ticket:"Тикет", complaint:"Жалоба",
    moderation:"Модерация", order:"Заказ", member:"Участник"};
  const labels = {low:"Низкий",normal:"Обычный",high:"Высокий",urgent:"Срочный",
    pending:"Новая",in_review:"На рассмотрении",needs_info:"Уточнение",
    awaiting_payment:"Ожидает оплаты",payment_reported:"Оплата заявлена",
    processing:"В работе",open:"Открыт",active:"Активно",completed:"Выполнен",
    cancelled:"Отменён",closed:"Закрыт",approved:"Одобрена",rejected:"Отклонена",
    creating:"Создаётся",closing:"Закрывается",action_failed:"Ошибка",
    approving:"Одобряется",rejecting:"Отклоняется"};
  const kindLabel = value => kinds[value] || value;
  const statusLabel = value => labels[value] || value;
  const pretty = timestamp => timestamp ? new Date(timestamp*1000)
    .toLocaleString("ru-RU",{dateStyle:"medium",timeStyle:"short"}) : "—";

  // One gate per query surface: abort obsolete reads, and ignore late responses
  // even if the browser/backend completed a request just before cancellation.
  function requestGate() {
    let serial = 0, controller = null;
    return {
      begin() {
        controller?.abort(); controller = new AbortController();
        const mine = ++serial, signal = controller.signal;
        return {signal, current: () => mine === serial && !signal.aborted};
      },
      cancel() {serial++; controller?.abort(); controller = null;},
    };
  }
  const isAbort = error => error?.name === "AbortError" || error?.message === "Запрос отменён";

  // Reusable list window: compact fixed-height rows with overscan. Keep the
  // focused row in the window or move focus to the scroll container safely.
  // Users may switch to normal paged rendering for screen-reader browsing.
  function virtualList(host, items, renderRow, {enabled = true, reset = false} = {}) {
    const oldScroll = reset ? 0 : host.scrollTop;
    host._virtualCleanup?.();
    host.replaceChildren();
    host.classList.remove("ob-virtual-list");
    host.removeAttribute("tabindex");
    host.removeAttribute("aria-label");
    if (!enabled || items.length <= 20 || window.matchMedia("(max-width: 1050px)").matches) {
      items.forEach((item, index) => host.append(renderRow(item,index)));
      host.scrollTop = 0;
      return;
    }
    host.classList.add("ob-virtual-list");
    host.tabIndex = 0;
    host.setAttribute("aria-label", "Прокручиваемый список, " + items.length + " записей");
    const height = 92, overscan = 4;
    let lastStart = -1, lastEnd = -1, frame = 0, initialScroll = oldScroll;
    function draw() {
      frame = 0;
      const firstScroll=initialScroll; initialScroll=null;
      const maxScroll=Math.max(0,items.length*height-(host.clientHeight||552));
      const position=Math.min(firstScroll ?? host.scrollTop,maxScroll);
      const start = Math.max(0, Math.min(items.length-1, Math.floor(position/height)-overscan));
      const end = Math.min(items.length, start + Math.ceil((host.clientHeight || 552)/height) + overscan*2);
      if (start === lastStart && end === lastEnd) return;
      const focused = document.activeElement;
      const activeIndex = Number(focused?.closest?.("[data-virtual-index]")?.dataset.virtualIndex ?? -1);
      const actionIndex = activeIndex >= 0
        ? Array.from(focused.closest("[data-virtual-index]").querySelectorAll("button,input,a")).indexOf(focused) : -1;
      const before = e("div","ob-virtual-spacer"), after = e("div","ob-virtual-spacer");
      before.style.height = (start*height) + "px"; after.style.height = ((items.length-end)*height) + "px";
      before.setAttribute("aria-hidden","true"); after.setAttribute("aria-hidden","true");
      const fragment = document.createDocumentFragment();
      fragment.append(before);
      for (let i=start; i<end; i++) {
        const row = renderRow(items[i],i);
        const block = e("div","ob-virtual-item");
        block.dataset.virtualIndex = String(i);
        block.setAttribute("role","listitem");
        block.setAttribute("aria-setsize",String(items.length));
        block.setAttribute("aria-posinset",String(i+1));
        block.append(row); fragment.append(block);
      }
      fragment.append(after); host.replaceChildren(fragment);
      if(firstScroll!==null)host.scrollTop=position;
      if (activeIndex >= 0) {
        const target = host.querySelector('[data-virtual-index="' + activeIndex + '"]');
        (target?.querySelectorAll("button,input,a")[actionIndex] || host).focus({preventScroll:true});
      }
      lastStart = start; lastEnd = end;
    }
    const onScroll = () => { if (!frame) frame = requestAnimationFrame(draw); };
    host.addEventListener("scroll",onScroll,{passive:true});
    host.setAttribute("role","list");
    const media=window.matchMedia("(max-width: 1050px)");
    const onNarrow=event=>{
      if(event.matches&&host.isConnected)virtualList(host,items,renderRow,{enabled,reset:false});
    };
    media.addEventListener("change",onNarrow);
    const observer=new ResizeObserver(()=>{if(!host.isConnected)host._virtualCleanup?.();});
    observer.observe(host);
    host._virtualCleanup = () => {
      media.removeEventListener("change",onNarrow);observer.disconnect();
      host.removeEventListener("scroll",onScroll);
      if (frame) cancelAnimationFrame(frame);
      host.removeAttribute("role");
      host._virtualCleanup = null;
    };
    draw();
  }

  // Track only explicitly registered editable controls; no message text is
  // persisted locally. Use snapshots to avoid treating newer typing as saved.
  const snapshotValue = node => node.type === "checkbox" ? node.checked :
    node.multiple ? JSON.stringify(Array.from(node.selectedOptions, x=>x.value)) : node.value;
  const tracked = new Map();
  function prune() {for (const node of tracked.keys()) if (!node.isConnected) tracked.delete(node);}
  function track(node) {tracked.set(node,snapshotValue(node)); return node;}
  function snapshot(nodes) {return nodes.map(node=>[node,snapshotValue(node)]);}
  function saved(values) {for(const [node,value] of values) if (tracked.has(node)) tracked.set(node,value);}
  function hasDraft() {
    prune(); return [...tracked].some(([node,value])=>snapshotValue(node)!==value);
  }

  const api = (path, opts) => window.portalAPI(path, opts);
  const openRecord = item => window.portalOpenRecord(item.kind, item.id);
  let memberClose = null;
  async function openMember(uid) {
    if (memberClose) memberClose();
    const overlay = e("div","portal-modal-overlay ob-member-overlay");
    const dialog = e("section","portal-modal ob-member-dialog");
    dialog.setAttribute("role","dialog"); dialog.setAttribute("aria-modal","true");
    const head = e("div","ob-member-head");
    const title = e("h3","","Карточка участника");
    const close = button("Закрыть",()=>done());
    const contents=e("div","portal-stack");
    contents.append(e("p","portal-muted","Загрузка данных..."));
    head.append(title,close); dialog.append(head,contents); overlay.append(dialog);
    const controller = new AbortController();
    let cleanup = () => overlay.remove();
    function done() {
      controller.abort(); cleanup(); if(memberClose===done)memberClose=null;
    }
    memberClose=done;
    cleanup = window.ObsidianDialog.mount(overlay,dialog,done,close);
    try {
      const result = await api("/api/workspace/members/"+encodeURIComponent(uid),{signal:controller.signal});
      if(controller.signal.aborted)return;
      const member=result.member, summary=card(member.name,"Discord ID: "+member.id);
      if(member.avatar_url) {
        const avatar=e("img","ob-member-avatar");avatar.src=member.avatar_url;avatar.alt="";
        summary.prepend(avatar);
      }
      const copy=button("Копировать ID",async()=>{
        try {await navigator.clipboard.writeText(member.id);window.portalToast("ID скопирован");}
        catch {window.portalToast("ID: "+member.id);}
      });
      summary.append(e("p","portal-muted",result.cached?"В кэше Discord · На сервере с "+pretty(member.joined_at):
        "Только локальная история: данные Discord временно недоступны."),copy);
      if(member.roles.length) summary.append(e("p","portal-muted","Роли: "+member.roles.join(" · ")));
      const counts=e("div","staff-kpis ob-member-kpis");
      for(const [key,value] of Object.entries(result.counts))counts.append(append(e("div","staff-kpi"),
        e("span","",kindLabel(key)),e("strong","",value)));
      const recent=card("Последние записи","До 20 записей из локальной базы.");
      for(const item of result.items) {
        const entry=row(kindLabel(item.kind)+" #"+item.id+" · "+item.title,statusLabel(item.status)+" · "+pretty(item.created_at));
        entry.append(button("Открыть",()=>{done();void openRecord(item);}));
        recent.append(entry);
      }
      if(!result.items.length)recent.append(e("p","portal-muted","Записей пока нет."));
      contents.replaceChildren(summary,counts,recent);
    } catch(error) {
      if(!isAbort(error)&&!controller.signal.aborted)contents.replaceChildren(e("p","portal-muted",error.message));
    }
  }
  window.ObsidianUI={e,append,button,input,select,textarea,row,card,pretty,kindLabel,statusLabel,
    requestGate,isAbort,virtualList,track,snapshot,saved,hasDraft,prune};
  window.ObsidianWorkspace={openMember,closeMember:()=>memberClose?.()};
})();
