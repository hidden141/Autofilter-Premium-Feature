# Review fixes (Dec 2026)

## Security
- `autofilter_delete` / `killfilesdq` buttons had NO admin check -> any user could wipe the file DB. Now ADMINS only. Same for `confirm_del_*`.
- `/img` upload (hard-coded imgbb key) and `/system` were open to everyone -> admin only; key can be set via `IMGBB_API_KEY`.
- Banned users could still search in groups / press buttons -> blocked.
- Redeem codes now use `secrets` + are stored in MongoDB.

## Money / premium
- New premium time is ADDED to remaining time (admin /add_premium, Stars, redeem, referral). Before it replaced it.
- Stars payments are idempotent (`payments` collection, charge id).
- Redeem codes persist across restarts and are no longer burnt when rejected.

## Bugs
- IMDb caption (`get_cap`) always crashed (`**locals()` clash + missing `message`).
- `/start` crashed for new users if LOG_CHANNEL was wrong; start-up crashed too. Guarded.
- Old group settings missing new keys -> KeyError. Defaults are merged now.
- Daily limit / free-file counters are atomic (no double-click bypass).
- A new invite link was created on EVERY button click (REQST_CHANNEL) -> cached once.
- `REQST_CHANNEL`/`SUPPORT_CHAT_ID` "-100" placeholder is now None.
- `delallcancel` clashed with `del` handler; `str(userid) in ADMINS` never matched.
- `get_bad_files` returned `[]` on error (callers unpack 2 values); query now regex-escaped.
- `dreamxbotz_fetch_media` passed the wrong object to `check_db_size`.
- Nameless videos crashed `get_name`/`clean_filename` (stream link, fallback delivery).
- Sticker failure left `m=None` -> no reply for "not found" searches.
- Extra bot token failing crashed boot (`dict(None)`).
- Anonymous admin messages crashed `give_filter`.
- `list_to_str` trailing ", "; HTML in user search text escaped.
- `export_chat_invite_link` (revokes group link each call) replaced by read-only lookup.

## Performance / reliability
- IMDb (Cinemagoer), imgbb upload, spell-check: moved off the event loop.
- `refer.py` converted to motor (was blocking pymongo on every file request).
- Caches (`FRESH`, `BUTTONS`, `temp.*`) are bounded (RAM leak).
- `/premium_users`: one query instead of N+1 with Telegram calls.
- Auto-delete of delivered files is stored in MongoDB (`autodelete`) and processed by a worker: survives restart/Render sleep.
- Removed useless `datetime` pip package.
