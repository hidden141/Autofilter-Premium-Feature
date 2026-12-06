import secrets
import string
import pytz
from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database.users_chats_db import db
from info import ADMINS, PREMIUM_LOGS
from utils import get_seconds, temp


def generate_code(length=10):
    alphabet = string.ascii_letters + string.digits
    return ''.join(secrets.choice(alphabet) for _ in range(length))   # secrets: codes are not guessable


@Client.on_message(filters.command("add_redeem") & filters.user(ADMINS))
async def add_redeem_code(client, message):
    if len(message.command) != 3:
        return await message.reply_text("<b>♻ Usage:\n\n➩ <code>/add_redeem 1min 1</code>,\n➩ <code>/add_redeem 1hour 10</code>,\n➩ <code>/add_redeem 1day 5</code></b>")
    time = message.command[1]
    try:
        num_codes = int(message.command[2])
    except ValueError:
        return await message.reply_text("Please provide a valid number of codes to generate.")
    if not 1 <= num_codes <= 100:
        return await message.reply_text("Number of codes must be between 1 and 100.")
    if await get_seconds(time) <= 0:
        return await message.reply_text("Invalid duration. Example: <code>/add_redeem 1day 5</code>")

    codes = [generate_code() for _ in range(num_codes)]
    await db.add_redeem_codes(codes, time)      # saved in MongoDB: survives restarts

    codes_text = '\n'.join(f"➔ <code>/redeem {code}</code>" for code in codes)
    text = (
        f"<b>🎉 <u>Gɪғᴛᴄᴏᴅᴇ Gᴇɴᴇʀᴀᴛᴇᴅ ✅</u></b>\n\n"
        f"<b><u>Tᴏᴛᴀʟ ᴄᴏᴅᴇ:</u></b> {num_codes}\n\n{codes_text}\n\n"
        f"<b>⏳ <u>Duration:</u></b> {time}\n\n"
        f"<b>Click on a code to copy it, then send it to the bot to unlock premium. 🚀</b>"
    )
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔑 Redeem Now 🔥", url=f"https://t.me/{temp.U_NAME}")]])
    await message.reply_text(text, reply_markup=keyboard)


@Client.on_message(filters.command("redeem"))
async def redeem_code(client, message):
    if not message.from_user:
        return
    if len(message.command) != 2:
        return await message.reply_text("Usage: /redeem <code>")
    user_id = message.from_user.id
    code = message.command[1]
    time = await db.claim_redeem_code(code)      # atomic: a code can be used exactly once
    if not time:
        return await message.reply_text("Invalid Redeem Code or Expired.")
    try:
        seconds = await get_seconds(time)
        if seconds <= 0:
            await db.restore_redeem_code(code, time)
            return await message.reply_text("Invalid time format in redeem code.")
        # stacks on top of any premium the user still has (the old version burnt the code and refused)
        expiry_time = await db.extend_premium(user_id, seconds)
        expiry_str = expiry_time.astimezone(pytz.timezone("Asia/Kolkata")).strftime("%d-%m-%Y\n⏱️ Expiry Time: %I:%M:%S %p")
        user = message.from_user
        await message.reply_text(
            f"🎉 <b>Premium activated successfully! 🚀</b>\n\n"
            f"👤 <b>User:</b> {user.mention}\n⚡ <b>User ID:</b> <code>{user_id}</code>\n"
            f"⏳ <b>Premium Access Duration:</b> <code>{time}</code>\n⌛️ <b>Expiry Date:</b> {expiry_str}",
            disable_web_page_preview=True)
        try:
            await client.send_message(
                PREMIUM_LOGS,
                text=f"#Redeem_Premium 🔓\n\n👤 <b>User:</b> {user.mention}\n⚡ <b>User ID:</b> <code>{user_id}</code>\n"
                     f"⏳ <b>Duration:</b> <code>{time}</code>\n⌛️ <b>Expiry:</b> {expiry_str}",
                disable_web_page_preview=True)
        except Exception:
            pass
    except Exception as e:
        await db.restore_redeem_code(code, time)   # DB error: give the code back
        await message.reply_text(f"An error occurred while redeeming the code: {e}")
