"use strict";
(() => {
  const U=window.ObsidianUI, {e,append,button,card,row,select,input,textarea,track,snapshot,saved}=U;
  const api=(path,options)=>window.portalAPI(path,options);
  const post=(path,body)=>api(path,{method:"POST",body});
  const notify=msg=>window.portalToast(msg);
  const fail=err=>{if(!U.isAbort(err))window.portalToast(err.message,true);};
  const base="/api/moderation-v2";
  const actionNames={warn:"Предупреждение",mute:"Тайм-аут",kick:"Исключение",ban:"Блокировка"};
  const appealNames={open:"Зарегистрирована",in_review:"На рассмотрении",accepted:"Удовлетворена",rejected:"Отклонена"};
  const controls=(...nodes)=>append(e("div","staff-form"),...nodes);
  const muted=t=>e("p","portal-muted",t);
  const number=(label,value="")=>input(label,"number",value);
  const safeNumber=value=>Number(value);
  const run=async(fn,source)=>{if(source)source.disabled=true;try{await fn();}catch(err){fail(err);}finally{if(source)source.disabled=false;}};
  const reload=()=>void window.portalReload();
  let pendingCase=null;
  function prepareCase(user,caseId) {
    pendingCase={user,caseId};
    void window.portalNavigate("Нарушения и апелляции").then(ok=>{if(!ok)pendingCase=null;});
  }

  function policyEditor(data) {
    const box=card("Баллы, уровни и шаблоны","Баллы учитываются за выбранный период. Рекомендации не применяют наказания автоматически.");
    const days=track(number("Период учёта баллов (дней)",data.window_days));
    const levels=e("div","staff-list"), templates=e("div","staff-list");
    const stamp=track(input("Изменения состава","hidden","0"));
    let revision=0;
    const bump=()=>{stamp.value=String(++revision);};
    const limit=(parent,n)=>parent.children.length<n;
    function addLevel(value,dirty=true){
      if(!limit(levels,8))return notify("Не более 8 уровней.");
      const threshold=track(number("Порог баллов",value.points));
      const kind=track(select("Рекомендуемое наказание",Object.entries(actionNames),value.kind));
      const duration=track(input("Срок наказания","text",value.duration));
      const entry=controls(threshold,kind,duration,button("Удалить уровень",()=>{entry.remove();bump();}));
      entry.read=()=>({points:safeNumber(threshold.value),kind:kind.value,duration:duration.value.trim()});
      kind.addEventListener("change",()=>{if(!["mute","ban"].includes(kind.value))duration.value="";});
      levels.append(entry);if(dirty)bump();
    }
    function addTemplate(value,dirty=true){
      if(!limit(templates,30))return notify("Не более 30 шаблонов.");
      const title=track(input("Имя шаблона","text",value.title));
      const body=track(textarea("Текст решения",400,value.body));
      const entry=controls(title,body,button("Удалить шаблон",()=>{entry.remove();bump();}));
      entry.read=()=>({title:title.value,body:body.value});
      templates.append(entry);if(dirty)bump();
    }
    for(const item of data.levels)addLevel(item,false);
    for(const item of data.templates)addTemplate(item,false);
    const save=button("Сохранить политику",()=>run(async()=>{
      const cfg={window_days:safeNumber(days.value),levels:[...levels.children].map(x=>x.read()),
        templates:[...templates.children].map(x=>x.read())};
      const snap=snapshot([...box.querySelectorAll("input,select,textarea")]);
      await post(base+"/policy",cfg);saved(snap);notify("Политика сохранена.");
    },save),"primary");
    box.append(days,stamp,e("h3","","Уровни наказаний"),levels,
      button("Добавить уровень",()=>addLevel({points:100,kind:"warn",duration:""})),
      e("h3","","Шаблоны решений"),templates,
      button("Добавить шаблон",()=>addTemplate({title:"",body:""})),save);
    return box;
  }

  async function violationsPage(){
    const preload=pendingCase;pendingCase=null;
    const root=e("div","portal-stack");
    const data=await api(base+"/policy");
    const create=card("Карточка нарушения","Одно нарушение может объединять до 20 дел одного участника. Баллы начисляются один раз за карточку.");
    const user=track(input("Discord ID участника","text",preload?.user||""));
    const title=track(input("Название нарушения"));
    const details=track(textarea("Описание и связь с правилами",1000));
    const points=track(number("Баллы нарушения","1"));
    const linked=track(input("Номера дел через запятую","text",preload?.caseId?String(preload.caseId):""));
    const template=select("Шаблон решения",[["","— Шаблон —"],...data.policy.templates.map((x,i)=>[String(i),x.title])]);
    template.addEventListener("change",()=>{if(template.value!=="")details.value=data.policy.templates[Number(template.value)].body;});
    const search=input("Фильтр по Discord ID","text",preload?.user||"");
    const list=card("Нарушения и баллы","До 50 карточек за страницу. Аннулированные карточки сохраняются в истории.");
    const body=e("div","staff-list"),score=muted("");
    const gate=U.requestGate();let cursor=null;
    const more=button("Следующие 50",()=>void load(cursor));
    const refresh=button("Найти участника",()=>void load());
    const reset=button("Первая страница",()=>void load());
    async function load(before=null){
      const job=gate.begin();
      try{
        const query=new URLSearchParams();if(search.value.trim())query.set("user",search.value.trim());
        if(before)query.set("before",String(before));
        const result=await api(base+"/violations?"+query,{signal:job.signal});
        if(!job.current())return;
        cursor=result.next;more.disabled=!cursor;
        const s=result.score;
        score.textContent=s?("Баллы: "+s.points+" / "+s.window_days+" дн. · "+(s.recommended?
          "Рекомендация: "+actionNames[s.recommended.kind]+" "+s.recommended.duration:"Уровень не достигнут")):"Выберите участника, чтобы увидеть сумму баллов.";
        body.replaceChildren();
        for(const item of result.items){
          const r=card("#"+item.id+" · "+item.title,item.user_id+" · "+item.points+" баллов · "+U.pretty(item.created_at)
            +(item.voided_at?" · Аннулировано":""));
          r.append(muted(item.details));
          if(item.voided_at)r.append(muted("Причина аннулирования: "+item.void_reason));
          const links=e("div","ob-view-controls");
          for(const id of item.case_ids)links.append(button("Дело #"+id,()=>void window.portalOpenRecord("moderation",id)));
          r.append(links);
          if(!item.voided_at){
            const caseId=number("Номер дополнительного дела"),cause=input("Причина аннулирования");
            const add=button("Связать дело",()=>run(async()=>{
              await post(base+"/violations/"+item.id,{action:"link",case_id:safeNumber(caseId.value)});notify("Дело связано.");await load(before);
            },add));
            const cancel=button("Аннулировать баллы",()=>run(async()=>{
              await post(base+"/violations/"+item.id,{action:"void",reason:cause.value});notify("Карточка аннулирована.");await load(before);
            },cancel),"danger");
            r.append(controls(caseId,add,cause,cancel));
          }
          body.append(r);
        }
        if(!result.items.length)body.append(muted("Карточек пока нет."));
      }catch(err){if(job.current())fail(err);}
    }
    const save=button("Создать карточку",()=>run(async()=>{
      const fields=[user,title,details,points,linked],snap=snapshot(fields);
      const payload={user_id:user.value.trim(),title:title.value,details:details.value,
        points:safeNumber(points.value),case_ids:linked.value.trim()?linked.value.split(",").map(x=>safeNumber(x.trim())):[]};
      await post(base+"/violations",payload);saved(snap);
      if(title.value===payload.title)title.value="";
      if(details.value===payload.details)details.value="";
      if(linked.value===snap[4][1])linked.value="";
      saved(snapshot([title,details,linked].filter((ctl,i)=>ctl.value==="")));
      search.value=payload.user_id;notify("Карточка создана.");await load();
    },save),"primary");
    create.append(controls(user,title,points,linked,template,details,save));
    list.append(controls(search,refresh),score,body,append(e("div","ob-view-controls"),reset,more));
    root.append(create,list,await appealPanel(data.policy.templates),policyEditor(data.policy));
    await load();
    return root;
  }

  async function appealPanel(templates=[]){
    const box=card("Апелляции","Участник подаёт /m appeal. Для заблокированных участников владелец регистрирует обращение вручную. Решение не меняет наказание автоматически.");
    const caseId=track(number("Номер дела для апелляции")),reason=track(textarea("Текст апелляции",1000));
    const filter=select("Статус апелляций",[["all","Все"],...Object.entries(appealNames)]);
    const list=e("div","staff-list");let cursor=null;
    const gate=U.requestGate();
    const next=button("Следующие 50 апелляций",()=>void load(cursor));
    async function load(before=null){
      const job=gate.begin();
      try{
        const query=new URLSearchParams({status:filter.value});if(before)query.set("before",String(before));
        const result=await api(base+"/appeals?"+query,{signal:job.signal});
        if(!job.current())return;
        cursor=result.next;next.disabled=!cursor;list.replaceChildren();
        for(const item of result.items){
          const r=card("Апелляция #"+item.id+" · "+appealNames[item.status],"Дело #"+item.case_id+" · "+item.user_id+" · "+U.pretty(item.created_at));
          r.append(muted(item.reason),button("Открыть дело",()=>void window.portalOpenRecord("moderation",item.case_id)));
          const history=e("div","staff-list");
          const show=button("История рассмотрения",()=>run(async()=>{
            const detail=(await api(base+"/appeals/"+item.id)).item;
            history.replaceChildren(...detail.history.map(step=>row(appealNames[step.status]+" · "+step.actor_id,step.note+" · "+U.pretty(step.at))));
          },show));
          r.append(show,history);
          if(["open","in_review"].includes(item.status)){
            const options=item.status==="open"?["in_review","accepted","rejected"]:["accepted","rejected"];
            const status=select("Решение по апелляции",options.map(x=>[x,appealNames[x]]));
            const note=textarea("Обоснование решения (видно участнику)",1000);
            const tpl=select("Шаблон решения",[["","— Шаблон —"],...templates.map((x,i)=>[String(i),x.title])]);
            tpl.addEventListener("change",()=>{if(tpl.value!=="")note.value=templates[Number(tpl.value)].body;});
            const decide=button("Записать решение",()=>run(async()=>{
              await post(base+"/appeals/"+item.id,{status:status.value,note:note.value});
              notify("Решение зафиксировано. Наказание не изменено.");await load(before);
            },decide),"primary");
            r.append(controls(status,tpl,note,decide));
          }
          list.append(r);
        }
        if(!result.items.length)list.append(muted("Нет апелляций."));
      }catch(err){if(job.current())fail(err);}
    }
    const create=button("Зарегистрировать апелляцию",()=>run(async()=>{
      const snap=snapshot([caseId,reason]);
      await post(base+"/appeals",{case_id:safeNumber(caseId.value),reason:reason.value});saved(snap);
      notify("Апелляция зарегистрирована.");await load();
    },create),"primary");
    filter.addEventListener("change",()=>void load());
    box.append(controls(caseId,reason,create),filter,list,append(e("div","ob-view-controls"),button("Первая страница",()=>void load()),next));
    await load();return box;
  }

  const triggers=[["application.new","Новая заявка"],["ticket.new","Новый тикет"],["order.new","Новый заказ"],
    ["moderation.new","Новое дело"],["schedule","По расписанию"]];
  const statusOptions={
    "application.new":["pending","in_review","needs_info","approved","rejected","action_failed","approving","rejecting"],
    "ticket.new":["creating","open","closing","closed"],
    "order.new":["awaiting_payment","payment_reported","processing","completed","cancelled"],
    "moderation.new":["pending","active","completed","failed","expired","revoked","removed","superseded","external_active"],
  };
  const actionOptions=[["task","Создать задачу"],["notice","Уведомить владельца"],["ticket_priority","Повысить приоритет тикета"]];
  async function automationPage(){
    const data=await api("/api/automation/rules");
    const root=e("div","portal-stack");
    const builder=card("Конструктор сценариев","Событие → условие → действие. Новые сценарии выключены. Нет произвольного кода и автоматических наказаний.");
    const title=track(input("Название сценария"));
    const trigger=track(select("Событие",triggers));
    const condition=track(select("Условие",[["any","Всегда"]]));
    const value=track(select("Значение условия",[["","—"]]));
    const action=track(select("Действие",actionOptions.slice(0,2)));
    const assignee=track(input("Discord ID исполнителя","text",data.operator_id));
    const taskTitle=track(input("Заголовок задачи","text","Проверить новую запись"));
    const due=track(number("Срок задачи в минутах (0 — без срока)","60"));
    const priority=track(select("Новый приоритет",[["high","Высокий"],["urgent","Срочный"]]));
    const interval=track(number("Интервал (минуты)","60")),limit=track(number("Выполнений за час","5"));
    const source=number("Номер записи для теста");
    const result=muted("Тестовый запуск не создаёт задач, уведомлений или записей журнала.");
    const all=[title,trigger,condition,value,action,assignee,taskTitle,due,priority,interval,limit];
    let editing=null;
    const options=(node,values,preferred)=>{
      node.replaceChildren(...values.map(([id,label])=>{const item=e("option","",label);item.value=id;return item;}));
      if(values.some(x=>x[0]===preferred))node.value=preferred;
    };
    function refreshUI(){
      const t=trigger.value, previous=condition.value;
      const fields=[["any","Всегда"]];
      if(statusOptions[t])fields.push(["status","Текущий статус"]);
      if(t==="moderation.new")fields.push(["kind","Тип наказания"]);
      if(t==="ticket.new")fields.push(["priority","Приоритет"]);
      options(condition,fields,previous);
      const field=condition.value, old=value.value;
      const vals=field==="status"?statusOptions[t]:field==="kind"?Object.keys(actionNames):
        field==="priority"?["low","normal","high","urgent"]:[""];
      options(value,vals.map(x=>[x,x||"—"]),old);value.hidden=field==="any";
      options(action,t==="ticket.new"?actionOptions:actionOptions.slice(0,2),action.value);
      const task=action.value==="task";
      for(const item of [assignee,taskTitle,due])item.hidden=!task;
      priority.hidden=action.value!=="ticket_priority";
      interval.hidden=t!=="schedule";source.hidden=t==="schedule";
    }
    for(const el of [trigger,condition,action])el.addEventListener("change",refreshUI);
    const config=()=>({trigger:trigger.value,condition:{field:condition.value,value:value.value},
      action:action.value==="task"?{kind:"task",assignee:assignee.value.trim(),title:taskTitle.value,due_minutes:safeNumber(due.value)}:
        action.value==="ticket_priority"?{kind:"ticket_priority",priority:priority.value}:{kind:"notice"},
      hourly_limit:safeNumber(limit.value),interval_minutes:trigger.value==="schedule"?safeNumber(interval.value):0});
    const preview=button("Тестовый запуск",()=>run(async()=>{
      const reply=await post("/api/automation/preview",{config:config(),source_id:trigger.value==="schedule"?null:safeNumber(source.value)});
      result.textContent=(reply.matched?"Сработает: ":"Пропуск: ")+reply.detail+" (без изменений)";
    },preview));
    const save=button("Сохранить выключенным",()=>run(async()=>{
      const snap=snapshot(all);
      const reply=await post("/api/automation/rules"+(editing?"/"+editing:""),{title:title.value,config:config()});
      editing=reply.item.id;saved(snap);notify("Сценарий сохранён выключенным.");
      if(builder.isConnected)await listRules();
    },save),"primary");
    const reset=button("Новый сценарий",async()=>{
      if(U.hasDraft()&&!await window.portalConfirmDiscard())return;
      editing=null;title.value="";trigger.value=triggers[0][0];refreshUI();
      condition.value="any";action.value="task";assignee.value=data.operator_id;taskTitle.value="Проверить новую запись";
      due.value="60";limit.value="5";interval.value="60";refreshUI();saved(snapshot(all));
      save.textContent="Сохранить выключенным";
    });
    refreshUI();saved(snapshot(all));
    builder.append(controls(title,trigger,condition,value,action,assignee,taskTitle,due,priority,interval,limit),
      append(e("div","ob-workspace-toolbar"),source,preview,save,reset),result);
    const list=card("Сценарии","Отключение действует до следующего запуска. После включения обрабатываются только новые записи; пропущенные интервалы объединяются."),
      rows=e("div","staff-list");
    const gate=U.requestGate();
    async function listRules(){
      const job=gate.begin();
      try{
        const {items}=await api("/api/automation/rules",{signal:job.signal});if(!job.current())return;
        rows.replaceChildren();
        for(const item of items){
          const r=card("#"+item.id+" · "+item.title,(item.enabled?"Включён":"Выключен")+" · "+triggers.find(x=>x[0]===item.config.trigger)[1]
            +" · "+item.config.hourly_limit+"/ч");
          if(item.failures)r.append(muted("Ошибок подряд: "+item.failures+(item.enabled?" · следующий повтор "+U.pretty(item.retry_at):" · сценарий отключён")));
          if(item.next_at&&item.enabled)r.append(muted("Следующий запуск: "+U.pretty(item.next_at)));
          const toggle=button(item.enabled?"Отключить":"Включить",()=>run(async()=>{
            await post("/api/automation/rules/"+item.id,{enabled:!item.enabled});notify(item.enabled?"Сценарий выключен.":"Сценарий включён.");
            await listRules();
          },toggle),item.enabled?"danger":"primary");
          const edit=button("Редактировать",async()=>{
            if(U.hasDraft()&&!await window.portalConfirmDiscard())return;
            editing=item.id;title.value=item.title;trigger.value=item.config.trigger;refreshUI();condition.value=item.config.condition.field;
            refreshUI();value.value=item.config.condition.value;action.value=item.config.action.kind;refreshUI();
            if(item.config.action.kind==="task"){
              assignee.value=item.config.action.assignee;taskTitle.value=item.config.action.title;due.value=String(item.config.action.due_minutes);
            }
            if(item.config.action.priority)priority.value=item.config.action.priority;
            interval.value=String(item.config.interval_minutes||60);limit.value=String(item.config.hourly_limit);refreshUI();
            saved(snapshot(all));save.textContent="Сохранить изменения";title.focus();
          });edit.disabled=item.enabled;
          const journal=e("div","staff-list");let cursor=null;
          const next=button("Следующие 50 запусков",()=>void history(cursor));next.hidden=true;
          async function history(before=null){
            try{
              const reply=await api("/api/automation/rules/"+item.id+"/runs"+(before?"?before="+before:""));
              cursor=reply.next;next.hidden=!cursor;
              journal.replaceChildren(...reply.items.map(x=>row(x.event_key+" · "+({done:"Выполнено",skipped:"Пропуск",limited:"Лимит",failed:"Ошибка"}[x.status]||x.status),x.detail+" · "+U.pretty(x.created_at))));
              if(!reply.items.length)journal.append(muted("Запусков ещё нет."));
            }catch(err){fail(err);}
          }
          r.append(append(e("div","ob-view-controls"),toggle,edit,button("Журнал выполнения",()=>void history())),journal,next);
          rows.append(r);
        }
        if(!items.length)rows.append(muted("Создайте первый сценарий."));
      }catch(err){if(job.current())fail(err);}
    }
    list.append(button("Обновить сценарии",()=>void listRules()),rows);
    root.append(builder,list);await listRules();return root;
  }
  window.ModerationV2={prepareCase,loaders:{"Нарушения и апелляции":violationsPage,"Автоматизация":automationPage},
    descriptions:{"Нарушения и апелляции":"Карточки, баллы, уровни и история решений.","Автоматизация":"Локальные сценарии с тестированием, расписанием и журналом."}};
})();
