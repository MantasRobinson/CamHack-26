"""Discord LEFT/RIGHT: a bot posts a message with two buttons in one channel; each click is a turn.

Buttons need no privileged intents (no Message Content). The bot runs on its own thread and
event loop; if discord.py is missing, the token is wrong or Discord is unreachable, the input
service keeps running (Reels and the /preview D-pad still steer) and `status` says why.
The token is never logged.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

BUTTONS = (("◀  LEFT", "LEFT", "oos8_left"), ("RIGHT  ▶", "RIGHT", "oos8_right"))
PROMPT = "**OoS-8 Snake**: steer left / right (Instagram Reels steers up / down)"


class DiscordButtons:
    def __init__(self, token: str, channel_id: int, on_press: Callable[[str], Any], log=print):
        self._token = token
        self.channel_id = channel_id
        self.on_press = on_press
        self.log = log
        self.state = "off"       # off | connecting | ready | error
        self.error: str | None = None
        self.presses = 0

    @property
    def status(self) -> dict[str, Any]:
        return {"state": self.state, "channel_id": str(self.channel_id), "presses": self.presses,
                "error": self.error}

    def start(self) -> None:
        self.state = "connecting"
        threading.Thread(target=self._run, daemon=True, name="discord-buttons").start()

    async def press(self, interaction: Any, direction: str) -> None:
        """A button click: acknowledge at once (Discord allows 3 s), then turn."""
        await interaction.response.defer()
        self.presses += 1
        try:
            self.on_press(direction)
        except Exception as exc:  # noqa: BLE001 - a bad press must not kill the bot
            self.log(f"[discord] {direction} press failed: {exc}")

    def _fail(self, message: str) -> None:
        self.state, self.error = "error", message
        self.log(f"[discord] {message}")

    def _run(self) -> None:
        try:
            import discord
        except ImportError:
            return self._fail("discord.py is not installed: pip install discord.py")

        intents = discord.Intents.none()
        intents.guilds = True
        client = discord.Client(intents=intents)
        bot = self

        class Pad(discord.ui.View):
            def __init__(self) -> None:
                super().__init__(timeout=None)
                for label, direction, custom_id in BUTTONS:
                    button = discord.ui.Button(label=label, custom_id=custom_id,
                                               style=discord.ButtonStyle.primary)
                    button.callback = self._handler(direction)
                    self.add_item(button)

            @staticmethod
            def _handler(direction: str):
                async def callback(interaction: discord.Interaction) -> None:
                    await bot.press(interaction, direction)
                return callback

        @client.event
        async def on_ready() -> None:
            try:
                channel = client.get_channel(bot.channel_id) or await client.fetch_channel(bot.channel_id)
                await channel.send(PROMPT, view=Pad())
            except Exception as exc:  # noqa: BLE001
                return bot._fail(f"could not post the buttons in channel {bot.channel_id}: "
                                 f"{type(exc).__name__}: {exc}")
            bot.state, bot.error = "ready", None
            bot.log(f"[discord] buttons posted in #{getattr(channel, 'name', bot.channel_id)} as {client.user}")

        try:
            client.run(self._token, log_handler=None)
        except discord.LoginFailure:
            self._fail("Discord rejected the bot token (DISCORD_BOT_TOKEN)")
        except Exception as exc:  # noqa: BLE001
            self._fail(f"Discord connection failed: {type(exc).__name__}")
