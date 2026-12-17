import asyncio
import logging
import os
import struct
from pathlib import Path
from typing import Optional

import discord
from discord import app_commands


REMINDER_ALLOWED_USERNAME = "melon728"
PLAY_DELAY_SECONDS = 1  # pause after joining before the audio starts
LEAVE_DELAY_SECONDS = 2  # pause after the audio ends before leaving
REMINDER_FILE = Path(__file__).resolve().parent / "santa reminder message 2.mp3"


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
    if interaction.user.name != REMINDER_ALLOWED_USERNAME:
        await interaction.response.send_message(
            "You are not allowed to use this command.", ephemeral=True
        )
        return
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


async def wait_for_voice_encryption(voice_client: discord.VoiceClient, timeout: float = 8.0) -> None:
    # Discord voice is end-to-end encrypted (DAVE). connect() returns before the
    # encryption handshake finishes, and audio sent before then is unencrypted,
    # which listeners drop silently. Wait until the session can encrypt.
    connection = getattr(voice_client, "_connection", None)
    deadline = asyncio.get_running_loop().time() + timeout
    while connection is not None and not getattr(connection, "can_encrypt", True):
        if asyncio.get_running_loop().time() >= deadline:
            session = getattr(connection, "dave_session", None)
            logging.warning(
                "Voice encryption was not ready after %.0fs; playing anyway. "
                "dave_protocol_version=%s session=%s session_ready=%s status=%s has_dave=%s",
                timeout,
                getattr(connection, "dave_protocol_version", None),
                session is not None,
                getattr(session, "ready", None),
                getattr(session, "status", None),
                getattr(__import__("discord.voice_state", fromlist=["has_dave"]), "has_dave", None),
            )
            return
        await asyncio.sleep(0.2)
    logging.info("Voice encryption ready.")


async def play_reminder(
    interaction: discord.Interaction, guild_id: int, lock: asyncio.Lock
) -> None:
    if interaction.guild_id != guild_id or not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message(
            "This command can only be used in the configured server.", ephemeral=True
        )
        return

    voice_state = interaction.user.voice
    if voice_state is None or voice_state.channel is None:
        await interaction.response.send_message(
            "Join a voice channel before playing the reminder.", ephemeral=True
        )
        return
    if lock.locked() or interaction.guild is None or interaction.guild.voice_client is not None:
        await interaction.response.send_message(
            "The bot is already in a voice channel or playing a reminder.", ephemeral=True
        )
        return
    if not REMINDER_FILE.is_file():
        logging.error("Reminder audio file not found: %s", REMINDER_FILE)
        await interaction.response.send_message(
            "The reminder audio file is missing on the bot host.", ephemeral=True
        )
        return

    async with lock:
        await interaction.response.defer(ephemeral=True, thinking=True)
        voice_client = None
        try:
            voice_client = await voice_state.channel.connect()
            await wait_for_voice_encryption(voice_client)
            await asyncio.sleep(PLAY_DELAY_SECONDS)
            source = discord.FFmpegPCMAudio(
                str(REMINDER_FILE), options="-af loudnorm=I=-16:TP=-1.5:LRA=11"
            )
            loop = asyncio.get_running_loop()
            finished = loop.create_future()

            def finish(error: Optional[Exception]) -> None:
                def resolve() -> None:
                    if not finished.done():
                        finished.set_result(error)

                loop.call_soon_threadsafe(resolve)

            started = False
            try:
                voice_client.play(source, after=finish)
                started = True
            finally:
                if not started:
                    source.cleanup()
            await interaction.followup.send("Playing the reminder.", ephemeral=True)
            error = await finished
            await asyncio.sleep(LEAVE_DELAY_SECONDS)
            if error is not None:
                logging.error("Reminder playback failed: %s", error, exc_info=error)
                await interaction.followup.send(
                    "The reminder could not be played completely.", ephemeral=True
                )
        except (discord.DiscordException, OSError, TimeoutError, RuntimeError):
            logging.exception("Could not play the reminder.")
            await interaction.followup.send(
                "Could not play the reminder. Check the bot's voice permissions and FFmpeg setup.",
                ephemeral=True,
            )
        finally:
            if voice_client is not None:
                try:
                    await voice_client.disconnect()
                except (discord.DiscordException, OSError, TimeoutError):
                    logging.exception("Could not disconnect after playing the reminder.")
                    await interaction.followup.send(
                        "The bot could not disconnect from the voice channel.", ephemeral=True
                    )


class AnonymousBot(discord.Client):
    def __init__(self, guild_id: int, channel_id: int) -> None:
        super().__init__(intents=discord.Intents.default())
        self.guild = discord.Object(id=guild_id)
        self.tree = app_commands.CommandTree(self)
        self.reminder_lock = asyncio.Lock()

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

        @self.tree.command(
            name="play_reminder",
            description="Play the saved reminder in your voice channel.",
            guild=self.guild,
        )
        async def reminder(interaction: discord.Interaction) -> None:
            await play_reminder(interaction, guild_id, self.reminder_lock)

    async def setup_hook(self) -> None:
        await self.tree.sync(guild=self.guild)


def patch_dave_transitions() -> None:
    """Work around discord.py 2.7.1 never telling davey about DAVE transitions.

    davey requires prepare_transition() after a processed commit/welcome and
    execute_transition() when the transition executes; discord.py skips both,
    so the session never becomes ready to encrypt and audio is dropped.
    """
    from discord.gateway import DiscordVoiceWebSocket
    from discord.voice_state import VoiceConnectionState

    original_binary = DiscordVoiceWebSocket.received_binary_message
    original_execute = VoiceConnectionState._execute_transition

    async def received_binary_message(self, msg: bytes) -> None:
        await original_binary(self, msg)
        try:
            op = msg[2]
            state = self._connection
            session = state.dave_session
            if op in (self.MLS_ANNOUNCE_COMMIT_TRANSITION, self.MLS_WELCOME) and session is not None:
                transition_id = struct.unpack_from(">H", msg, 3)[0]
                session.prepare_transition(transition_id, state.dave_protocol_version)
                if transition_id == 0:
                    session.execute_transition(0)
                logging.info(
                    "DAVE prepared transition %s: status=%s ready=%s",
                    transition_id, session.status, session.ready,
                )
        except Exception:
            logging.exception("DAVE transition workaround failed.")

    async def _execute_transition(self, transition_id: int) -> None:
        try:
            if self.dave_session is not None:
                self.dave_session.execute_transition(transition_id)
        except Exception:
            logging.exception("DAVE execute_transition failed.")
        await original_execute(self, transition_id)

    DiscordVoiceWebSocket.received_binary_message = received_binary_message
    VoiceConnectionState._execute_transition = _execute_transition


def main() -> None:
    # Temporary: DAVE handshake diagnostics (voice gateway messages).
    logging.getLogger("discord.voice_state").setLevel(logging.DEBUG)
    logging.getLogger("discord.gateway").setLevel(logging.DEBUG)
    patch_dave_transitions()
    token = required_setting("DISCORD_BOT_TOKEN")
    guild_id = required_id("DISCORD_GUILD_ID")
    channel_id = required_id("DISCORD_CHANNEL_ID")
    AnonymousBot(guild_id, channel_id).run(token)


if __name__ == "__main__":
    main()
