import asyncio
import io
import logging
import os
import random
import re
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Optional

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update, WebAppInfo
from telegram.error import Conflict
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes, MessageHandler, filters
from telegram.request import HTTPXRequest

import database

try:
    import edge_tts

    EDGE_TTS_AVAILABLE = True
except ImportError:
    edge_tts = None
    EDGE_TTS_AVAILABLE = False

try:
    import config
except ImportError:
    config = None

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

BOT_TOKEN = (os.environ.get("BOT_TOKEN") or (config and getattr(config, "BOT_TOKEN", None)) or "").strip()
FOUNDER_ID = (os.environ.get("FOUNDER_ID") or (config and getattr(config, "FOUNDER_ID", None)) or "8245373459").strip()
WEBHOOK_PATH = "/telegram/webhook"

VOICE_FEMALE = "tr-TR-EmelNeural"
VOICE_MALE = "tr-TR-AhmetNeural"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = os.path.join(BASE_DIR, "public")
HEROES_DIR = os.path.join(PUBLIC_DIR, "heroes")
SCENES_DIR = os.path.join(PUBLIC_DIR, "scenes")
GV_AUDIO_DIR = (os.environ.get("GV_AUDIO_DIR") or "/tmp/gv_audio").strip()
GW_AUDIO_DIR = (os.environ.get("GW_AUDIO_DIR") or "/tmp/gw_audio").strip()
GV_COVER_DIR = (os.environ.get("GV_COVER_DIR") or "/tmp/gv_cover").strip()

tg_application = None
_ml_state_lock = asyncio.Lock()
_gw_state_lock = asyncio.Lock()


def _get_base_url() -> str:
    base_url = (os.environ.get("WEBAPP_URL") or (config and getattr(config, "WEBAPP_URL", "")) or "").rstrip("/")
    if not base_url:
        host_env = (os.environ.get("RENDER_EXTERNAL_HOSTNAME") or "").strip()
        base_url = f"https://{host_env}" if host_env else "https://goldengame.onrender.com"
    return base_url


def log_event(level: str, message: str):
    timestamp = datetime.now().strftime("%H:%M:%S")
    print(f"[{timestamp}] [{level}] {message}", flush=True)


def _clean_tts_text(raw_text: str) -> str:
    cleaned = re.sub(r"[#@*_`~|•]+", " ", str(raw_text or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if cleaned and not re.search(r"[.!?…]$", cleaned):
        cleaned = f"{cleaned}."
    return cleaned[:450]


def _safe_audio_filename(raw_name: str) -> str:
    base = os.path.basename(raw_name or "song.mp3")
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    if not cleaned.lower().endswith(".mp3"):
        cleaned = f"{cleaned or 'song'}.mp3"
    return cleaned


def _safe_image_filename(raw_name: str) -> str:
    base = os.path.basename(raw_name or "cover.jpg")
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    _, ext = os.path.splitext(cleaned.lower())
    if ext not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
        cleaned = f"{cleaned or 'cover'}.jpg"
    return cleaned


def _resolve_cover_file_path(filename: str) -> Optional[str]:
    safe_name = _safe_image_filename(filename)
    candidate_dirs = [
        GV_COVER_DIR,
        os.path.join(BASE_DIR, "public", "gv_cover"),
        os.path.join("public", "gv_cover"),
        "/tmp/gv_cover",
    ]
    for d in candidate_dirs:
        base_abs = os.path.abspath(d)
        full_path = os.path.abspath(os.path.join(base_abs, safe_name))
        if full_path.startswith(base_abs) and os.path.isfile(full_path):
            return full_path

    if hasattr(database, "get_gv_cover_record"):
        try:
            rec = database.get_gv_cover_record(safe_name)
            raw_b = rec.get("img_bytes") if rec else None
            if raw_b:
                os.makedirs(GV_COVER_DIR, exist_ok=True)
                restore_path = os.path.abspath(os.path.join(os.path.abspath(GV_COVER_DIR), safe_name))
                if restore_path.startswith(os.path.abspath(GV_COVER_DIR)):
                    with open(restore_path, "wb") as rf:
                        rf.write(bytes(raw_b))
                    return restore_path
        except Exception as e:
            logger.error(f"Kapak görseli MongoDB geri yükleme hatası ({safe_name}): {e}")
    return None


def _resolve_audio_file_path(filename: str) -> Optional[str]:
    safe_name = _safe_audio_filename(filename)
    candidate_dirs = [
        GV_AUDIO_DIR,
        GW_AUDIO_DIR,
        os.path.join(BASE_DIR, "public", "gv_audio"),
        os.path.join(BASE_DIR, "public", "gw_audio"),
        os.path.join("public", "gv_audio"),
        "/tmp/gv_audio",
        "/tmp/gw_audio",
    ]
    for d in candidate_dirs:
        base_abs = os.path.abspath(d)
        full_path = os.path.abspath(os.path.join(base_abs, safe_name))
        if full_path.startswith(base_abs) and os.path.isfile(full_path):
            return full_path

    if hasattr(database, "get_gw_audio_record"):
        try:
            gw_rec = database.get_gw_audio_record(safe_name)
            raw_gw = gw_rec.get("audio_bytes") if gw_rec else None
            if raw_gw:
                os.makedirs(GW_AUDIO_DIR, exist_ok=True)
                restore_path = os.path.abspath(os.path.join(os.path.abspath(GW_AUDIO_DIR), safe_name))
                if restore_path.startswith(os.path.abspath(GW_AUDIO_DIR)):
                    with open(restore_path, "wb") as rf:
                        rf.write(bytes(raw_gw))
                    return restore_path
        except Exception as e:
            logger.error(f"GoldenWords MP3 MongoDB geri yükleme hatası ({safe_name}): {e}")

    if hasattr(database, "get_gv_audio_record"):
        try:
            rec = database.get_gv_audio_record(safe_name)
            raw_b = rec.get("audio_bytes") if rec else None
            if raw_b:
                os.makedirs(GV_AUDIO_DIR, exist_ok=True)
                restore_path = os.path.abspath(os.path.join(os.path.abspath(GV_AUDIO_DIR), safe_name))
                if restore_path.startswith(os.path.abspath(GV_AUDIO_DIR)):
                    with open(restore_path, "wb") as rf:
                        rf.write(bytes(raw_b))
                    return restore_path
        except Exception as e:
            logger.error(f"MP3 MongoDB geri yükleme hatası ({safe_name}): {e}")
    return None


async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    if isinstance(context.error, Conflict):
        logger.warning("Telegram çakışması algılandı.")
        return
    logger.error(f"Telegram Bot Hatası: {context.error}")


def _is_founder_id(user_id: int) -> bool:
    return bool(FOUNDER_ID) and str(int(user_id)) == str(FOUNDER_ID).strip()


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    uid = update.effective_user.id if update.effective_user else 0
    uname = (update.effective_user.username or "").lower() if update.effective_user else ""

    welcome_text = (
        "🎟️ Üye Girişi & 👑 GameStaff Portalı\n\n"
        "• Üye Girişi: Üye ekranı, GoldenVision ve Mini Legends\n"
        "• YT Girişi: GameStaff yönetim masası ve yayın kontrolü"
    )
    base_url = _get_base_url()

    keyboard = [
        [InlineKeyboardButton(text="🎟️ Üye Girişi", web_app=WebAppInfo(url=f"{base_url}/member"))],
        [InlineKeyboardButton(text="👑 YT Girişi", web_app=WebAppInfo(url=f"{base_url}/"))],
    ]
    await update.message.reply_text(welcome_text, reply_markup=InlineKeyboardMarkup(keyboard))

    if uid and uname:
        try:
            asyncio.create_task(asyncio.to_thread(database.save_user, 0, uid, uname))
        except Exception:
            pass


COMMAND_MAP = {
    "start": cmd_start,
    "help": cmd_start,
}


async def master_message_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_user:
        return
    user = update.effective_user
    if user.username:
        try:
            asyncio.create_task(asyncio.to_thread(database.save_user, 0, user.id, user.username.lower()))
        except Exception:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    global tg_application
    if not EDGE_TTS_AVAILABLE:
        logger.warning("edge_tts yüklü değil; /api/ml/tts aktif olmayacak.")
    os.makedirs(GV_AUDIO_DIR, exist_ok=True)
    os.makedirs(GW_AUDIO_DIR, exist_ok=True)
    os.makedirs(GV_COVER_DIR, exist_ok=True)
    try:
        await asyncio.to_thread(database.init_db)
        async with _ml_state_lock:
            await asyncio.to_thread(database.ensure_ml_initialized)
        if hasattr(database, "ensure_gw_initialized"):
            async with _gw_state_lock:
                await asyncio.to_thread(database.ensure_gw_initialized)
    except Exception as e:
        logger.error(f"Başlangıç veritabanı hazırlığı hatası: {e}")

    if BOT_TOKEN:
        tg_application = (
            ApplicationBuilder()
            .token(BOT_TOKEN)
            .request(HTTPXRequest(connect_timeout=20.0, read_timeout=20.0))
            .updater(None)
            .build()
        )
        tg_application.add_error_handler(global_error_handler)

        for cmd, func in COMMAND_MAP.items():
            tg_application.add_handler(CommandHandler(cmd, func))

        tg_application.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, master_message_router))

        await tg_application.initialize()
        webhook_url = f"{_get_base_url()}{WEBHOOK_PATH}"
        try:
            await tg_application.bot.set_webhook(url=webhook_url, drop_pending_updates=True)
            log_event("SYS", f"Telegram Webhook ayarlandı: {webhook_url}")
        except Exception as e:
            logger.error(f"Telegram set_webhook hatası: {e}")
        await tg_application.start()
        log_event("SYS", "Portal Bot (Webhook) ve FastAPI aktif!")

    yield

    if tg_application:
        try:
            if tg_application.running:
                await tg_application.stop()
        except Exception:
            pass
        try:
            await tg_application.shutdown()
        except Exception:
            pass
    log_event("SYS", "Sunucu kapatıldı.")


app = FastAPI(lifespan=lifespan)

if os.path.isdir(PUBLIC_DIR):
    app.mount("/static", StaticFiles(directory=PUBLIC_DIR), name="static")

if os.path.isdir(SCENES_DIR):
    app.mount("/scenes", StaticFiles(directory=SCENES_DIR), name="scenes")


@app.post(WEBHOOK_PATH)
async def telegram_webhook(request: Request):
    if not tg_application:
        return Response(status_code=503)
    try:
        payload = await request.json()
        update = Update.de_json(payload, tg_application.bot)
        if update is not None:
            await tg_application.process_update(update)
        return Response(status_code=200)
    except Exception as e:
        logger.error(f"Webhook işleme hatası: {e}")
        return Response(status_code=200)


@app.get("/favicon.ico")
async def favicon():
    return Response(status_code=204)


@app.get("/heroes/{filename}")
async def serve_hero_image(filename: str):
    safe_name = os.path.basename(filename or "")
    if not safe_name or safe_name != filename or not os.path.isdir(HEROES_DIR):
        return Response(status_code=404)
    stem, _ = os.path.splitext(safe_name)
    target_stem = stem.lower()
    allowed_exts = {".jpg", ".jpeg", ".png", ".webp"}
    try:
        for entry in os.listdir(HEROES_DIR):
            e_stem, e_ext = os.path.splitext(entry)
            if e_stem.lower() == target_stem and e_ext.lower() in allowed_exts:
                full_path = os.path.abspath(os.path.join(HEROES_DIR, entry))
                if full_path.startswith(os.path.abspath(HEROES_DIR)) and os.path.isfile(full_path):
                    ext_l = e_ext.lower()
                    media_type = (
                        "image/png"
                        if ext_l == ".png"
                        else ("image/webp" if ext_l == ".webp" else "image/jpeg")
                    )
                    return FileResponse(
                        full_path,
                        media_type=media_type,
                        headers={"Cache-Control": "public, max-age=86400"},
                    )
    except Exception:
        pass
    return Response(status_code=404)


@app.get("/health")
async def health_check():
    return HTMLResponse("PORTAL_FASTAPI_OK")


@app.post("/api/verify-admin")
async def api_verify_admin(request: Request):
    try:
        data = await request.json()
        user_id = int(data.get("user_id", 0) or 0)
        is_f = _is_founder_id(user_id)
        can_gv = False
        if user_id:
            try:
                can_gv = await asyncio.to_thread(database.can_access_gv_studio, user_id, FOUNDER_ID)
            except Exception as e:
                logger.error(f"can_access_gv_studio hatası: {e}")
        return {
            "authorized": bool(is_f or can_gv),
            "is_founder": bool(is_f),
            "can_gv_studio": bool(is_f or can_gv),
        }
    except Exception as e:
        logger.error(f"api_verify_admin hatası: {e}")
        return {"authorized": False, "is_founder": False, "can_gv_studio": False, "error": str(e)}


# --- GOLDENWORDS HOT (CASINO WORD + INFINITE LEVELS + YT PANEL MP3) ---
@app.get("/api/wordcasino/music")
async def api_gw_get_music():
    try:
        if hasattr(database, "get_gw_music_playlist"):
            payload = await asyncio.to_thread(database.get_gw_music_playlist)
            return JSONResponse({"success": True, **payload})
        return JSONResponse({"success": True, "tracks": [], "active_url": "", "active_title": ""})
    except Exception as e:
        logger.error(f"GoldenWords müzik listesi hatası: {e}")
        return JSONResponse({"success": False, "error": str(e), "tracks": [], "active_url": "", "active_title": ""})


@app.post("/api/wordcasino/studio/music")
async def api_gw_studio_music(request: Request):
    content_type = (request.headers.get("content-type") or "").lower()
    uid = 0
    action = "upload"
    title = ""
    track_id = ""
    raw_bytes = b""
    upload_filename = ""

    try:
        if "application/json" in content_type:
            data = await request.json()
            uid = int(data.get("user_id", 0) or 0)
            action = str(data.get("action", "select") or "select").strip().lower()
            title = str(data.get("title", "") or "").strip()
            track_id = str(data.get("track_id", "") or "").strip()
        else:
            form = await request.form()
            uid = int(str(form.get("user_id", "0") or "0").strip() or 0)
            action = str(form.get("action", "upload") or "upload").strip().lower()
            title = str(form.get("title", "") or "").strip()
            track_id = str(form.get("track_id", "") or "").strip()
            mp3_item = form.get("mp3_file")
            if mp3_item is not None and getattr(mp3_item, "filename", ""):
                upload_filename = mp3_item.filename
                raw_bytes = await mp3_item.read()
    except Exception as e:
        logger.error(f"GoldenWords müzik isteği okunamadı: {e}")
        return {"success": False, "error": "Müzik verisi okunurken hata oluştu."}

    try:
        can_access = await asyncio.to_thread(database.can_access_gv_studio, uid, FOUNDER_ID)
        if not can_access:
            return {"success": False, "error": "Bu masaya erişim yetkiniz yok!"}

        max_bytes = 20 * 1024 * 1024
        if raw_bytes and len(raw_bytes) > max_bytes:
            return {"success": False, "error": "MP3 dosyası 20 MB sınırını aşıyor."}

        audio_url = ""
        stored_filename = ""

        if raw_bytes and upload_filename:
            os.makedirs(GW_AUDIO_DIR, exist_ok=True)
            ts_prefix = int(datetime.now().timestamp() * 1000)
            clean_orig = _safe_audio_filename(upload_filename)
            stored_filename = f"gw_{ts_prefix}_{clean_orig}"
            save_path = os.path.join(GW_AUDIO_DIR, stored_filename)
            with open(save_path, "wb") as out_f:
                out_f.write(raw_bytes)
            audio_url = f"/api/wordcasino/audio/{stored_filename}"
            if not title:
                title = os.path.splitext(upload_filename)[0]

        if not hasattr(database, "manage_gw_music"):
            return {"success": False, "error": "Veritabanı müzik fonksiyonu hazır değil."}

        async with _gw_state_lock:
            res = await asyncio.to_thread(
                database.manage_gw_music,
                action=action,
                track_id=track_id,
                title=title,
                audio_url=audio_url,
                stored_filename=stored_filename,
                audio_bytes=raw_bytes if raw_bytes else None,
                actor_id=uid,
            )

        if action == "delete" and res.get("removed_filename"):
            safe_n = _safe_audio_filename(res["removed_filename"])
            for d in [GW_AUDIO_DIR, os.path.join(BASE_DIR, "public", "gw_audio"), "/tmp/gw_audio"]:
                cand = os.path.abspath(os.path.join(os.path.abspath(d), safe_n))
                if cand.startswith(os.path.abspath(d)) and os.path.isfile(cand):
                    try:
                        os.remove(cand)
                    except Exception:
                        pass

        try:
            asyncio.create_task(
                asyncio.to_thread(database.log_action, 0, "GW_MUSIC", uid, "GameStaff", f"GoldenWords müzik aksiyonu: {action} ({title or track_id})")
            )
        except Exception:
            pass
        return res
    except Exception as e:
        logger.error(f"api_gw_studio_music hatası: {e}")
        return {"success": False, "error": f"Müzik işlemi başarısız: {e}"}


@app.get("/api/wordcasino/audio/{filename}")
async def api_gw_audio_stream(filename: str, request: Request):
    try:
        safe_name = _safe_audio_filename(filename)
        full_path = await asyncio.to_thread(_resolve_audio_file_path, safe_name)
        if not full_path:
            return Response(status_code=404)

        file_size = os.path.getsize(full_path)
        range_header = request.headers.get("range")
        headers = {"Accept-Ranges": "bytes", "Cache-Control": "no-cache"}

        if range_header and range_header.startswith("bytes="):
            try:
                range_spec = range_header.replace("bytes=", "", 1).split(",")[0].strip()
                start_str, end_str = range_spec.split("-", 1)
                start = int(start_str) if start_str else 0
                end = int(end_str) if end_str else file_size - 1
                start = max(0, min(start, file_size - 1))
                end = max(start, min(end, file_size - 1))
                length = end - start + 1
                with open(full_path, "rb") as f:
                    f.seek(start)
                    chunk = f.read(length)
                headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
                headers["Content-Length"] = str(len(chunk))
                return Response(content=chunk, status_code=206, media_type="audio/mpeg", headers=headers)
            except Exception:
                pass

        return FileResponse(full_path, media_type="audio/mpeg", filename=safe_name, headers=headers)
    except Exception as e:
        logger.error(f"api_gw_audio_stream hatası: {e}")
        return Response(status_code=500)


@app.get("/api/wordcasino/state")
async def api_gw_get_state(user_id: str = "guest_1", concept_id: int = 1):
    try:
        if hasattr(database, "get_gw_player_state"):
            async with _gw_state_lock:
                state = await asyncio.to_thread(database.get_gw_player_state, str(user_id), int(concept_id))
            return JSONResponse({"success": True, "state": state})
        return JSONResponse({"success": True, "state": {}})
    except Exception as e:
        logger.error(f"api_gw_get_state hatası: {e}")
        return JSONResponse({"success": False, "error": str(e)})


@app.post("/api/wordcasino/round")
async def api_gw_save_round(request: Request):
    try:
        data = await request.json()
        uid = str(data.get("user_id", "") or "").strip()
        if not uid:
            return {"success": False, "error": "Kullanıcı kimliği eksik."}
        if hasattr(database, "save_gw_round_result"):
            async with _gw_state_lock:
                res = await asyncio.to_thread(database.save_gw_round_result, uid, data)
            return res
        return {"success": True}
    except Exception as e:
        logger.error(f"api_gw_save_round hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/wordcasino/cashout")
async def api_gw_cashout(request: Request):
    try:
        data = await request.json()
        uid = str(data.get("user_id", "") or "").strip()
        if not uid:
            return {"success": False, "error": "Kullanıcı kimliği eksik."}
        if hasattr(database, "cashout_gw_pot"):
            async with _gw_state_lock:
                res = await asyncio.to_thread(database.cashout_gw_pot, uid, data)
            return res
        return {"success": True}
    except Exception as e:
        logger.error(f"api_gw_cashout hatası: {e}")
        return {"success": False, "error": str(e)}


@app.get("/api/wordcasino/leaderboard")
async def api_gw_leaderboard(limit: int = 15):
    try:
        if hasattr(database, "get_gw_leaderboard"):
            rows = await asyncio.to_thread(database.get_gw_leaderboard, int(limit))
            return JSONResponse({"success": True, "leaderboard": rows})
        return JSONResponse({"success": True, "leaderboard": []})
    except Exception as e:
        logger.error(f"api_gw_leaderboard hatası: {e}")
        return JSONResponse({"success": False, "error": str(e), "leaderboard": []})


@app.post("/api/wordcasino/lobby/sync")
async def api_gw_lobby_sync(request: Request):
    try:
        data = await request.json()
        if hasattr(database, "sync_gw_lobby"):
            async with _gw_state_lock:
                state = await asyncio.to_thread(database.sync_gw_lobby, data)
            return JSONResponse({"success": True, "lobby": state})
        return JSONResponse({"success": True})
    except Exception as e:
        logger.error(f"api_gw_lobby_sync hatası: {e}")
        return JSONResponse({"success": False, "error": str(e)})


# --- MINI LEGENDS EDGE-TTS ---
@app.post("/api/ml/tts")
async def api_ml_tts(request: Request):
    try:
        if not EDGE_TTS_AVAILABLE or edge_tts is None:
            return JSONResponse({"success": False, "error": "edge-tts kurulu değil."}, status_code=503)

        data = await request.json()
        text = _clean_tts_text(data.get("text", ""))
        if not text:
            return JSONResponse({"success": False, "error": "Seslendirilecek metin boş."}, status_code=400)

        voice_mode = str(data.get("voice_mode", "auto") or "auto").strip().lower()
        hero_gender = str(data.get("hero_gender", "female") or "female").strip().lower()

        if voice_mode == "female":
            chosen_voice = VOICE_FEMALE
        elif voice_mode == "male":
            chosen_voice = VOICE_MALE
        elif voice_mode == "random":
            chosen_voice = random.choice([VOICE_FEMALE, VOICE_MALE])
        else:
            chosen_voice = VOICE_MALE if hero_gender == "male" else VOICE_FEMALE

        communicate = edge_tts.Communicate(text=text, voice=chosen_voice, rate="-4%")
        audio_buffer = io.BytesIO()
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                audio_buffer.write(chunk["data"])

        audio_buffer.seek(0)
        return StreamingResponse(
            audio_buffer,
            media_type="audio/mpeg",
            headers={"Cache-Control": "no-store", "X-TTS-Voice": chosen_voice},
        )
    except Exception as e:
        logger.error(f"Mini Legends TTS hatası: {e}")
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)


# --- MINI LEGENDS LOBİ & PROGRESS ---
@app.get("/api/lobby")
async def api_ml_get_lobby():
    try:
        async with _ml_state_lock:
            state = await asyncio.to_thread(database.get_ml_full_state)
        return JSONResponse(state)
    except Exception as e:
        logger.error(f"api_ml_get_lobby hatası: {e}")
        return JSONResponse({**database.DEFAULT_ML_GAME_STATE, "profiles": {}, "error": str(e)})


@app.post("/api/lobby/join")
async def api_ml_lobby_join(request: Request):
    try:
        data = await request.json()
        uid = str(data.get("user_id", "")).strip()
        if not uid:
            return {"success": False, "error": "Kullanıcı kimliği eksik."}
        name = str(data.get("name", "Oyuncu")).strip() or "Oyuncu"
        handle = str(data.get("handle", "@oyuncu")).strip() or "@oyuncu"
        preferred_side = str(data.get("preferred_side", "Gündüz")).strip() or "Gündüz"

        async with _ml_state_lock:
            state = await asyncio.to_thread(database.join_ml_lobby, uid, name, handle, preferred_side)
        return {"success": True, "state": state}
    except Exception as e:
        logger.error(f"api_ml_lobby_join hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/lobby/ready")
async def api_ml_lobby_ready(request: Request):
    try:
        data = await request.json()
        target_id = str(data.get("target_user_id") or data.get("user_id") or "").strip()
        if not target_id:
            return {"success": False, "error": "Kullanıcı kimliği eksik."}
        has_explicit_ready = "ready" in data and data.get("ready") is not None
        explicit_ready = bool(data.get("ready")) if has_explicit_ready else None

        async with _ml_state_lock:
            state = await asyncio.to_thread(
                database.set_ml_lobby_ready,
                target_id,
                explicit_ready,
                str(data.get("name", "")).strip(),
                str(data.get("handle", "")).strip(),
            )
        return {"success": True, "state": state}
    except Exception as e:
        logger.error(f"api_ml_lobby_ready hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/lobby/start")
async def api_ml_lobby_start(request: Request):
    try:
        data = await request.json()
        actor_id = int(data.get("user_id", 0) or 0)
        async with _ml_state_lock:
            current = await asyncio.to_thread(database.get_ml_full_state)
            members = data.get("lobbyMembers") if isinstance(data.get("lobbyMembers"), list) else current.get("lobbyMembers", [])
            active = [m for m in members if m.get("status") != "left"]
            if not active or not all(bool(m.get("ready")) for m in active):
                return {"success": False, "error": "Tüm aktif katılımcılar Hazır vermeden oyun başlatılamaz."}

            sync_payload = {
                "gameStarted": True,
                "mode": data.get("mode", current.get("mode", "anon_equal")),
                "startPhase": data.get("startPhase", current.get("startPhase", "night")),
                "maxTurns": data.get("maxTurns", current.get("maxTurns", 3)),
                "isNight": data.get("isNight", current.get("isNight", True)),
                "dawnCount": data.get("dawnCount", current.get("dawnCount", 1)),
                "skyEvent": data.get("skyEvent", current.get("skyEvent", "blue_moon")),
                "turn": data.get("turn", current.get("turn", 1)),
                "timeLeft": data.get("timeLeft", current.get("timeLeft", 165)),
                "activeMechStage": data.get("activeMechStage", "🃏 Çekirdek Kart Aktif"),
                "lastActionSummary": data.get("lastActionSummary", current.get("lastActionSummary", "")),
                "anonItem": data.get("anonItem", None),
                "lobbyMembers": members,
            }
            state = await asyncio.to_thread(database.sync_ml_state, sync_payload)

        try:
            asyncio.create_task(asyncio.to_thread(database.log_action, 0, "ML_LOBBY_START", actor_id, "GameStaff", f"Oyun başlatıldı ({len(active)} oyuncu)."))
        except Exception:
            pass
        return {"success": True, "state": state}
    except Exception as e:
        logger.error(f"api_ml_lobby_start hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/lobby/sync")
async def api_ml_lobby_sync(request: Request):
    try:
        data = await request.json()
        async with _ml_state_lock:
            state = await asyncio.to_thread(database.sync_ml_state, data)
        return JSONResponse({"success": True, "state": state})
    except Exception as e:
        logger.error(f"api_ml_lobby_sync hatası: {e}")
        return JSONResponse({"success": False, "error": str(e)})


@app.post("/api/progress")
async def api_ml_progress(request: Request):
    try:
        data = await request.json()
        uid = str(data.get("user_id") or data.get("id") or "").strip()
        if not uid:
            return {"success": False, "error": "Kullanıcı kimliği eksik."}
        name = str(data.get("name", "")).strip()
        handle = str(data.get("handle", "")).strip()
        xp_gain = int(data.get("xp_gain", 0) or 0)
        won = bool(data.get("won", False))
        lvl_val = int(data["level"]) if "level" in data and data["level"] is not None else None
        xp_val = int(data["xp"]) if "xp" in data and data["xp"] is not None else None

        async with _ml_state_lock:
            prof = await asyncio.to_thread(
                database.update_ml_progress,
                uid,
                name,
                handle,
                xp_gain,
                won,
                lvl_val,
                xp_val,
            )
            all_profiles = await asyncio.to_thread(database.get_all_ml_profiles)
        return {"success": True, "profile": prof, "profiles": all_profiles}
    except Exception as e:
        logger.error(f"api_ml_progress hatası: {e}")
        return {"success": False, "error": str(e)}


@app.get("/api/proxy-image")
async def proxy_image(url: str):
    try:
        if not url or not url.startswith("https://api.telegram.org/"):
            return Response(status_code=400)
        async with httpx.AsyncClient() as client:
            resp = await client.get(url, timeout=10.0)
            if resp.status_code == 200:
                return Response(content=resp.content, media_type=resp.headers.get("content-type", "image/jpeg"))
        return Response(status_code=404)
    except Exception as e:
        logger.error(f"proxy_image hatası: {e}")
        return Response(status_code=500)


@app.get("/api/logs")
async def api_get_logs(filter: str = "all", limit: int = 100):
    try:
        return await asyncio.to_thread(database.get_recent_logs, limit, filter)
    except Exception as e:
        logger.error(f"api_get_logs hatası: {e}")
        return []


# --- GOLDENVISION ---
@app.get("/api/goldenvision/overview")
async def api_gv_overview(season: Optional[int] = None, user_id: int = 0):
    try:
        data = await asyncio.to_thread(database.get_gv_overview, season, user_id)
        active_week = data.get("active_week") or {}
        if not isinstance(active_week.get("withdrawals"), list):
            note_txt = str(active_week.get("withdrawal_note") or "").strip()
            active_week["withdrawals"] = [note_txt] if note_txt else []
        data["active_week"] = active_week

        can_gv = False
        if user_id:
            try:
                can_gv = await asyncio.to_thread(database.can_access_gv_studio, user_id, FOUNDER_ID)
            except Exception as e:
                logger.error(f"can_access_gv_studio hatası: {e}")
        data["can_gv_studio"] = can_gv
        data["is_founder"] = _is_founder_id(user_id) if user_id else False
        return data
    except Exception as e:
        logger.error(f"api_gv_overview hatası: {e}")
        return {
            "season": int(season or 3),
            "available_seasons": [int(season or 3)],
            "state": {},
            "current_week": 1,
            "active_week": {"withdrawals": []},
            "weeks": [],
            "entries": [],
            "pending_entries": [],
            "ranking": [],
            "reveal_sequence": [],
            "ballots_count": 0,
            "comments": [],
            "my_entry": None,
            "my_pending": None,
            "my_ballot": None,
            "ban_info": None,
            "my_notifications": [],
            "can_gv_studio": _is_founder_id(user_id) if user_id else False,
            "is_founder": _is_founder_id(user_id) if user_id else False,
            "error": str(e),
        }


@app.get("/api/goldenvision/cover/{filename}")
async def api_gv_cover_stream(filename: str):
    try:
        safe_name = _safe_image_filename(filename)
        full_path = await asyncio.to_thread(_resolve_cover_file_path, safe_name)
        if not full_path:
            return Response(status_code=404)
        _, ext = os.path.splitext(full_path.lower())
        media_map = {
            ".png": "image/png",
            ".webp": "image/webp",
            ".gif": "image/gif",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
        }
        return FileResponse(
            full_path,
            media_type=media_map.get(ext, "image/jpeg"),
            headers={"Cache-Control": "public, max-age=86400"},
        )
    except Exception as e:
        logger.error(f"api_gv_cover_stream hatası: {e}")
        return Response(status_code=500)


@app.get("/api/goldenvision/audio/{filename}")
async def api_gv_audio_stream(filename: str, request: Request):
    try:
        safe_name = _safe_audio_filename(filename)
        full_path = await asyncio.to_thread(_resolve_audio_file_path, safe_name)
        if not full_path:
            return Response(status_code=404)

        file_size = os.path.getsize(full_path)
        range_header = request.headers.get("range")
        headers = {"Accept-Ranges": "bytes", "Cache-Control": "no-cache"}

        if range_header and range_header.startswith("bytes="):
            try:
                range_spec = range_header.replace("bytes=", "", 1).split(",")[0].strip()
                start_str, end_str = range_spec.split("-", 1)
                start = int(start_str) if start_str else 0
                end = int(end_str) if end_str else file_size - 1
                start = max(0, min(start, file_size - 1))
                end = max(start, min(end, file_size - 1))
                length = end - start + 1
                with open(full_path, "rb") as f:
                    f.seek(start)
                    chunk = f.read(length)
                headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
                headers["Content-Length"] = str(len(chunk))
                return Response(content=chunk, status_code=206, media_type="audio/mpeg", headers=headers)
            except Exception:
                pass

        return FileResponse(full_path, media_type="audio/mpeg", filename=safe_name, headers=headers)
    except Exception as e:
        logger.error(f"api_gv_audio_stream hatası: {e}")
        return Response(status_code=500)


async def _save_uploaded_cover_bytes(s: int, w: int, raw_img: bytes, img_filename: str, content_type: str = "image/jpeg") -> str:
    if not raw_img or not img_filename:
        return ""
    os.makedirs(GV_COVER_DIR, exist_ok=True)
    ts_prefix = int(datetime.now().timestamp() * 1000)
    clean_orig = _safe_image_filename(img_filename)
    stored_img = f"cov_s{s}_w{w}_{ts_prefix}_{clean_orig}"
    save_path = os.path.join(GV_COVER_DIR, stored_img)
    with open(save_path, "wb") as out_f:
        out_f.write(raw_img)
    if hasattr(database, "save_gv_cover_record"):
        await asyncio.to_thread(database.save_gv_cover_record, stored_img, raw_img, content_type)
    return f"/api/goldenvision/cover/{stored_img}"


@app.post("/api/goldenvision/upload-cover")
async def api_gv_upload_cover(request: Request):
    try:
        form = await request.form()
        uid = int(str(form.get("user_id", "0") or "0").strip() or 0)
        if not uid:
            return {"success": False, "error": "Kullanıcı kimliği eksik."}
        cover_item = form.get("cover_file")
        if cover_item is None or not getattr(cover_item, "filename", ""):
            return {"success": False, "error": "Görsel dosyası seçilmedi."}
        raw_img = await cover_item.read()
        if len(raw_img) > 10 * 1024 * 1024:
            return {"success": False, "error": "Görsel dosyası 10 MB sınırını aşıyor."}
        s = await asyncio.to_thread(database.get_active_season_number)
        overview = await asyncio.to_thread(database.get_gv_overview, s, uid)
        w = int(overview.get("current_week", 1))
        cover_url = await _save_uploaded_cover_bytes(
            s,
            w,
            raw_img,
            cover_item.filename,
            getattr(cover_item, "content_type", "image/jpeg"),
        )
        return {"success": True, "cover_image": cover_url}
    except Exception as e:
        logger.error(f"api_gv_upload_cover hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/goldenvision/studio/media")
async def api_gv_studio_media(request: Request):
    content_type = (request.headers.get("content-type") or "").lower()
    uid = 0
    s = 3
    w = 1
    entry_id = 0
    pending_id = 0
    final_doc_name = ""
    start_sec = 0
    dur_val = 20.0
    unit_norm = "sec"
    raw_bytes = b""
    upload_filename = ""
    raw_img_bytes = b""
    upload_img_filename = ""
    img_content_type = "image/jpeg"

    try:
        s = await asyncio.to_thread(database.get_active_season_number)
    except Exception:
        s = 3

    try:
        if "application/json" in content_type:
            data = await request.json()
            uid = int(data.get("user_id", 0) or 0)
            s = int(data.get("season") or s)
            try:
                overview = await asyncio.to_thread(database.get_gv_overview, s, uid)
                w = int(data.get("week") or overview.get("current_week", 1))
            except Exception:
                w = int(data.get("week") or 1)
            entry_id = int(data.get("entry_id", 0) or 0)
            pending_id = int(data.get("pending_id", 0) or 0)
            final_doc_name = str(data.get("doc_name", "") or "").strip()
            start_sec = max(0, int(data.get("clip_start_sec", 0) or 0))
            dur_val = max(1.0, float(data.get("clip_duration_value", 20.0) or 20.0))
            unit_norm = str(data.get("clip_duration_unit", "sec") or "sec").strip().lower()
        else:
            form = await request.form()
            uid = int(str(form.get("user_id", "0") or "0").strip() or 0)
            raw_season = str(form.get("season") or "").strip()
            s = int(raw_season) if raw_season.isdigit() else s
            try:
                overview = await asyncio.to_thread(database.get_gv_overview, s, uid)
                default_w = int(overview.get("current_week", 1))
            except Exception:
                default_w = 1
            raw_week = str(form.get("week") or "").strip()
            w = int(raw_week) if raw_week.isdigit() else default_w

            entry_id = int(str(form.get("entry_id", "0") or "0").strip() or 0)
            pending_id = int(str(form.get("pending_id", "0") or "0").strip() or 0)
            final_doc_name = str(form.get("doc_name", "") or "").strip()
            start_sec = max(0, int(float(str(form.get("clip_start_sec", "0") or "0").strip() or 0)))
            dur_val = max(1.0, float(str(form.get("clip_duration_value", "20.0") or "20.0").strip() or 20.0))
            unit_norm = str(form.get("clip_duration_unit", "sec") or "sec").strip().lower()

            mp3_item = form.get("mp3_file")
            if mp3_item is not None and getattr(mp3_item, "filename", ""):
                upload_filename = mp3_item.filename
                raw_bytes = await mp3_item.read()

            cover_item = form.get("cover_file")
            if cover_item is not None and getattr(cover_item, "filename", ""):
                upload_img_filename = cover_item.filename
                img_content_type = getattr(cover_item, "content_type", "image/jpeg") or "image/jpeg"
                raw_img_bytes = await cover_item.read()
    except Exception as e:
        logger.error(f"Medya isteği okunamadı: {e}")
        return {"success": False, "error": "Dosya/form verisi okunurken hata oluştu."}

    try:
        can_access = await asyncio.to_thread(database.can_access_gv_studio, uid, FOUNDER_ID)
        if not can_access:
            return {"success": False, "error": "Bu masaya erişim yetkiniz yok!"}

        max_bytes = 15 * 1024 * 1024
        if raw_bytes and len(raw_bytes) > max_bytes:
            return {"success": False, "error": "MP3 dosyası 15 MB sınırını aşıyor."}
        if raw_img_bytes and len(raw_img_bytes) > 10 * 1024 * 1024:
            return {"success": False, "error": "Görsel dosyası 10 MB sınırını aşıyor."}

        cover_url = ""
        if raw_img_bytes and upload_img_filename:
            cover_url = await _save_uploaded_cover_bytes(s, w, raw_img_bytes, upload_img_filename, img_content_type)
            if cover_url and hasattr(database, "set_gv_entry_cover_image"):
                try:
                    await asyncio.to_thread(database.set_gv_entry_cover_image, s, w, entry_id, pending_id, cover_url)
                except Exception:
                    pass

        dur_sec = max(1, int(round(dur_val * 60.0 if unit_norm in ["min", "dk", "dakika"] else dur_val)))
        audio_url = ""
        stored_filename = ""

        if raw_bytes and upload_filename:
            os.makedirs(GV_AUDIO_DIR, exist_ok=True)
            ts_prefix = int(datetime.now().timestamp() * 1000)
            clean_orig = _safe_audio_filename(upload_filename)
            stored_filename = f"s{s}_w{w}_{ts_prefix}_{clean_orig}"
            save_path = os.path.join(GV_AUDIO_DIR, stored_filename)
            with open(save_path, "wb") as out_f:
                out_f.write(raw_bytes)
            audio_url = f"/api/goldenvision/audio/{stored_filename}"
            if not final_doc_name:
                final_doc_name = upload_filename

        media_doc = await asyncio.to_thread(
            database.save_gv_song_media,
            s,
            w,
            entry_id,
            pending_id,
            audio_url,
            stored_filename,
            final_doc_name,
            start_sec,
            dur_sec,
            raw_bytes if raw_bytes else None,
        )
        resolved_audio_url = media_doc.get("audio_url") or audio_url
        if cover_url:
            media_doc["cover_image"] = cover_url
        try:
            asyncio.create_task(asyncio.to_thread(database.log_action, 0, "GV_MEDIA_SAVE", uid, "GameStaff", f"Sezon {s} H{w} medya kaydı ({start_sec}sn / {dur_sec}sn)."))
        except Exception:
            pass
        return {"success": True, "media": media_doc, "audio_url": resolved_audio_url, "cover_image": cover_url}
    except Exception as e:
        logger.error(f"api_gv_studio_media hatası: {e}")
        return {"success": False, "error": f"Medya kaydı sırasında veritabanı hatası: {e}"}


@app.post("/api/goldenvision/studio/delete-song")
async def api_gv_studio_delete_song(request: Request):
    try:
        data = await request.json()
        user_id = int(data.get("user_id", 0) or 0)
        can_access = await asyncio.to_thread(database.can_access_gv_studio, user_id, FOUNDER_ID)
        if not can_access:
            return {"success": False, "error": "Bu masaya erişim yetkiniz yok!"}

        season = int(data.get("season") or await asyncio.to_thread(database.get_active_season_number))
        overview = await asyncio.to_thread(database.get_gv_overview, season, user_id)
        week = int(data.get("week") or overview.get("current_week", 1))
        entry_id = int(data.get("entry_id", 0) or 0)

        if not entry_id:
            return {"success": False, "error": "Silinecek şarkı kimliği (entry_id) bulunamadı."}

        res = await asyncio.to_thread(database.delete_gv_approved_entry, season, week, entry_id)
        if not res.get("ok"):
            return {"success": False, "error": res.get("error") or "Şarkı silinemedi."}

        removed_audio = res.get("removed_audio_filename") or ""
        audio_deleted = False
        if removed_audio:
            safe_n = _safe_audio_filename(removed_audio)
            for d in [GV_AUDIO_DIR, os.path.join(BASE_DIR, "public", "gv_audio"), "/tmp/gv_audio"]:
                cand = os.path.abspath(os.path.join(os.path.abspath(d), safe_n))
                if cand.startswith(os.path.abspath(d)) and os.path.isfile(cand):
                    try:
                        os.remove(cand)
                        audio_deleted = True
                    except Exception:
                        pass

        report = {
            "season": season,
            "week": week,
            "entry_id": entry_id,
            "country": res.get("country", ""),
            "flag": res.get("flag", ""),
            "artist": res.get("artist", ""),
            "song": res.get("song", ""),
            "audio_deleted": audio_deleted,
            "timestamp": datetime.now().strftime("%H:%M:%S"),
        }

        try:
            asyncio.create_task(asyncio.to_thread(database.log_action, 0, "GV_DELETE_SONG", user_id, "GameStaff", f"Sezon {season} H{week} şarkı silindi: {report['song']}"))
        except Exception:
            pass
        return {"success": True, "report": report}
    except Exception as e:
        logger.error(f"Şarkı silme hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/goldenvision/studio/clear-week-songs")
async def api_gv_studio_clear_week_songs(request: Request):
    try:
        data = await request.json()
        user_id = int(data.get("user_id", 0) or 0)
        can_access = await asyncio.to_thread(database.can_access_gv_studio, user_id, FOUNDER_ID)
        if not can_access:
            return {"success": False, "error": "Bu masaya erişim yetkiniz yok!"}

        season = int(data.get("season") or await asyncio.to_thread(database.get_active_season_number))
        overview = await asyncio.to_thread(database.get_gv_overview, season, user_id)
        week = int(data.get("week") or overview.get("current_week", 1))

        result = await asyncio.to_thread(database.clear_gv_week_songs_and_audio, season, week)
        for fname in result.get("removed_files", []):
            if not fname:
                continue
            safe_n = _safe_audio_filename(fname)
            for d in [GV_AUDIO_DIR, os.path.join(BASE_DIR, "public", "gv_audio"), "/tmp/gv_audio"]:
                cand = os.path.abspath(os.path.join(os.path.abspath(d), safe_n))
                if cand.startswith(os.path.abspath(d)) and os.path.exists(cand):
                    try:
                        os.remove(cand)
                    except Exception:
                        pass

        try:
            asyncio.create_task(asyncio.to_thread(database.log_action, 0, "GV_CLEAR_SONGS", user_id, "GameStaff", f"Sezon {season} H{week} şarkı ve MP3 kayıtları temizlendi."))
        except Exception:
            pass
        return {"success": True, "result": result}
    except Exception as e:
        logger.error(f"api_gv_studio_clear_week_songs hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/goldenvision/entry")
async def api_gv_entry(request: Request):
    try:
        data = await request.json()
        user_id = int(data.get("user_id", 0) or 0)
        if not user_id:
            return {"success": False, "error": "Kullanıcı kimliği bulunamadı."}
        season = int(data.get("season") or await asyncio.to_thread(database.get_active_season_number))
        overview = await asyncio.to_thread(database.get_gv_overview, season, user_id)
        week = int(data.get("week") or overview.get("current_week", 1))

        views_mil = database.normalize_views_to_millions(
            float(data.get("views_amount", data.get("views_m", 0)) or 0),
            str(data.get("views_unit", "M")),
        )
        cover_image = str(data.get("cover_image", "") or "").strip()

        res = await asyncio.to_thread(
            database.submit_gv_entry,
            season,
            week,
            user_id,
            str(data.get("username", "")),
            str(data.get("full_name", "")),
            data.get("countries", []),
            str(data.get("country", "")),
            str(data.get("flag", "🏳️")),
            str(data.get("artist", "")),
            str(data.get("song", "")),
            str(data.get("song_url", "")),
            views_mil,
            str(data.get("pair_partner", "")),
        )
        if not res.get("ok"):
            return {"success": False, "error": res.get("error")}

        pending_obj = res.get("pending") or {}
        if cover_image and hasattr(database, "set_gv_pending_cover_image"):
            try:
                await asyncio.to_thread(database.set_gv_pending_cover_image, season, week, int(pending_obj.get("pending_id", 0) or 0), cover_image)
                pending_obj["cover_image"] = cover_image
            except Exception:
                pass

        try:
            asyncio.create_task(asyncio.to_thread(database.log_action, 0, "GV_PENDING_ENTRY", user_id, str(data.get("username", "")), f"Sezon {season} H{week} başvuru."))
        except Exception:
            pass
        return {"success": True, "pending": pending_obj}
    except Exception as e:
        logger.error(f"api_gv_entry hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/goldenvision/studio/flag")
async def api_gv_studio_flag(request: Request):
    content_type = (request.headers.get("content-type") or "").lower()
    uid = 0
    season = 3
    week = 1
    entry_id = 0
    pending_id = 0
    new_flag = "🏳️"
    cover_image = ""
    raw_img_bytes = b""
    upload_img_filename = ""
    img_content_type = "image/jpeg"

    try:
        season = await asyncio.to_thread(database.get_active_season_number)
    except Exception:
        season = 3

    try:
        if "application/json" in content_type:
            data = await request.json()
            uid = int(data.get("user_id", 0) or 0)
            season = int(data.get("season") or season)
            overview = await asyncio.to_thread(database.get_gv_overview, season, uid)
            week = int(data.get("week") or overview.get("current_week", 1))
            entry_id = int(data.get("entry_id", 0) or 0)
            pending_id = int(data.get("pending_id", 0) or 0)
            new_flag = str(data.get("flag", "🏳️")).strip() or "🏳️"
            cover_image = str(data.get("cover_image", "") or "").strip()
        else:
            form = await request.form()
            uid = int(str(form.get("user_id", "0") or "0").strip() or 0)
            raw_s = str(form.get("season") or "").strip()
            season = int(raw_s) if raw_s.isdigit() else season
            overview = await asyncio.to_thread(database.get_gv_overview, season, uid)
            raw_w = str(form.get("week") or "").strip()
            week = int(raw_w) if raw_w.isdigit() else int(overview.get("current_week", 1))
            entry_id = int(str(form.get("entry_id", "0") or "0").strip() or 0)
            pending_id = int(str(form.get("pending_id", "0") or "0").strip() or 0)
            new_flag = str(form.get("flag", "🏳️") or "🏳️").strip() or "🏳️"
            cover_image = str(form.get("cover_image", "") or "").strip()
            cover_item = form.get("cover_file")
            if cover_item is not None and getattr(cover_item, "filename", ""):
                upload_img_filename = cover_item.filename
                img_content_type = getattr(cover_item, "content_type", "image/jpeg") or "image/jpeg"
                raw_img_bytes = await cover_item.read()
    except Exception as e:
        logger.error(f"api_gv_studio_flag istek okuma hatası: {e}")
        return {"success": False, "error": str(e)}

    try:
        can_access = await asyncio.to_thread(database.can_access_gv_studio, uid, FOUNDER_ID)
        if not can_access:
            return {"success": False, "error": "Bu masaya erişim yetkiniz yok!"}

        if raw_img_bytes and len(raw_img_bytes) > 10 * 1024 * 1024:
            return {"success": False, "error": "Görsel dosyası 10 MB sınırını aşıyor."}

        if raw_img_bytes and upload_img_filename:
            cover_image = await _save_uploaded_cover_bytes(season, week, raw_img_bytes, upload_img_filename, img_content_type)

        res = await asyncio.to_thread(database.update_gv_entry_flag, season, week, entry_id, pending_id, new_flag)
        if not res.get("ok"):
            return {"success": False, "error": res.get("error")}

        if hasattr(database, "set_gv_entry_cover_image"):
            try:
                await asyncio.to_thread(database.set_gv_entry_cover_image, season, week, entry_id, pending_id, cover_image)
            except Exception:
                pass

        try:
            asyncio.create_task(asyncio.to_thread(database.log_action, 0, "GV_FLAG_SET", uid, "GameStaff", f"Bayrak/Görsel güncellendi: {new_flag}"))
        except Exception:
            pass
        return {"success": True, "flag": res["flag"], "cover_image": cover_image}
    except Exception as e:
        logger.error(f"api_gv_studio_flag hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/goldenvision/studio/reorder")
async def api_gv_studio_reorder(request: Request):
    try:
        data = await request.json()
        user_id = int(data.get("user_id", 0) or 0)
        can_access = await asyncio.to_thread(database.can_access_gv_studio, user_id, FOUNDER_ID)
        if not can_access:
            return {"success": False, "error": "Bu masaya erişim yetkiniz yok!"}

        season = int(data.get("season") or await asyncio.to_thread(database.get_active_season_number))
        overview = await asyncio.to_thread(database.get_gv_overview, season, user_id)
        week = int(data.get("week") or overview.get("current_week", 1))
        entry_ids = [int(x) for x in (data.get("entry_ids") or []) if str(x).isdigit()]

        if hasattr(database, "reorder_gv_entries"):
            await asyncio.to_thread(database.reorder_gv_entries, season, week, entry_ids)

        try:
            asyncio.create_task(asyncio.to_thread(database.log_action, 0, "GV_REORDER", user_id, "GameStaff", f"Sezon {season} H{week} şarkı sırası güncellendi."))
        except Exception:
            pass
        return {"success": True, "entry_ids": entry_ids}
    except Exception as e:
        logger.error(f"api_gv_studio_reorder hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/goldenvision/studio/review")
async def api_gv_studio_review(request: Request):
    try:
        data = await request.json()
        user_id = int(data.get("user_id", 0) or 0)
        can_access = await asyncio.to_thread(database.can_access_gv_studio, user_id, FOUNDER_ID)
        if not can_access:
            return {"success": False, "error": "Bu masaya erişim yetkiniz yok!"}

        season = int(data.get("season") or await asyncio.to_thread(database.get_active_season_number))
        overview = await asyncio.to_thread(database.get_gv_overview, season, user_id)
        week = int(data.get("week") or overview.get("current_week", 1))
        pending_id = int(data.get("pending_id", 0) or 0)
        approve = bool(data.get("approve", False))
        reject_reason = str(data.get("reject_reason", ""))
        cover_image = str(data.get("cover_image", "") or "").strip()

        dur_val = max(1.0, float(data.get("clip_duration_value", data.get("clip_duration_sec", 20)) or 20))
        dur_unit = str(data.get("clip_duration_unit", "sec")).strip().lower()
        dur_sec = max(1, int(round(dur_val * 60.0 if dur_unit in ["min", "dk", "dakika"] else dur_val)))
        start_sec = max(0, int(data.get("clip_start_sec", 0) or 0))

        audio_fname = str(data.get("audio_filename", "") or "").strip()
        audio_u = str(data.get("audio_url", "") or "").strip()
        if not audio_u and audio_fname:
            audio_u = f"/api/goldenvision/audio/{_safe_audio_filename(audio_fname)}"

        res = await asyncio.to_thread(
            database.review_gv_pending_entry,
            season,
            week,
            pending_id,
            approve,
            reject_reason,
            audio_u,
            audio_fname,
            str(data.get("doc_name", "")),
            start_sec,
            dur_sec,
        )
        if not res.get("ok"):
            return {"success": False, "error": res.get("error")}

        approved_entry = res.get("entry")
        if approve and cover_image and approved_entry and hasattr(database, "set_gv_entry_cover_image"):
            try:
                await asyncio.to_thread(database.set_gv_entry_cover_image, season, week, int(approved_entry.get("entry_id", 0) or 0), 0, cover_image)
                approved_entry["cover_image"] = cover_image
            except Exception:
                pass

        if not approve and res.get("rejected_user_id") and tg_application and tg_application.bot:
            try:
                await tg_application.bot.send_message(
                    chat_id=int(res["rejected_user_id"]),
                    text=f"❌ GOLDENVISION Başvuru Reddedildi\n\nSebep: {reject_reason or 'Kurallara uygun bulunmadı.'}",
                )
            except Exception:
                pass

        try:
            asyncio.create_task(asyncio.to_thread(database.log_action, 0, "GV_REVIEW", user_id, "GameStaff", f"Başvuru #{pending_id} -> {'ONAYLANDI' if approve else 'REDDEDİLDİ'}"))
        except Exception:
            pass
        return {"success": True, "approved": res.get("approved"), "entry": approved_entry}
    except Exception as e:
        logger.error(f"api_gv_studio_review hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/goldenvision/studio/finale")
async def api_gv_studio_finale(request: Request):
    try:
        data = await request.json()
        user_id = int(data.get("user_id", 0) or 0)
        can_access = await asyncio.to_thread(database.can_access_gv_studio, user_id, FOUNDER_ID)
        if not can_access:
            return {"success": False, "error": "Bu masaya erişim yetkiniz yok!"}

        season = int(data.get("season") or await asyncio.to_thread(database.get_active_season_number))
        overview = await asyncio.to_thread(database.get_gv_overview, season, user_id)
        week = int(data.get("week") or overview.get("current_week", 1))

        await asyncio.to_thread(database.trigger_grand_finale, season, week)
        try:
            asyncio.create_task(asyncio.to_thread(database.log_action, 0, "GV_GRAND_FINALE", user_id, "GameStaff", f"Sezon {season} Hafta {week} final başlatıldı."))
        except Exception:
            pass
        return {"success": True}
    except Exception as e:
        logger.error(f"api_gv_studio_finale hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/goldenvision/ballot")
async def api_gv_ballot(request: Request):
    try:
        data = await request.json()
        voter_id = int(data.get("user_id", 0) or 0)
        if not voter_id:
            return {"success": False, "error": "Kullanıcı kimliği bulunamadı."}
        season = int(data.get("season") or await asyncio.to_thread(database.get_active_season_number))
        overview = await asyncio.to_thread(database.get_gv_overview, season, voter_id)
        week = int(data.get("week") or overview.get("current_week", 1))

        res = await asyncio.to_thread(
            database.submit_gv_ballot,
            season,
            week,
            voter_id,
            str(data.get("username", "")),
            str(data.get("voter_flag", "🏳️")),
            data.get("allocations", {}),
        )
        if not res.get("ok"):
            return {"success": False, "error": res.get("error")}
        try:
            asyncio.create_task(asyncio.to_thread(database.log_action, 0, "GV_VOTE", voter_id, str(data.get("username", "")), f"Sezon {season} H{week} oyları mühürlendi."))
        except Exception:
            pass
        return {"success": True, "ballot": res["ballot"]}
    except Exception as e:
        logger.error(f"api_gv_ballot hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/goldenvision/comment")
async def api_gv_comment(request: Request):
    try:
        data = await request.json()
        user_id = int(data.get("user_id", 0) or 0)
        season = int(data.get("season") or await asyncio.to_thread(database.get_active_season_number))
        overview = await asyncio.to_thread(database.get_gv_overview, season, user_id)
        week = int(data.get("week") or overview.get("current_week", 1))
        entry_id = int(data.get("entry_id", 0) or 0)
        text = str(data.get("text", ""))
        res = await asyncio.to_thread(database.add_gv_comment, season, week, user_id, str(data.get("username", "")), entry_id, text)
        if not res.get("ok"):
            return {"success": False, "error": res.get("error")}
        return {"success": True, "comment": res["comment"]}
    except Exception as e:
        logger.error(f"api_gv_comment hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/goldenvision/studio/state")
async def api_gv_studio_state(request: Request):
    try:
        data = await request.json()
        user_id = int(data.get("user_id", 0) or 0)
        can_access = await asyncio.to_thread(database.can_access_gv_studio, user_id, FOUNDER_ID)
        if not can_access:
            return {"success": False, "error": "Bu masaya erişim yetkiniz yok!"}

        season = int(data.get("season") or await asyncio.to_thread(database.get_active_season_number))
        action = str(data.get("action", "update"))

        if action == "restart_week":
            week = int(data.get("week") or 1)
            await asyncio.to_thread(database.restart_gv_week, season, week)
            try:
                asyncio.create_task(asyncio.to_thread(database.log_action, 0, "GV_RESTART_WEEK", user_id, "GameStaff", f"Sezon {season} Hafta {week} baştan alındı."))
            except Exception:
                pass
            return {"success": True, "season": season}

        if action == "next_season":
            new_s = season + 1
            await asyncio.to_thread(database.set_active_season, new_s, True)
            try:
                asyncio.create_task(asyncio.to_thread(database.log_action, 0, "GV_NEW_SEASON", user_id, "GameStaff", f"Yeni sezon: Sezon {new_s}"))
            except Exception:
                pass
            return {"success": True, "season": new_s}

        if action == "jump_season":
            target_s = max(1, int(data.get("target_season") or 1))
            await asyncio.to_thread(database.set_active_season, target_s, False)
            try:
                asyncio.create_task(asyncio.to_thread(database.log_action, 0, "GV_JUMP_SEASON", user_id, "GameStaff", f"Sezon {target_s} aktifleştirildi."))
            except Exception:
                pass
            return {"success": True, "season": target_s}

        await asyncio.to_thread(database.update_gv_state, season, data.get("updates", {}))
        return {"success": True, "season": season}
    except Exception as e:
        logger.error(f"api_gv_studio_state hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/goldenvision/studio/week")
async def api_gv_studio_week(request: Request):
    try:
        data = await request.json()
        user_id = int(data.get("user_id", 0) or 0)
        can_access = await asyncio.to_thread(database.can_access_gv_studio, user_id, FOUNDER_ID)
        if not can_access:
            return {"success": False, "error": "Bu masaya erişim yetkiniz yok!"}
        season = int(data.get("season") or await asyncio.to_thread(database.get_active_season_number))
        week = int(data.get("week", 1) or 1)
        await asyncio.to_thread(database.update_gv_week, season, week, data.get("updates", {}))
        return {"success": True}
    except Exception as e:
        logger.error(f"api_gv_studio_week hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/goldenvision/studio/hosts")
async def api_gv_studio_hosts(request: Request):
    try:
        data = await request.json()
        user_id = int(data.get("user_id", 0) or 0)
        sub = str(data.get("sub", "list"))

        if sub == "list":
            can_access = await asyncio.to_thread(database.can_access_gv_studio, user_id, FOUNDER_ID)
            if not can_access:
                return {"success": False, "error": "Yetkisiz!", "hosts": [], "bans": []}
            hosts = await asyncio.to_thread(database.list_gv_hosts)
            bans = await asyncio.to_thread(database.list_gv_bans)
            return {"success": True, "hosts": hosts, "bans": bans}

        if not _is_founder_id(user_id):
            return {"success": False, "error": "Host yetki ataması ve ceza işlemleri sadece Kurucu (Founder) tarafından yapılabilir!"}

        target_id = await asyncio.to_thread(
            database.resolve_user_id_by_identifier,
            data.get("target_user_id", 0),
            str(data.get("target_username", "") or ""),
        )
        if not target_id:
            return {
                "success": False,
                "error": "Kullanıcı bulunamadı. Önce bota /start vermesini sağlayın veya sayısal Telegram ID girin.",
            }

        if sub == "set":
            can_manage = bool(data.get("can_manage", True))
            await asyncio.to_thread(database.set_gv_host_access, target_id, can_manage, user_id)
            hosts = await asyncio.to_thread(database.list_gv_hosts)
            return {"success": True, "can_manage": can_manage, "hosts": hosts}

        if sub == "remove":
            await asyncio.to_thread(database.remove_gv_host_access, target_id)
            hosts = await asyncio.to_thread(database.list_gv_hosts)
            return {"success": True, "hosts": hosts}

        if sub == "penalty":
            mode = str(data.get("mode", "leak_first"))
            reason = str(data.get("reason", ""))
            await asyncio.to_thread(database.apply_gv_penalty, target_id, mode, reason)
            bans = await asyncio.to_thread(database.list_gv_bans)
            return {"success": True, "bans": bans}

        hosts = await asyncio.to_thread(database.list_gv_hosts)
        bans = await asyncio.to_thread(database.list_gv_bans)
        return {"success": True, "hosts": hosts, "bans": bans}
    except Exception as e:
        logger.error(f"api_gv_studio_hosts hatası: {e}")
        return {"success": False, "error": f"Veritabanı işlemi sırasında hata oluştu: {e}", "hosts": [], "bans": []}


# --- ETKİNLİK KARTLARI ---
@app.get("/api/events/list")
async def api_list_events(only_active: bool = False):
    try:
        return await asyncio.to_thread(database.get_all_events, only_active)
    except Exception as e:
        logger.error(f"api_list_events hatası: {e}")
        return []


@app.post("/api/events/save")
async def api_save_event(request: Request):
    try:
        data = await request.json()
        user_id = int(data.get("user_id", 0) or 0)
        can_access = await asyncio.to_thread(database.can_access_gv_studio, user_id, FOUNDER_ID)
        if not can_access:
            return {"success": False, "error": "Yetkisiz!"}
        e_id = await asyncio.to_thread(database.save_event_db, data)
        try:
            asyncio.create_task(asyncio.to_thread(database.log_action, 0, "EVENT_SAVE", user_id, "GameStaff", f"Etkinlik kaydedildi: {data.get('title', '')}"))
        except Exception:
            pass
        return {"success": True, "event_id": e_id}
    except Exception as e:
        logger.error(f"api_save_event hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/events/delete")
async def api_delete_event(request: Request):
    try:
        data = await request.json()
        user_id = int(data.get("user_id", 0) or 0)
        event_id = int(data.get("event_id", 0) or 0)
        can_access = await asyncio.to_thread(database.can_access_gv_studio, user_id, FOUNDER_ID)
        if not can_access:
            return {"success": False, "error": "Yetkisiz!"}
        await asyncio.to_thread(database.delete_event_db, event_id)
        try:
            asyncio.create_task(asyncio.to_thread(database.log_action, 0, "EVENT_DELETE", user_id, "GameStaff", f"Etkinlik silindi ID: {event_id}"))
        except Exception:
            pass
        return {"success": True}
    except Exception as e:
        logger.error(f"api_delete_event hatası: {e}")
        return {"success": False, "error": str(e)}


@app.post("/api/events/vote")
async def api_vote_event(request: Request):
    try:
        data = await request.json()
        event_id = int(data.get("event_id", 0) or 0)
        user_id = int(data.get("user_id", 0) or 0)
        username = str(data.get("username", "Üye")).strip()
        choice = str(data.get("choice", "Katıldı")).strip()
        total_votes = await asyncio.to_thread(database.vote_event_db, event_id, user_id, username, choice)
        try:
            asyncio.create_task(asyncio.to_thread(database.log_action, 0, "EVENT_INTERACT", user_id, f"@{username}", f"Etkinlik #{event_id} aksiyon: {choice}"))
        except Exception:
            pass
        return {"success": True, "votes_count": total_votes}
    except Exception as e:
        logger.error(f"api_vote_event hatası: {e}")
        return {"success": False, "error": str(e)}


# --- SAYFA ROTALARI ---
def _serve_html(filename: str):
    paths_to_check = [os.path.join(PUBLIC_DIR, filename), os.path.join(BASE_DIR, filename)]
    for path in paths_to_check:
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return HTMLResponse(
                        content=f.read(),
                        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
                    )
            except Exception as e:
                logger.error(f"HTML hata ({filename}): {e}")
    return HTMLResponse(content=f"{filename} bulunamadı!", status_code=500)


@app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def handle_root():
    return _serve_html("index.html")


@app.api_route("/member", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def handle_member_portal():
    return _serve_html("member.html")


@app.api_route("/mini_legends.html", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def handle_mini_legends_html():
    return _serve_html("mini_legends.html")


@app.api_route("/yt_panel.html", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def handle_yt_panel_html():
    return _serve_html("yt_panel.html")


@app.api_route("/goldenwords_hot.html", methods=["GET", "HEAD"], response_class=HTMLResponse)
async def handle_goldenwords_hot_html():
    return _serve_html("goldenwords_hot.html")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    uvicorn.run("main:app", host="0.0.0.0", port=port)
