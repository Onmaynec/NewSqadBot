"""Игровые профили, постоянные составы и турниры в Discord."""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from app.core.permissions import can_manage_settings
from app.services import events, gaming
from app.ui.theme import card, notice

log = logging.getLogger(__name__)
MENTIONS = discord.AllowedMentions.none()


def safe(value):
    return discord.utils.escape_markdown(discord.utils.escape_mentions(str(value)))


def lines_message(lines):
    lines = list(lines)
    text = "\n".join(lines) or "Пока нет записей."
    return text if len(text) <= 3900 else text[:3800].rsplit("\n", 1)[0] + "\n…"


async def answer(i, title, lines):
    sender = i.followup.send if i.response.is_done() else i.response.send_message
    await sender(embed=card(title, lines_message(lines)), ephemeral=True, allowed_mentions=MENTIONS)


class Gaming(commands.Cog):
    squad = app_commands.Group(name="squad", description="Постоянные игровые составы и кланы")
    tournament = app_commands.Group(name="tournament", description="Турнирные сетки NewSquad")

    def __init__(self, bot):
        self.bot = bot
        self.db = bot.database

    async def allowed(self, i, *, staff=False):
        party = self.bot.get_cog("PartyFinder")
        ok = (i.guild_id == self.bot.config.guild_id and party is not None and await party.enabled()
              and (can_manage_settings(i, self.bot.config.owner_ids) if staff else await party.permitted(i.user)))
        if not ok:
            await i.response.send_message(embed=notice("Игровой модуль недоступен или недостаточно прав.", kind="warning"),
                                          ephemeral=True)
        return ok

    async def run(self, i, operation, *args, staff=False, text="Готово.", **kwargs):
        if not await self.allowed(i, staff=staff):
            return
        await i.response.defer(ephemeral=True, thinking=True)
        try:
            result = await operation(self.db, i.guild_id, *args, **kwargs)
            await answer(i, "NewSquad / Игровое сообщество", [text.format(result=result)])
        except ValueError as exc:
            await answer(i, "NewSquad / Проверьте данные", [str(exc)])

    @squad.command(name="create", description="Создать постоянный состав или клан")
    @app_commands.choices(kind=[app_commands.Choice(name="Группа", value="group"), app_commands.Choice(name="Клан", value="clan")])
    async def create(self, i: discord.Interaction, name: str, game: str, kind: str = "group"):
        await self.run(i, gaming.create_group, i.user.id, name, game, kind, text="Состав #{result} создан. Вы капитан.")

    @squad.command(name="invite", description="Пригласить участника в состав на 7 дней")
    async def invite(self, i: discord.Interaction, number: int, member: discord.Member):
        if not await self.allowed(i):
            return
        if not await self.bot.get_cog("PartyFinder").permitted(member):
            await answer(i, "Приглашение", ["Участник не допущен к игровому модулю."])
            return
        await i.response.defer(ephemeral=True, thinking=True)
        try:
            await gaming.invite(self.db, i.guild_id, number, i.user.id, member.id)
        except ValueError as exc:
            await answer(i, "Приглашение", [str(exc)])
            return
        try:
            await member.send(f"NewSquad: вас пригласили в состав #{number}. На сервере используйте /squad accept number:{number}.",
                              allowed_mentions=MENTIONS)
            delivered = "Приглашение отправлено."
        except discord.HTTPException:
            delivered = "Приглашение сохранено. Личные сообщения недоступны — участник может принять его через /squad accept."
        await answer(i, "Приглашение", [delivered])

    @squad.command(name="accept", description="Принять приглашение в состав")
    async def accept(self, i: discord.Interaction, number: int):
        await self.run(i, gaming.accept, number, i.user.id, text="Вы вступили в состав.")

    @squad.command(name="leave", description="Покинуть состав или отклонить приглашение")
    async def leave(self, i: discord.Interaction, number: int):
        await self.run(i, gaming.remove, number, i.user.id, i.user.id, text="Участие отменено.")

    @squad.command(name="remove", description="Исключить участника или отменить его приглашение")
    async def remove(self, i: discord.Interaction, number: int, member: discord.Member):
        await self.run(i, gaming.remove, number, i.user.id, member.id)

    @squad.command(name="transfer", description="Передать капитанство участнику")
    async def transfer(self, i: discord.Interaction, number: int, member: discord.Member):
        if not await self.allowed(i):
            return
        if not await self.bot.get_cog("PartyFinder").permitted(member):
            await answer(i, "Капитанство", ["Новый капитан должен быть допущен к игровому модулю."])
            return
        await self.run(i, gaming.transfer, number, i.user.id, member.id, text="Капитанство передано.")

    @squad.command(name="archive", description="Архивировать состав без удаления истории")
    async def archive(self, i: discord.Interaction, number: int):
        await self.run(i, gaming.archive, number, i.user.id, text="Состав архивирован.")

    @squad.command(name="list", description="Список постоянных составов")
    async def list_squads(self, i: discord.Interaction, game: str | None = None, mine: bool = False):
        if await self.allowed(i):
            try:
                data = await gaming.groups(self.db, i.guild_id, game=game, user=i.user.id if mine else None)
                await answer(i, "NewSquad / Составы", [f"#{r['id']} · {safe(r['name'])} · {safe(r['game'])} · "
                    f"{len(r['members'])} чел. · {'клан' if r['kind']=='clan' else 'группа'}"
                    + (" · приглашён ( /squad accept )" if r["my_status"] == "invited" else "") for r in data])
            except ValueError as exc:
                await answer(i, "Составы", [str(exc)])

    @squad.command(name="roster", description="Посмотреть состав и его капитана")
    async def roster(self, i: discord.Interaction, number: int):
        if await self.allowed(i):
            rows = await gaming.groups(self.db, i.guild_id, group_id=number)
            await answer(i, "NewSquad / Состав", [f"**{safe(r['name'])}** · {safe(r['game'])}\n"
                f"Капитан: <@{r['captain_id']}>\n" + "\n".join(f"<@{uid}>" for uid in r["members"]) for r in rows])

    @squad.command(name="play", description="Открыть игровую сессию состава с временной голосовой комнатой")
    async def play(self, i: discord.Interaction, number: int, capacity: app_commands.Range[int, 2, 25] = 5,
                   expires_in: str = "6h"):
        if not await self.allowed(i):
            return
        rows = await gaming.groups(self.db, i.guild_id, group_id=number)
        if not rows or rows[0]["captain_id"] != str(i.user.id) or rows[0]["archived"]:
            await answer(i, "Сессия", ["Доступно капитану активного состава."])
            return
        g = rows[0]
        party = self.bot.get_cog("PartyFinder")
        await party.create.callback(party, i, g["game"], f"Игровая сессия состава {g['name']}", capacity,
                                    expires_in, None, True, number)

    @squad.command(name="training", description="Запланировать тренировку только для участников состава")
    async def training(self, i: discord.Interaction, number: int, title: str, starts: str,
                       channel: discord.TextChannel, duration_minutes: app_commands.Range[int, 15, 240] = 90,
                       timezone_name: str | None = None):
        if not await self.allowed(i):
            return
        cog = self.bot.get_cog("Events")
        if (not cog or not await cog._enabled("events_enabled") or channel.guild.id != i.guild_id
                or not channel.permissions_for(i.user).send_messages):
            await answer(i, "Тренировка", ["Мероприятия отключены или нет доступа к каналу."])
            return
        await i.response.defer(ephemeral=True, thinking=True)
        try:
            tz = timezone_name or self.bot.config.timezone
            row = await gaming.training(self.db, i.guild_id, number, i.user.id, title=title,
                starts_at=events.local_to_utc(starts, tz), timezone_name=tz, channel_id=channel.id,
                duration_minutes=duration_minutes)
        except ValueError as exc:
            await answer(i, "Тренировка", [str(exc)])
            return
        try:
            await cog._schedule_event(row)
            await cog._publish_event(row)
            msg = f"Тренировка #{row.id} опубликована."
        except Exception:
            log.exception("Тренировка сохранена event=%s", row.id)
            msg = f"Тренировка #{row.id} сохранена; восстановление публикации/расписания при перезапуске."
        await answer(i, "Тренировка", [msg])

    @squad.command(name="history", description="История игровых сессий и тренировок состава")
    async def history(self, i: discord.Interaction, number: int):
        if await self.allowed(i):
            try:
                data = await gaming.group_history(self.db, i.guild_id, number)
                await answer(i, "NewSquad / История", [f"{'Тренировка' if r['kind']=='training' else 'Игра'} #{r['id']} · "
                    f"{safe(r['title'])} · <t:{r['starts_at']}:f> · {r['status']}" for r in data])
            except ValueError as exc:
                await answer(i, "История", [str(exc)])

    @squad.command(name="ranking", description="Рейтинг кланов по победам в турнирах")
    async def ranking(self, i: discord.Interaction, game: str | None = None):
        if await self.allowed(i):
            try:
                data = await gaming.rankings(self.db, i.guild_id, game)
                await answer(i, "NewSquad / Рейтинг кланов", [f"{n}. {safe(r['name'])} · {safe(r['game'])} · "
                    f"{r['points']} оч. · {r['wins']} побед / {r['losses']} поражений" for n,r in enumerate(data,1)])
            except ValueError as exc:
                await answer(i, "Рейтинг", [str(exc)])

    @tournament.command(name="create", description="Создать турнир на выбывание (администрация)")
    @app_commands.choices(capacity=[app_commands.Choice(name=str(n),value=n) for n in (2,4,8,16)])
    async def create_tournament(self, i: discord.Interaction, title: str, game: str, capacity: int,
                                team_size: app_commands.Range[int, 1, 25]):
        await self.run(i, gaming.create_tournament, i.user.id, title, game, capacity, team_size,
                       staff=True, text="Турнир #{result} создан. Регистрация открыта.")

    @tournament.command(name="join", description="Капитан регистрирует свой состав")
    async def join(self, i: discord.Interaction, number: int, squad: int):
        await self.run(i, gaming.register_team, number, squad, i.user.id, text="Состав зарегистрирован.")

    @tournament.command(name="leave", description="Снять состав с регистрации до старта")
    async def withdraw(self, i: discord.Interaction, number: int, squad: int):
        await self.run(i, gaming.withdraw_team, number, squad, i.user.id, text="Регистрация отменена.")

    @tournament.command(name="start", description="Зафиксировать составы и построить турнирную сетку")
    async def start(self, i: discord.Interaction, number: int):
        await self.run(i, gaming.start_tournament, number, actor=i.user.id, staff=True, text="Сетка сформирована.")

    @tournament.command(name="cancel", description="Отменить незавершённый турнир")
    async def cancel(self, i: discord.Interaction, number: int):
        await self.run(i, gaming.cancel_tournament, number, actor=i.user.id, staff=True, text="Турнир отменён.")

    @tournament.command(name="result", description="Записать результат матча и продвинуть победителя")
    async def result(self, i: discord.Interaction, number: int, match: int,
                     left: app_commands.Range[int, 0, 999], right: app_commands.Range[int, 0, 999]):
        await self.run(i, gaming.report, number, match, i.user.id, left, right, staff=True,
                       text="Победитель — состав #{result}. Сетка обновлена.")

    @tournament.command(name="list", description="Посмотреть турниры и регистрацию")
    async def list_tournament(self, i: discord.Interaction):
        if await self.allowed(i):
            rows = await gaming.tournaments(self.db, i.guild_id)
            await answer(i, "NewSquad / Турниры", [f"#{t['id']} · {safe(t['title'])} · {safe(t['game'])} · "
                f"{len(t['entries'])}/{t['capacity']} команд · {t['status']}" for t in rows])

    @tournament.command(name="bracket", description="Посмотреть сетку, счёт матчей и победителя")
    async def bracket(self, i: discord.Interaction, number: int):
        if await self.allowed(i):
            rows = await gaming.tournaments(self.db, i.guild_id, number)
            if not rows:
                await answer(i, "Турнир", ["Турнир не найден."])
                return
            t = rows[0]
            desc = [f"**{safe(t['title'])}** · {t['status']}", "Команды: " + ", ".join(safe(e["name"]) for e in t["entries"])]
            desc += [f"Раунд {m['round']} · матч #{m['id']}: {safe(m['left'] or '—')} — {safe(m['right'] or '—')} "
                     + (f"({m['left_score']}:{m['right_score']})" if m["winner"] else "") for m in t["matches"]]
            if t["champion"]:
                desc.append(f"**Чемпион: {safe(t['champion'])}**")
            await answer(i, "NewSquad / Турнирная сетка", desc)
