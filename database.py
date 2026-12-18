import datetime
import os
import threading
from typing import Optional

import certifi
from bson.binary import Binary
from pymongo import MongoClient

MONGO_URI = os.environ.get("MONGO_URI", "mongodb://localhost:27017/").strip()
DB_NAME = os.environ.get("MONGO_DB_NAME", "golden_portal_db").strip()

_is_remote_mongo = MONGO_URI.startswith("mongodb+srv://") or "mongodb.net" in MONGO_URI

_client_lock = threading.Lock()
_cached_client: Optional[MongoClient] = None


def _create_mongo_client() -> MongoClient:
    base_kwargs = {
        "serverSelectionTimeoutMS": 15000,
        "connectTimeoutMS": 20000,
        "socketTimeoutMS": 20000,
    }
    if not _is_remote_mongo:
        return MongoClient(MONGO_URI, **base_kwargs)

    return MongoClient(
        MONGO_URI,
        tls=True,
        tlsCAFile=certifi.where(),
        **base_kwargs,
    )


def get_mongo_client(force_reconnect: bool = False) -> MongoClient:
    global _cached_client
    with _client_lock:
        if force_reconnect and _cached_client is not None:
            try:
                _cached_client.close()
            except Exception:
                pass
            _cached_client = None
        if _cached_client is None:
            _cached_client = _create_mongo_client()
        return _cached_client


class _DatabaseProxy:
    def __getitem__(self, name: str):
        return get_mongo_client()[DB_NAME][name]

    def __getattr__(self, name: str):
        return getattr(get_mongo_client()[DB_NAME], name)


class _CollectionProxy:
    def __init__(self, col_name: str):
        self._col_name = col_name

    def _col(self):
        return get_mongo_client()[DB_NAME][self._col_name]

    def __getattr__(self, name: str):
        return getattr(self._col(), name)


client = get_mongo_client()
db = _DatabaseProxy()

users_col = _CollectionProxy("users")
logs_col = _CollectionProxy("logs")
events_col = _CollectionProxy("events")
event_votes_col = _CollectionProxy("event_votes")

gv_state_col = _CollectionProxy("goldenvision_state")
gv_weeks_col = _CollectionProxy("goldenvision_weeks")
gv_entries_col = _CollectionProxy("goldenvision_entries")
gv_pending_col = _CollectionProxy("goldenvision_pending_entries")
gv_notifications_col = _CollectionProxy("goldenvision_notifications")
gv_ballots_col = _CollectionProxy("goldenvision_ballots")
gv_comments_col = _CollectionProxy("goldenvision_comments")
gv_bans_col = _CollectionProxy("goldenvision_bans")
gv_hosts_col = _CollectionProxy("goldenvision_hosts")
gv_audio_col = _CollectionProxy("goldenvision_audio")
gv_covers_col = _CollectionProxy("goldenvision_covers")

ml_state_col = _CollectionProxy("mini_legends_state")
ml_profiles_col = _CollectionProxy("mini_legends_profiles")

gw_profiles_col = _CollectionProxy("goldenwords_profiles")
gw_music_col = _CollectionProxy("goldenwords_music")
gw_lobbies_col = _CollectionProxy("goldenwords_lobbies")

DEFAULT_ML_GAME_STATE = {
    "gameStarted": False,
    "mode": "anon_equal",
    "startPhase": "night",
    "maxTurns": 3,
    "isNight": True,
    "dawnCount": 1,
    "skyEvent": "blue_moon",
    "turn": 1,
    "timeLeft": 165,
    "activeMechStage": "🃏 Çekirdek Kart • Lvl 1",
    "lastActionSummary": "Level 1 • Lobby simgesinden katılabilir ve herkes hazır olduğunda başlatabilirsiniz.",
    "anonItem": None,
    "lobbyMembers": [],
}

DEFAULT_GW_LOBBY = {
    "room_code": "#GW-777",
    "mode": "solo",
    "concept_id": 1,
    "started": False,
    "players": [
        {"name": "Sen (Kaptan)", "team": "Kırmızı", "score": 2500, "ready": True},
        {"name": "AslanBey", "team": "Zümrüt", "score": 2150, "ready": True},
        {"name": "GeceKraliçesi", "team": "Kırmızı", "score": 1980, "ready": True},
        {"name": "RünAvcısı", "team": "Zümrüt", "score": 1840, "ready": True},
        {"name": "AltınKurt", "team": "Kırmızı", "score": 1720, "ready": True},
    ],
}


def _now_str() -> str:
    return datetime.datetime.now().strftime("%d.%m.%Y %H:%M:%S")


def _fold_country_key(raw: str) -> str:
    s = str(raw or "").strip().lower()
    repl = {
        "ğ": "g", "ü": "u", "ş": "s", "ı": "i", "i̇": "i",
        "ö": "o", "ç": "c", "ã": "a", "é": "e",
    }
    for k, v in repl.items():
        s = s.replace(k, v)
    return " ".join(s.split())


# --- GOLDENWORDS HOT (20 KONSEPT + SONSUZ LEVEL + KASA + YT MP3) ---
def ensure_gw_initialized():
    try:
        gw_profiles_col.create_index("user_id", unique=True)
        gw_music_col.create_index("track_id", unique=True)
        if not gw_lobbies_col.find_one({"_id": "main_lobby"}):
            gw_lobbies_col.insert_one({
                "_id": "main_lobby",
                **DEFAULT_GW_LOBBY,
                "updated_at": _now_str(),
            })
    except Exception:
        pass


def get_gw_player_state(user_id: str, concept_id: int = 1) -> dict:
    ensure_gw_initialized()
    uid = str(user_id or "guest_1").strip() or "guest_1"
    cid = max(1, min(20, int(concept_id or 1)))
    try:
        doc = gw_profiles_col.find_one({"user_id": uid}, {"_id": 0})
        if not doc:
            levels_map = {str(i): 1 for i in range(1, 21)}
            doc = {
                "user_id": uid,
                "balance": 2500,
                "total_won": 0,
                "solved_count": 0,
                "best_streak": 0,
                "current_streak": 0,
                "concept_id": cid,
                "levels": levels_map,
                "updated_at": _now_str(),
            }
            gw_profiles_col.update_one({"user_id": uid}, {"$set": doc}, upsert=True)
        levels_map = doc.get("levels") if isinstance(doc.get("levels"), dict) else {}
        for i in range(1, 21):
            levels_map[str(i)] = max(1, int(levels_map.get(str(i), 1) or 1))
        return {
            "user_id": uid,
            "balance": max(0, int(doc.get("balance", 2500) or 0)),
            "total_won": max(0, int(doc.get("total_won", 0) or 0)),
            "solved_count": max(0, int(doc.get("solved_count", 0) or 0)),
            "best_streak": max(0, int(doc.get("best_streak", 0) or 0)),
            "current_streak": max(0, int(doc.get("current_streak", 0) or 0)),
            "concept_id": cid,
            "levels": levels_map,
        }
    except Exception:
        return {
            "user_id": uid,
            "balance": 2500,
            "total_won": 0,
            "solved_count": 0,
            "best_streak": 0,
            "current_streak": 0,
            "concept_id": cid,
            "levels": {str(i): 1 for i in range(1, 21)},
        }


def save_gw_round_result(user_id: str, payload: dict) -> dict:
    uid = str(user_id).strip()
    cid = max(1, min(20, int(payload.get("concept_id", 1) or 1)))
    st = get_gw_player_state(uid, cid)
    levels_map = st["levels"]

    req_level = payload.get("level")
    if req_level is not None and int(req_level) >= 1:
        levels_map[str(cid)] = max(1, int(req_level))
    elif payload.get("won"):
        levels_map[str(cid)] = int(levels_map.get(str(cid), 1)) + 1

    new_balance = max(0, int(payload.get("balance", st["balance"]) or 0))
    gain = max(0, int(payload.get("gain", 0) or 0))
    won = bool(payload.get("won", False))

    cur_streak = (st["current_streak"] + 1) if won else 0
    best_streak = max(st["best_streak"], cur_streak)
    solved_count = st["solved_count"] + (1 if won else 0)
    total_won = st["total_won"] + gain

    updated = {
        "user_id": uid,
        "balance": new_balance,
        "total_won": total_won,
        "solved_count": solved_count,
        "best_streak": best_streak,
        "current_streak": cur_streak,
        "concept_id": cid,
        "levels": levels_map,
        "updated_at": _now_str(),
    }
    try:
        gw_profiles_col.update_one({"user_id": uid}, {"$set": updated}, upsert=True)
    except Exception:
        pass
    return {"success": True, "state": updated}


def cashout_gw_pot(user_id: str, payload: dict) -> dict:
    uid = str(user_id).strip()
    cid = max(1, min(20, int(payload.get("concept_id", 1) or 1)))
    st = get_gw_player_state(uid, cid)
    cash_amount = max(0, int(payload.get("amount", 0) or 0))
    new_balance = st["balance"] + cash_amount
    new_total_won = st["total_won"] + cash_amount

    try:
        gw_profiles_col.update_one(
            {"user_id": uid},
            {"$set": {
                "balance": new_balance,
                "total_won": new_total_won,
                "concept_id": cid,
                "updated_at": _now_str(),
            }},
            upsert=True,
        )
    except Exception:
        pass
    return {
        "success": True,
        "balance": new_balance,
        "total_won": new_total_won,
        "cashed_out": cash_amount,
    }


def get_gw_leaderboard(limit: int = 15) -> list:
    try:
        lim = max(1, min(50, int(limit or 15)))
        rows = list(gw_profiles_col.find({}, {"_id": 0, "levels": 0}).sort("balance", -1).limit(lim))
        return rows
    except Exception:
        return []


def sync_gw_lobby(payload: dict) -> dict:
    ensure_gw_initialized()
    allowed = {"room_code", "mode", "concept_id", "started", "players"}
    clean = {k: v for k, v in (payload or {}).items() if k in allowed}
    if "players" in clean and not isinstance(clean["players"], list):
        clean.pop("players")
    clean["updated_at"] = _now_str()
    try:
        gw_lobbies_col.update_one({"_id": "main_lobby"}, {"$set": clean}, upsert=True)
        doc = gw_lobbies_col.find_one({"_id": "main_lobby"}, {"_id": 0}) or {}
        return {**DEFAULT_GW_LOBBY, **doc}
    except Exception:
        return {**DEFAULT_GW_LOBBY, **clean}


def get_gw_music_playlist() -> dict:
    try:
        tracks = list(gw_music_col.find({}, {"_id": 0, "audio_bytes": 0}).sort("_id", -1))
        active = next((t for t in tracks if bool(t.get("active"))), tracks[0] if tracks else None)
        return {
            "tracks": tracks,
            "active_track": active,
            "active_url": (active or {}).get("audio_url", ""),
            "active_title": (active or {}).get("title", ""),
        }
    except Exception:
        return {"tracks": [], "active_track": None, "active_url": "", "active_title": ""}


def manage_gw_music(
    action: str = "upload",
    track_id: str = "",
    title: str = "",
    audio_url: str = "",
    stored_filename: str = "",
    audio_bytes: Optional[bytes] = None,
    actor_id: int = 0,
) -> dict:
    ensure_gw_initialized()
    act = (action or "upload").strip().lower()
    try:
        if act == "upload" and audio_url and stored_filename:
            tid = track_id or f"gw_trk_{int(datetime.datetime.now().timestamp() * 1000)}"
            gw_music_col.update_many({}, {"$set": {"active": False}})
            doc = {
                "track_id": tid,
                "title": (title or stored_filename).strip()[:100],
                "audio_url": audio_url.strip(),
                "audio_filename": stored_filename.strip(),
                "active": True,
                "uploaded_by": int(actor_id or 0),
                "updated_at": _now_str(),
            }
            db_doc = {**doc}
            if audio_bytes:
                db_doc["audio_bytes"] = Binary(audio_bytes)
            gw_music_col.update_one({"track_id": tid}, {"$set": db_doc}, upsert=True)
            playlist = get_gw_music_playlist()
            return {"success": True, "track": doc, **playlist}

        if act == "select" and track_id:
            target = gw_music_col.find_one({"track_id": track_id})
            if not target:
                return {"success": False, "error": "Parça bulunamadı."}
            gw_music_col.update_many({}, {"$set": {"active": False}})
            gw_music_col.update_one({"track_id": track_id}, {"$set": {"active": True, "updated_at": _now_str()}})
            playlist = get_gw_music_playlist()
            return {"success": True, **playlist}

        if act == "delete" and track_id:
            target = gw_music_col.find_one({"track_id": track_id})
            removed_fname = (target or {}).get("audio_filename", "")
            was_active = bool((target or {}).get("active"))
            gw_music_col.delete_one({"track_id": track_id})
            if was_active:
                first_left = gw_music_col.find_one({})
                if first_left:
                    gw_music_col.update_one({"_id": first_left["_id"]}, {"$set": {"active": True}})
            playlist = get_gw_music_playlist()
            return {"success": True, "removed_filename": removed_fname, **playlist}

        playlist = get_gw_music_playlist()
        return {"success": True, **playlist}
    except Exception as e:
        return {"success": False, "error": str(e)}


def get_gw_audio_record(filename: str) -> Optional[dict]:
    clean_file = (filename or "").strip()
    if not clean_file:
        return None
    try:
        return gw_music_col.find_one({"audio_filename": clean_file, "audio_bytes": {"$exists": True}})
    except Exception:
        return None


def ensure_ml_initialized():
    try:
        if not ml_state_col.find_one({"_id": "global_room"}):
            ml_state_col.insert_one({
                "_id": "global_room",
                **DEFAULT_ML_GAME_STATE,
                "updated_at": _now_str(),
            })
    except Exception:
        pass


def ensure_ml_profile(user_id: str, name: str = "Oyuncu", handle: str = "@oyuncu") -> dict:
    uid = str(user_id).strip()
    clean_name = (name or "Oyuncu").strip() or "Oyuncu"
    clean_handle = (handle or "@oyuncu").strip() or "@oyuncu"
    try:
        doc = ml_profiles_col.find_one({"user_id": uid}, {"_id": 0})
        if not doc:
            doc = {
                "user_id": uid,
                "name": clean_name,
                "handle": clean_handle,
                "level": 1,
                "xp": 0,
                "wins": 0,
                "updated_at": _now_str(),
            }
            ml_profiles_col.update_one({"user_id": uid}, {"$set": doc}, upsert=True)
            return doc

        updates = {"updated_at": _now_str()}
        if name and name.strip():
            updates["name"] = clean_name
            doc["name"] = clean_name
        if handle and handle.strip():
            updates["handle"] = clean_handle
            doc["handle"] = clean_handle
        doc["level"] = max(1, int(doc.get("level", 1) or 1))
        doc["xp"] = max(0, int(doc.get("xp", 0) or 0))
        doc["wins"] = max(0, int(doc.get("wins", 0) or 0))
        ml_profiles_col.update_one({"user_id": uid}, {"$set": updates})
        return doc
    except Exception:
        return {
            "user_id": uid,
            "name": clean_name,
            "handle": clean_handle,
            "level": 1,
            "xp": 0,
            "wins": 0,
        }


def get_all_ml_profiles() -> dict:
    out = {}
    try:
        for row in ml_profiles_col.find({}, {"_id": 0}):
            uid = str(row.get("user_id", "")).strip()
            if uid:
                out[uid] = {
                    "id": uid,
                    "user_id": uid,
                    "name": row.get("name", "Oyuncu"),
                    "handle": row.get("handle", "@oyuncu"),
                    "level": max(1, int(row.get("level", 1) or 1)),
                    "xp": max(0, int(row.get("xp", 0) or 0)),
                    "wins": max(0, int(row.get("wins", 0) or 0)),
                }
    except Exception:
        pass
    return out


def _get_raw_ml_room_state() -> dict:
    ensure_ml_initialized()
    try:
        doc = ml_state_col.find_one({"_id": "global_room"}, {"_id": 0}) or {}
        st = {**DEFAULT_ML_GAME_STATE, **doc}
    except Exception:
        st = {**DEFAULT_ML_GAME_STATE}
    if not isinstance(st.get("lobbyMembers"), list):
        st["lobbyMembers"] = []
    return st


def get_ml_full_state() -> dict:
    st = _get_raw_ml_room_state()
    st["profiles"] = get_all_ml_profiles()
    return st


def join_ml_lobby(user_id: str, name: str = "Oyuncu", handle: str = "@oyuncu", preferred_side: str = "Gündüz") -> dict:
    uid = str(user_id).strip()
    prof = ensure_ml_profile(uid, name, handle)
    st = _get_raw_ml_room_state()
    members = st.get("lobbyMembers", [])
    existing = next((m for m in members if str(m.get("id")) == uid), None)
    if existing:
        existing["status"] = "joined"
        existing["name"] = prof["name"]
        existing["handle"] = prof["handle"]
    else:
        members.append({
            "id": uid,
            "name": prof["name"],
            "handle": prof["handle"],
            "ready": False,
            "status": "joined",
            "secretSide": preferred_side or "Gündüz",
            "secretRole": "Muhafız Galadriel",
            "charId": "galadriel",
            "alive": True,
        })
    try:
        ml_state_col.update_one(
            {"_id": "global_room"},
            {"$set": {
                "lobbyMembers": members,
                "updated_at": _now_str(),
            }},
            upsert=True,
        )
    except Exception:
        pass
    return get_ml_full_state()


def set_ml_lobby_ready(target_user_id: str, ready: Optional[bool] = None, name: str = "", handle: str = "") -> dict:
    uid = str(target_user_id).strip()
    prof = ensure_ml_profile(uid, name or "Oyuncu", handle or "@oyuncu")
    st = _get_raw_ml_room_state()
    members = st.get("lobbyMembers", [])
    existing = next((m for m in members if str(m.get("id")) == uid), None)
    if not existing:
        existing = {
            "id": uid,
            "name": prof["name"],
            "handle": prof["handle"],
            "ready": bool(ready) if ready is not None else True,
            "status": "joined",
            "secretSide": "Gündüz",
            "secretRole": "Muhafız Galadriel",
            "charId": "galadriel",
            "alive": True,
        }
        members.append(existing)
    else:
        existing["status"] = "joined"
        existing["ready"] = bool(ready) if ready is not None else (not bool(existing.get("ready")))
    try:
        ml_state_col.update_one(
            {"_id": "global_room"},
            {"$set": {
                "lobbyMembers": members,
                "updated_at": _now_str(),
            }},
            upsert=True,
        )
    except Exception:
        pass
    return get_ml_full_state()


def sync_ml_state(payload: dict) -> dict:
    ensure_ml_initialized()
    allowed_keys = [
        "gameStarted",
        "mode",
        "startPhase",
        "maxTurns",
        "isNight",
        "dawnCount",
        "skyEvent",
        "turn",
        "timeLeft",
        "activeMechStage",
        "lastActionSummary",
        "anonItem",
        "lobbyMembers",
    ]
    updates = {k: payload[k] for k in allowed_keys if k in payload}
    if "lobbyMembers" in updates and not isinstance(updates["lobbyMembers"], list):
        updates.pop("lobbyMembers")

    updates["updated_at"] = _now_str()
    try:
        ml_state_col.update_one({"_id": "global_room"}, {"$set": updates}, upsert=True)
    except Exception:
        pass

    pp = payload.get("playerProgress")
    if isinstance(pp, dict):
        uid = str(pp.get("id") or pp.get("user_id") or "").strip()
        if uid:
            prof = ensure_ml_profile(uid, str(pp.get("name", "")), str(pp.get("handle", "")))
            new_lvl = max(1, int(pp.get("level", prof["level"]) or 1))
            new_xp = max(0, int(pp.get("xp", prof["xp"]) or 0))
            new_wins = max(0, int(pp.get("wins", prof["wins"]) or 0))
            try:
                ml_profiles_col.update_one(
                    {"user_id": uid},
                    {"$set": {
                        "level": new_lvl,
                        "xp": new_xp,
                        "wins": new_wins,
                        "updated_at": _now_str(),
                    }},
                    upsert=True,
                )
            except Exception:
                pass

    return get_ml_full_state()


def update_ml_progress(
    user_id: str,
    name: str = "",
    handle: str = "",
    xp_gain: int = 0,
    won: bool = False,
    level: Optional[int] = None,
    xp: Optional[int] = None,
) -> dict:
    ensure_ml_initialized()
    uid = str(user_id).strip()
    prof = ensure_ml_profile(uid, name or "Oyuncu", handle or "@oyuncu")
    cur_lvl = max(1, int(level if level is not None else prof.get("level", 1) or 1))
    cur_xp = max(0, int(xp if xp is not None else prof.get("xp", 0) or 0))
    cur_wins = max(0, int(prof.get("wins", 0) or 0))

    if int(xp_gain or 0) > 0:
        cur_xp += int(xp_gain)
    if won:
        cur_wins += 1

    while cur_xp >= cur_lvl * 100:
        cur_xp -= cur_lvl * 100
        cur_lvl += 1

    updated_doc = {
        "user_id": uid,
        "name": (name or prof.get("name") or "Oyuncu").strip(),
        "handle": (handle or prof.get("handle") or "@oyuncu").strip(),
        "level": cur_lvl,
        "xp": cur_xp,
        "wins": cur_wins,
        "updated_at": _now_str(),
    }
    try:
        ml_profiles_col.update_one({"user_id": uid}, {"$set": updated_doc}, upsert=True)
    except Exception:
        pass
    updated_doc["id"] = uid
    return updated_doc


def _default_25_weeks():
    week_types = {
        1: ("ÇAKILI HAFTA", "Çakılı Hafta • Tek Ülke / Farklı Şarkı", "3 hafta tek ülke; her hafta farklı şarkı. Standart 75M, ABD & TR 50M."),
        2: ("ÇAKILI HAFTA", "Çakılı Hafta • Tek Ülke / Farklı Şarkı", "3 hafta tek ülke; her hafta farklı şarkı. Standart 75M, ABD & TR 50M."),
        3: ("ÇAKILI HAFTA", "Çakılı Hafta • Tek Ülke / Farklı Şarkı", "3 hafta tek ülke; her hafta farklı şarkı. Standart 75M, ABD & TR 50M."),
        7: ("ÇİFT HAFTASI", "Çift Haftası • İkili Sahne", "2'şer kişilik çiftler 1 ülke ve 1 şarkı ile yarışır."),
        10: ("ÖZEL HAFTA", "Özel Konsept / Saygı Haftası", "Konsept / saygı haftası (Örn: Madonna Haftası — izlenme sınırı esnek)."),
        15: ("ÖZEL HAFTA", "Özel Konsept / Saygı Haftası", "Konsept / saygı haftası."),
        16: ("ÇAKILI HAFTA", "Çakılı Hafta • Tek Ülke / Farklı Şarkı", "3 hafta tek ülke; her hafta farklı şarkı."),
        17: ("ÇAKILI HAFTA", "Çakılı Hafta • Tek Ülke / Farklı Şarkı", "3 hafta tek ülke; her hafta farklı şarkı."),
        18: ("ÇAKILI HAFTA", "Çakılı Hafta • Tek Ülke / Farklı Şarkı", "3 hafta tek ülke; her hafta farklı şarkı."),
        20: ("ÖZEL HAFTA", "Özel Konsept / Saygı Haftası", "Özel konsept / saygı haftası."),
        25: ("SECOND CHANCE", "Second Chance • Büyük Şans", "Sezonun favori/yarışmış şarkılarıyla ikinci şans haftası."),
    }
    out = []
    for w in range(1, 26):
        wtype, concept, rule = week_types.get(
            w,
            ("NORMAL HAFTA", "Standart Eurovision Haftası", "3 ülke tercihi; her hafta farklı ülke ve şarkıcı (Genel 75M, ABD & TR 50M).")
        )
        out.append({
            "week": w,
            "week_type": wtype,
            "concept": concept,
            "rule_note": rule,
            "withdrawals": [],
            "withdrawal_note": "",
            "song_duration_sec": 120,
            "no_view_limit": (wtype == "ÖZEL HAFTA"),
            "submissions_open": True,
            "voting_open": False,
            "comments_open": False,
            "results_published": False,
            "grand_finale_triggered": False
        })
    return out


def ensure_season_initialized(season: int):
    season = max(1, int(season))
    if not gv_state_col.find_one({"season": season}):
        gv_state_col.insert_one({
            "season": season,
            "current_week": 1,
            "paused": False,
            "max_views_million": 75.0,
            "special_country_limit_million": 50.0,
            "song_duration_sec": 120,
            "submissions_open": True,
            "voting_open": False,
            "comments_open": False,
            "results_published": False,
            "grand_finale_triggered": False,
            "reveal_usernames": False,
            "updated_at": _now_str()
        })
    if gv_weeks_col.count_documents({"season": season}) < 25:
        for wk in _default_25_weeks():
            gv_weeks_col.update_one(
                {"season": season, "week": wk["week"]},
                {"$setOnInsert": {**wk, "season": season}},
                upsert=True
            )


def get_active_season_number() -> int:
    meta = gv_state_col.find_one({"_id": "meta_active"})
    if meta and meta.get("active_season"):
        s = int(meta["active_season"])
        ensure_season_initialized(s)
        return s
    latest = gv_state_col.find_one({"season": {"$exists": True}}, sort=[("season", -1)])
    s = int(latest["season"]) if latest else 3
    gv_state_col.update_one({"_id": "meta_active"}, {"$set": {"active_season": s}}, upsert=True)
    ensure_season_initialized(s)
    return s


def set_active_season(season: int, reset_week_to_one: bool = False):
    season = max(1, int(season))
    ensure_season_initialized(season)
    gv_state_col.update_one({"_id": "meta_active"}, {"$set": {"active_season": season}}, upsert=True)
    if reset_week_to_one:
        gv_state_col.update_one(
            {"season": season},
            {"$set": {
                "current_week": 1,
                "paused": False,
                "grand_finale_triggered": False,
                "updated_at": _now_str()
            }}
        )
    return season


def normalize_views_to_millions(amount: float, unit: str) -> float:
    val = float(amount or 0)
    u = (unit or "M").strip().upper()
    if u in ["B", "MİLYAR", "MILYAR", "BILLION"]:
        return round(val * 1000.0, 3)
    if u in ["K", "BİN", "BIN", "THOUSAND"]:
        return round(val / 1000.0, 4)
    return round(val, 3)


def _sort_entries_by_saved_order(st: dict, week: int, entries: list) -> list:
    order_map = st.get("stage_order") if isinstance(st.get("stage_order"), dict) else {}
    saved_ids = order_map.get(str(week))
    if not isinstance(saved_ids, list) or not saved_ids:
        return entries
    pos_map = {int(eid): idx for idx, eid in enumerate(saved_ids) if str(eid).isdigit()}
    return sorted(entries, key=lambda e: pos_map.get(int(e.get("entry_id", 0) or 0), 99999))


def reorder_gv_entries(season: int, week: int, entry_ids: list):
    s = int(season)
    w = int(week)
    ensure_season_initialized(s)
    clean_ids = [int(x) for x in (entry_ids or []) if str(x).isdigit()]
    gv_state_col.update_one(
        {"season": s},
        {"$set": {f"stage_order.{w}": clean_ids, "updated_at": _now_str()}},
        upsert=True
    )


def save_gv_cover_record(filename: str, img_bytes: bytes, content_type: str = "image/jpeg"):
    clean_file = (filename or "").strip()
    if not clean_file or not img_bytes:
        return
    try:
        gv_covers_col.update_one(
            {"cover_filename": clean_file},
            {"$set": {
                "cover_filename": clean_file,
                "content_type": content_type or "image/jpeg",
                "img_bytes": Binary(img_bytes),
                "updated_at": _now_str(),
            }},
            upsert=True,
        )
    except Exception:
        pass


def get_gv_cover_record(filename: str) -> Optional[dict]:
    clean_file = (filename or "").strip()
    if not clean_file:
        return None
    try:
        return gv_covers_col.find_one({"cover_filename": clean_file, "img_bytes": {"$exists": True}})
    except Exception:
        return None


def set_gv_pending_cover_image(season: int, week: int, pending_id: int, cover_image: str):
    if not pending_id:
        return
    clean_img = (cover_image or "").strip()
    gv_pending_col.update_one(
        {"season": int(season), "week": int(week), "pending_id": int(pending_id)},
        {"$set": {"cover_image": clean_img}}
    )


def set_gv_entry_cover_image(season: int, week: int, entry_id: int = 0, pending_id: int = 0, cover_image: str = ""):
    clean_img = (cover_image or "").strip()
    if entry_id:
        gv_entries_col.update_one(
            {"season": int(season), "week": int(week), "entry_id": int(entry_id)},
            {"$set": {"cover_image": clean_img}}
        )
    if pending_id:
        gv_pending_col.update_one(
            {"season": int(season), "week": int(week), "pending_id": int(pending_id)},
            {"$set": {"cover_image": clean_img}}
        )


def get_gv_overview(season: int = None, user_id: int = 0):
    s = int(season) if season else get_active_season_number()
    ensure_season_initialized(s)
    st = gv_state_col.find_one({"season": s}, {"_id": 0}) or {}
    cur_week = int(st.get("current_week", 1))
    weeks = list(gv_weeks_col.find({"season": s}, {"_id": 0}).sort("week", 1))
    active_week_obj = next((w for w in weeks if int(w.get("week", 1)) == cur_week), weeks[0] if weeks else {})

    raw_entries = list(gv_entries_col.find({"season": s, "week": cur_week}, {"_id": 0}))
    entries = _sort_entries_by_saved_order(st, cur_week, raw_entries)
    pending_entries = list(gv_pending_col.find({"season": s, "week": cur_week}, {"_id": 0}))
    ballots = list(gv_ballots_col.find({"season": s, "week": cur_week}, {"_id": 0}))
    comments = list(gv_comments_col.find({"season": s, "week": cur_week}, {"_id": 0}).sort("_id", -1).limit(50))

    score_map = {}
    for e in entries:
        eid = e["entry_id"]
        score_map[eid] = {
            "entry_id": eid,
            "country": e.get("country", ""),
            "flag": e.get("flag", "🏳️"),
            "cover_image": e.get("cover_image", ""),
            "song": e.get("song", ""),
            "artist": e.get("artist", ""),
            "song_url": e.get("song_url", ""),
            "audio_url": e.get("audio_url", ""),
            "doc_name": e.get("doc_name", ""),
            "clip_start_sec": int(e.get("clip_start_sec", 0) or 0),
            "clip_duration_sec": int(e.get("clip_duration_sec", 20) or 20),
            "views_m": e.get("views_m", 0),
            "pair_partner": e.get("pair_partner", ""),
            "user_id": e.get("user_id"),
            "username": e.get("username", ""),
            "full_name": e.get("full_name", e.get("username", "")),
            "total": 0,
            "twelve_count": 0,
            "votes_from": {}
        }

    for b in ballots:
        voter_id = str(b.get("voter_id"))
        voter_flag = b.get("voter_flag", "🏳️")
        voter_code = b.get("voter_code", voter_id[-3:])
        allocations = b.get("allocations", {})
        for eid_str, pts in allocations.items():
            eid = int(eid_str)
            p = int(pts)
            if eid in score_map:
                score_map[eid]["total"] += p
                if p == 12:
                    score_map[eid]["twelve_count"] += 1
                score_map[eid]["votes_from"][voter_id] = {
                    "pts": p,
                    "flag": voter_flag,
                    "code": voter_code
                }

    ranking = sorted(
        score_map.values(),
        key=lambda x: (x["total"], x["twelve_count"]),
        reverse=True
    )

    reveal_sequence = [
        {
            "entry_id": r["entry_id"],
            "country": r["country"],
            "flag": r["flag"],
            "cover_image": r.get("cover_image", ""),
            "song": r["song"],
            "artist": r["artist"],
            "audio_url": r.get("audio_url", ""),
            "clip_start_sec": int(r.get("clip_start_sec", 0) or 0),
            "clip_duration_sec": int(r.get("clip_duration_sec", 20) or 20),
            "user_id": r.get("user_id"),
            "username": r.get("username", ""),
            "full_name": r.get("full_name", r.get("username", "")),
            "total": r["total"],
            "twelve_count": r["twelve_count"]
        }
        for r in reversed(ranking)
    ]

    my_entry = None
    my_pending = None
    my_ballot = None
    ban_info = None
    my_notifications = []

    if user_id:
        my_entry = next((e for e in entries if int(e.get("user_id", 0)) == int(user_id)), None)
        my_pending = next((p for p in pending_entries if int(p.get("user_id", 0)) == int(user_id)), None)
        my_ballot = next((b for b in ballots if int(b.get("voter_id", 0)) == int(user_id)), None)
        ban_doc = gv_bans_col.find_one({"user_id": int(user_id)}, {"_id": 0})
        if ban_doc:
            ban_info = ban_doc
        my_notifications = list(
            gv_notifications_col.find({"user_id": int(user_id)}, {"_id": 0}).sort("_id", -1).limit(10)
        )

    all_seasons = sorted([int(x["season"]) for x in gv_state_col.find({"season": {"$exists": True}}, {"season": 1}) if x.get("season")])
    if s not in all_seasons:
        all_seasons.append(s)
        all_seasons.sort()

    return {
        "season": s,
        "available_seasons": all_seasons,
        "state": st,
        "current_week": cur_week,
        "active_week": active_week_obj,
        "weeks": weeks,
        "entries": entries,
        "pending_entries": pending_entries,
        "ranking": ranking,
        "reveal_sequence": reveal_sequence,
        "ballots_count": len(ballots),
        "comments": comments,
        "my_entry": my_entry,
        "my_pending": my_pending,
        "my_ballot": my_ballot,
        "ban_info": ban_info,
        "my_notifications": my_notifications
    }


def update_gv_state(season: int, updates: dict):
    season = int(season)
    ensure_season_initialized(season)
    allowed = {
        "current_week", "paused", "max_views_million", "special_country_limit_million",
        "song_duration_sec", "submissions_open", "voting_open", "comments_open",
        "results_published", "grand_finale_triggered", "reveal_usernames"
    }
    clean = {k: v for k, v in updates.items() if k in allowed}
    if not clean:
        return

    clean["updated_at"] = _now_str()
    gv_state_col.update_one({"season": season}, {"$set": clean}, upsert=True)

    st = gv_state_col.find_one({"season": season}) or {}
    target_week = int(clean.get("current_week", st.get("current_week", 1)))

    if "current_week" in clean:
        wk = gv_weeks_col.find_one({"season": season, "week": target_week})
        if wk:
            sync_from_week = {
                "submissions_open": wk.get("submissions_open", True),
                "voting_open": wk.get("voting_open", False),
                "comments_open": wk.get("comments_open", False),
                "results_published": wk.get("results_published", False),
                "grand_finale_triggered": wk.get("grand_finale_triggered", False),
                "song_duration_sec": wk.get("song_duration_sec", 120)
            }
            for k in ["submissions_open", "voting_open", "comments_open", "results_published", "grand_finale_triggered", "song_duration_sec"]:
                if k in clean:
                    sync_from_week[k] = clean[k]
            gv_state_col.update_one({"season": season}, {"$set": sync_from_week})

    week_sync_keys = {
        k: v for k, v in clean.items()
        if k in {"submissions_open", "voting_open", "comments_open", "results_published", "grand_finale_triggered", "song_duration_sec"}
    }
    if week_sync_keys:
        gv_weeks_col.update_one({"season": season, "week": target_week}, {"$set": week_sync_keys}, upsert=True)


def trigger_grand_finale(season: int, week: int):
    season = int(season)
    week = int(week)
    ensure_season_initialized(season)
    gv_state_col.update_one(
        {"season": season},
        {"$set": {
            "voting_open": False,
            "results_published": True,
            "grand_finale_triggered": True,
            "updated_at": _now_str()
        }},
        upsert=True
    )
    gv_weeks_col.update_one(
        {"season": season, "week": week},
        {"$set": {"voting_open": False, "results_published": True, "grand_finale_triggered": True}}
    )


def update_gv_week(season: int, week: int, updates: dict):
    season = int(season)
    week = int(week)
    ensure_season_initialized(season)
    allowed = {
        "week_type", "concept", "rule_note", "withdrawals", "withdrawal_note",
        "song_duration_sec", "no_view_limit", "submissions_open", "voting_open",
        "comments_open", "results_published", "grand_finale_triggered"
    }
    clean = {k: v for k, v in updates.items() if k in allowed}

    if "withdrawals" in clean:
        raw_wd = clean["withdrawals"]
        if isinstance(raw_wd, str):
            wd_list = [line.strip() for line in raw_wd.splitlines() if line.strip()]
        elif isinstance(raw_wd, list):
            wd_list = [str(item).strip() for item in raw_wd if str(item).strip()]
        else:
            wd_list = []
        clean["withdrawals"] = wd_list
        clean["withdrawal_note"] = " | ".join(wd_list)
    elif "withdrawal_note" in clean:
        note_str = str(clean["withdrawal_note"] or "").strip()
        clean["withdrawal_note"] = note_str
        clean["withdrawals"] = [note_str] if note_str else []

    gv_weeks_col.update_one({"season": season, "week": week}, {"$set": clean}, upsert=True)
    st = gv_state_col.find_one({"season": season}) or {}
    if int(st.get("current_week", 1)) == week:
        sync_keys = {k: v for k, v in clean.items() if k in {
            "submissions_open", "voting_open", "comments_open",
            "results_published", "grand_finale_triggered", "song_duration_sec"
        }}
        if sync_keys:
            gv_state_col.update_one({"season": season}, {"$set": sync_keys})


def restart_gv_week(season: int, week: int):
    season = int(season)
    week = int(week)
    ensure_season_initialized(season)
    gv_ballots_col.delete_many({"season": season, "week": week})
    gv_comments_col.delete_many({"season": season, "week": week})
    gv_state_col.update_one(
        {"season": season},
        {"$set": {
            "paused": False,
            "results_published": False,
            "grand_finale_triggered": False,
            "updated_at": _now_str()
        }}
    )
    gv_weeks_col.update_one(
        {"season": season, "week": week},
        {"$set": {"results_published": False, "grand_finale_triggered": False}}
    )


def save_gv_song_media(
    season: int, week: int, entry_id: int = 0, pending_id: int = 0,
    audio_url: str = "", audio_filename: str = "", doc_name: str = "",
    clip_start_sec: int = 0, clip_duration_sec: int = 20,
    audio_bytes: Optional[bytes] = None
):
    season = int(season)
    week = int(week)
    start_s = max(0, int(clip_start_sec or 0))
    dur_s = max(1, int(clip_duration_sec or 20))
    clean_file = (audio_filename or "").strip()
    clean_url = (audio_url or "").strip()
    if not clean_url and clean_file:
        clean_url = f"/api/goldenvision/audio/{clean_file}"

    media_doc = {
        "season": season,
        "week": week,
        "entry_id": int(entry_id or 0),
        "pending_id": int(pending_id or 0),
        "audio_url": clean_url,
        "audio_filename": clean_file,
        "doc_name": (doc_name or "").strip(),
        "clip_start_sec": start_s,
        "clip_duration_sec": dur_s,
        "updated_at": _now_str()
    }

    db_payload = {**media_doc}
    if audio_bytes:
        db_payload["audio_bytes"] = Binary(audio_bytes)

    if entry_id:
        set_doc = {**db_payload}
        if not audio_bytes:
            existing_aud = gv_audio_col.find_one({"season": season, "week": week, "entry_id": int(entry_id)}, {"audio_bytes": 1})
            if existing_aud and existing_aud.get("audio_bytes"):
                set_doc["audio_bytes"] = existing_aud["audio_bytes"]
        gv_audio_col.update_one({"season": season, "week": week, "entry_id": int(entry_id)}, {"$set": set_doc}, upsert=True)
        gv_entries_col.update_one(
            {"season": season, "week": week, "entry_id": int(entry_id)},
            {"$set": {
                "audio_url": media_doc["audio_url"],
                "audio_filename": media_doc["audio_filename"],
                "doc_name": media_doc["doc_name"],
                "clip_start_sec": start_s,
                "clip_duration_sec": dur_s
            }}
        )
    if pending_id:
        set_p = {**db_payload}
        if not audio_bytes:
            existing_p = gv_audio_col.find_one({"season": season, "week": week, "pending_id": int(pending_id)}, {"audio_bytes": 1})
            if existing_p and existing_p.get("audio_bytes"):
                set_p["audio_bytes"] = existing_p["audio_bytes"]
        gv_audio_col.update_one({"season": season, "week": week, "pending_id": int(pending_id)}, {"$set": set_p}, upsert=True)
        gv_pending_col.update_one(
            {"season": season, "week": week, "pending_id": int(pending_id)},
            {"$set": {
                "audio_url": media_doc["audio_url"],
                "audio_filename": media_doc["audio_filename"],
                "doc_name": media_doc["doc_name"],
                "clip_start_sec": start_s,
                "clip_duration_sec": dur_s
            }}
        )
    return media_doc


def get_gv_audio_record(filename: str) -> Optional[dict]:
    clean_file = (filename or "").strip()
    if not clean_file:
        return None
    try:
        return gv_audio_col.find_one({"audio_filename": clean_file, "audio_bytes": {"$exists": True}})
    except Exception:
        return None


def delete_gv_approved_entry(season: int, week: int, entry_id: int):
    try:
        s = int(season)
        w = int(week)
        eid = int(entry_id)
        doc = gv_entries_col.find_one({"season": s, "week": w, "entry_id": eid})
        if not doc:
            doc = gv_entries_col.find_one({"entry_id": eid})
        if not doc:
            return {"ok": False, "error": "Onaylanmış şarkı kaydı bulunamadı."}

        removed_audio = (doc.get("audio_filename") or "").strip()
        if not removed_audio:
            aud = gv_audio_col.find_one({"season": int(doc.get("season", s)), "week": int(doc.get("week", w)), "entry_id": eid})
            if aud:
                removed_audio = (aud.get("audio_filename") or "").strip()

        gv_entries_col.delete_one({"_id": doc["_id"]})
        gv_audio_col.delete_many({"season": int(doc.get("season", s)), "week": int(doc.get("week", w)), "entry_id": eid})

        return {
            "ok": True,
            "entry_id": eid,
            "country": doc.get("country", ""),
            "flag": doc.get("flag", "🏳️"),
            "artist": doc.get("artist", ""),
            "song": doc.get("song", ""),
            "removed_audio_filename": removed_audio,
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def clear_gv_week_songs_and_audio(season: int, week: int):
    season = int(season)
    week = int(week)
    audio_docs = list(gv_audio_col.find({"season": season, "week": week}, {"audio_filename": 1}))
    entry_docs = list(gv_entries_col.find({"season": season, "week": week}, {"audio_filename": 1}))
    deleted_entries = gv_entries_col.delete_many({"season": season, "week": week}).deleted_count
    deleted_audio = gv_audio_col.delete_many({"season": season, "week": week}).deleted_count
    gv_ballots_col.delete_many({"season": season, "week": week})
    files_set = {
        (a.get("audio_filename") or "").strip()
        for a in audio_docs
        if (a.get("audio_filename") or "").strip()
    } | {
        (e.get("audio_filename") or "").strip()
        for e in entry_docs
        if (e.get("audio_filename") or "").strip()
    }
    return {
        "deleted_entries": int(deleted_entries),
        "deleted_audio": int(deleted_audio),
        "removed_files": list(files_set)
    }


def update_gv_entry_flag(season: int, week: int, entry_id: int = 0, pending_id: int = 0, new_flag: str = "🏳️"):
    season = int(season)
    week = int(week)
    fl = (new_flag or "🏳️").strip()
    if entry_id:
        res = gv_entries_col.find_one_and_update(
            {"season": season, "week": week, "entry_id": int(entry_id)},
            {"$set": {"flag": fl}},
            return_document=True
        )
        if res:
            gv_notifications_col.insert_one({
                "user_id": int(res["user_id"]),
                "type": "flag_updated",
                "title": "Bayrak Güncellendi 🚩",
                "message": f"{res.get('country', '')} yarışma bayrağı Host tarafından {fl} olarak ayarlandı.",
                "timestamp": _now_str()
            })
            return {"ok": True, "flag": fl}
    if pending_id:
        res = gv_pending_col.find_one_and_update(
            {"season": season, "week": week, "pending_id": int(pending_id)},
            {"$set": {"flag": fl}},
            return_document=True
        )
        if res:
            return {"ok": True, "flag": fl}
    return {"ok": False, "error": "Kayıt bulunamadı."}


def _is_usa_or_turkey(country_name: str) -> str:
    c = (country_name or "").strip().lower()
    if c in ["usa", "abd", "united states", "united states of america", "amerika", "birleşik devletler"]:
        return "USA"
    if c in ["turkey", "türkiye", "turkiye", "tr"]:
        return "TURKEY"
    return ""


def submit_gv_entry(
    season: int, week: int, user_id: int, username: str, full_name: str,
    countries_list: list, country: str, flag: str, artist: str, song: str,
    song_url: str, views_m: float, pair_partner: str = ""
):
    season = int(season)
    week = int(week)
    ensure_season_initialized(season)

    ban_doc = gv_bans_col.find_one({"user_id": int(user_id)})
    if ban_doc and ban_doc.get("banned"):
        return {"ok": False, "error": ban_doc.get("reason", "Yarışma katılım yasağınız bulunuyor.")}

    st = gv_state_col.find_one({"season": season}) or {}
    if st.get("paused"):
        return {"ok": False, "error": "Yarışma şu anda Host tarafından duraklatıldı."}
    if not st.get("submissions_open", True):
        return {"ok": False, "error": "Bu hafta için katılım penceresi kapalı."}

    wk_doc = gv_weeks_col.find_one({"season": season, "week": week}) or {}
    wtype = (wk_doc.get("week_type") or "").upper()
    no_view_limit = bool(wk_doc.get("no_view_limit", False))

    clean_countries = [c.strip() for c in (countries_list or []) if str(c).strip()]
    primary_country = (country or (clean_countries[0] if clean_countries else "")).strip()
    clean_flag = (flag or "🏳️").strip()
    if not primary_country or not artist.strip() or not song.strip():
        return {"ok": False, "error": "Ülke, şarkıcı ve şarkı adı zorunludur."}

    if "ÇİFT" not in wtype and "SECOND CHANCE" not in wtype and len(clean_countries) < 1:
        return {"ok": False, "error": "En az 1 ülke adı girilmelidir."}

    # Aynı hafta içinde başka bir yarışmacı tarafından alınmış ülke/bayrak engeli
    target_country_key = _fold_country_key(primary_country)
    week_taken_docs = list(gv_entries_col.find({"season": season, "week": week})) + list(
        gv_pending_col.find({"season": season, "week": week})
    )
    for taken in week_taken_docs:
        if int(taken.get("user_id", 0) or 0) == int(user_id):
            continue
        taken_key = _fold_country_key(taken.get("country", ""))
        taken_flag = str(taken.get("flag", "") or "").strip()
        if (taken_key and taken_key == target_country_key) or (
            clean_flag and clean_flag != "🏳️" and taken_flag == clean_flag
        ):
            return {
                "ok": False,
                "error": f"{primary_country} bu haftada zaten başka bir yarışmacı tarafından alınmıştır. Lütfen başka bir ülke seçin."
            }

    v_mil = float(views_m or 0)
    if not no_view_limit:
        special_tag = _is_usa_or_turkey(primary_country)
        special_cap = float(st.get("special_country_limit_million", 50.0))
        general_cap = float(st.get("max_views_million", 75.0))
        if special_tag in ["USA", "TURKEY"]:
            if v_mil > special_cap:
                return {"ok": False, "error": f"{primary_country} için izlenme sınırı {special_cap:g}M (Milyon) olmalıdır!"}
        else:
            if v_mil > general_cap:
                return {"ok": False, "error": f"Genel izlenme sınırı {general_cap:g}M (Milyon) olmalıdır!"}

    all_user_entries = list(gv_entries_col.find({"season": season, "user_id": int(user_id)}))
    usa_count = sum(1 for x in all_user_entries if _is_usa_or_turkey(x.get("country", "")) == "USA")
    if _is_usa_or_turkey(primary_country) == "USA":
        already_this_week = any(int(x.get("week", -1)) == week and _is_usa_or_turkey(x.get("country", "")) == "USA" for x in all_user_entries)
        if usa_count >= 1 and not already_this_week:
            return {"ok": False, "error": "ABD (USA) her yarışmacı tarafından sezonda 1 kez alınabilir!"}

    if "ÇAKILI" not in wtype:
        same_country_past = [x for x in all_user_entries if int(x.get("week", -1)) != week and (x.get("country") or "").strip().lower() == primary_country.lower()]
        if same_country_past:
            return {"ok": False, "error": f"{primary_country} ülkesi bu sezonda zaten kullanıldı!"}

    same_artist_count = sum(1 for x in all_user_entries if (x.get("artist") or "").strip().lower() == artist.strip().lower())
    if same_artist_count > 3:
        return {"ok": False, "error": f"{artist} sanatçısı sınırını aştı!"}

    pending_id = int(datetime.datetime.now().timestamp() * 1000)
    doc = {
        "pending_id": pending_id,
        "season": season,
        "week": week,
        "user_id": int(user_id),
        "username": (username or "").lstrip("@"),
        "full_name": full_name or username or f"Üye_{user_id}",
        "countries": clean_countries[:3],
        "country": primary_country,
        "flag": clean_flag,
        "cover_image": "",
        "artist": artist.strip(),
        "song": song.strip(),
        "song_url": (song_url or "").strip(),
        "audio_url": "",
        "audio_filename": "",
        "doc_name": "",
        "clip_start_sec": 0,
        "clip_duration_sec": 20,
        "views_m": v_mil,
        "pair_partner": pair_partner.strip(),
        "status": "pending",
        "created_at": _now_str()
    }
    gv_pending_col.update_one({"season": season, "week": week, "user_id": int(user_id)}, {"$set": doc}, upsert=True)
    return {"ok": True, "pending": doc}


def review_gv_pending_entry(
    season: int, week: int, pending_id: int, approve: bool, reject_reason: str = "",
    audio_url: str = "", audio_filename: str = "", doc_name: str = "",
    clip_start_sec: int = 0, clip_duration_sec: int = 20
):
    season = int(season)
    week = int(week)
    p_doc = gv_pending_col.find_one({"pending_id": int(pending_id)})
    if not p_doc:
        return {"ok": False, "error": "Bekleyen başvuru bulunamadı."}

    target_uid = int(p_doc["user_id"])
    gv_pending_col.delete_one({"pending_id": int(pending_id)})

    if approve:
        existing = gv_entries_col.find_one({"season": season, "week": week, "user_id": target_uid})
        entry_id = int(existing["entry_id"]) if existing else int(datetime.datetime.now().timestamp() * 1000)
        final_audio_file = (audio_filename or p_doc.get("audio_filename") or "").strip()
        final_audio_url = (audio_url or p_doc.get("audio_url") or "").strip()
        if not final_audio_url and final_audio_file:
            final_audio_url = f"/api/goldenvision/audio/{final_audio_file}"
        final_doc_name = (doc_name or p_doc.get("doc_name") or "").strip()
        start_s = max(0, int(clip_start_sec if clip_start_sec is not None else p_doc.get("clip_start_sec", 0) or 0))
        dur_s = max(1, int(clip_duration_sec if clip_duration_sec is not None else p_doc.get("clip_duration_sec", 20) or 20))

        approved_doc = {
            "entry_id": entry_id,
            "season": season,
            "week": week,
            "user_id": target_uid,
            "username": p_doc.get("username", ""),
            "full_name": p_doc.get("full_name", ""),
            "countries": p_doc.get("countries", []),
            "country": p_doc.get("country", ""),
            "flag": p_doc.get("flag", "🏳️"),
            "cover_image": p_doc.get("cover_image", ""),
            "artist": p_doc.get("artist", ""),
            "song": p_doc.get("song", ""),
            "song_url": p_doc.get("song_url", ""),
            "audio_url": final_audio_url,
            "audio_filename": final_audio_file,
            "doc_name": final_doc_name,
            "clip_start_sec": start_s,
            "clip_duration_sec": dur_s,
            "views_m": p_doc.get("views_m", 0),
            "pair_partner": p_doc.get("pair_partner", ""),
            "approved_at": _now_str()
        }
        gv_entries_col.update_one({"season": season, "week": week, "user_id": target_uid}, {"$set": approved_doc}, upsert=True)
        if final_audio_url or final_audio_file or final_doc_name:
            save_gv_song_media(
                season=season, week=week, entry_id=entry_id,
                audio_url=final_audio_url, audio_filename=final_audio_file,
                doc_name=final_doc_name, clip_start_sec=start_s, clip_duration_sec=dur_s
            )
        gv_notifications_col.insert_one({
            "user_id": target_uid,
            "type": "approved",
            "title": "Başvurun Onaylandı 👑",
            "message": f"{approved_doc['flag']} {approved_doc['country']} — '{approved_doc['song']}' yarışma listesine eklendi.",
            "timestamp": _now_str()
        })
        return {"ok": True, "approved": True, "entry": approved_doc}
    else:
        reason_txt = (reject_reason or "Host tarafından katılım talebiniz reddedildi.").strip()
        gv_notifications_col.insert_one({
            "user_id": target_uid,
            "type": "rejected",
            "title": "Başvurun Reddedildi ❌",
            "message": f"{p_doc.get('flag', '🏳️')} {p_doc.get('country', '')} — '{p_doc.get('song', '')}' başvurusu silindi. Sebep: {reason_txt}",
            "timestamp": _now_str()
        })
        return {"ok": True, "approved": False, "rejected_user_id": target_uid}


def submit_gv_ballot(season: int, week: int, voter_id: int, voter_username: str, voter_flag: str, allocations: dict):
    season = int(season)
    week = int(week)
    ensure_season_initialized(season)

    st = gv_state_col.find_one({"season": season}) or {}
    if st.get("paused"):
        return {"ok": False, "error": "Yarışma duraklatıldı."}
    if not st.get("voting_open", False):
        return {"ok": False, "error": "Oylama şu anda kapalı."}

    allowed_points = {12, 10, 8, 7, 6, 5, 4, 3, 2, 1}
    clean_alloc = {}
    used_pts = []

    entries = list(gv_entries_col.find({"season": season, "week": week}))
    valid_eids = {int(e["entry_id"]) for e in entries}
    own_eids = {int(e["entry_id"]) for e in entries if int(e.get("user_id", 0)) == int(voter_id)}
    votable_eids = valid_eids - own_eids

    if not votable_eids:
        return {"ok": False, "error": "Oy verebileceğin rakip şarkı bulunmuyor."}

    for eid_str, pts in (allocations or {}).items():
        if pts is None or str(pts).strip() == "" or int(pts) == 0:
            continue
        eid = int(eid_str)
        p = int(pts)
        if eid not in valid_eids:
            return {"ok": False, "error": "Geçersiz şarkı seçimi."}
        if eid in own_eids:
            return {"ok": False, "error": "Kendi şarkınıza oy veremezsiniz!"}
        if p not in allowed_points:
            return {"ok": False, "error": "Puanlar 12, 10, 8, 7, 6, 5, 4, 3, 2, 1 olmalıdır."}
        if p in used_pts:
            return {"ok": False, "error": f"{p} puanı birden fazla şarkıya verilemez!"}
        used_pts.append(p)
        clean_alloc[str(eid)] = p

    if not clean_alloc:
        return {"ok": False, "error": "En az 1 şarkıya puan atamalısınız."}

    ballot_doc = {
        "season": season,
        "week": week,
        "voter_id": int(voter_id),
        "voter_username": (voter_username or "").lstrip("@"),
        "voter_flag": voter_flag or "🏳️",
        "voter_code": (voter_username or str(voter_id))[:8],
        "allocations": clean_alloc,
        "updated_at": _now_str()
    }
    gv_ballots_col.update_one({"season": season, "week": week, "voter_id": int(voter_id)}, {"$set": ballot_doc}, upsert=True)
    return {"ok": True, "ballot": ballot_doc}


def add_gv_comment(season: int, week: int, user_id: int, username: str, entry_id: int, text: str):
    season = int(season)
    week = int(week)
    st = gv_state_col.find_one({"season": season}) or {}
    if not st.get("comments_open", False):
        return {"ok": False, "error": "Yorumlar şu anda Host tarafından kapalı tutuluyor."}
    if not text or not text.strip():
        return {"ok": False, "error": "Yorum metni boş olamaz."}
    doc = {
        "season": season,
        "week": week,
        "entry_id": int(entry_id),
        "user_id": int(user_id),
        "username": (username or "").lstrip("@") or f"Üye_{user_id}",
        "text": text.strip()[:240],
        "timestamp": datetime.datetime.now().strftime("%H:%M")
    }
    gv_comments_col.insert_one(doc)
    doc.pop("_id", None)
    return {"ok": True, "comment": doc}


def resolve_user_id_by_identifier(raw_id=0, raw_username: str = "") -> int:
    try:
        uid = int(raw_id or 0)
        if uid > 0:
            return uid
    except (TypeError, ValueError):
        pass
    uname = str(raw_username or "").lstrip("@").strip().lower()
    if uname:
        udoc = users_col.find_one({"username": uname})
        if udoc and udoc.get("user_id"):
            return int(udoc["user_id"])
        pdoc = ml_profiles_col.find_one({"handle": {"$in": [f"@{uname}", uname]}})
        if pdoc and pdoc.get("user_id"):
            return int(pdoc["user_id"])
    return 0


def set_gv_host_access(target_user_id: int, can_manage: bool, granted_by: int):
    uid = int(target_user_id)
    udoc = users_col.find_one({"user_id": uid}) or {}
    uname = str(udoc.get("username", "") or "")
    gv_hosts_col.update_one(
        {"user_id": uid},
        {"$set": {
            "user_id": uid,
            "username": uname,
            "can_manage": bool(can_manage),
            "granted_by": int(granted_by),
            "updated_at": _now_str()
        }},
        upsert=True
    )


def remove_gv_host_access(target_user_id: int):
    gv_hosts_col.delete_one({"user_id": int(target_user_id)})


def can_access_gv_studio(user_id: int, founder_id: str) -> bool:
    if str(user_id) == str(founder_id).strip():
        return True
    doc = gv_hosts_col.find_one({"user_id": int(user_id)})
    return bool(doc and doc.get("can_manage"))


def list_gv_hosts():
    hosts = list(gv_hosts_col.find({}, {"_id": 0}))
    for h in hosts:
        uid = int(h.get("user_id", 0) or 0)
        if not h.get("username") and uid:
            udoc = users_col.find_one({"user_id": uid})
            if udoc and udoc.get("username"):
                h["username"] = str(udoc["username"])
    return hosts


def apply_gv_penalty(target_user_id: int, mode: str, reason: str = ""):
    uid = int(target_user_id)
    if mode == "clear":
        gv_bans_col.delete_one({"user_id": uid})
        return {"banned": False, "weeks_ban": 0}
    if mode == "leak_repeat":
        doc = {
            "user_id": uid,
            "banned": True,
            "permanent": True,
            "weeks_ban": 999,
            "reason": reason or "Gizlilik ihlali tekrarı: Kalıcı yarışma banı.",
            "updated_at": _now_str()
        }
        gv_bans_col.update_one({"user_id": uid}, {"$set": doc}, upsert=True)
        return doc
    doc = {
        "user_id": uid,
        "banned": True,
        "permanent": False,
        "weeks_ban": 3,
        "reason": reason or "Seçim sızdırma cezası: 3 hafta yarışma banı.",
        "updated_at": _now_str()
    }
    gv_bans_col.update_one({"user_id": uid}, {"$set": doc}, upsert=True)
    return doc


def list_gv_bans():
    bans = list(gv_bans_col.find({"banned": True}, {"_id": 0}))
    for b in bans:
        uid = int(b.get("user_id", 0) or 0)
        if not b.get("username") and uid:
            udoc = users_col.find_one({"user_id": uid})
            if udoc and udoc.get("username"):
                b["username"] = str(udoc["username"])
    return bans


def init_db():
    try:
        users_col.create_index("user_id", unique=True)
        events_col.create_index("event_id", unique=True)
        event_votes_col.create_index([("event_id", 1), ("user_id", 1)], unique=True)
        gv_weeks_col.create_index([("season", 1), ("week", 1)], unique=True)
        gv_entries_col.create_index([("season", 1), ("week", 1), ("user_id", 1)], unique=True)
        gv_pending_col.create_index([("season", 1), ("week", 1), ("user_id", 1)], unique=True)
        gv_ballots_col.create_index([("season", 1), ("week", 1), ("voter_id", 1)], unique=True)
        gv_bans_col.create_index("user_id", unique=True)
        gv_hosts_col.create_index("user_id", unique=True)
        gv_audio_col.create_index([("season", 1), ("week", 1), ("entry_id", 1)])
        gv_covers_col.create_index("cover_filename", unique=True)
        ml_profiles_col.create_index("user_id", unique=True)
        ensure_ml_initialized()
        ensure_gw_initialized()
        ensure_season_initialized(get_active_season_number())
        seed_default_events()
    except Exception:
        pass


def seed_default_events():
    try:
        if events_col.count_documents({}) == 0:
            default_items = [
                {
                    "event_id": 1001,
                    "title": "GOLDENVISION",
                    "subtitle": "25 Haftalık Saray Şarkı Yarışması",
                    "icon": "👑",
                    "badge": "CANLI",
                    "description": "Ülkeni seç, şarkını sahneye taşı, 12-1 oylarıyla gecenin şampiyonunu belirle.",
                    "schedule_time": "Sezon Aktif",
                    "media_url": "",
                    "options": ["Sahneye Gir 👑"],
                    "active": True,
                    "order": 1
                }
            ]
            events_col.insert_many(default_items)
    except Exception:
        pass


def get_all_events(only_active=False):
    try:
        query = {"active": True} if only_active else {}
        events = list(events_col.find(query, {"_id": 0}).sort("order", 1))
        for ev in events:
            ev["votes_count"] = event_votes_col.count_documents({"event_id": ev["event_id"]})
        return events
    except Exception:
        return []


def save_event_db(data: dict):
    try:
        e_id = int(data.get("event_id")) if data.get("event_id") else int(datetime.datetime.now().timestamp() * 1000)
        options_raw = data.get("options", [])
        if isinstance(options_raw, str):
            options_list = [o.strip() for o in options_raw.split(",") if o.strip()]
        else:
            options_list = options_raw or ["Katıl ✨", "Oy Ver 👑"]

        doc = {
            "event_id": e_id,
            "title": str(data.get("title", "Yeni Etkinlik")).strip(),
            "subtitle": str(data.get("subtitle", "Özel Sahne Etkinliği")).strip(),
            "icon": str(data.get("icon", "✨")).strip(),
            "badge": str(data.get("badge", "YENİ")).strip(),
            "description": str(data.get("description", "")).strip(),
            "schedule_time": str(data.get("schedule_time", "Yakında")).strip(),
            "media_url": str(data.get("media_url", "")).strip(),
            "options": options_list,
            "active": bool(data.get("active", True)),
            "order": int(data.get("order", 10))
        }
        events_col.update_one({"event_id": e_id}, {"$set": doc}, upsert=True)
        return e_id
    except Exception:
        return None


def delete_event_db(event_id: int):
    try:
        events_col.delete_one({"event_id": int(event_id)})
        event_votes_col.delete_many({"event_id": int(event_id)})
        return True
    except Exception:
        return False


def vote_event_db(event_id: int, user_id: int, username: str, choice: str):
    try:
        event_votes_col.update_one(
            {"event_id": int(event_id), "user_id": int(user_id)},
            {"$set": {
                "event_id": int(event_id),
                "user_id": int(user_id),
                "username": username,
                "choice": choice,
                "timestamp": _now_str()
            }},
            upsert=True
        )
        return event_votes_col.count_documents({"event_id": int(event_id)})
    except Exception:
        return 0


def save_user(chat_id, user_id, username):
    try:
        clean_uname = username.lstrip("@").lower() if username else ""
        users_col.update_one(
            {"user_id": int(user_id)},
            {"$set": {"chat_id": chat_id, "username": clean_uname}},
            upsert=True
        )
    except Exception:
        pass


def log_action(chat_id, action_type, target_id, username, details):
    try:
        now = _now_str()
        log_doc = {
            "chat_id": int(chat_id) if chat_id else 0,
            "group_title": "Portal",
            "action_type": action_type,
            "target_id": str(target_id),
            "username": username.lstrip("@") if username else "Bilinmiyor",
            "details": details,
            "timestamp": now,
            "datetime_obj": datetime.datetime.now()
        }
        logs_col.insert_one(log_doc)
    except Exception:
        pass


def get_recent_logs(limit=100, log_filter="all"):
    try:
        return list(logs_col.find({}, {"_id": 0, "datetime_obj": 0}).sort("_id", -1).limit(limit))
    except Exception:
        return []
