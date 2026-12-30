import asyncio
import binascii
import hashlib
import hmac
import io
import json
import time

import discord
import requests
from Cryptodome.Cipher import AES
from discord.ext import commands, tasks


class ABUpdate(commands.Cog):
    API_URL_PREFIX = 'https://iotapi.abupdate.com'
    DEVICE_TYPE = 'pad_phone'
    MID = '33333333334'

    def __init__(self, bot):
        self.bot = bot
        self.lock = asyncio.Lock()
        self.fetch_updates.start()

    def cog_unload(self):
        self.fetch_updates.cancel()

    @commands.Cog.listener()
    async def on_ready(self):
        print(f'Loaded {__name__}')

    @tasks.loop(hours=1)
    async def fetch_updates(self):
        if not self._get_channel():
            print('Please !config hset config abupdate.channel #channel')
            return

        for device in self._tracked():
            try:
                await self._check_device(device)
            except Exception as e:  # noqa: BLE001
                print(f'abupdate: {device}: {e!r}')

    @fetch_updates.before_loop
    async def before_fetch_updates(self):
        await self.bot.wait_until_ready()

    def _get_channel(self):
        channel = self.redis.hget('config', 'abupdate.channel')
        if not channel:
            return None
        return self.bot.get_channel(int(channel.decode('utf-8')[2:-1]))

    async def _check_device(self, device):
        # The lock keeps !abupdate track and the loop from posting duplicates
        async with self.lock:
            value = self.redis.hget('abupdate-fetch:tracked', device)
            if not value:
                return
            value = json.loads(value)
            seen = {value['version']}

            # Updates are served one at a time, follow them to the newest one
            while True:
                update = await asyncio.to_thread(
                    self._get_update, device, value
                )
                if not update:
                    return

                version = update['version']['versionName']
                if version in seen:
                    return
                seen.add(version)

                await self._get_channel().send(
                    embed=self._build_embed(device, value['version'], update)
                )

                value['version'] = version
                self.redis.hset(
                    'abupdate-fetch:tracked', device, json.dumps(value)
                )

    @classmethod
    def _post(cls, path, data):
        resp = requests.post(
            f'{cls.API_URL_PREFIX}/{path}', json=data, timeout=30
        )
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def _sign(key, message):
        return hmac.new(key.encode(), message.encode(), hashlib.md5).hexdigest()

    @classmethod
    def _get_product(cls, oem, device, platform):
        sign = hashlib.md5(
            f'{device}{cls.DEVICE_TYPE}{oem}{platform}'.encode()
        ).hexdigest()
        sign = hashlib.md5(sign.encode()).hexdigest()

        resp = cls._post(
            'product/obtainProduct',
            {
                'oem': oem,
                'models': device,
                'platform': platform,
                'deviceType': cls.DEVICE_TYPE,
                'timestamp': int(time.time()),
                'sign': sign,
            },
        )
        if not resp.get('data'):
            raise ValueError(resp.get('msg') or 'Unknown device')

        cipher = AES.new(sign[8:24].encode(), AES.MODE_ECB)
        data = cipher.decrypt(binascii.unhexlify(resp['data']))
        return data[: -data[-1]].decode().split('_')

    @classmethod
    def _get_update(cls, device, value):
        product_id, product_secret = cls._get_product(
            value['oem'], device, value['platform']
        )

        # Updates are served for the version sent during registration
        timestamp = int(time.time())
        resp = cls._post(
            f'register/{product_id}',
            {
                'mid': cls.MID,
                'oem': value['oem'],
                'models': device,
                'platform': value['platform'],
                'deviceType': cls.DEVICE_TYPE,
                'sdkversion': '2.1.8',
                'appversion': '1.0.0-20250526_142315',
                'version': value['version'],
                'networkType': 'WIFI',
                'timestamp': timestamp,
                'sign': cls._sign(
                    product_secret, f'{cls.MID}{product_id}{timestamp}'
                ),
            },
        )
        if not resp.get('data'):
            raise ValueError(resp.get('msg') or 'Registration failed')
        device_id = resp['data']['deviceId']
        device_secret = resp['data']['deviceSecret']

        timestamp = int(time.time())
        resp = cls._post(
            f'product/{product_id}/{device_id}/ota/checkVersion',
            {
                'mid': cls.MID,
                'version': value['version'],
                'timestamp': timestamp,
                'sign': cls._sign(
                    device_secret, f'{device_id}{product_id}{timestamp}'
                ),
            },
        )
        if resp.get('status') != 1000:
            return None
        return resp.get('data')

    @staticmethod
    def _get_changelog(update):
        content = update.get('releaseNotes', {}).get('content') or ''

        try:
            entries = json.loads(content)
            content = next(
                (x for x in entries if x['country'].startswith('en')),
                entries[0],
            )['content']
        except (ValueError, TypeError, KeyError, IndexError):
            pass

        return content.replace('\\r\\n', '\n').replace('\\n', '\n')

    @classmethod
    def _build_embed(cls, device, old_version, update):
        version = update['version']
        url = version.get('deltaUrl') or version.get('bakUrl')

        embed = discord.Embed(
            title='New update spotted',
            description=cls._get_changelog(update)[:4096],
            url=url,
        )
        embed.add_field(name='Device', value=device, inline=False)
        embed.add_field(
            name='Version',
            value=f'{old_version} -> {version["versionName"]}',
            inline=False,
        )
        if url:
            embed.add_field(name='URL', value=url[:1024], inline=False)
        return embed

    def _tracked(self):
        tracked = {}

        for key, value in self.redis.hscan_iter('abupdate-fetch:tracked'):
            tracked[key.decode()] = json.loads(value)

        return tracked

    @commands.group()
    @commands.has_role('Maintainer')
    async def abupdate(self, ctx):
        pass

    @abupdate.command(help='e.g. !abupdate track AYN Odin3 SM8750 1.0.0.107')
    @commands.has_role('Maintainer')
    async def track(self, ctx, oem, device, platform, version):
        if not self._get_channel():
            raise ValueError('abupdate.channel is not configured')

        # Raises if the device doesn't exist
        await asyncio.to_thread(self._get_product, oem, device, platform)

        self.redis.hset(
            'abupdate-fetch:tracked',
            device,
            json.dumps({'oem': oem, 'platform': platform, 'version': version}),
        )
        await ctx.message.add_reaction('👍')
        await self._check_device(device)

    @abupdate.command()
    @commands.has_role('Maintainer')
    async def untrack(self, ctx, device):
        async with self.lock:
            removed = self.redis.hdel('abupdate-fetch:tracked', device)
        await ctx.message.add_reaction('👍' if removed else '👎')

    @abupdate.command()
    @commands.has_role('Maintainer')
    async def tracked(self, ctx):
        response = []

        for device, value in self._tracked().items():
            response.append(
                f'{value["oem"]} {device} {value["platform"]} '
                f'{value["version"]}'
            )

        await ctx.reply(
            file=discord.File(
                io.StringIO('\n'.join(sorted(response))), filename='tracked.txt'
            )
        )


async def setup(bot):
    await bot.add_cog(ABUpdate(bot))
