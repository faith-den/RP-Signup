import asyncio
import json
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import tasks

import config as C

IST = ZoneInfo("Asia/Kolkata")
STATE_FILE = "state.json"
lock = asyncio.Lock()

# ---------------- state ----------------
def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"message_id": None, "channel_id": None, "event_ts": None,
            "open": False, "main": [], "subs": [], "posted": []}

def save_state():
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f)

state = load_state()

# ---------------- embed ----------------
def roster_text(ids):
    if not ids:
        return "```No Participants Yet```"
    return "\n".join(f"`{i+1}.` <@{uid}>" for i, uid in enumerate(ids))

def build_embed():
    is_open = state["open"]
    title = "🔔 RP Ticket — OPEN" if is_open else "🔔 RP Ticket — CLOSED"
    status = ("✅ **Registration Is Open!**" if is_open
              else "🛑 **Registration Is Closed!**")
    desc = f"🗺️ **Map:** {C.MAP_NAME}\n{status}"
    if state["event_ts"]:
        desc += f"\n⏰ **Event starts:** <t:{state['event_ts']}:t> (<t:{state['event_ts']}:R>)"
    e = discord.Embed(title=title, description=desc,
                      color=0x2ECC71 if is_open else 0xE74C3C)
    e.add_field(name=f"Main Roster ({len(state['main'])}/{C.MAIN_LIMIT}):",
                value=roster_text(state["main"]), inline=False)
    e.add_field(name=f"Subs Roster ({len(state['subs'])}/{C.SUBS_LIMIT}):",
                value=roster_text(state["subs"]), inline=False)
    if C.LOGO_URL.startswith("http"):
        e.set_thumbnail(url=C.LOGO_URL)
    return e

# ---------------- view ----------------
def can_drag(member: discord.Member) -> bool:
    if member.guild_permissions.manage_guild or member.guild_permissions.administrator:
        return True
    return any(r.id in C.DRAG_ROLE_IDS for r in member.roles)

class RPView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        if not state["open"]:
            for child in self.children:
                if child.custom_id in ("rp_join", "rp_leave", "rp_swap"):
                    child.disabled = True

    async def refresh(self, interaction: discord.Interaction):
        save_state()
        await interaction.response.edit_message(embed=build_embed(), view=RPView())

    @discord.ui.button(label="Join", style=discord.ButtonStyle.success, emoji="✅", custom_id="rp_join")
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with lock:
            uid = interaction.user.id
            if uid in state["main"] or uid in state["subs"]:
                return await interaction.response.send_message("You are already registered.", ephemeral=True)
            if len(state["main"]) < C.MAIN_LIMIT:
                state["main"].append(uid)
            elif len(state["subs"]) < C.SUBS_LIMIT:
                state["subs"].append(uid)
            else:
                return await interaction.response.send_message("Both rosters are full.", ephemeral=True)
            await self.refresh(interaction)

    @discord.ui.button(label="Leave", style=discord.ButtonStyle.danger, emoji="❌", custom_id="rp_leave")
    async def leave(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with lock:
            uid = interaction.user.id
            if uid in state["main"]:
                state["main"].remove(uid)
                if state["subs"]:                      # auto-promote first sub
                    state["main"].append(state["subs"].pop(0))
            elif uid in state["subs"]:
                state["subs"].remove(uid)
            else:
                return await interaction.response.send_message("You are not registered.", ephemeral=True)
            await self.refresh(interaction)

    @discord.ui.button(label="Swap", style=discord.ButtonStyle.secondary, emoji="🔄", custom_id="rp_swap")
    async def swap(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with lock:
            uid = interaction.user.id
            if uid in state["main"]:
                if len(state["subs"]) >= C.SUBS_LIMIT:
                    return await interaction.response.send_message("Subs roster is full.", ephemeral=True)
                state["main"].remove(uid)
                state["subs"].append(uid)
            elif uid in state["subs"]:
                if len(state["main"]) >= C.MAIN_LIMIT:
                    return await interaction.response.send_message("Main roster is full.", ephemeral=True)
                state["subs"].remove(uid)
                state["main"].append(uid)
            else:
                return await interaction.response.send_message("Join first, then swap.", ephemeral=True)
            await self.refresh(interaction)

    @discord.ui.button(label="Drag RP Voice", style=discord.ButtonStyle.primary, emoji="🎙️", custom_id="rp_drag")
    async def drag(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not can_drag(interaction.user):
            return await interaction.response.send_message("You don't have permission to use this.", ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        target = interaction.guild.get_channel(C.RP_VOICE_CHANNEL_ID)
        if not isinstance(target, discord.VoiceChannel):
            return await interaction.followup.send("RP voice channel not found. Check config.py.", ephemeral=True)

        ids = list(state["main"]) + (list(state["subs"]) if C.DRAG_SUBS_TOO else [])
        moved, not_in_vc, failed = [], [], []
        for uid in ids:
            member = interaction.guild.get_member(uid)
            if member is None:
                failed.append(f"<@{uid}>")
                continue
            if member.voice is None or member.voice.channel is None:
                not_in_vc.append(member.mention)
                continue
            if member.voice.channel.id == target.id:
                moved.append(member.mention)
                continue
            try:
                await member.move_to(target, reason=f"RP Register drag by {interaction.user}")
                moved.append(member.mention)
                await asyncio.sleep(0.3)   # avoid rate limits
            except discord.HTTPException:
                failed.append(member.mention)

        msg = f"✅ **Moved to {target.mention}:** {len(moved)}"
        if not_in_vc:
            msg += f"\n⚠️ **Not in any voice channel (can't be dragged):** {' '.join(not_in_vc)}"
        if failed:
            msg += f"\n❌ **Failed:** {' '.join(failed)}"
        await interaction.followup.send(msg, ephemeral=True)

# ---------------- bot ----------------
class RPBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True        # enable "Server Members Intent" in the dev portal
        intents.voice_states = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        self.add_view(RPView())       # keeps buttons working after restart
        await self.tree.sync()
        scheduler.start()

bot = RPBot()

def next_events(now):
    """Event datetimes for yesterday-today-tomorrow, sorted."""
    out = []
    for d in (-1, 0, 1):
        base = (now + timedelta(days=d)).replace(second=0, microsecond=0)
        for h, m in C.EVENT_TIMES:
            out.append(base.replace(hour=h, minute=m))
    return sorted(out)

async def post_signup(event_dt: datetime):
    channel = bot.get_channel(C.SIGNUP_CHANNEL_ID)
    if channel is None:
        print("Sign-up channel not found.")
        return
    state.update({"event_ts": int(event_dt.timestamp()), "open": True,
                  "main": [], "subs": []})
    ping = f"<@&{C.PING_ROLE_ID}>" if C.PING_ROLE_ID else None
    msg = await channel.send(content=ping, embed=build_embed(), view=RPView(),
                             allowed_mentions=discord.AllowedMentions(roles=True))
    state["message_id"], state["channel_id"] = msg.id, channel.id
    save_state()

async def close_signup():
    state["open"] = False
    save_state()
    try:
        channel = bot.get_channel(state["channel_id"])
        msg = await channel.fetch_message(state["message_id"])
        await msg.edit(embed=build_embed(), view=RPView())
    except (discord.NotFound, discord.Forbidden, AttributeError):
        pass

@tasks.loop(seconds=20)
async def scheduler():
    now = datetime.now(IST)
    for ev in next_events(now):
        key = ev.strftime("%Y-%m-%d %H:%M")
        signup_dt = ev - timedelta(minutes=C.SIGNUP_BEFORE_MINUTES)
        if signup_dt <= now < ev and key not in state["posted"]:
            state["posted"] = (state["posted"] + [key])[-20:]
            await post_signup(ev)
    # close when event starts
    if state["open"] and state["event_ts"] and now.timestamp() >= state["event_ts"]:
        await close_signup()

@scheduler.before_loop
async def before_scheduler():
    await bot.wait_until_ready()

# ---------------- admin commands ----------------
@bot.tree.command(name="rp_post", description="Post the RP sign-up message right now (admin)")
@app_commands.default_permissions(manage_guild=True)
async def rp_post(interaction: discord.Interaction):
    await interaction.response.send_message("Posting sign-up...", ephemeral=True)
    nxt = next(e for e in next_events(datetime.now(IST)) if e > datetime.now(IST))
    await post_signup(nxt)

@bot.tree.command(name="rp_close", description="Close registration now (admin)")
@app_commands.default_permissions(manage_guild=True)
async def rp_close(interaction: discord.Interaction):
    await interaction.response.send_message("Registration closed.", ephemeral=True)
    await close_signup()

@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} | IST now: {datetime.now(IST):%Y-%m-%d %H:%M}")

with open("token.txt", "r", encoding="utf-8") as f:
    TOKEN = f.read().strip()

bot.run(TOKEN)
