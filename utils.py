import re
import os
import html
import random
from collections import OrderedDict
import logging
from info import *
from imdb import Cinemagoer 
import asyncio
import time
from pyrogram.types import Message, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
from pyrogram.errors import InputUserDeactivated, UserNotParticipant, FloodWait, UserIsBlocked, PeerIdInvalid, ChatAdminRequired, MessageNotModified, ChannelInvalid, ChannelPrivate
from pyrogram import enums
from typing import Union
from Script import script
from typing import List
from database.users_chats_db import db
from bs4 import BeautifulSoup
import requests
from shortzy import Shortzy

from plugins.Dreamxfutures.Imdbposter import get_movie_detailsx

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

BTN_URL_REGEX = re.compile(
    r"(\[([^\[]+?)\]\((buttonurl|buttonalert):(?:/{0,2})(.+?)(:same)?\))"
)


imdb = Cinemagoer() 
BANNED = {}
SMART_OPEN = '“'
SMART_CLOSE = '”'
START_CHAR = ('\'', '"', SMART_OPEN)


class BoundedDict(OrderedDict):
    """dict that forgets its oldest keys after `maxlen` entries (the old plain dicts grew forever -> RAM leak)."""
    def __init__(self, maxlen=3000):
        super().__init__()
        self.maxlen = maxlen

    def __setitem__(self, key, value):
        if key in self:
            self.move_to_end(key)
        super().__setitem__(key, value)
        while len(self) > self.maxlen:
            self.popitem(last=False)


class temp(object):   
    BANNED_USERS = []
    BANNED_CHATS = []
    ME = None
    CURRENT=int(os.environ.get("SKIP", 2))
    CANCEL = False
    B_USERS_CANCEL = False
    B_GROUPS_CANCEL = False 
    MELCOW = {}
    U_NAME = None
    B_NAME = None
    B_LINK = None
    SETTINGS = BoundedDict(5000)
    GETALL = BoundedDict(3000)
    SHORT = BoundedDict(5000)
    IMDB_CAP = BoundedDict(5000)
    VERIFICATIONS = BoundedDict(5000)
    TEMP_INVITE_LINKS = {}

# ---------------------------------------------------------------------------
# FORCE SUBSCRIBE
# ---------------------------------------------------------------------------
INVITE_TTL = 3600  # seconds an invite link stays cached (avoids creating a new link on every /start)
_CONFIG_ERRORS = (ChatAdminRequired, ChannelInvalid, ChannelPrivate, PeerIdInvalid)


def _needs_to_join(member):
    """True when this chat-member record means the user is NOT inside the channel.
    Banned users are let through (they can never join, so blocking them would lock them out forever)."""
    status = member.status
    if status == enums.ChatMemberStatus.LEFT:
        return True
    if status == enums.ChatMemberStatus.RESTRICTED and getattr(member, "is_member", True) is False:
        return True
    return False


async def _invite_button(bot, channel_id, request=False):
    """Join button for a channel. The invite link is created once and cached."""
    key = (channel_id, request)
    cached = temp.TEMP_INVITE_LINKS.get(key)
    if cached and time.time() - cached[2] < INVITE_TTL:
        return InlineKeyboardButton(cached[0], url=cached[1])

    chat = await bot.get_chat(channel_id)
    if chat.username and not request:
        link = f"https://t.me/{chat.username}"
    else:
        invite = await bot.create_chat_invite_link(channel_id, creates_join_request=request)
        link = invite.invite_link
    label = f"⛔️ Join {chat.title}" if request else f"📢 Join {chat.title}"
    temp.TEMP_INVITE_LINKS[key] = (label, link, time.time())
    return InlineKeyboardButton(label, url=link)


async def _check_one(bot, user_id, channel_id, request=False):
    """Returns (button, blocking) for `channel_id`, or None when nothing has to be shown.

    * blocking=True  -> the user really has not joined: the join screen must be shown.
    * blocking=False -> the bot cannot verify this channel (not admin there / wrong id) but a join link
      could still be built. It is only listed next to the blocking channels, it never locks anybody out.
    If nothing can be shown for a broken channel a warning is logged (see /fsub_status)."""
    if request:
        try:
            if await db.has_joined_channel(user_id, channel_id):
                return None
        except Exception as e:
            logger.warning(f"has_joined_channel failed for {channel_id}: {e}")

    blocking = True
    try:
        try:
            member = await bot.get_chat_member(channel_id, user_id)
        except (KeyError, ValueError, PeerIdInvalid):
            # Pyrogram has not cached this channel yet ("Peer id invalid") -> resolve it once and retry
            await bot.get_chat(channel_id)
            member = await bot.get_chat_member(channel_id, user_id)
        if not _needs_to_join(member):
            if request and member.status != enums.ChatMemberStatus.BANNED:
                await db.add_join_req(user_id, channel_id)
            return None
    except UserNotParticipant:
        pass
    except FloodWait as e:
        await asyncio.sleep(min(e.value, 5))
        return None
    except Exception as e:
        # _CONFIG_ERRORS (not admin / bad id) and "Peer id invalid" ValueErrors end up here:
        # the user can not be verified, so never block on this channel.
        blocking = False
        logger.warning(f"Force-sub: bot cannot check channel {channel_id} ({type(e).__name__}: {e}). "
                       f"Make the bot ADMIN in that channel and check the channel id. Run /fsub_status.")

    try:
        return await _invite_button(bot, channel_id, request), blocking
    except FloodWait as e:
        logger.warning(f"Invite link FloodWait for {channel_id}: {e.value}s")
    except Exception as e:
        logger.warning(f"Force-sub: cannot create join link for {channel_id} ({type(e).__name__}: {e}). "
                       f"Make the bot ADMIN with 'Invite users' right. Run /fsub_status.")
    return None


def _rows(results):
    """Button rows to show. Empty unless at least one channel is really blocking the user."""
    results = [r for r in results if r]
    if not any(blocking for _, blocking in results):
        return []
    return [[b] for b, _ in results]


async def is_req_subscribed(bot, user_id, rqfsub_channels):
    """Request-to-join channels. Returns a list of button rows for the channels still to join."""
    return _rows(await asyncio.gather(*[_check_one(bot, user_id, ch, True) for ch in rqfsub_channels]))


async def is_subscribed(bot, user_id, fsub_channels):
    """Normal force-sub channels. Returns a list of button rows for the channels still to join."""
    return _rows(await asyncio.gather(*[_check_one(bot, user_id, ch, False) for ch in fsub_channels]))


async def fsub_status(bot, channels, request=False):
    """Admin diagnostics: one line per channel telling whether the bot can really check it."""
    lines = []
    for ch in channels:
        try:
            chat = await bot.get_chat(ch)
            me = await bot.get_chat_member(ch, "me")
            if me.status not in (enums.ChatMemberStatus.ADMINISTRATOR, enums.ChatMemberStatus.OWNER):
                lines.append(f"⚠️ <code>{ch}</code> <b>{chat.title}</b> - bot is NOT admin (membership cannot be checked)")
                continue
            priv = getattr(me, "privileges", None)
            if request and priv is not None and not getattr(priv, "can_invite_users", True):
                lines.append(f"⚠️ <code>{ch}</code> <b>{chat.title}</b> - admin but missing 'Invite users' right")
                continue
            lines.append(f"✅ <code>{ch}</code> <b>{chat.title}</b> - OK")
        except Exception as e:
            lines.append(f"❌ <code>{ch}</code> - bot cannot access it ({type(e).__name__}). Wrong id, or bot is not in the channel")
    return lines


def fsub_retry_button(kk, file_id):
    """'Try again' button. Telegram allows only 64 bytes in callback_data, so a long file id
    falls back to a normal start-link button (same payload the user originally opened)."""
    label = "♻️ ᴛʀʏ ᴀɢᴀɪɴ ♻️"
    cb = f"checksub#{kk}#{file_id}"
    if len(cb.encode()) <= 64:
        return InlineKeyboardButton(label, callback_data=cb)
    return InlineKeyboardButton(label, url=f"https://t.me/{temp.U_NAME}?start={kk}_{file_id}")


async def is_check_admin(bot, chat_id, user_id):
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return member.status in [enums.ChatMemberStatus.ADMINISTRATOR, enums.ChatMemberStatus.OWNER]
    except:
        return False
    
async def users_broadcast(user_id, message, is_pin):
    try:
        m=await message.copy(chat_id=user_id)
        if is_pin:
            await m.pin(both_sides=True)
        return True, "Success"
    except FloodWait as e:
        await asyncio.sleep(e.value)
        return await users_broadcast(user_id, message, is_pin)
    except InputUserDeactivated:
        await db.delete_user(int(user_id))
        logging.info(f"{user_id}-Removed from Database, since deleted account.")
        return False, "Deleted"
    except UserIsBlocked:
        logging.info(f"{user_id} -Blocked the bot.")
        await db.delete_user(user_id)
        return False, "Blocked"
    except PeerIdInvalid:
        await db.delete_user(int(user_id))
        logging.info(f"{user_id} - PeerIdInvalid")
        return False, "Error"
    except Exception as e:
        return False, "Error"

async def groups_broadcast(chat_id, message, is_pin):
    try:
        m = await message.copy(chat_id=chat_id)
        if is_pin:
            try:
                await m.pin()
            except:
                pass
        return "Success"
    except FloodWait as e:
        await asyncio.sleep(e.value)
        return await groups_broadcast(chat_id, message, is_pin)
    except (ChannelInvalid, ChannelPrivate, PeerIdInvalid):
        await db.delete_chat(chat_id)          # bot was removed / group deleted
        return "Error"
    except Exception as e:
        logging.info(f"group broadcast to {chat_id} failed (kept in DB): {e}")
        return "Error"

async def junk_group(chat_id, message):
    try:
        kk = await message.copy(chat_id=chat_id)
        await kk.delete(True)
        return True, "Succes", 'mm'
    except FloodWait as e:
        await asyncio.sleep(e.value)
        return await junk_group(chat_id, message)
    except Exception as e:
        await db.delete_chat(int(chat_id))       
        logging.info(f"{chat_id} - PeerIdInvalid")
        return False, "deleted", f'{e}\n\n'
    

async def clear_junk(user_id, message):
    try:
        key = await message.copy(chat_id=user_id)
        await key.delete(True)
        return True, "Success"
    except FloodWait as e:
        await asyncio.sleep(e.value)
        return await clear_junk(user_id, message)
    except InputUserDeactivated:
        await db.delete_user(int(user_id))
        logging.info(f"{user_id}-Removed from Database, since deleted account.")
        return False, "Deleted"
    except UserIsBlocked:
        logging.info(f"{user_id} -Blocked the bot.")
        return False, "Blocked"
    except PeerIdInvalid:
        await db.delete_user(int(user_id))
        logging.info(f"{user_id} - PeerIdInvalid")
        return False, "Error"
    except Exception as e:
        return False, "Error"
     
async def get_status(bot_id):
    try:
        return await db.movie_update_status(bot_id) or False  
    except Exception as e:
        logging.error(f"Error in get_movie_update_status: {e}")
        return False  

async def add_name_to_db(filename):
    """
    Helper function to add a filename to the database.
    """
    
    return await db.add_name(filename) 

async def _get_poster_imdb(query, bulk=False, id=False, file=None):
    # Cinemagoer is synchronous (network): run it in a thread so the bot keeps answering other users
    return await asyncio.to_thread(_get_poster_imdb_sync, query, bulk, id, file)


def _get_poster_imdb_sync(query, bulk=False, id=False, file=None):
    if not id:
        query = (query.strip()).lower()
        title = query
        year = re.findall(r'[1-2]\d{3}$', query, re.IGNORECASE)
        imdb
        if year:
            year = list_to_str(year[:1])
            title = (query.replace(year, "")).strip()
        elif file is not None:
            year = re.findall(r'[1-2]\d{3}', file, re.IGNORECASE)
            if year:
                year = list_to_str(year[:1]) 
        else:
            year = None
        movieid = imdb.search_movie(title.lower(), results=10)
        if not movieid:
            return None
        if year:
            filtered=list(filter(lambda k: str(k.get('year')) == str(year), movieid))
            if not filtered:
                filtered = movieid
        else:
            filtered = movieid
        movieid=list(filter(lambda k: k.get('kind') in ['movie', 'tv series'], filtered))
        if not movieid:
            movieid = filtered
        if bulk:
            return movieid
        movieid = movieid[0].movieID
    else:
        movieid = query
    movie = imdb.get_movie(movieid)
    imdb.update(movie, info=['main', 'vote details'])
    if movie.get("original air date"):
        date = movie["original air date"]
    elif movie.get("year"):
        date = movie.get("year")
    else:
        date = "N/A"
    plot = ""
    if not LONG_IMDB_DESCRIPTION:
        plot = movie.get('plot')
        if plot and len(plot) > 0:
            plot = plot[0]
    else:
        plot = movie.get('plot outline')
    if plot and len(plot) > 800:
        plot = plot[0:800] + "..."
    STANDARD_GENRES = {
        'Action', 'Adventure', 'Animation', 'Biography', 'Comedy', 'Crime', 'Documentary',
        'Drama', 'Family', 'Fantasy', 'Film-Noir', 'History', 'Horror', 'Music',
        'Musical', 'Mystery', 'Romance', 'Sci-Fi', 'Sport', 'Thriller', 'War', 'Western'
    }
    raw_genres = movie.get("genres", "N/A")
    if isinstance(raw_genres, str):
        genre_list = [g.strip() for g in raw_genres.split(",")]
        genres = ", ".join(g for g in genre_list if g in STANDARD_GENRES) or "N/A"
    else:
        genres = ", ".join(g for g in raw_genres if g in STANDARD_GENRES) or "N/A"
        
    return {
        'title': movie.get('title'),
        'votes': movie.get('votes'),
        "aka": list_to_str(movie.get("akas")),
        "seasons": movie.get("number of seasons"),
        "box_office": movie.get('box office'),
        'localized_title': movie.get('localized title'),
        'kind': movie.get("kind"),
        "imdb_id": f"tt{movie.get('imdbID')}",
        "cast": list_to_str(movie.get("cast")),
        "runtime": list_to_str(movie.get("runtimes")),
        "countries": list_to_str(movie.get("countries")),
        "certificates": list_to_str(movie.get("certificates")),
        "languages": list_to_str(movie.get("languages")),
        "director": list_to_str(movie.get("director")),
        "writer":list_to_str(movie.get("writer")),
        "producer":list_to_str(movie.get("producer")),
        "composer":list_to_str(movie.get("composer")) ,
        "cinematographer":list_to_str(movie.get("cinematographer")),
        "music_team": list_to_str(movie.get("music department")),
        "distributors": list_to_str(movie.get("distributors")),
        'release_date': date,
        'year': movie.get('year'),
        'genres': genres,
        'poster': movie.get('full-size cover url'),
        'plot': plot,
        'rating': str(movie.get("rating")),
        'url':f'https://www.imdb.com/title/tt{movieid}'
    }
    
_POSTER_CACHE = BoundedDict(2000)
POSTER_TIMEOUT = float(os.environ.get("POSTER_TIMEOUT", "2.5"))   # seconds we are willing to wait for IMDb


async def get_poster(query, bulk=False, id=False, file=None):
    """Cached + time-boxed wrapper: a slow IMDb never delays the search result any more."""
    if bulk or id:
        return await _get_poster_raw(query, bulk, id, file)
    key = str(query).strip().lower()
    if key in _POSTER_CACHE:
        return _POSTER_CACHE[key]
    task = asyncio.ensure_future(_get_poster_raw(query, bulk, id, file))
    task.add_done_callback(lambda t: (not t.cancelled()) and t.exception() is None and _POSTER_CACHE.__setitem__(key, t.result()))
    try:
        return await asyncio.wait_for(asyncio.shield(task), POSTER_TIMEOUT)
    except asyncio.TimeoutError:
        return None            # keeps running in background and is cached for the next search
    except Exception:
        return None


async def _get_poster_raw(query, bulk=False, id=False, file=None):
    """IMDb (Cinemagoer) first; if it fails/finds nothing, fall back to OMDb/TMDB (needs their API keys)."""
    result = None
    try:
        result = await _get_poster_imdb(query, bulk=bulk, id=id, file=file)
    except Exception as e:
        logger.error(f"IMDb poster lookup failed: {e}")
    if result or bulk or not (OMDB_API_KEY or TMDB_API_KEY):
        return result
    q = str(query)
    if id and q.isdigit():
        q = "tt" + q.zfill(7)      # Cinemagoer numeric id -> IMDb id
    return await get_posterx(q, id=id, file=file)

async def get_posterx(query, bulk=False, id=False, file=None):
    """
    Fetches movie details from TMDB using the get_movie_detailsx helper
    and formats the output to be compatible with the original get_poster function.
    """
    if not id:
        # The get_movie_detailsx function handles searching by query string.
        details = await get_movie_detailsx(query, file=file)
    else:
        # Assumes the 'id' is a TMDB ID or IMDb ID that get_movie_detailsx can handle.
        details = await get_movie_detailsx(query, id=True)

    if not details or details.get("error"):
        return None
    
    plot = ""
    if not LONG_IMDB_DESCRIPTION:
        plot = details.get('plot')
    else:
        plot = details.get('plot') or details.get('plot outline')
    if plot and len(plot) > 800:
        plot = plot[0:800] + "..."

    # --- Mapping TMDB keys to the original IMDb key format ---

    def list_to_str(val):
        if isinstance(val, list):
            return ", ".join(str(x) for x in val if x)
        return str(val) if val else ""

    return {
        'title': details.get('title'),
        'votes': details.get('votes'),
        "aka": None,  # Not typically provided by TMDB in this format
        "seasons": details.get('seasons'),
        "box_office": details.get('box_office'),
        'localized_title': details.get('localized_title'),
        'kind': details.get('kind') or ('movie' if 'movie' in (details.get('tmdb_url') or '') else 'tv series'),
        "imdb_id": details.get('imdb_id'),
        "cast": list_to_str(details.get("cast")),
        "runtime": list_to_str(details.get("runtime")),
        "countries": list_to_str(details.get("countries")),
        "certificates": list_to_str(details.get("certificates")),
        "languages": list_to_str(details.get("languages")),
        "director": list_to_str(details.get("director")),
        "writer": list_to_str(details.get("writer")),
        "producer": list_to_str(details.get("producer")),
        "composer": list_to_str(details.get("composer")),
        "cinematographer": list_to_str(details.get("cinematographer")),
        "music_team": None, # Not provided by the TMDB API wrapper
        "distributors": list_to_str(details.get("distributors")),
        'release_date': details.get('release_date'),
        'year': details.get('year'),
        'genres': list_to_str(details.get("genres")),
        'poster': details.get('poster_url'),
        'backdrop' : details.get('backdrop_url'),
        'plot': plot,
        'rating': str(details.get("rating") or "N/A"),
        'url': details.get('tmdb_url'),
        'rt_rating': details.get('rt_rating'),
        'metascore': details.get('metascore'),
        'awards': details.get('awards'),
    }
    
async def search_gagala(text):
    usr_agent = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/61.0.3163.100 Safari/537.36'
        }
    text = text.replace(" ", '+')
    url = f'https://www.google.com/search?q={text}'
    response = await asyncio.to_thread(requests.get, url, headers=usr_agent, timeout=15)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, 'html.parser')
    titles = soup.find_all( 'h3' )
    return [title.getText() for title in titles]

async def get_shortlink(link, grp_id, is_second_shortener=False, is_third_shortener=False):
    settings = await get_settings(grp_id) or {}
    # .get() + config fallback: groups saved before the 2nd/3rd shortener existed
    # don't have those keys, and indexing them raised KeyError -> verification dead.
    if is_third_shortener:
        api = settings.get('api_three') or SHORTENER_API3
        site = settings.get('shortner_three') or SHORTENER_WEBSITE3
    elif is_second_shortener:
        api = settings.get('api_two') or SHORTENER_API2
        site = settings.get('shortner_two') or SHORTENER_WEBSITE2
    else:
        api = settings.get('api') or SHORTENER_API
        site = settings.get('shortner') or SHORTENER_WEBSITE
    if not api or not site:
        raise ValueError(f"Shortener not configured (site={site!r}, api set={bool(api)})")
    shortzy = Shortzy(api, site)
    try:
        short = await shortzy.convert(link)
    except Exception as e:
        logging.warning(f"Shortener convert failed ({site}): {e!r}; trying quick link")
        short = await shortzy.get_quick_link(link)
    if not short or not str(short).startswith(("http://", "https://")):
        raise ValueError(f"Shortener {site} returned an invalid link: {short!r}")
    return short

async def get_settings(group_id):
    settings = temp.SETTINGS.get(group_id)
    if not settings:
        settings = await db.get_settings(group_id)
        temp.SETTINGS.update({group_id: settings})
    return settings
    
async def save_group_settings(group_id, key, value):
    current = await get_settings(group_id)
    current.update({key: value})
    temp.SETTINGS.update({group_id: current})
    await db.update_settings(group_id, current)

def clean_filename(file_name):
    if not file_name:      # videos often have no file name
        return ""
    prefixes = ('[', '@', 'www.')
    unwanted = {word.lower() for word in BAD_WORDS}
    
    file_name = ' '.join(
        word for word in file_name.split()
        if not (word.startswith(prefixes) or word.lower() in unwanted)
    )
    return file_name

def get_size(size):
    units = ["Bytes", "KB", "MB", "GB", "TB", "PB", "EB"]
    size = float(size)
    i = 0
    while size >= 1024.0 and i < len(units) - 1:
        i += 1
        size /= 1024.0
    return "%.2f %s" % (size, units[i])

def split_list(l, n):
    for i in range(0, len(l), n):
        yield l[i:i + n]  

def extract_request_content(message_text):
    match = re.search(r"<u>(.*?)</u>", message_text)
    if match:
        return match.group(1).strip()
    match = re.search(r"📝 ʀᴇǫᴜᴇꜱᴛ ?: ?(.*?)(?:\n|$)", message_text)
    if match:
        return match.group(1).strip()
    return message_text.strip()

def generate_settings_text(settings, title, reset_done=False):
    note = "\n<b>📌 ɴᴏᴛᴇ :- ʀᴇꜱᴇᴛ ꜱᴜᴄᴄᴇꜱꜱғᴜʟʟʏ ✅</b>" if reset_done else ""
    return f"""<b>⚙️ ʏᴏᴜʀ sᴇᴛᴛɪɴɢs ꜰᴏʀ - {title}</b>

✅️ <b><u>1sᴛ ᴠᴇʀɪꜰʏ sʜᴏʀᴛɴᴇʀ</u></b>
<b>ɴᴀᴍᴇ</b> - <code>{settings.get("shortner", "N/A")}</code>
<b>ᴀᴘɪ</b> - <code>{settings.get("api", "N/A")}</code>

✅️ <b><u>2ɴᴅ ᴠᴇʀɪꜰʏ sʜᴏʀᴛɴᴇʀ</u></b>
<b>ɴᴀᴍᴇ</b> - <code>{settings.get("shortner_two", "N/A")}</code>
<b>ᴀᴘɪ</b> - <code>{settings.get("api_two", "N/A")}</code>

✅️ <b><u>𝟹ʀᴅ ᴠᴇʀɪꜰʏ sʜᴏʀᴛɴᴇʀ</u></b>
<b>ɴᴀᴍᴇ</b> - <code>{settings.get("shortner_three", "N/A")}</code>
<b>ᴀᴘɪ</b> - <code>{settings.get("api_three", "N/A")}</code>

⏰ <b>2ɴᴅ ᴠᴇʀɪꜰɪᴄᴀᴛɪᴏɴ ᴛɪᴍᴇ</b> - <code>{settings.get("verify_time", "N/A")}</code>
⏰ <b>𝟹ʀᴅ ᴠᴇʀɪꜰɪᴄᴀᴛɪᴏɴ ᴛɪᴍᴇ</b> - <code>{settings.get("third_verify_time", "N/A")}</code>

1️⃣ <b>ᴛᴜᴛᴏʀɪᴀʟ ʟɪɴᴋ 1</b> - {settings.get("tutorial", TUTORIAL)}
2️⃣ <b>ᴛᴜᴛᴏʀɪᴀʟ ʟɪɴᴋ 2</b> - {settings.get("tutorial_2", TUTORIAL_2)}
3️⃣ <b>ᴛᴜᴛᴏʀɪᴀʟ ʟɪɴᴋ 3</b> - {settings.get("tutorial_3", TUTORIAL_3)}

📝 <b>ʟᴏɢ ᴄʜᴀɴɴᴇʟ ɪᴅ</b> - <code>{settings.get("log", "N/A")}</code>
🚫 <b>ꜰꜱᴜʙ ᴄʜᴀɴɴᴇʟ ɪᴅ</b> - <code>{settings.get("fsub", "N/A")}</code>


🎯 <b>ɪᴍᴅʙ ᴛᴇᴍᴘʟᴀᴛᴇ</b> - <code>{settings.get("template", "N/A")}</code>

📂 <b>ꜰɪʟᴇ ᴄᴀᴘᴛɪᴏɴ</b> - <code>{settings.get("caption", "N/A")}</code>
{note}
"""

async def group_setting_buttons(grp_id):
    settings = await get_settings(grp_id)
    buttons = [[
                InlineKeyboardButton('ʀᴇꜱᴜʟᴛ ᴘᴀɢᴇ', callback_data=f'setgs#button#{settings.get("button")}#{grp_id}',),
                InlineKeyboardButton('ʙᴜᴛᴛᴏɴ' if settings.get("button") else 'ᴛᴇxᴛ', callback_data=f'setgs#button#{settings.get("button")}#{grp_id}',),
            ],[
                InlineKeyboardButton('ꜰɪʟᴇ ꜱᴇᴄᴜʀᴇ', callback_data=f'setgs#file_secure#{settings["file_secure"]}#{grp_id}',),
                InlineKeyboardButton('✔ Oɴ' if settings["file_secure"] else '✘ Oғғ', callback_data=f'setgs#file_secure#{settings["file_secure"]}#{grp_id}',),
            ],[
                InlineKeyboardButton('ɪᴍᴅʙ ᴘᴏꜱᴛᴇʀ', callback_data=f'setgs#imdb#{settings["imdb"]}#{grp_id}',),
                InlineKeyboardButton('✔ Oɴ' if settings["imdb"] else '✘ Oғғ', callback_data=f'setgs#imdb#{settings["imdb"]}#{grp_id}',),
            ],[
                InlineKeyboardButton('ᴡᴇʟᴄᴏᴍᴇ ᴍꜱɢ', callback_data=f'setgs#welcome#{settings["welcome"]}#{grp_id}',),
                InlineKeyboardButton('✔ Oɴ' if settings["welcome"] else '✘ Oғғ', callback_data=f'setgs#welcome#{settings["welcome"]}#{grp_id}',),
            ],[
                InlineKeyboardButton('ᴀᴜᴛᴏ ᴅᴇʟᴇᴛᴇ', callback_data=f'setgs#auto_delete#{settings["auto_delete"]}#{grp_id}',),
                InlineKeyboardButton('✔ Oɴ' if settings["auto_delete"] else '✘ Oғғ', callback_data=f'setgs#auto_delete#{settings["auto_delete"]}#{grp_id}',),
            ],[
                InlineKeyboardButton('ᴍᴀx ʙᴜᴛᴛᴏɴꜱ', callback_data=f'setgs#max_btn#{settings["max_btn"]}#{grp_id}',),
                InlineKeyboardButton('10' if settings["max_btn"] else f'{MAX_B_TN}', callback_data=f'setgs#max_btn#{settings["max_btn"]}#{grp_id}',),
            ],[
                InlineKeyboardButton('ꜱᴘᴇʟʟ ᴄʜᴇᴄᴋ',callback_data=f'setgs#spell_check#{settings["spell_check"]}#{str(grp_id)}'),
                InlineKeyboardButton('✔ Oɴ' if settings["spell_check"] else '✘ Oғғ',callback_data=f'setgs#spell_check#{settings["spell_check"]}#{str(grp_id)}')
            ],[
                InlineKeyboardButton('Vᴇʀɪғʏ', callback_data=f'setgs#is_verify#{settings.get("is_verify", IS_VERIFY)}#{grp_id}'),
                InlineKeyboardButton('✔ Oɴ' if settings.get("is_verify", IS_VERIFY) else '✘ Oғғ', callback_data=f'setgs#is_verify#{settings.get("is_verify", IS_VERIFY)}#{grp_id}'),
            ],
            [
                InlineKeyboardButton("❌ Remove ❌ ", callback_data=f"removegrp#{grp_id}")
            ],
            [
                InlineKeyboardButton('⇋ ᴄʟᴏꜱᴇ ꜱᴇᴛᴛɪɴɢꜱ ᴍᴇɴᴜ ⇋', callback_data='close_data')
    ]]
    return buttons

def get_file_id(msg: Message):
    if msg.media:
        for message_type in (
            "photo",
            "animation",
            "audio",
            "document",
            "video",
            "video_note",
            "voice",
            "sticker"
        ):
            obj = getattr(msg, message_type)
            if obj:
                setattr(obj, "message_type", message_type)
                return obj

def extract_user(message: Message) -> Union[int, str]:
    user_id = None
    user_first_name = None
    if message.reply_to_message:
        user_id = message.reply_to_message.from_user.id
        user_first_name = message.reply_to_message.from_user.first_name

    elif len(message.command) > 1:
        if (
            len(message.entities) > 1 and
            message.entities[1].type == enums.MessageEntityType.TEXT_MENTION
        ):
           
            required_entity = message.entities[1]
            user_id = required_entity.user.id
            user_first_name = required_entity.user.first_name
        else:
            user_id = message.command[1]
            # don't want to make a request -_-
            user_first_name = user_id
        try:
            user_id = int(user_id)
        except ValueError:
            pass
    else:
        user_id = message.from_user.id
        user_first_name = message.from_user.first_name
    return (user_id, user_first_name)

def list_to_str(k):
    if not k:
        return "N/A"
    elif len(k) == 1:
        return str(k[0])
    elif MAX_LIST_ELM:
        k = k[:int(MAX_LIST_ELM)]
        return ', '.join(str(elem) for elem in k)
    else:
        return ', '.join(str(elem) for elem in k)

def last_online(from_user):
    time = ""
    if from_user.is_bot:
        time += "🤖 Bot :("
    elif from_user.status == enums.UserStatus.RECENTLY:
        time += "Recently"
    elif from_user.status == enums.UserStatus.LAST_WEEK:
        time += "Within the last week"
    elif from_user.status == enums.UserStatus.LAST_MONTH:
        time += "Within the last month"
    elif from_user.status == enums.UserStatus.LONG_AGO:
        time += "A long time ago :("
    elif from_user.status == enums.UserStatus.ONLINE:
        time += "Currently Online"
    elif from_user.status == enums.UserStatus.OFFLINE:
        time += from_user.last_online_date.strftime("%a, %d %b %Y, %H:%M:%S")
    return time


def split_quotes(text: str) -> List:
    if not any(text.startswith(char) for char in START_CHAR):
        return text.split(None, 1)
    counter = 1
    while counter < len(text):
        if text[counter] == "\\":
            counter += 1
        elif text[counter] == text[0] or (text[0] == SMART_OPEN and text[counter] == SMART_CLOSE):
            break
        counter += 1
    else:
        return text.split(None, 1)
    key = remove_escapes(text[1:counter].strip())
    rest = text[counter + 1:].strip()
    if not key:
        key = text[0] + text[0]
    return list(filter(None, [key, rest]))

def gfilterparser(text, keyword):
    if "buttonalert" in text:
        text = (text.replace("\n", "\\n").replace("\t", "\\t"))
    buttons = []
    note_data = ""
    prev = 0
    i = 0
    alerts = []
    for match in BTN_URL_REGEX.finditer(text):
        n_escapes = 0
        to_check = match.start(1) - 1
        while to_check > 0 and text[to_check] == "\\":
            n_escapes += 1
            to_check -= 1
        if n_escapes % 2 == 0:
            note_data += text[prev:match.start(1)]
            prev = match.end(1)
            if match.group(3) == "buttonalert":
                if bool(match.group(5)) and buttons:
                    buttons[-1].append(InlineKeyboardButton(
                        text=match.group(2),
                        callback_data=f"gfilteralert:{i}:{keyword}"
                    ))
                else:
                    buttons.append([InlineKeyboardButton(
                        text=match.group(2),
                        callback_data=f"gfilteralert:{i}:{keyword}"
                    )])
                i += 1
                alerts.append(match.group(4))
            elif bool(match.group(5)) and buttons:
                buttons[-1].append(InlineKeyboardButton(
                    text=match.group(2),
                    url=match.group(4).replace(" ", "")
                ))
            else:
                buttons.append([InlineKeyboardButton(
                    text=match.group(2),
                    url=match.group(4).replace(" ", "")
                )])

        else:
            note_data += text[prev:to_check]
            prev = match.start(1) - 1
    else:
        note_data += text[prev:]

    try:
        return note_data, buttons, alerts
    except:
        return note_data, buttons, None

def parser(text, keyword):
    if "buttonalert" in text:
        text = (text.replace("\n", "\\n").replace("\t", "\\t"))
    buttons = []
    note_data = ""
    prev = 0
    i = 0
    alerts = []
    for match in BTN_URL_REGEX.finditer(text):
        n_escapes = 0
        to_check = match.start(1) - 1
        while to_check > 0 and text[to_check] == "\\":
            n_escapes += 1
            to_check -= 1
        if n_escapes % 2 == 0:
            note_data += text[prev:match.start(1)]
            prev = match.end(1)
            if match.group(3) == "buttonalert":
                if bool(match.group(5)) and buttons:
                    buttons[-1].append(InlineKeyboardButton(
                        text=match.group(2),
                        callback_data=f"alertmessage:{i}:{keyword}"
                    ))
                else:
                    buttons.append([InlineKeyboardButton(
                        text=match.group(2),
                        callback_data=f"alertmessage:{i}:{keyword}"
                    )])
                i += 1
                alerts.append(match.group(4))
            elif bool(match.group(5)) and buttons:
                buttons[-1].append(InlineKeyboardButton(
                    text=match.group(2),
                    url=match.group(4).replace(" ", "")
                ))
            else:
                buttons.append([InlineKeyboardButton(
                    text=match.group(2),
                    url=match.group(4).replace(" ", "")
                )])

        else:
            note_data += text[prev:to_check]
            prev = match.start(1) - 1
    else:
        note_data += text[prev:]

    try:
        return note_data, buttons, alerts
    except:
        return note_data, buttons, None

def remove_escapes(text: str) -> str:
    res = ""
    is_escaped = False
    for counter in range(len(text)):
        if is_escaped:
            res += text[counter]
            is_escaped = False
        elif text[counter] == "\\":
            is_escaped = True
        else:
            res += text[counter]
    return res

async def log_error(client, error_message):
    try:
        await client.send_message(
            chat_id=LOG_CHANNEL, 
            text=f"<b>⚠️ Error Log:</b>\n<code>{error_message}</code>"
        )
    except Exception as e:
        print(f"Failed to log error: {e}")


def get_time(seconds):
    periods = [(' ᴅᴀʏs', 86400), (' ʜᴏᴜʀ', 3600), (' ᴍɪɴᴜᴛᴇ', 60), (' sᴇᴄᴏɴᴅ', 1)]
    result = ''
    for period_name, period_seconds in periods:
        if seconds >= period_seconds:
            period_value, seconds = divmod(seconds, period_seconds)
            result += f'{int(period_value)}{period_name}'
    return result
    
def humanbytes(size):
    if not size:
        return ""
    power = 2**10
    n = 0
    Dic_powerN = {0: ' ', 1: 'Ki', 2: 'Mi', 3: 'Gi', 4: 'Ti'}
    while size > power:
        size /= power
        n += 1
    return str(round(size, 2)) + " " + Dic_powerN[n] + 'B'

def get_readable_time(seconds):
    periods = [('d', 86400), ('h', 3600), ('m', 60), ('s', 1)]
    result = []
    for period_name, period_seconds in periods:
        if seconds >= period_seconds:
            period_value, seconds = divmod(seconds, period_seconds)
            result.append(f'{int(period_value)}{period_name}')
    return ' '.join(result)  

def generate_season_variations(search_raw: str, season_number: int):
    return [
        f"{search_raw} s{season_number:02}",
        f"{search_raw} season {season_number}",
        f"{search_raw} season {season_number:02}",
    ]



from time_utils import get_seconds  # noqa: E402,F401  (kept for backward compatibility)


def clean_search_text(search_raw: str) -> str:
    search_lower = search_raw.lower()
    phrases = re.split(r'\s{2,}', search_lower.strip())
    lang_pattern = r'\b(hin(di)?|eng(lish)?|mal(ayalam)?|tam(il)?|tel(ugu)?|kan(nada)?|ben(gali)?|mar(athi)?|urdu|guj(arat)?|punj(abi)?)\b'
    season_pattern = r's(eason)?\s*0*\d+'
    quality_pattern = r'\b(360p|480p|720p|1080p|1440p|2160p|4k)\b'  
    cleaned_phrases = []
    for phrase in phrases:
        phrase = re.sub(season_pattern, '', phrase, flags=re.IGNORECASE)
        phrase = re.sub(lang_pattern, '', phrase, flags=re.IGNORECASE)
        phrase = re.sub(quality_pattern, '', phrase, flags=re.IGNORECASE)
        phrase = re.sub(r'\s+', ' ', phrase).strip()
        if phrase:
            cleaned_phrases.append(phrase)
    unique_phrases = []
    seen = set()
    for cp in cleaned_phrases:
        if cp not in seen:
            unique_phrases.append(cp)
            seen.add(cp)
    if unique_phrases:
        return unique_phrases[0].title()
    else:
        return ""

async def get_cap(settings, remaining_seconds, files, query, total_results, search, offset=0):
    raw_search = search
    search = html.escape(str(search))     # user text goes into HTML captions
    try:
        if settings["imdb"]:
            IMDB_CAP = temp.IMDB_CAP.get(query.from_user.id)
            if IMDB_CAP:
                cap = IMDB_CAP
                cap += "\n\n<u>Your Requested Files Are Here</u>\n\n</b>"
                for idx, file in enumerate(files, start=offset + 1):
                        cap += (
                            f"<b>{idx}. "
                            f"<a href='https://telegram.me/{temp.U_NAME}"
                            f"?start=file_{query.message.chat.id}_{file.file_id}'>"
                            f"[{get_size(file.file_size)}] "
                            f"{clean_filename(file.file_name)}\n\n"
                            f"</a></b>"
                        )
            else:
                if settings["imdb"]:
                    imdb = await get_posterx(raw_search, file=(files[0]).file_name) if TMDB_ON_SEARCH else await get_poster(raw_search, file=(files[0]).file_name)
                else:
                    imdb = None
                if imdb:
                    TEMPLATE = script.IMDB_TEMPLATE_TXT
                    cap = TEMPLATE.format(
                        query=search, 
                        title=imdb['title'],
                        votes=imdb['votes'],
                        rt_rating=imdb.get('rt_rating') or 'N/A',
                        metascore=imdb.get('metascore') or 'N/A',
                        awards=imdb.get('awards') or 'N/A',
                        aka=imdb["aka"],
                        seasons=imdb["seasons"],
                        box_office=imdb['box_office'],
                        localized_title=imdb['localized_title'],
                        kind=imdb['kind'],
                        imdb_id=imdb["imdb_id"],
                        cast=imdb["cast"],
                        runtime=imdb["runtime"],
                        countries=imdb["countries"],
                        certificates=imdb["certificates"],
                        languages=imdb["languages"],
                        director=imdb["director"],
                        writer=imdb["writer"],
                        producer=imdb["producer"],
                        composer=imdb["composer"],
                        cinematographer=imdb["cinematographer"],
                        music_team=imdb["music_team"],
                        distributors=imdb["distributors"],
                        release_date=imdb['release_date'],
                        year=imdb['year'],
                        genres=imdb['genres'],
                        poster=imdb['poster'],
                        plot=imdb['plot'],
                        rating=imdb['rating'],
                        url=imdb['url'],
                        remaining_seconds=remaining_seconds,
                        message=query,
                    )
                    
                    for idx, file in enumerate(files, start=offset+1):
                        cap += (
                            f"<b>{idx}. "
                            f"<a href='https://telegram.me/{temp.U_NAME}"
                            f"?start=file_{query.message.chat.id}_{file.file_id}'>"
                            f"[{get_size(file.file_size)}] "
                            f"{clean_filename(file.file_name)}\n\n"
                            f"</a></b>"
                        )
                else:
                    if ULTRA_FAST_MODE:
                        cap = (
                            f"<b>🏷 ᴛɪᴛʟᴇ : <code>{search}</code>\n"
                            f"⏰ ʀᴇsᴜʟᴛ ɪɴ : <code>{remaining_seconds} Sᴇᴄᴏɴᴅs</code>\n\n"
                            f"📝 ʀᴇǫᴜᴇsᴛᴇᴅ ʙʏ : {query.from_user.mention}\n"
                            f"⚜️ ᴘᴏᴡᴇʀᴇᴅ ʙʏ :⚡ {query.message.chat.title or temp.B_LINK or 'ᴅʀᴇᴀᴍxʙᴏᴛᴢ'}\n</b>"
                        )
                    else:
                        cap = (
                            f"<b>🏷 ᴛɪᴛʟᴇ : <code>{search}</code>\n"
                            f"🧱 ᴛᴏᴛᴀʟ ꜰɪʟᴇꜱ : <code>{total_results}</code>\n"
                            f"⏰ ʀᴇsᴜʟᴛ ɪɴ : <code>{remaining_seconds} Sᴇᴄᴏɴᴅs</code>\n\n"
                            f"📝 ʀᴇǫᴜᴇsᴛᴇᴅ ʙʏ : {query.from_user.mention}\n"
                            f"⚜️ ᴘᴏᴡᴇʀᴇᴅ ʙʏ :⚡ {query.message.chat.title or temp.B_LINK or 'ᴅʀᴇᴀᴍxʙᴏᴛᴢ'}\n</b>"
                        )
                    cap += "\n\n<u>Your Requested Files Are Here</u> \n\n</b>"
                    for idx, file in enumerate(files, start=offset + 1):
                        cap += (
                            f"<b>{idx}. "
                            f"<a href='https://telegram.me/{temp.U_NAME}"
                            f"?start=file_{query.message.chat.id}_{file.file_id}'>"
                            f"[{get_size(file.file_size)}] "
                            f"{clean_filename(file.file_name)}\n\n"
                            f"</a></b>"
                        )

        else:
            if ULTRA_FAST_MODE:
                cap = (
                    f"<b>🏷 ᴛɪᴛʟᴇ : <code>{search}</code>\n"
                    f"⏰ ʀᴇsᴜʟᴛ ɪɴ : <code>{remaining_seconds} Sᴇᴄᴏɴᴅs</code>\n\n"
                    f"⚜️ ᴘᴏᴡᴇʀᴇᴅ ʙʏ : ⚡ {query.message.chat.title or temp.B_LINK or 'ᴅʀᴇᴀᴍxʙᴏᴛᴢ'}\n</b>"
                )
            else:
                cap = (
                    f"<b>🏷 ᴛɪᴛʟᴇ : <code>{search}</code>\n"
                    f"🧱 ᴛᴏᴛᴀʟ ꜰɪʟᴇꜱ : <code>{total_results}</code>\n"
                    f"⏰ ʀᴇsᴜʟᴛ ɪɴ : <code>{remaining_seconds} Sᴇᴄᴏɴᴅs</code>\n\n"
                    f"📝 ʀᴇǫᴜᴇsᴛᴇᴅ ʙʏ : {query.from_user.mention}\n"
                    f"⚜️ ᴘᴏᴡᴇʀᴇᴅ ʙʏ : ⚡ {query.message.chat.title or temp.B_LINK or 'ᴅʀᴇᴀᴍxʙᴏᴛᴢ'}\n</b>"
                )

            cap += "\n\n<u>Your Requested Files Are Here</u>\n\n</b>"
            for idx, file in enumerate(files, start=offset):
                        cap += (
                            f"<b>{idx}. "
                            f"<a href='https://telegram.me/{temp.U_NAME}"
                            f"?start=file_{query.message.chat.id}_{file.file_id}'>"
                            f"[{get_size(file.file_size)}] "
                            f"{clean_filename(file.file_name)}\n\n"
                            f"</a></b>"
                        )
        return cap
    except Exception as e:
        logging.error(f"Error in get_cap: {e}")
        pass


# ============================================================
#  Beautiful button + background-photo helpers
# ============================================================


def start_buttons():
    """Main menu keyboard (used by /start and the 'back to home' callback)."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton('📢 ᴄʜᴀɴɴᴇʟꜱ', callback_data='channel'),
         InlineKeyboardButton('🔎 ꜱᴇᴀʀᴄʜ ɢʀᴏᴜᴘ', callback_data='ɢʀᴏᴜᴘ')],
        [InlineKeyboardButton('🆘 ʜᴇʟᴘ', callback_data='help'),
         InlineKeyboardButton('ℹ️ ᴀʙᴏᴜᴛ', callback_data='about')],
        [InlineKeyboardButton('🔥 ᴛʀᴇɴᴅɪɴɢ', callback_data='topsearch'),
         InlineKeyboardButton('💎 ᴘʀᴇᴍɪᴜᴍ', callback_data='premium_info')],
    ])


def back_btn(cb='start', label='🏠 ʙᴀᴄᴋ ᴛᴏ ʜᴏᴍᴇ'):
    return [InlineKeyboardButton(label, callback_data=cb)]


def _menu_pic(pic=None):
    """Random menu photo from PICS (or the given one)."""
    if pic:
        return pic
    try:
        return random.choice(PICS) if PICS else None
    except Exception:
        return None


def _to_markup(buttons):
    if buttons is None or isinstance(buttons, InlineKeyboardMarkup):
        return buttons
    return InlineKeyboardMarkup(buttons)


async def send_menu(message, text, buttons=None, pic=None):
    """Reply with a photo + caption (old style). Falls back to plain text if the
    photo fails to load or the text is longer than Telegram's 1024 caption limit."""
    markup = _to_markup(buttons)
    photo = _menu_pic(pic)
    if photo and len(text) <= 1024:
        try:
            return await message.reply_photo(photo=photo, caption=text, reply_markup=markup,
                                             parse_mode=enums.ParseMode.HTML)
        except Exception as e:
            logger.warning(f"send_menu photo failed, using text: {e}")
    return await message.reply_text(text, reply_markup=markup,
                                    parse_mode=enums.ParseMode.HTML,
                                    disable_web_page_preview=True)


async def edit_menu(query, text, buttons, pic=None):
    """Edit the current menu in place, keeping the photo (old style).
    Photo message -> swap photo + caption; text message -> edit text.
    Any failure falls back to a fresh message so the button never looks dead."""
    markup = _to_markup(buttons)
    msg = query.message
    try:
        if msg.photo:
            photo = _menu_pic(pic)
            if photo and len(text) <= 1024:
                try:
                    await msg.edit_media(
                        InputMediaPhoto(photo, caption=text, parse_mode=enums.ParseMode.HTML),
                        reply_markup=markup)
                    return
                except MessageNotModified:
                    return
                except Exception:
                    await msg.edit_caption(text, reply_markup=markup,
                                           parse_mode=enums.ParseMode.HTML)
                    return
            # text too long for a caption -> replace by a text message
            try:
                await msg.delete()
            except Exception:
                pass
            await msg.chat.send_message(text, reply_markup=markup,
                                        parse_mode=enums.ParseMode.HTML,
                                        disable_web_page_preview=True)
        else:
            await msg.edit_text(text, reply_markup=markup,
                                parse_mode=enums.ParseMode.HTML,
                                disable_web_page_preview=True)
    except MessageNotModified:
        pass
    except Exception as e:
        logger.warning(f"edit_menu failed: {e}")
