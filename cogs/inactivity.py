import discord
from discord.ext import commands


class Inactivity(commands.Cog):
    """Removes 'inactive' role on message
    """

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.role_id = 1575067739029242006

    @commands.Cog.listener()
    async def on_ready(self):
        print(f'Loaded {__name__}')
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.get_role(self.role_id):
            await message.author.remove_roles(type('obj', (object,), {'id': self.role_id}))

async def setup(bot):
    await bot.add_cog(Inactivity(bot))
