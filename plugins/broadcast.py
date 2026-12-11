import datetime
import time
import os
import asyncio
import logging
from pyrogram import Client, filters
from pyrogram.errors.exceptions.bad_request_400 import MessageTooLong
from pyrogram.errors import FloodWait
from database.users_chats_db import db
from info import ADMINS
from utils import users_broadcast, groups_broadcast, temp, get_readable_time, clear_junk, junk_group
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup

lock = asyncio.Lock()

@Client.on_callback_query(filters.regex(r'^broadcast_cancel'))
async def broadcast_cancel(bot, query):
    _, target = query.data.split("#", 1)
    if target == 'users':
        temp.B_USERS_CANCEL = True
        await query.message.edit("🛑 ᴛʀʏɪɴɢ ᴛᴏ ᴄᴀɴᴄᴇʟ ᴜꜱᴇʀꜱ ʙʀᴏᴀᴅᴄᴀꜱᴛɪɴɢ...")
    elif target == 'groups':
        temp.B_GROUPS_CANCEL = True
        await query.message.edit("🛑 ᴛʀʏɪɴɢ ᴛᴏ ᴄᴀɴᴄᴇʟ ɢʀᴏᴜᴘꜱ ʙʀᴏᴀᴅᴄᴀꜱᴛɪɴɢ...")

PENDING = {}   # ask-message id -> (admin_id, message to broadcast)


async def _ask_pin(message, kind):
    """pyromod's `bot.listen` was never imported, so the old Yes/No prompt crashed. Inline buttons need no extra lib."""
    ask = await message.reply(
        f"<b>Do you want to pin this message in {kind}?</b>",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("📌 Yes", callback_data=f"bcast#{kind}#1"),
            InlineKeyboardButton("No", callback_data=f"bcast#{kind}#0"),
            InlineKeyboardButton("❌", callback_data=f"bcast#{kind}#x"),
        ]]))
    PENDING[ask.id] = (message.from_user.id, message.reply_to_message)


@Client.on_message(filters.command("broadcast") & filters.user(ADMINS) & filters.reply)
async def broadcast_users_cmd(bot, message):
    if lock.locked():
        return await message.reply("⚠️ Another broadcast is in progress. Please wait...")
    await _ask_pin(message, "users")


@Client.on_message(filters.command("grp_broadcast") & filters.user(ADMINS) & filters.reply)
async def broadcast_group_cmd(bot, message):
    if lock.locked():
        return await message.reply("⚠️ Another broadcast is in progress. Please wait...")
    await _ask_pin(message, "groups")


@Client.on_callback_query(filters.regex(r"^bcast#") & filters.user(ADMINS))
async def broadcast_choice(bot, query):
    _, kind, choice = query.data.split("#")
    item = PENDING.pop(query.message.id, None)
    if not item:
        return await query.answer("Expired - send the command again.", show_alert=True)
    if choice == "x":
        return await query.message.edit("❌ Broadcast cancelled.")
    if lock.locked():
        return await query.answer("Another broadcast is running.", show_alert=True)
    await query.answer()
    status = await query.message.edit("📤 <b>Broadcasting...</b>")
    runner = _run_users if kind == "users" else _run_groups
    await runner(status, item[1], choice == "1")


async def _run_users(status, b_msg, is_pin):
    users = [u["id"] async for u in await db.get_all_users()]
    total = len(users)
    success = blocked = deleted = failed = 0
    start = time.time()
    cancelled = False
    cancel_btn = InlineKeyboardMarkup([[InlineKeyboardButton("❌ CANCEL", callback_data="broadcast_cancel#users")]])

    async def send(uid):
        try:
            return (await users_broadcast(int(uid), b_msg, is_pin))[1]
        except Exception:
            logging.exception(f"broadcast to {uid} failed")
            return "Error"

    async with lock:
        CHUNK = 25                       # Telegram allows ~30 msgs/sec: stay just below it
        for n, i in enumerate(range(0, total, CHUNK)):
            if temp.B_USERS_CANCEL:
                temp.B_USERS_CANCEL = False
                cancelled = True
                break
            t0 = time.time()
            for res in await asyncio.gather(*[send(u) for u in users[i:i + CHUNK]]):
                if res == "Success": success += 1
                elif res == "Blocked": blocked += 1
                elif res == "Deleted": deleted += 1
                else: failed += 1
            if n % 8 == 0:
                try:
                    await status.edit(
                        f"📣 <b>Broadcast Progress:</b>\n\n👥 Total: <code>{total}</code>\n"
                        f"✅ Done: <code>{min(i + CHUNK, total)}</code>\n📬 Success: <code>{success}</code>\n"
                        f"⛔ Blocked: <code>{blocked}</code>\n🗑️ Deleted: <code>{deleted}</code>\n"
                        f"⏱️ Time: {get_readable_time(time.time() - start)}", reply_markup=cancel_btn)
                except Exception:
                    pass
            await asyncio.sleep(max(0, 1.0 - (time.time() - t0)))
    await status.edit(
        f"{'❌ <b>Broadcast Cancelled.</b>' if cancelled else '✅ <b>Broadcast Completed.</b>'}\n\n"
        f"🕒 Time: {get_readable_time(time.time() - start)}\n👥 Total: <code>{total}</code>\n"
        f"📬 Success: <code>{success}</code>\n⛔ Blocked: <code>{blocked}</code>\n"
        f"🗑️ Deleted: <code>{deleted}</code>\n❌ Failed: <code>{failed}</code>")


async def _run_groups(status, b_msg, is_pin):
    chats = [c["id"] async for c in await db.get_all_chats()]
    total = len(chats)
    success = failed = 0
    start = time.time()
    cancelled = False
    cancel_btn = InlineKeyboardMarkup([[InlineKeyboardButton("❌ CANCEL", callback_data="broadcast_cancel#groups")]])

    async def send(cid):
        try:
            return await groups_broadcast(int(cid), b_msg, is_pin)
        except Exception:
            logging.exception(f"group broadcast to {cid} failed")
            return "Error"

    async with lock:
        CHUNK = 20
        for n, i in enumerate(range(0, total, CHUNK)):
            if temp.B_GROUPS_CANCEL:
                temp.B_GROUPS_CANCEL = False
                cancelled = True
                break
            t0 = time.time()
            for res in await asyncio.gather(*[send(c) for c in chats[i:i + CHUNK]]):
                if res == "Success": success += 1
                else: failed += 1
            if n % 3 == 0:
                try:
                    await status.edit(
                        f"📣 <b>Group broadcast progress:</b>\n\n👥 Total Groups: <code>{total}</code>\n"
                        f"✅ Completed: <code>{min(i + CHUNK, total)} / {total}</code>\n"
                        f"📬 Success: <code>{success}</code>\n❌ Failed: <code>{failed}</code>", reply_markup=cancel_btn)
                except Exception:
                    pass
            await asyncio.sleep(max(0, 1.0 - (time.time() - t0)))
    await status.edit(
        f"{'❌ <b>Groups broadcast cancelled!</b>' if cancelled else '✅ <b>Group broadcast completed.</b>'}\n"
        f"⏱️ Completed in {get_readable_time(time.time() - start)}\n\n"
        f"👥 Total Groups: <code>{total}</code>\n📬 Success: <code>{success}</code>\n❌ Failed: <code>{failed}</code>")

@Client.on_message(filters.command("clear_junk") & filters.user(ADMINS))
async def remove_junkuser__db(bot, message):
    users = await db.get_all_users()
    b_msg = message 
    sts = await message.reply_text('ɪɴ ᴘʀᴏɢʀᴇss.... ᴘʟᴇᴀsᴇ ᴡᴀɪᴛ')   
    start_time = time.time()
    total_users = await db.total_users_count()
    blocked = 0
    deleted = 0
    failed = 0
    done = 0
    async for user in users:
        pti, sh = await clear_junk(int(user['id']), b_msg)
        if pti == False:
            if sh == "Blocked":
                blocked+=1
            elif sh == "Deleted":
                deleted += 1
            elif sh == "Error":
                failed += 1
        done += 1
        if not done % 50:
            await sts.edit(f"In Progress:\n\nTotal Users {total_users}\nCompleted: {done} / {total_users}\nBlocked: {blocked}\nDeleted: {deleted}")    
    time_taken = datetime.timedelta(seconds=int(time.time()-start_time))
    await sts.delete()
    await bot.send_message(message.chat.id, f"Completed:\nCompleted in {time_taken} seconds.\n\nTotal Users {total_users}\nCompleted: {done} / {total_users}\nBlocked: {blocked}\nDeleted: {deleted}")

@Client.on_message(filters.command(["junk_group", "clear_junk_group"]) & filters.user(ADMINS))
async def junk_clear_group(bot, message):
    groups = await db.get_all_chats()
    if not groups:
        grp = await message.reply_text("❌ Nᴏ ɢʀᴏᴜᴘs ғᴏᴜɴᴅ ғᴏʀ ᴄʟᴇᴀʀ Jᴜɴᴋ ɢʀᴏᴜᴘs.")
        await asyncio.sleep(60)
        await grp.delete()
        return
    b_msg = message
    sts = await message.reply_text(text='..............')
    start_time = time.time()
    total_groups = await db.total_chat_count()
    done = 0
    failed = ""
    deleted = 0
    async for group in groups:
        pti, sh, ex = await junk_group(int(group['id']), b_msg)        
        if pti == False:
            if sh == "deleted":
                deleted+=1 
                failed += ex 
                try:
                    await bot.leave_chat(int(group['id']))
                except Exception as e:
                    print(f"{e} > {group['id']}")  
        done += 1
        if not done % 50:
            await sts.edit(f"in progress:\n\nTotal Groups {total_groups}\nCompleted: {done} / {total_groups}\nDeleted: {deleted}")    
    time_taken = datetime.timedelta(seconds=int(time.time()-start_time))
    await sts.delete()
    try:
        await bot.send_message(message.chat.id, f"Completed:\nCompleted in {time_taken} seconds.\n\nTotal Groups {total_groups}\nCompleted: {done} / {total_groups}\nDeleted: {deleted}\n\nFiled Reson:- {failed}")    
    except MessageTooLong:
        with open('junk.txt', 'w+') as outfile:
            outfile.write(failed)
        await message.reply_document('junk.txt', caption=f"Completed:\nCompleted in {time_taken} seconds.\n\nTotal Groups {total_groups}\nCompleted: {done} / {total_groups}\nDeleted: {deleted}")
        os.remove("junk.txt")
