"""NewSqadBot seller-managed store (real-currency orders, no payment execution)."""
from __future__ import annotations

import asyncio
import logging
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands

from app.core.permissions import can_manage_settings
from app.modules.store_views import (
    STATE_LABELS,
    StoreBuyerOrderView,
    StoreCatalogView,
    StorePanelView,
    StoreStaffOrderView,
    order_embed,
    product_embed,
)
from app.services import store as records
from app.ui.theme import BRAND_BLUE

log = logging.getLogger(__name__)
SAFE_PAYMENT_TEXT = (
    "Свяжитесь с продавцом для получения реквизитов и условий оплаты. "
    "Никогда не передавайте пароль Discord, токены или реквизиты карт в чат."
)


class Store(commands.Cog):
    store = app_commands.Group(name="store", description="NEW SQAD SHOP · реальные товары и заказы")

    def __init__(self, bot):
        self.bot = bot
        self._delivery_lock = asyncio.Lock()
        self._delivery_worker: asyncio.Task | None = None
        self._delivery_cursor = 0
        self._contact_lock = asyncio.Lock()
        self._expiry_cursor = 0
        bot.add_view(StorePanelView(self))

    async def cog_load(self) -> None:
        cursor = 0
        while True:
            batch = await records.open_orders(self.bot.database, self.bot.config.guild_id,
                                              after_id=cursor)
            if not batch:
                break
            for order in batch:
                if order.staff_message_id:
                    self.bot.add_view(StoreStaffOrderView(self, order.id),
                                      message_id=order.staff_message_id)
            cursor = batch[-1].id
        self._delivery_worker = asyncio.create_task(
            self._delivery_loop(), name="store-card-recovery")

    async def cog_unload(self) -> None:
        await self.stop_delivery()

    async def stop_delivery(self) -> None:
        worker, self._delivery_worker = self._delivery_worker, None
        if worker:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    async def _delivery_loop(self) -> None:
        await self.bot.wait_until_ready()
        while True:
            try:
                if self.bot.is_ready():
                    await self.expire_reserves()
                    await self.recover_cards()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Магазин: ошибка фонового восстановления карточек")
            await asyncio.sleep(30)

    async def expire_reserves(self) -> None:
        await records.expire_due(self.bot.database, self.bot.config.guild_id, limit=50)
        # Durable pending markers also cover expiry during checkout or a button click.
        pending = await records.pending_expirations(self.bot.database, self.bot.config.guild_id,
                                                     after_id=self._expiry_cursor)
        for order in pending:
            if await self.sync_staff(order):
                await self.notify_buyer(order)
                await records.ack_expiration(self.bot.database, order.guild_id, order.id)
            self._expiry_cursor = order.id
        if len(pending) < 25:
            self._expiry_cursor = 0

    async def recover_cards(self) -> None:
        batch = await records.open_orders(self.bot.database, self.bot.config.guild_id,
            missing_card=True, after_id=self._delivery_cursor, limit=25)
        if not batch:
            self._delivery_cursor = 0
            return
        for order in batch:
            try:
                await self.notify_new(order)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Магазин: ошибка восстановления заказа #%s", order.id)
            self._delivery_cursor = order.id
        if len(batch) < 25:
            self._delivery_cursor = 0

    def is_staff(self, interaction: discord.Interaction) -> bool:
        return (interaction.guild_id == self.bot.config.guild_id and
                can_manage_settings(interaction, self.bot.config.owner_ids))

    async def staff(self, interaction: discord.Interaction) -> bool:
        return self.is_staff(interaction)

    async def customer(self, interaction: discord.Interaction) -> bool:
        if (interaction.guild_id == self.bot.config.guild_id
                and isinstance(interaction.user, discord.Member)
                and not interaction.user.bot):
            return True
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "Магазин доступен только участникам сервера NEW SQAD.", ephemeral=True)
        return False

    async def staff_channel(self, guild: discord.Guild) -> discord.TextChannel | None:
        channel_id = await self.bot.database.get_setting(guild.id, "store_staff_channel_id")
        channel = guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            return None
        if channel.permissions_for(guild.default_role).view_channel:
            return None
        member = guild.me
        if member is None:
            return None
        perms = channel.permissions_for(member)
        if not (perms.view_channel and perms.send_messages and perms.embed_links):
            return None
        return channel

    async def ready_for_orders(self, guild: discord.Guild) -> bool:
        return (guild is not None and guild.id == self.bot.config.guild_id
                and await self.staff_channel(guild) is not None)

    async def payment_instructions(self, guild_id: int) -> str:
        return str(await self.bot.database.get_setting(
            guild_id, "store_payment_instructions", SAFE_PAYMENT_TEXT))

    async def notify_new(self, order) -> bool:
        # Checkout и фоновое восстановление используют одну блокировку.
        # Состояние перечитывается до обращения к Discord.
        async with self._delivery_lock:
            current = await records.order_by_id(self.bot.database, order.guild_id, order.id)
            if current is None or current.status not in records.OPEN_STATES:
                return False
            if current.staff_message_id:
                return True
            guild = self.bot.get_guild(current.guild_id)
            channel = await self.staff_channel(guild) if guild else None
            if channel is None:
                log.warning("Магазин: карточка заказа #%s ожидает приватного канала", current.id)
                return False
            view = StoreStaffOrderView(self, current.id)
            try:
                message = await channel.send(
                    content=f"**Заказ #{current.id:05d}.** Проверьте получение оплаты самостоятельно.",
                    embed=order_embed(current, staff=True), view=view,
                    nonce=str(current.interaction_id),
                    allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                log.warning("Магазин: карточка заказа #%s будет доставлена повторно", current.id)
                return False
            if await records.set_staff_message(self.bot.database, guild.id, current.id,
                                               channel.id, message.id):
                self.bot.add_view(view, message_id=message.id)
            return True

    async def notify_payment_reported(self, order) -> bool:
        guild = self.bot.get_guild(order.guild_id)
        channel = await self.staff_channel(guild) if guild else None
        if channel is None:
            log.warning("Магазин: оплата заявлена, но канал персонала недоступен, заказ #%s", order.id)
            return False
        try:
            await channel.send(
                f"**Заказ #{order.id:05d}: покупатель сообщил об оплате.** "
                "Проверьте поступление средств вручную, затем нажмите «Оплата проверена».",
                allowed_mentions=discord.AllowedMentions.none())
            return True
        except discord.HTTPException:
            log.warning("Магазин: сообщение о заявленной оплате #%s не доставлено", order.id)
            return False

    async def sync_staff(self, order) -> bool:
        async with self._delivery_lock:
            order = await records.order_by_id(self.bot.database, order.guild_id, order.id)
            if order is None or not order.staff_message_id or not order.staff_channel_id:
                return True
            guild = self.bot.get_guild(order.guild_id)
            channel = guild.get_channel(order.staff_channel_id) if guild else None
            if not isinstance(channel, discord.TextChannel):
                return False
            if channel.permissions_for(guild.default_role).view_channel:
                log.warning("Магазин: карточка #%s больше не в приватном канале", order.id)
                return False
            try:
                message = await channel.fetch_message(order.staff_message_id)
                view = (StoreStaffOrderView(self, order.id) if order.status in records.OPEN_STATES
                        else None)
                await message.edit(embed=order_embed(order, staff=True), view=view)
                return True
            except discord.NotFound:
                await records.clear_staff_message(self.bot.database, order.guild_id,
                                                  order.id, order.staff_message_id)
                return True
            except discord.HTTPException:
                log.warning("Магазин: карточка заказа #%s не обновилась; данные SQLite сохранены", order.id)
                return False

    async def notify_buyer(self, order) -> None:
        try:
            recipient = self.bot.get_user(order.user_id) or await self.bot.fetch_user(order.user_id)
            await recipient.send(
                content=f"Статус заказа #{order.id:05d}: {STATE_LABELS[order.status]}.",
                embed=order_embed(order), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.info("Магазин: покупателю #%s недоступны личные сообщения", order.user_id)

    async def buyer_action(self, interaction: discord.Interaction, order_id: int, action: str) -> None:
        if not await self.customer(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            order = await records.transition(
                self.bot.database, interaction.guild_id, order_id,
                actor_id=interaction.user.id, owner_id=interaction.user.id, action=action)
        except (PermissionError, ValueError) as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        if order is None:
            await interaction.followup.send(
                "Заказ не найден или его статус уже изменён. Используйте /store order.",
                ephemeral=True)
            return
        await self.sync_staff(order)
        if action == "report_payment":
            await self.notify_payment_reported(order)
        await interaction.followup.send(
            embed=order_embed(order),
            content=("Информация о заявленной оплате сохранена. "
                     "Оплата ещё не подтверждена." if action == "report_payment"
                     else "Заказ отменён. Зарезервированный остаток восстановлен."),
            ephemeral=True)

    async def staff_action(self, interaction: discord.Interaction, order_id: int, action: str) -> None:
        if not self.is_staff(interaction):
            await interaction.response.send_message("Только администратор магазина.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            order = await records.transition(self.bot.database, interaction.guild_id,
                order_id, actor_id=interaction.user.id, action=action, staff=True)
        except (PermissionError, ValueError) as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        if order is None:
            await interaction.followup.send(
                "Заказ уже изменён или этот переход статуса невозможен.", ephemeral=True)
            return
        await self.sync_staff(order)
        await self.notify_buyer(order)
        await interaction.followup.send(embed=order_embed(order, staff=True), ephemeral=True)

    async def show_my_orders(self, interaction: discord.Interaction, page: int = 1) -> None:
        entries = await records.orders(self.bot.database, interaction.guild_id,
                                       user_id=interaction.user.id, limit=10, offset=(page - 1)*10)
        if not entries:
            await interaction.response.send_message("У вас пока нет заказов.", ephemeral=True)
            return
        lines = [f"**#{order.id:05d}** · {discord.utils.escape_markdown(order.product_title)} "
                 f"· {records.format_money(order.price_minor, order.currency)} "
                 f"· {STATE_LABELS[order.status]}" for order in entries]
        await interaction.response.send_message("\n".join(lines)[:1900], ephemeral=True)

    @store.command(name="catalog", description="Посмотреть реальные товары магазина")
    async def catalog_command(self, interaction: discord.Interaction,
                              category: Literal["nitro_gift", "server_boost", "digital", "service", "other"] | None = None,
                              search: str = "") -> None:
        if not await self.customer(interaction):
            return
        entries = await records.products(self.bot.database, interaction.guild_id, public=True)
        query = search.casefold().strip()
        entries = [item for item in entries if (category is None or item.category == category)
            and (not query or query in " ".join((item.title, item.sku, item.subcategory, item.variant)).casefold())]
        if not entries:
            await interaction.response.send_message("Магазин пока пуст.", ephemeral=True)
            return
        await interaction.response.send_message(
            embed=discord.Embed(title="NEW SQAD SHOP", description=(
                "Выберите товар из каталога. Оплата и передача товаров выполняются "
                "продавцом вручную; бот только регистрирует заказ."), color=BRAND_BLUE),
            view=StoreCatalogView(self, interaction.user.id, entries), ephemeral=True)

    @store.command(name="my", description="Список ваших заказов")
    async def my_command(self, interaction: discord.Interaction,
                         page: app_commands.Range[int, 1, 10000] = 1) -> None:
        if await self.customer(interaction):
            await self.show_my_orders(interaction, page)

    @store.command(name="order", description="Статус заказа по номеру")
    async def order_command(self, interaction: discord.Interaction, number: int) -> None:
        if not await self.customer(interaction):
            return
        order = await records.order_by_id(self.bot.database, interaction.guild_id, number)
        if order is None or (order.user_id != interaction.user.id and not self.is_staff(interaction)):
            await interaction.response.send_message("Заказ не найден.", ephemeral=True)
            return
        can_edit = order.user_id == interaction.user.id and order.status in (
            "awaiting_payment", "payment_reported")
        view = (StoreBuyerOrderView(self, interaction.user.id, order.id) if can_edit else None)
        instructions = (await self.payment_instructions(interaction.guild_id)
                        if order.status == "awaiting_payment" and order.user_id == interaction.user.id
                        else "")
        staff = self.is_staff(interaction)
        note = ("\nВнутренняя заметка: " + order.seller_note) if staff and order.seller_note else ""
        content = discord.utils.escape_mentions(instructions + note).strip() or None
        await interaction.response.send_message(embed=order_embed(
            order, staff=staff), view=view, ephemeral=True, content=content,
            allowed_mentions=discord.AllowedMentions.none())

    @store.command(name="add", description="Добавить товар с реальной ценой")
    @app_commands.describe(price="Цена, например 399.00", stock="-1 для безлимита")
    async def add_command(self, interaction: discord.Interaction,
                          sku: str, title: str, price: str,
                          currency: Literal["RUB", "EUR", "USD"] = "RUB",
                          category: Literal["nitro_gift", "server_boost", "digital", "service", "other"] = "digital",
                          description: str = "", stock: int = -1, subcategory: str = "",
                          variant: str = "", image_url: str = "", fulfillment_hours: int | None = None) -> None:
        if not self.is_staff(interaction):
            await interaction.response.send_message("Только администратор магазина.", ephemeral=True)
            return
        if await records.product_by_sku(self.bot.database, interaction.guild_id, sku):
            await interaction.response.send_message(
                "Такой артикул уже существует. Измените товар через веб-консоль.", ephemeral=True)
            return
        try:
            item = await records.save_product(self.bot.database, interaction.guild_id,
                sku=sku, title=title, description=description, category=category,
                price_minor=records.parse_price(price), currency=currency,
                stock=None if stock == -1 else stock, create_only=True, actor_id=interaction.user.id,
                subcategory=subcategory, variant=variant, image_url=image_url, fulfillment_hours=fulfillment_hours)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(embed=product_embed(item), ephemeral=True)

    @store.command(name="stock", description="Изменить доступное количество товара")
    @app_commands.describe(quantity="-1 для безлимита, 0 означает нет в наличии")
    async def stock_command(self, interaction: discord.Interaction,
                            sku: str, quantity: int) -> None:
        if not self.is_staff(interaction):
            await interaction.response.send_message("Только администратор магазина.", ephemeral=True)
            return
        item = await records.product_by_sku(self.bot.database, interaction.guild_id, sku)
        if item is None:
            await interaction.response.send_message("Товар не найден.", ephemeral=True)
            return
        try:
            saved = await records.change_product(self.bot.database, interaction.guild_id, sku,
                                                   stock=None if quantity == -1 else quantity, actor_id=interaction.user.id)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(embed=product_embed(saved), ephemeral=True)

    @store.command(name="toggle", description="Показать/скрыть товар в каталоге")
    async def toggle_command(self, interaction: discord.Interaction,
                             sku: str, enabled: bool) -> None:
        if not self.is_staff(interaction):
            await interaction.response.send_message("Только администратор магазина.", ephemeral=True)
            return
        item = await records.product_by_sku(self.bot.database, interaction.guild_id, sku)
        if item is None:
            await interaction.response.send_message("Товар не найден.", ephemeral=True)
            return
        try:
            saved = await records.change_product(self.bot.database, interaction.guild_id, sku,
                                                   active=enabled, actor_id=interaction.user.id)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(
            f"**{discord.utils.escape_markdown(saved.title)}**: "
            f"{'доступен' if saved.active else 'скрыт'} в каталоге.", ephemeral=True)

    @store.command(name="settings", description="Приватный канал, куда приходят заказы")
    async def settings_command(self, interaction: discord.Interaction,
                               orders_channel: discord.TextChannel) -> None:
        if not self.is_staff(interaction):
            await interaction.response.send_message("Только администратор магазина.", ephemeral=True)
            return
        if orders_channel.guild.id != interaction.guild_id or (
                orders_channel.permissions_for(interaction.guild.default_role).view_channel):
            await interaction.response.send_message(
                "Выберите приватный канал, невидимый для @everyone.", ephemeral=True)
            return
        perms = orders_channel.permissions_for(interaction.guild.me)
        if not (perms.view_channel and perms.send_messages and perms.embed_links):
            await interaction.response.send_message(
                "Боту нужны View Channel, Send Messages и Embed Links в канале.", ephemeral=True)
            return
        await self.bot.database.set_setting(interaction.guild_id, "store_staff_channel_id",
            orders_channel.id, actor_id=interaction.user.id)
        await interaction.response.send_message(
            f"Заказы будут приходить в {orders_channel.mention}.", ephemeral=True)

    @store.command(name="payment", description="Инструкция покупателю по оплате (не принимать оплату ботом)")
    async def payment_command(self, interaction: discord.Interaction, instruction: str) -> None:
        if not self.is_staff(interaction):
            await interaction.response.send_message("Только администратор магазина.", ephemeral=True)
            return
        if not 20 <= len(instruction.strip()) <= 650:
            await interaction.response.send_message(
                "Инструкция: от 20 до 650 символов.", ephemeral=True)
            return
        await self.bot.database.set_setting(interaction.guild_id, "store_payment_instructions",
            instruction.strip(), actor_id=interaction.user.id)
        await interaction.response.send_message("Инструкция оплаты сохранена.", ephemeral=True)

    @store.command(name="panel", description="Опубликовать магазин в указанном канале")
    async def panel_command(self, interaction: discord.Interaction,
                            channel: discord.TextChannel) -> None:
        if not self.is_staff(interaction):
            await interaction.response.send_message("Только администратор магазина.", ephemeral=True)
            return
        if channel.guild.id != interaction.guild_id:
            await interaction.response.send_message("Чужой канал.", ephemeral=True)
            return
        if not await self.ready_for_orders(interaction.guild):
            await interaction.response.send_message(
                "Сначала настройте закрытый канал заказов: /store settings.", ephemeral=True)
            return
        embed = discord.Embed(title="NEW SQAD · МАГАЗИН",
            description=(
                "Nitro, подарочные подписки, бусты и другие товары — "
                "только при наличии разрешённых способов передачи.\n\n"
                "**Как заказать**\n"
                "1. Откройте каталог и выберите товар.\n"
                "2. Укажите количество и подтвердите заказ.\n"
                "3. Получите номер заказа и инструкцию продавца.\n"
                "4. После оплаты сообщите через кнопку «Я оплатил».\n"
                "5. Продавец проверит оплату и выполнит заказ.\n\n"
                "Никогда не передавайте пароли, токены и данные карты."),
            color=BRAND_BLUE)
        try:
            message = await channel.send(embed=embed, view=StorePanelView(self),
                allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await interaction.response.send_message(
                "Не удалось отправить панель. Проверьте права бота.", ephemeral=True)
            return
        await records.register_panel(self.bot.database, interaction.guild_id, channel.id,
                                     message.id, interaction.user.id)
        await interaction.response.send_message(
            f"Магазин опубликован в {channel.mention}.", ephemeral=True)

    @store.command(name="orders", description="Последние заказы для продавца")
    async def orders_command(self, interaction: discord.Interaction,
                             status: Literal["awaiting_payment", "payment_reported", "processing", "completed", "cancelled"] | None = None,
                             search: str = "", page: app_commands.Range[int, 1, 10000] = 1) -> None:
        if not self.is_staff(interaction):
            await interaction.response.send_message("Только администратор магазина.", ephemeral=True)
            return
        rows = await records.orders(self.bot.database, interaction.guild_id, limit=10,
            status=status, q=search[:100].strip(), offset=(page-1)*10, priority_first=True)
        lines = [f"**#{o.id:05d}** · <@{o.user_id}> · {discord.utils.escape_markdown(o.product_title)}"
                 f" · {records.format_money(o.price_minor, o.currency)} · {STATE_LABELS[o.status]}"
                 for o in rows]
        await interaction.response.send_message(
            "\n".join(lines)[:1900] if lines else "Заказов пока нет.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

    @store.command(name="status", description="Изменить состояние заказа (только продавец)")
    async def status_command(self, interaction: discord.Interaction, number: int,
                             action: Literal["confirm_payment", "complete", "cancel"]) -> None:
        await self.staff_action(interaction, number, action)

    async def contact_channel(self, order_id: int, actor_id: int, *, staff: bool = False):
        guild_id = self.bot.config.guild_id
        async with self._contact_lock:
            order = await records.order_by_id(self.bot.database, guild_id, order_id)
            if order is None or (not staff and order.user_id != actor_id):
                raise ValueError("Заказ не найден.")
            guild = self.bot.get_guild(guild_id)
            staff_channel = await self.staff_channel(guild) if guild else None
            if staff_channel is None or not guild.me.guild_permissions.manage_channels:
                raise ValueError("Настройте приватный канал персонала и право Manage Channels.")
            buyer = guild.get_member(order.user_id)
            if buyer is None:
                try:
                    buyer = await guild.fetch_member(order.user_id)
                except discord.HTTPException as exc:
                    raise ValueError("Покупатель недоступен на сервере.") from exc
            owner_ids = set(self.bot.config.owner_ids) | {guild.owner_id}
            allowed_members = owner_ids | {buyer.id, guild.me.id}
            def safe(channel):
                return (isinstance(channel, discord.TextChannel)
                    and not channel.permissions_for(guild.default_role).view_channel
                    and channel.permissions_for(buyer).view_channel
                    and all(not perms.view_channel or (isinstance(target, discord.Member) and target.id in allowed_members)
                            for target, perms in channel.overwrites.items()))
            topic = f"NewSqadBot order {order.id}; buyer {order.user_id}"
            if order.contact_channel_id:
                channel = guild.get_channel(order.contact_channel_id)
                if channel is None:
                    try:
                        channel = await guild.fetch_channel(order.contact_channel_id)
                    except discord.NotFound:
                        channel = None
                if channel is not None:
                    if not safe(channel):
                        raise ValueError("Канал заказа настроен небезопасно. Проверьте права Discord.")
                    return channel
            # Recover a channel created immediately before a process crash, without duplicates.
            recovered = [ch for ch in guild.text_channels if ch.topic == topic]
            if len(recovered) == 1 and safe(recovered[0]) and await records.set_contact_channel(self.bot.database, guild_id,
                    order.id, recovered[0].id, expected=order.contact_channel_id):
                return recovered[0]
            if recovered:
                raise ValueError("Найдены существующие каналы заказа. Проверьте их вручную.")
            overwrites = {
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True,
                    read_message_history=True, manage_channels=True),
                buyer: discord.PermissionOverwrite(view_channel=True, send_messages=True,
                    read_message_history=True),
            }
            # Explicitly allow configured owners (admins already bypass overwrites).
            for uid in owner_ids:
                member = guild.get_member(uid)
                if member:
                    overwrites[member] = discord.PermissionOverwrite(view_channel=True,
                        send_messages=True, read_message_history=True)
            channel = await guild.create_text_channel(f"order-{order.id:05d}",
                category=staff_channel.category, overwrites=overwrites,
                topic=topic,
                reason=f"Private store order {order.id}")
            if not await records.set_contact_channel(self.bot.database, guild_id, order.id,
                    channel.id, expected=order.contact_channel_id):
                await channel.delete(reason="Duplicate order contact channel")
                raise ValueError("Канал уже создан. Повторите запрос.")
            return channel

    @store.command(name="contact", description="Открыть приватный канал связи по заказу")
    async def contact_command(self, interaction: discord.Interaction, number: int) -> None:
        if not await self.customer(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            channel = await self.contact_channel(number, interaction.user.id, staff=self.is_staff(interaction))
            await interaction.followup.send(f"Канал заказа: {channel.mention}", ephemeral=True)
        except (ValueError, discord.HTTPException) as exc:
            await interaction.followup.send(f"Канал недоступен: {exc}", ephemeral=True)

    @store.command(name="reserve", description="Настроить срок новых резервов в минутах")
    async def reserve_command(self, interaction: discord.Interaction, minutes: int) -> None:
        if not self.is_staff(interaction):
            await interaction.response.send_message("Только администратор магазина.", ephemeral=True)
            return
        try:
            await self.bot.database.set_setting(interaction.guild_id, "store_reservation_minutes",
                records.validate_reservation(minutes), actor_id=interaction.user.id)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message("Срок новых резервов сохранён.", ephemeral=True)

    @store.command(name="promo", description="Создать или изменить промокод")
    async def promo_command(self, interaction: discord.Interaction, code: str, percent: int,
                            max_uses: int | None = None, active: bool = True) -> None:
        if not self.is_staff(interaction):
            await interaction.response.send_message("Только администратор магазина.", ephemeral=True)
            return
        try:
            promo = await records.save_promo(self.bot.database, interaction.guild_id, code=code,
                percent=percent, max_uses=max_uses, active=active)
            await interaction.response.send_message(f"{promo.code}: {promo.percent}% · применений {promo.uses}", ephemeral=True)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)

    @store.command(name="manage", description="Приоритет, ответственный, заметка или спор по заказу")
    async def manage_command(self, interaction: discord.Interaction, number: int,
                             priority: Literal[0, 1, 2] | None = None,
                             assignee: discord.Member | None = None, note: str | None = None,
                             dispute: Literal["open", "resolved"] | None = None,
                             clear_assignee: bool = False) -> None:
        if not self.is_staff(interaction):
            await interaction.response.send_message("Только администратор магазина.", ephemeral=True)
            return
        if assignee and clear_assignee:
            await interaction.response.send_message("Выберите назначение или снятие ответственного.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        kwargs = {k: v for k, v in {"priority": priority, "seller_note": note,
                  "dispute_status": dispute}.items() if v is not None}
        if assignee or clear_assignee:
            kwargs["assignee_id"] = assignee.id if assignee else None
        try:
            order = await records.update_order(self.bot.database, interaction.guild_id, number,
                actor_id=interaction.user.id, **kwargs)
            await self.sync_staff(order)
            await interaction.followup.send(embed=order_embed(order, staff=True), ephemeral=True,
                content=f"Заметка продавца: {discord.utils.escape_mentions(order.seller_note) or '—'}",
                allowed_mentions=discord.AllowedMentions.none())
        except ValueError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)

    @store.command(name="refund", description="Учесть уже выполненный вручную возврат")
    async def refund_command(self, interaction: discord.Interaction, number: int, amount: str,
                             already_refunded: str = "0") -> None:
        if not self.is_staff(interaction):
            await interaction.response.send_message("Только администратор магазина.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            order = await records.update_order(self.bot.database, interaction.guild_id, number,
                actor_id=interaction.user.id, refund_minor=records.parse_price(amount),
                expected_refunded_minor=0 if already_refunded == "0" else records.parse_price(already_refunded))
            await self.sync_staff(order)
            await interaction.followup.send(embed=order_embed(order, staff=True), ephemeral=True,
                content="Возврат записан в журнал. Бот не переводит деньги.")
        except ValueError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)

    @store.command(name="ledger", description="Последние операции с остатком товара")
    async def ledger_command(self, interaction: discord.Interaction, sku: str,
                             page: app_commands.Range[int, 1, 10000] = 1) -> None:
        if not self.is_staff(interaction):
            await interaction.response.send_message("Только администратор магазина.", ephemeral=True)
            return
        product = await records.product_by_sku(self.bot.database, interaction.guild_id, sku)
        if not product:
            await interaction.response.send_message("Товар не найден.", ephemeral=True)
            return
        rows = await records.stock_movements(self.bot.database, interaction.guild_id,
            product_id=product.id, limit=15, offset=(page-1)*15)
        def stock(value):
            return "∞" if value is None else str(value)
        lines = [f"<t:{r.created_at}:f> · {r.reason} · {stock(r.before_stock)} → {stock(r.after_stock)}"
                 + (f" · #{r.order_id}" if r.order_id else "") for r in rows]
        await interaction.response.send_message("\n".join(lines) or "Записей нет.", ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(Store(bot), guild=discord.Object(id=bot.config.guild_id))
