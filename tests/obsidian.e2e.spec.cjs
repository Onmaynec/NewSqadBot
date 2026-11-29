"use strict";

const {test, expect, request} = require("@playwright/test");

async function login(page) {
  await page.goto("/");
  await expect(page.locator("#login-screen")).toBeVisible();
  await page.locator("#password").fill("Local test password 2026!");
  await page.locator("#login-submit").click();
  await expect(page.locator("#shell")).toBeVisible();
  await expect(page.locator("#navigation .nav-item").first()).toBeVisible();
}

test("real Chromium: Ctrl+K opens palette, searches and navigates by keyboard", async ({page}) => {
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("response", response => {
    if (response.url().startsWith("http://127.0.0.1:9876/api/") && response.status() >= 500)
      errors.push("HTTP " + response.status() + " " + response.url());
  });
  await login(page);
  await page.keyboard.press("Control+k");
  await expect(page.locator("#command-palette")).toBeVisible();
  await page.locator("#command-input").fill("Роли");
  await expect(page.locator("#command-results .command-result").first()).toBeVisible();
  await page.keyboard.press("Enter");
  await expect(page.locator("#command-palette")).toBeHidden();
  await expect(page.locator("#breadcrumb")).toHaveText("Роли");
  expect(errors).toEqual([]);
});

test("real Chromium: unsaved settings survive cancelled navigation", async ({page}) => {
  await login(page);
  await page.locator('#navigation .nav-item[aria-label="Голосовые"]').click();
  await expect(page.locator("#settings-section")).toBeVisible();
  const checkbox = page.locator('#settings-grid input[type="checkbox"]').first();
  await expect(checkbox).toBeVisible();
  await checkbox.click();
  await expect(page.locator("#bulk-save")).toBeVisible();

  await page.keyboard.press("Control+k");
  await page.locator("#command-input").fill("Роли");
  await page.keyboard.press("Enter");
  await expect(page.locator("#leave-dialog")).toBeVisible();
  await page.locator("#stay-here").click();
  await expect(page.locator("#breadcrumb")).toHaveText("Голосовые");
  await expect(page.locator("#bulk-save")).toBeVisible();
  await page.locator('#navigation .nav-item[aria-label="Роли"]').click();
  await page.locator("#leave-anyway").click();
  await expect(page.locator("#breadcrumb")).toHaveText("Роли");
  await expect(page.locator("#bulk-save")).toBeHidden();
});

test("real Chromium mobile: menu and palette do not hang after toggles", async ({page}) => {
  await page.setViewportSize({width: 390, height: 844});
  await login(page);
  for (let i = 0; i < 3; i++) {
    await page.locator("#menu-toggle").click();
    await expect(page.locator("#mobile-nav-backdrop")).toBeVisible();
    await page.locator("#mobile-nav-backdrop").click();
    await expect(page.locator("#mobile-nav-backdrop")).toBeHidden();
  }
  await page.keyboard.press("Control+k");
  await expect(page.locator("#command-palette")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.locator("#command-palette")).toBeHidden();
});


test("real Chromium: local password Staff Center inbox, tasks and templates", async ({page}) => {
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("response", response => {
    if (response.url().includes("/api/") && response.status() >= 500)
      errors.push("HTTP " + response.status() + " " + response.url());
  });
  await login(page);
  await page.locator('#navigation .nav-item[aria-label="Единая очередь"]').click();
  await expect(page.locator("#breadcrumb")).toHaveText("Единая очередь");
  await expect(page.locator("#portal-section .staff-kpis")).toBeVisible();
  await expect(page.locator('#portal-section select[aria-label="Тип обращений"]')).toBeVisible();

  await page.locator('#navigation .nav-item[aria-label="Мои задачи"]').click();
  await expect(page.locator("#portal-section .staff-card").first()).toBeVisible();
  await page.locator('#portal-section input[aria-label="Заголовок"]').fill("Проверить тестовую заявку");
  await page.locator('#portal-section textarea[aria-label="Описание задачи"]').fill("Проверить перед одобрением");
  await page.locator("#portal-section").getByRole("button", {name: "Добавить задачу"}).click();
  await expect(page.locator("#portal-section")).toContainText("Проверить тестовую заявку");

  await page.locator('#navigation .nav-item[aria-label="Шаблоны ответов"]').click();
  await expect(page.locator("#portal-section")).toContainText("Шаблоны ответов");
  await page.locator('#portal-section input[aria-label="Название шаблона"]').fill("Ответ администратора");
  await page.locator('#portal-section textarea[aria-label="Текст шаблона"]').fill("Здравствуйте, ваша заявка на рассмотрении.");
  await page.locator("#portal-section").getByRole("button", {name: "Сохранить шаблон"}).click();
  await expect(page.locator("#portal-section")).toContainText("Ответ администратора");
  expect(errors).toEqual([]);
});

test("real Chromium: local-only authentication removes OAuth entry points", async ({page}) => {
  await page.goto("/");
  await expect(page.locator("#login-form")).toBeVisible();
  await expect(page.locator("#discord-login")).toHaveCount(0);
  const oauth = await page.request.get("/auth/discord");
  const callback = await page.request.get("/auth/callback");
  const protectedApi = await page.request.get("/api/staff/inbox");
  expect(oauth.status()).toBe(404);
  expect(callback.status()).toBe(404);
  expect(protectedApi.status()).toBe(401);
});

test("real Chromium: v2.1 candidate forms, SLA and voice pages load and remain navigable", async ({page}) => {
  const errors = [];
  page.on("pageerror", err => errors.push(err.message));
  page.on("response", response => {
    if (response.url().includes("/api/") && response.status() >= 500)
      errors.push("HTTP " + response.status() + " " + response.url());
  });
  await login(page);

  await page.locator('#navigation .nav-item[aria-label="Кандидаты и адаптация"]').click();
  await expect(page.locator("#breadcrumb")).toHaveText("Кандидаты и адаптация");
  await expect(page.locator("#portal-section")).toContainText("Типы заявок");
  await page.locator('#portal-section input[aria-label="Ключ типа (латиница)"]').fill("squad");
  await page.locator('#portal-section input[aria-label="Название типа"]').fill("Командная");
  await page.locator('#portal-section textarea[aria-label="Дополнительный вопрос"]').fill("Какой у вас игровой опыт?");
  await page.locator("#portal-section").getByRole("button", {name: "Сохранить тип"}).click();
  await expect(page.locator("#portal-section")).toContainText("Командная");

  await page.locator('#navigation .nav-item[aria-label="SLA поддержки"]').click();
  await expect(page.locator("#breadcrumb")).toHaveText("SLA поддержки");
  await expect(page.locator("#portal-section")).toContainText("Целевые показатели поддержки");
  await expect(page.locator('#portal-section input[aria-label="Первый ответ — Срочный"]')).toHaveValue("30");

  await page.locator('#navigation .nav-item[aria-label="Голосовые 2.0"]').click();
  await expect(page.locator("#breadcrumb")).toHaveText("Голосовые 2.0");
  await expect(page.locator("#portal-section")).toContainText("/voice preset private");
  expect(errors).toEqual([]);
});

test("real Chromium: owner can create storefront product without exposing payment credentials", async ({page}) => {
  const errors = [];
  page.on("pageerror", err => errors.push(err.message));
  await login(page);
  await page.locator('#navigation .nav-item[aria-label="Магазин заказов"]').click();
  await expect(page.locator("#breadcrumb")).toHaveText("Магазин заказов");
  await expect(page.locator("#portal-section")).toContainText("Каталог товаров");
  await expect(page.locator("#portal-section")).toContainText("Заказы покупателей");

  await page.locator('#portal-section input[aria-label="Артикул, например nitro_1m"]').fill("gift_1m");
  await page.locator('#portal-section input[aria-label="Название товара"]').fill("Подарок Nitro на месяц");
  await page.locator('#portal-section input[aria-label="Цена (например 399.00)"]').fill("399.00");
  await page.locator("#portal-section").getByRole("button", {name: "Сохранить товар"}).click();
  await expect(page.locator("#portal-section")).toContainText("Подарок Nitro на месяц");
  await expect(page.locator("#portal-section")).toContainText("399,00 RUB");
  await expect(page.locator("#portal-section")).toContainText("Приватный канал принимает новые заказы");

  const notLoggedIn = await request.newContext({baseURL:"http://127.0.0.1:9876"});
  const hidden = await notLoggedIn.get("/api/v1/store/orders");
  expect(hidden.status()).toBe(401);
  await notLoggedIn.dispose();
  expect(errors).toEqual([]);
});


test("real Chromium: Commerce 2.0 promo, order management, reservation setting and ledger", async ({page}) => {
  const errors = [];
  page.on("pageerror", err => errors.push(err.message));
  await login(page);
  await page.locator('#navigation .nav-item[aria-label="Магазин заказов"]').click();
  const host = page.locator("#portal-section");
  await expect(host).toContainText("Промокоды");
  await host.getByLabel("Промокод", {exact:true}).fill("QA15");
  await host.getByLabel("Скидка (%)").fill("15");
  await host.getByLabel("Лимит применений (пусто — безлимит)").fill("2");
  await host.getByRole("button", {name:"Сохранить промокод"}).click();
  await expect(host).toContainText("QA15 · 15%");
  await host.getByLabel("Номер, товар, артикул, Discord ID").fill("qa_order");
  await host.getByLabel("Номер, товар, артикул, Discord ID").press("Tab");
  const order = host.locator(".staff-row").filter({hasText:/#\d+ · QA test order/});
  await expect(order).toHaveCount(1);
  await order.getByRole("button", {name:"Управление", exact:true}).click();
  await order.getByLabel("Приоритет", {exact:true}).selectOption("2");
  await order.getByLabel("Внутренняя заметка").fill("Контроль тестового заказа");
  await order.getByRole("button", {name:"Сохранить управление"}).click();
  await expect(order).toContainText("Срочный");
  await order.getByRole("button", {name:"История", exact:true}).click();
  await expect(order).toContainText("Контроль тестового заказа");
  await host.getByLabel("Срок нового резерва (минут)").fill("20");
  await host.getByRole("button", {name:"Сохранить срок резервов"}).click();
  await expect(host).toContainText("Движение остатков");
  await expect(host).toContainText("qa_order · Резерв");
  await expect(host.getByRole("link", {name:"Экспорт CSV"})).toHaveAttribute("href","/api/v1/store/orders/export");
  expect(errors).toEqual([]);
});


test("Workspace 2.0: virtual queue, saved view, exact order record, draft and notification", async ({page}) => {
  const errors=[];
  page.on("pageerror", err=>errors.push(err.message));
  await login(page);
  const host=page.locator("#portal-section");
  await page.locator('#navigation .nav-item[aria-label="Единая очередь"]').click();
  await expect(host.getByText("Страница 1 · 50 из 66",{exact:true})).toBeVisible();
  const virtual=host.locator(".ob-virtual-list");
  await expect(virtual).toBeVisible();
  expect(await virtual.locator(".ob-virtual-item").count()).toBeLessThan(50);
  await virtual.evaluate(node=>node.scrollTop=node.scrollHeight);
  await expect(virtual.locator('[data-virtual-index="49"]')).toBeVisible();
  await Promise.all([page.waitForResponse(r=>r.url().includes("/api/staff/inbox?")&&r.ok()),host.getByRole("button",{name:"Обновить",exact:true}).click()]);
  await expect(virtual.locator('[data-virtual-index="49"]')).toBeVisible();
  await host.getByRole("button",{name:"Далее →",exact:true}).click();
  await expect(host.getByText("Страница 2 · 16 из 66",{exact:true})).toBeVisible();
  await host.getByLabel("Тип обращений").selectOption("order");
  await expect(host.getByText("Страница 1 · 1 из 1",{exact:true})).toBeVisible();
  await host.getByLabel("Имя представления").fill("QA Заказы");
  await host.getByRole("button",{name:"Сохранить новое",exact:true}).click();
  await expect(host.getByLabel("Сохранённое представление").locator("option",{hasText:"QA Заказы"})).toHaveCount(1);
  await page.getByLabel("Рабочее пространство",{exact:true}).selectOption("commerce");
  await expect(page.locator('#navigation .nav-item[aria-label="Роли"]')).toHaveCount(0);
  await page.locator('#navigation .nav-item[aria-label="Обзор"]').click();
  await page.locator('#navigation .nav-item[aria-label="Единая очередь"]').click();
  const saved=host.getByLabel("Сохранённое представление");
  await saved.selectOption({label:"QA Заказы"});
  await expect(host.getByText("Страница 1 · 1 из 1",{exact:true})).toBeVisible();
  const row=host.locator(".staff-row").filter({hasText:"QA test order"});
  await row.getByRole("button",{name:"Участник",exact:true}).click();
  const dialog=page.getByRole("dialog",{name:"Карточка участника"});
  await expect(dialog).toContainText("Discord ID: 2");
  await expect(dialog).toContainText("QA test order");
  await dialog.locator(".staff-row").filter({hasText:"QA test order"}).getByRole("button",{name:"Открыть",exact:true}).click();
  await expect(page.locator("#breadcrumb")).toHaveText("Магазин заказов");
  const order=host.locator(".staff-row").filter({hasText:"QA test order"});
  await expect(order).toHaveCount(1);
  await order.getByRole("button",{name:"Управление",exact:true}).click();
  await order.getByLabel("Внутренняя заметка").fill("Черновик остаётся на месте");
  await page.locator("#notice-button").click();
  await expect(page.locator("#leave-dialog")).toBeVisible();
  await page.locator("#stay-here").click();
  await expect(order.getByLabel("Внутренняя заметка")).toHaveValue("Черновик остаётся на месте");
  await page.locator("#notice-button").click();
  await page.locator("#leave-anyway").click();
  await expect(page.locator("#breadcrumb")).toHaveText("Уведомления");
  await host.getByLabel("Тип уведомления").selectOption("order_new");
  const notice=host.locator(".portal-notice").filter({has:page.locator("strong").filter({hasText:/^Новый заказ$/})});
  await expect(notice).toHaveCount(1);
  await expect(host.locator(".portal-notice")).toHaveCount(1);
  await notice.getByRole("button",{name:"Открыть",exact:true}).click();
  await expect(host).toContainText("QA test order");
  expect(errors).toEqual([]);
});

test("Workspace 2.0: global search cancels stale requests and opens exact record", async ({page}) => {
  await login(page);
  let started;
  const requestStarted=new Promise(resolve=>{started=resolve;});
  await page.route("**/api/workspace/search?**", async route=>{
    const url=new URL(route.request().url());
    if(url.searchParams.get("q")==="Кандидат QA 01"){
      started();
      await new Promise(resolve=>setTimeout(resolve,650));
    }
    await route.continue().catch(()=>{});
  });
  await page.keyboard.press("Control+k");
  const field=page.locator("#command-input");
  await field.fill("Кандидат QA 01");
  await requestStarted;
  await field.fill("QA test order");
  const result=page.locator("#command-results").getByRole("option").filter({hasText:"QA test order"});
  await expect(result).toBeVisible();
  await expect(page.locator("#command-results")).not.toContainText("Кандидат QA 01");
  await result.click();
  await expect(page.locator("#breadcrumb")).toHaveText("Магазин заказов");
  await expect(page.locator("#portal-section")).toContainText("QA test order");
  await expect(page.locator("#portal-section")).not.toContainText("Каталог товаров");
});

test("Workspace 2.0: small screens keep bounded pages and no horizontal overflow",async({page})=>{
  await page.setViewportSize({width:390,height:844});
  await login(page);
  await page.locator("#menu-toggle").click();
  await page.locator('#navigation .nav-item[aria-label="Единая очередь"]').click();
  await expect(page.locator("#portal-section")).toContainText("Страница 1");
  await expect(page.locator(".ob-virtual-list")).toHaveCount(0);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
});

test("Moderation 2.0: linked violation, appeal decision history and score",async({page})=>{
  const errors=[];page.on("pageerror",e=>errors.push(e.message));
  await login(page);
  await page.locator('#navigation .nav-item[aria-label="Нарушения и апелляции"]').click();
  const host=page.locator("#portal-section");
  const card=host.locator(".staff-card").filter({has:page.getByRole("heading",{name:"Карточка нарушения",exact:true})});
  await card.getByLabel("Discord ID участника",{exact:true}).fill("2");
  await card.getByLabel("Название нарушения").fill("QA нарушение");
  await card.getByLabel("Описание и связь с правилами").fill("Проверенное нарушение правил.");
  await card.getByLabel("Баллы нарушения").fill("6");
  await card.getByLabel("Номера дел через запятую").fill("1");
  await card.getByRole("button",{name:"Создать карточку"}).click();
  await expect(host.getByText(/Баллы: 6 \/ 90 дн./)).toBeVisible();
  await expect(host.getByRole("heading",{name:/QA нарушение/})).toBeVisible();
  await host.getByLabel("Номер дела для апелляции").fill("1");
  await host.getByLabel("Текст апелляции").fill("Прошу пересмотреть решение по делу.");
  await host.getByRole("button",{name:"Зарегистрировать апелляцию"}).click();
  const appeal=host.locator(".staff-card").filter({has:page.locator("h3").filter({hasText:/^Апелляция #/})}).last();
  await expect(appeal).toHaveCount(1);
  await appeal.getByLabel("Решение по апелляции").selectOption("accepted");
  await appeal.getByLabel("Обоснование решения (видно участнику)").fill("Результат проверки.");
  await appeal.getByRole("button",{name:"Записать решение"}).click();
  await expect(appeal.getByRole("heading",{name:/Удовлетворена/})).toBeVisible();
  await appeal.getByRole("button",{name:"История рассмотрения"}).click();
  await expect(appeal).toContainText("Результат проверки.");
  await appeal.getByRole("button",{name:"Открыть дело"}).click();
  await expect(page.locator("#breadcrumb")).toHaveText("Модерация");
  await expect(host).toContainText("Карточка #1 · QA нарушение");
  expect(errors).toEqual([]);
});

test("Automation: builder, dry run, persisted rule, one-click disable and journal",async({page})=>{
  const errors=[];page.on("pageerror",e=>errors.push(e.message));
  await login(page);
  await page.locator('#navigation .nav-item[aria-label="Автоматизация"]').click();
  const host=page.locator("#portal-section");
  await host.getByLabel("Название сценария").fill("QA сценарий");
  await host.getByLabel("Событие",{exact:true}).selectOption("schedule");
  await host.getByLabel("Действие",{exact:true}).selectOption("notice");
  await host.getByLabel("Интервал (минуты)").fill("5");
  await host.getByRole("button",{name:"Тестовый запуск",exact:true}).click();
  await expect(host.getByText(/Сработает:.*без изменений/)).toBeVisible();
  await host.getByRole("button",{name:"Сохранить выключенным",exact:true}).click();
  const row=host.locator(".staff-card").filter({has:page.getByRole("heading",{name:/^#\d+ · QA сценарий$/})}).last();
  await expect(row).toHaveCount(1);
  await row.getByRole("button",{name:"Включить",exact:true}).click();
  await expect(row.getByRole("button",{name:"Отключить",exact:true})).toBeVisible();
  await row.getByRole("button",{name:"Отключить",exact:true}).click();
  await expect(row.getByRole("button",{name:"Включить",exact:true})).toBeVisible();
  await row.getByRole("button",{name:"Журнал выполнения"}).click();
  await expect(row).toContainText("Запусков ещё нет.");
  expect(errors).toEqual([]);
});

test("Community & Gaming: calendar, clan history, tournament result and ranking",async({page})=>{
  const errors=[];page.on("pageerror",error=>errors.push(error.message));
  await login(page);
  await page.locator('#navigation .nav-item[aria-label="Игровое сообщество"]').click();
  const host=page.locator("#portal-section");
  await expect(host.getByText(/QA Тренировка/)).toBeVisible();
  const alpha=host.locator(".staff-card").filter({has:page.getByRole("heading",{name:/^#\d+ · QA Alpha$/})}).last();
  await alpha.getByRole("button",{name:"История сессий"}).click();
  await expect(alpha.getByText(/QA Тренировка/)).toBeVisible();
  await page.locator('#navigation .nav-item[aria-label="Турниры"]').click();
  const cup=host.locator(".staff-card").filter({has:page.getByRole("heading",{name:/^#\d+ · QA Кубок$/})}).last();
  await expect(cup.getByText("QA Alpha")).toBeVisible();
  await cup.getByRole("button",{name:"Начать турнир"}).click();
  await cup.getByLabel("Счёт: QA Alpha").fill("2");
  await cup.getByLabel("Счёт: QA Bravo").fill("0");
  page.once("dialog",dialog=>dialog.accept());
  await cup.getByRole("button",{name:"Записать результат"}).click();
  await expect(cup.getByText("Чемпион: QA Alpha")).toBeVisible();
  await page.locator('#navigation .nav-item[aria-label="Игровое сообщество"]').click();
  await expect(host.getByText("3 оч. · 1 побед / 0 поражений")).toBeVisible();
  expect(errors).toEqual([]);
});
