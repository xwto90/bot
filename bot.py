import os
import re
import sqlite3
from datetime import date

import discord
from discord import app_commands

TOKEN = os.environ["DISCORD_TOKEN"]
ADULT_ROLE = "18+"
MINOR_ROLE = "Under 18"
LOG_CHANNEL = "mod-log"  # create this as a private channel for staff

# Add the words you want to block, in any language
BLOCKED_WORDS = ["nsfw", "porn", "hentai", "nude", "nudes"]
BLOCKED = re.compile(r"\b(" + "|".join(map(re.escape, BLOCKED_WORDS)) + r")\b", re.I)

RULES = (
    "**NSFW rules**\n"
    "1. NSFW channels are only for members 18+.\n"
    "2. Never send sexual content to anyone under 18.\n"
    "3. No NSFW content, links, names or avatars outside NSFW channels.\n"
    "4. Lying about your age can get you banned.\n"
    "5. If someone sends you something uncomfortable, tell a moderator."
)

db = sqlite3.connect("ages.db")
db.execute("CREATE TABLE IF NOT EXISTS members "
           "(guild INTEGER, user INTEGER, grp TEXT, PRIMARY KEY (guild, user))")
db.commit()


def get_group(guild_id, user_id):
    row = db.execute("SELECT grp FROM members WHERE guild=? AND user=?",
                     (guild_id, user_id)).fetchone()
    return row[0] if row else None


def age_from(birthday):
    today = date.today()
    return today.year - birthday.year - ((today.month, today.day) < (birthday.month, birthday.day))


async def log(guild, text):
    channel = discord.utils.get(guild.text_channels, name=LOG_CHANNEL)
    if channel:
        await channel.send(text)


async def get_role(guild, name):
    return discord.utils.get(guild.roles, name=name) or await guild.create_role(name=name)


async def apply_group(member, group):
    adult = await get_role(member.guild, ADULT_ROLE)
    minor = await get_role(member.guild, MINOR_ROLE)
    if group == "adult":
        await member.remove_roles(minor)
        await member.add_roles(adult)
    else:  # "minor" or "under13": never give adult access
        await member.remove_roles(adult)
        if group == "minor":
            await member.add_roles(minor)


class AgeModal(discord.ui.Modal, title="Age check"):
    birthday = discord.ui.TextInput(label="Your birth date (YYYY-MM-DD)",
                                    placeholder="YYYY-MM-DD", max_length=10)

    async def on_submit(self, interaction: discord.Interaction):
        member = interaction.user
        if get_group(interaction.guild_id, member.id):
            await interaction.response.send_message(
                "You already answered. Ask a moderator if it is wrong.", ephemeral=True)
            return
        try:
            age = age_from(date.fromisoformat(self.birthday.value.strip()))
        except ValueError:
            age = -1
        if not 0 <= age <= 100:
            await interaction.response.send_message(
                "Invalid date. Use YYYY-MM-DD.", ephemeral=True)
            return

        group = "adult" if age >= 18 else "minor" if age >= 13 else "under13"
        await interaction.response.defer(ephemeral=True)
        # Only the group is saved, not the birth date
        db.execute("INSERT INTO members VALUES (?, ?, ?)",
                   (interaction.guild_id, member.id, group))
        db.commit()
        await apply_group(member, group)

        if group == "adult":
            text = "You got the 18+ role.\n\n" + RULES
        elif group == "minor":
            text = "You are under 18, so NSFW channels are blocked for you.\n\n" + RULES
        else:
            text = "You must be at least 13 to use Discord. A moderator has been notified."
        await interaction.followup.send(text, ephemeral=True)
        await log(interaction.guild, f"Age check: {member.mention} -> {group}")


class VerifyView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)  # button keeps working after restart

    @discord.ui.button(label="Verify my age", style=discord.ButtonStyle.primary,
                       custom_id="verify_age")
    async def verify(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(AgeModal())


class Bot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        self.add_view(VerifyView())
        await self.tree.sync()

    async def on_member_join(self, member):
        group = get_group(member.guild.id, member.id)
        if group:  # leaving and rejoining does not reset the answer
            await apply_group(member, group)

    async def on_message(self, message):
        if message.author.bot or not message.guild:
            return
        parent = getattr(message.channel, "parent", None) or message.channel
        if getattr(parent, "nsfw", False):
            return
        # Normal channels are shared with minors, so the filter covers everyone
        if BLOCKED.search(message.content) or any(a.is_spoiler() for a in message.attachments):
            await message.delete()
            await message.channel.send(
                f"{message.author.mention} that is not allowed here.", delete_after=10)
            await log(message.guild,
                      f"Removed a message from {message.author.mention} in {message.channel.mention}")

    async def on_message_edit(self, before, after):
        await self.on_message(after)


bot = Bot()


@bot.tree.command(description="Post the age check button here")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def setup(interaction: discord.Interaction):
    await interaction.response.send_message("Done.", ephemeral=True)
    await interaction.channel.send("Press the button to verify your age.\n\n" + RULES,
                                   view=VerifyView())


@bot.tree.command(description="Allow only 18+ members in all age-restricted channels")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def lock_nsfw(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    adult = await get_role(guild, ADULT_ROLE)
    count = 0
    for channel in guild.channels:
        if isinstance(channel, discord.CategoryChannel) or not getattr(channel, "nsfw", False):
            continue
        overwrites = channel.overwrites
        # Remove other "view" permissions that would let people bypass the lock
        for target, perms in overwrites.items():
            if target != guild.me:
                perms.update(view_channel=None)
        for target, allowed in ((guild.default_role, False), (adult, True), (guild.me, True)):
            perms = overwrites.get(target, discord.PermissionOverwrite())
            perms.update(view_channel=allowed)
            overwrites[target] = perms
        await channel.edit(overwrites=overwrites)
        count += 1
    await interaction.followup.send(f"Locked {count} channel(s).", ephemeral=True)


@bot.tree.command(description="Let a member do the age check again")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def reset_age(interaction: discord.Interaction, member: discord.Member):
    await interaction.response.defer(ephemeral=True)
    db.execute("DELETE FROM members WHERE guild=? AND user=?", (interaction.guild_id, member.id))
    db.commit()
    for role in member.roles:
        if role.name in (ADULT_ROLE, MINOR_ROLE):
            await member.remove_roles(role)
    await interaction.followup.send("Reset done.", ephemeral=True)


bot.run(TOKEN)
