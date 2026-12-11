"""/link  – make a deep link for ONE file      (reply to a file, or `/link` then send the file)
   /batch – make a deep link for MANY files   (`/batch <first post link> <last post link>`
                                               or `/batch`, send/forward the files, then `/done`)
The links look like  t.me/<bot>?start=allfiles_0_BT<key>  and are delivered by the normal /start flow
(force-sub, verification and daily limit still apply)."""
import re
import random
import string
import logging
from pyrogram import Client, filters, enums
from pyrogram.types import Message
from database.users_chats_db import db
from info import ADMINS
from utils import temp, get_file_id

logger = logging.getLogger(__name__)
SESSIONS = {}          # admin_id -> {"mode": "link"|"batch", "files": [...]}
MAX_BATCH = 500
POST_RE = re.compile(r"(?:https?://)?t\.me/(c/)?([\w\d_]+)/(\d+)")


def _file_info(msg: Message):
    media = get_file_id(msg)
    if not media or msg.media in (enums.MessageMediaType.PHOTO, enums.MessageMediaType.STICKER):
        return None
    return {
        "file_id": media.file_id,
        "name": getattr(media, "file_name", None) or "",
        "size": getattr(media, "file_size", 0) or 0,
        "caption": msg.caption.html if msg.caption else "",
    }


async def _make_link(files):
    key = "BT" + "".join(random.choices(string.ascii_letters + string.digits, k=8))
    await db.save_link(key, files)
    return f"https://t.me/{temp.U_NAME}?start=allfiles_0_{key}"


@Client.on_message(filters.command("link") & filters.user(ADMINS) & filters.private)
async def link_cmd(client, message):
    target = message.reply_to_message
    if target:
        info = _file_info(target)
        if not info:
            return await message.reply("<b>❌ ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴠɪᴅᴇᴏ / ᴅᴏᴄᴜᴍᴇɴᴛ / ᴀᴜᴅɪᴏ ꜰɪʟᴇ.</b>")
        link = await _make_link([info])
        return await message.reply(f"<b>✅ ʟɪɴᴋ ʀᴇᴀᴅʏ:</b>\n\n<code>{link}</code>", disable_web_page_preview=True)
    SESSIONS[message.from_user.id] = {"mode": "link", "files": []}
    await message.reply("<b>📎 Send / forward the file now (or /cancel).</b>")


@Client.on_message(filters.command("batch") & filters.user(ADMINS) & filters.private)
async def batch_cmd(client, message):
    args = message.command[1:]
    if len(args) >= 2:                                  # range mode: two post links
        a, b = POST_RE.search(args[0]), POST_RE.search(args[1])
        if not a or not b or a.group(2) != b.group(2):
            return await message.reply("<b>❌ ɪɴᴠᴀʟɪᴅ ʟɪɴᴋꜱ.</b> Use two post links of the SAME channel.")
        chat = int("-100" + a.group(2)) if a.group(1) else a.group(2)
        first, last = sorted((int(a.group(3)), int(b.group(3))))
        if last - first + 1 > MAX_BATCH:
            return await message.reply(f"<b>❌ Max {MAX_BATCH} posts per batch.</b>")
        sts = await message.reply("<b>⏳ ᴘʀᴏᴄᴇꜱꜱɪɴɢ...</b>")
        files = []
        try:
            ids = list(range(first, last + 1))
            for i in range(0, len(ids), 100):
                for m in await client.get_messages(chat, ids[i:i + 100]):
                    info = _file_info(m) if m and not m.empty else None
                    if info:
                        files.append(info)
        except Exception as e:
            return await sts.edit(f"<b>❌ Error:</b> <code>{e}</code>\nBot must be a member/admin of that channel.")
        if not files:
            return await sts.edit("<b>❌ No files found in that range.</b>")
        link = await _make_link(files)
        return await sts.edit(f"<b>✅ ʙᴀᴛᴄʜ ʟɪɴᴋ ({len(files)} files):</b>\n\n<code>{link}</code>", disable_web_page_preview=True)
    SESSIONS[message.from_user.id] = {"mode": "batch", "files": []}
    await message.reply("<b>📦 Batch mode ON.</b>\nSend / forward files, then send /done  (or /cancel).\n"
                        "<i>Tip: /batch &lt;first_post_link&gt; &lt;last_post_link&gt; works for channel posts.</i>")


@Client.on_message(filters.command(["done", "cancel"]) & filters.user(ADMINS) & filters.private)
async def done_cmd(client, message):
    sess = SESSIONS.pop(message.from_user.id, None)
    if not sess:
        return message.continue_propagation()
    if message.command[0] == "cancel" or not sess["files"]:
        return await message.reply("<b>❌ Cancelled.</b>" if message.command[0] == "cancel" else "<b>❌ No files received.</b>")
    link = await _make_link(sess["files"])
    await message.reply(f"<b>✅ ʟɪɴᴋ ʀᴇᴀᴅʏ ({len(sess['files'])} files):</b>\n\n<code>{link}</code>", disable_web_page_preview=True)


@Client.on_message(filters.private & filters.user(ADMINS) & filters.incoming & ~filters.command(["link", "batch", "done", "cancel"]) & filters.media, group=-5)
async def collect_files(client, message):
    sess = SESSIONS.get(message.from_user.id)
    if not sess:
        return message.continue_propagation()
    info = _file_info(message)
    if not info:
        return await message.reply("<b>❌ Not a file.</b>")
    sess["files"].append(info)
    if sess["mode"] == "link":
        SESSIONS.pop(message.from_user.id, None)
        link = await _make_link(sess["files"])
        return await message.reply(f"<b>✅ ʟɪɴᴋ ʀᴇᴀᴅʏ:</b>\n\n<code>{link}</code>", disable_web_page_preview=True)
    if len(sess["files"]) % 10 == 1 or len(sess["files"]) >= MAX_BATCH:
        await message.reply(f"<b>➕ {len(sess['files'])} file(s) added.</b> Send more or /done", quote=True)
    if len(sess["files"]) >= MAX_BATCH:
        SESSIONS.pop(message.from_user.id, None)
        link = await _make_link(sess["files"])
        await message.reply(f"<b>✅ ʟɪɴᴋ ʀᴇᴀᴅʏ ({len(sess['files'])} files):</b>\n\n<code>{link}</code>", disable_web_page_preview=True)
    message.stop_propagation()
