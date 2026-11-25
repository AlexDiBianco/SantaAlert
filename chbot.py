import logging
import os

import discord
from discord import app_commands


def required_setting(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"Set the {name} environment variable before starting the bot.")
    return value


def required_id(name: str) -> int:
    value = required_setting(name)
    if not value.isascii() or not value.isdecimal() or int(value) <= 0:
        raise ValueError(f"{name} must be a positive Discord ID.")
    return int(value)


async def send_anonymously(
    interaction: discord.Interaction,
    target: discord.Member,
    message: str,
    guild_id: int,
    channel_id: int,
) -> None:
    if interaction.guild_id != guild_id or not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message(
            "This command can only be used in the configured server.", ephemeral=True
        )
        return

    if not message.strip():
        await interaction.response.send_message("The message cannot be empty.", ephemeral=True)
        return

    content = f"{target.mention} {message}"
    if len(content.encode("utf-16-le")) // 2 > 2000:
        await interaction.response.send_message(
            "The message is too long once the mention is included.", ephemeral=True
        )
        return

    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        channel = await interaction.client.fetch_channel(channel_id)
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild_id:
            await interaction.followup.send(
                "The configured destination must be a text channel in this server.",
                ephemeral=True,
            )
            return
        if not channel.permissions_for(interaction.user).view_channel:
            await interaction.followup.send(
                "You need permission to view the destination channel.", ephemeral=True
            )
            return
        await channel.send(
            content,
            allowed_mentions=discord.AllowedMentions(
                everyone=False, users=[target], roles=False, replied_user=False
            ),
        )
    except discord.HTTPException:
        logging.exception("Could not send an anonymous message.")
        await interaction.followup.send(
            "The bot could not send the message. Check its channel permissions and try again.",
            ephemeral=True,
        )
        return

    await interaction.followup.send("Your message was sent.", ephemeral=True)


class AnonymousBot(discord.Client):
    def __init__(self, guild_id: int, channel_id: int) -> None:
        super().__init__(intents=discord.Intents.default())
        self.guild = discord.Object(id=guild_id)
        self.tree = app_commands.CommandTree(self)

        @self.tree.command(
            name="santa_alert",
            description="Send a message anonymously to the configured channel.",
            guild=self.guild,
        )
        @app_commands.describe(
            target="The server member to mention.", message="The message the bot should post."
        )
        async def anonymous(
            interaction: discord.Interaction,
            target: discord.Member,
            message: app_commands.Range[str, 1, 2000],
        ) -> None:
            await send_anonymously(interaction, target, message, guild_id, channel_id)

    async def setup_hook(self) -> None:
        await self.tree.sync(guild=self.guild)


def main() -> None:
    token = required_setting("DISCORD_BOT_TOKEN")
    guild_id = required_id("DISCORD_GUILD_ID")
    channel_id = required_id("DISCORD_CHANNEL_ID")
    AnonymousBot(guild_id, channel_id).run(token)


if __name__ == "__main__":
    main()