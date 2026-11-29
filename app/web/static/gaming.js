"use strict";
(() => {
  const U=window.ObsidianUI,{e,append,button,card,row,input,select,track,snapshot,saved}=U;
  const api=(path,options)=>window.portalAPI("/api/gaming"+path,options);
  const post=(path,body)=>api(path,{method:"POST",body});
  const status={registration:"Регистрация",active:"Идёт",finished:"Завершён",cancelled:"Отменён",
    scheduled:"Запланировано",live:"Идёт",open:"Открыт",full:"Заполнен",closed:"Закрыт",expired:"Истёк"};
  const text=t=>e("p","portal-muted",t);
  const list=(items,render)=>items.length?items.map(render):[text("Пока нет записей.")];
  const err=error=>{if(!U.isAbort(error))window.portalToast(error.message,true);};
  async function run(btn,fn){btn.disabled=true;try{await fn();}catch(error){err(error);}finally{if(btn.isConnected)btn.disabled=false;}}
  async function overview(){
    const data=await api("/overview"),root=e("div","portal-stack");
    const calendar=card("Календарь на 90 дней","Мероприятия, серии и тренировки по времени начала.");
    calendar.append(...list(data.calendar,r=>row("#"+r.id+" · "+r.title,U.pretty(r.starts_at)+" · "+r.confirmed+
      " участников · "+(status[r.status]||r.status)+(r.series?" · серия #"+r.series:"")+(r.group?" · тренировка #"+r.group:""))));
    const groups=card("Постоянные составы и кланы","Приглашения, вступление и управление капитанством выполняются в Discord.");
    groups.append(...list(data.groups,g=>{
      const body=card("#"+g.id+" · "+g.name,g.game+" · "+(g.kind==="clan"?"Клан":"Группа")+" · "+g.members.length+" участников");
      body.append(text("Капитан: "+g.captain_id),text("Состав: "+g.members.join(", ")));
      const history=e("div","staff-list"),load=button("История сессий",()=>run(load,async()=>{
        const result=await api("/groups/"+g.id+"/history");
        history.replaceChildren(...list(result.items,r=>row((r.kind==="training"?"Тренировка":"Игровая сессия")+" #"+r.id+" · "+r.title,
          U.pretty(r.starts_at)+" · "+(status[r.status]||r.status))));
      }));
      body.append(load,history);return body;
    }));
    const ranks=card("Рейтинг кланов","3 очка за победу в турнирном матче; отменённые турниры не учитываются.");
    ranks.append(...list(data.rankings,(r)=>row(r.name+" · "+r.game,r.points+" оч. · "+r.wins+" побед / "+r.losses+" поражений")));
    root.append(calendar,groups,ranks);return root;
  }

  async function tournaments(){
    const root=e("div","portal-stack"),create=card("Новый турнир","Составы регистрируют капитаны в Discord. Сетка заполняется до старта.");
    const title=track(input("Название турнира")),game=track(input("Игра")),
      capacity=track(select("Число команд",[2,4,8,16].map(n=>[String(n),String(n)+" команд"]),"4")),
      team=track(input("Игроков в команде","number","5"));
    const panel=card("Турнирные сетки","После старта состав фиксируется. Результат матча нельзя записать повторно.");
    const rows=e("div","staff-list");
    const refresh=async()=>{
      const result=await api("/tournaments");
      rows.replaceChildren(...list(result.items,draw));
    };
    const createBtn=button("Создать турнир",()=>run(createBtn,async()=>{
      const fields=[title,game,capacity,team],snap=snapshot(fields);
      const reply=await post("/tournaments",{title:title.value,game:game.value,capacity:Number(capacity.value),team_size:Number(team.value)});
      saved(snap);window.portalToast("Турнир #"+reply.id+" создан.");await refresh();
    }),"primary");
    create.append(append(e("div","staff-form"),title,game,capacity,team,createBtn));
    function draw(t){
      const box=card("#"+t.id+" · "+t.title,t.game+" · "+status[t.status]+" · "+t.entries.length+"/"+t.capacity+" команд");
      box.append(...list(t.entries,r=>row(r.name,r.roster.length+" игроков"+(r.seed?" · посев "+r.seed:"")+" · "+r.roster.join(", "))));
      if(t.champion)box.append(e("h3","","Чемпион: "+t.champion));
      const action=async(body)=>{await post("/tournaments/"+t.id,body);window.portalToast("Турнир обновлён.");await refresh();};
      const toolbar=e("div","ob-view-controls");
      if(t.status==="registration"){
        const start=button("Начать турнир",()=>run(start,()=>action({action:"start"})),"primary");
        start.disabled=t.entries.length!==t.capacity;toolbar.append(start);
      }
      if(["registration","active"].includes(t.status)){
        const cancel=button("Отменить турнир",()=>run(cancel,async()=>{
          if(window.confirm("Отменить турнир #"+t.id+"? Результаты останутся в истории."))await action({action:"cancel"});
        }));
        toolbar.append(cancel);
      }
      box.append(toolbar);
      for(const m of t.matches){
        const match=card("Раунд "+m.round+" · матч #"+m.id,(m.left||"Ожидается")+" — "+(m.right||"Ожидается"));
        if(m.winner)match.append(row(m.left_score+" : "+m.right_score,"Победитель: "+m.winner));
        else if(t.status==="active"&&m.left&&m.right){
          const left=track(input("Счёт: "+m.left,"number")),right=track(input("Счёт: "+m.right,"number"));
          left.min=right.min="0";left.max=right.max="999";left.step=right.step="1";
          const save=button("Записать результат",()=>run(save,async()=>{
            if(left.value===""||right.value==="")throw new Error("Введите оба значения счёта.");
            if(!window.confirm("Сохранить результат матча #"+m.id+"? Он будет окончательным."))return;
            const snap=snapshot([left,right]);
            await post("/tournaments/"+t.id,{action:"result",match:m.id,left:Number(left.value),right:Number(right.value)});
            saved(snap);window.portalToast("Результат сохранён.");await refresh();
          }),"primary");
          match.append(append(e("div","staff-form"),left,right,save));
        }
        box.append(match);
      }
      return box;
    }
    const reload=button("Обновить",()=>run(reload,refresh));
    panel.append(reload,rows);root.append(create,panel);await refresh();return root;
  }
  window.Gaming={loaders:{"Игровое сообщество":overview,"Турниры":tournaments},
    descriptions:{"Игровое сообщество":"Календарь, составы, история игр и рейтинги кланов.","Турниры":"Регистрация, сетки на выбывание, результаты и чемпионы."}};
})();
