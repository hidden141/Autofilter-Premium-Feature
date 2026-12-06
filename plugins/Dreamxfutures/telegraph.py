import os
import asyncio
import requests
from pyrogram import Client, filters
from pyrogram.types import Message
from info import ADMINS

# Prefer the IMGBB_API_KEY environment variable (the key used to be hard-coded here; if this repo was ever
# public, rotate it on imgbb.com). The command is admin-only so strangers cannot burn your quota.
IMGBB_API_KEY = os.environ.get("IMGBB_API_KEY", "d4cc3d793cb68b2c6cdc2197588e895c")


def _upload(path):
    with open(path, "rb") as f:
        return requests.post("https://api.imgbb.com/1/upload", data={"key": IMGBB_API_KEY},
                             files={"image": f}, timeout=60)


@Client.on_message(filters.command(["img", "cup", "telegraph"], prefixes="/") & filters.reply & filters.user(ADMINS))
async def c_upload(client, message: Message):
    reply = message.reply_to_message
    if not reply.media:
        return await message.reply_text("Reply to a media to upload it to Cloud.")
    if reply.document and reply.document.file_size > 5 * 1024 * 1024:  # 5 MB
        return await message.reply_text("File size limit is 5 MB.")
    msg = await message.reply_text("Processing...")
    downloaded_media = None
    try:
        downloaded_media = await reply.download()
        if not downloaded_media:
            return await msg.edit_text("Something went wrong during download.")
        resp = await asyncio.to_thread(_upload, downloaded_media)   # was blocking the event loop
        if resp.status_code == 200 and resp.json().get("success"):
            await msg.edit_text(f"{resp.json()['data']['url']}")
        else:
            await msg.edit_text("Something went wrong. Please try again later.")
    except Exception as e:
        await msg.edit_text(f"Error: {str(e)}")
    finally:
        if downloaded_media and os.path.exists(downloaded_media):
            os.remove(downloaded_media)
